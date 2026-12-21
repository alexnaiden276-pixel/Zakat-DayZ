import contextlib
import html
import logging

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from keyboards.menus import MenuBtn
from utils.ui import cancel_kb, safe_render_menu

router = Router(name="bounty")
logger = logging.getLogger(__name__)


class CreateBountyFSM(StatesGroup):
    wait_target = State()
    wait_reward = State()
    wait_anonymity = State()


def _resolve_bounty_destination(settings) -> tuple[int, int | None]:
    """Определяет чат и тему для анонсов Bounty с приоритетом BOUNTY_* -> TARGET_* -> KILL_*."""
    bounty_chat = getattr(settings, "bounty_chat_id", None)
    bounty_thread = getattr(settings, "bounty_thread_id", None)
    if bounty_chat:
        return int(bounty_chat), int(bounty_thread) if bounty_thread is not None else None
    if bounty_thread is not None:
        base_chat = getattr(settings, "target_chat_id", None) or getattr(settings, "kill_chat_id", 0)
        return int(base_chat), int(bounty_thread)

    target_chat = getattr(settings, "target_chat_id", None)
    if target_chat:
        target_thread = getattr(settings, "target_thread_id", None)
        return int(target_chat), int(target_thread) if target_thread is not None else None

    kill_chat = getattr(settings, "kill_chat_id", 0)
    kill_thread = getattr(settings, "kill_thread_id", None)
    return int(kill_chat or 0), int(kill_thread) if kill_thread is not None else None


def _bounty_main_kb(enabled: bool = True) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if enabled:
        rows.append([InlineKeyboardButton(text="➕ Назначить награду за голову", callback_data="bounty:new")])
    rows.append([
        InlineKeyboardButton(text="📜 Мои заказы", callback_data="bounty:mine"),
        InlineKeyboardButton(text="🔄 Обновить", callback_data="bounty:menu"),
    ])
    rows.append([InlineKeyboardButton(text="⬅️ В главное меню", callback_data="menu")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _build_bounty_board_text(db) -> tuple[str, bool]:
    eco = await db.get_economy_config()
    enabled = int(eco.get("eco_bounty_enabled", 1)) == 1
    min_rew = int(eco.get("eco_bounty_min_reward", 200))
    fee_pct = int(eco.get("eco_bounty_fee_percent", 10))
    expire_hrs = int(eco.get("eco_bounty_expire_hours", 72))

    targets = await db.get_active_bounty_targets()
    lines = ["🎯 <b>ДОСКА ЗАКАЗОВ ЗА ГОЛОВЫ (BOUNTY)</b>\n"]
    if not enabled:
        lines.append("⚠️ <i>Приём новых заказов временно приостановлен администрацией.</i>\n")

    if not targets:
        lines.append("🕊 <i>Активных контрактов сейчас нет. Станьте первым заказчиком!</i>")
    else:
        lines.append(f"🔥 <b>Разыскиваемые цели ({len(targets)}):</b>\n")
        for idx, t in enumerate(targets[:20], start=1):
            nick = html.escape(str(t["target_nick"]))
            pool = int(t["total_reward"] or 0)
            cnt = int(t["contracts_count"] or 1)
            sys_badge = " 👑 <i>(Синдикат)</i>" if int(t["has_system"] or 0) == 1 else ""
            cnt_note = f" • {cnt} контр." if cnt > 1 else ""
            lines.append(f"{idx}. <b>{nick}</b> — 💰 <b>{pool} 🪙</b>{cnt_note}{sys_badge}")

    expire_str = f"{expire_hrs} ч." if expire_hrs > 0 else "бессрочно"
    lines.append(
        f"\nℹ️ <i>Условия: мин. награда <b>{min_rew} 🪙</b> • комиссия <b>{fee_pct}%</b> • срок <b>{expire_str}</b>.\n"
        "Устраните цель в PvP на сервере, чтобы автоматически забрать весь банк!</i>"
    )
    return "\n".join(lines), enabled


@router.message(F.text == MenuBtn.BOUNTY)
async def bounty_menu_msg(message: Message, db, state: FSMContext):
    await state.clear()
    text, enabled = await _build_bounty_board_text(db)
    await message.answer(text, reply_markup=_bounty_main_kb(enabled), parse_mode="HTML")


@router.callback_query(F.data == "bounty:menu")
async def bounty_menu_cb(callback: CallbackQuery, db, state: FSMContext):
    await state.clear()
    text, enabled = await _build_bounty_board_text(db)
    await safe_render_menu(callback, text, _bounty_main_kb(enabled))
    await callback.answer()
# ==================== СОЗДАНИЕ КОНТРАКТА (FSM) ====================


@router.callback_query(F.data == "bounty:new")
async def bounty_new_start(callback: CallbackQuery, db, state: FSMContext):
    eco = await db.get_economy_config()
    if int(eco.get("eco_bounty_enabled", 1)) != 1:
        await callback.answer("Система заказов временно отключена.", show_alert=True)
        return

    user = await db.get_user(callback.from_user.id)
    if not user:
        await callback.answer("Сначала завершите регистрацию.", show_alert=True)
        return

    await state.clear()
    await state.set_state(CreateBountyFSM.wait_target)
    await safe_render_menu(
        callback,
        "🎯 <b>Новый заказ на голову (Шаг 1/3)</b>\n\n"
        "Введите точный игровой никнейм цели (PSN / ник на сервере):",
        cancel_kb("bounty:menu"),
    )
    await callback.answer()


@router.message(CreateBountyFSM.wait_target)
async def bounty_new_target(message: Message, db, state: FSMContext):
    raw_nick = (message.text or "").strip()
    if raw_nick.lower() == "/cancel":
        await state.clear()
        text, enabled = await _build_bounty_board_text(db)
        await message.answer(
            f"❌ Создание заказа отменено.\n\n{text}",
            reply_markup=_bounty_main_kb(enabled),
            parse_mode="HTML",
        )
        return

    canonical = await db.resolve_bounty_target_nick(raw_nick)
    if not canonical:
        await message.answer(
            "❌ Игрок с таким ником не найден на сервере.\n"
            "Проверьте правильность написания ника и попробуйте снова:",
            reply_markup=cancel_kb("bounty:menu"),
            parse_mode="HTML",
        )
        return

    user = await db.get_user(message.from_user.id)
    if not user:
        await state.clear()
        await message.answer("❌ Профиль не найден. Нажмите /start.")
        return

    if str(user["game_nick"]).lower() == canonical.lower():
        await message.answer(
            "❌ Нельзя назначить награду за самого себя! Введите ник другого игрока:",
            reply_markup=cancel_kb("bounty:menu"),
            parse_mode="HTML",
        )
        return

    eco = await db.get_economy_config()
    min_rew = int(eco.get("eco_bounty_min_reward", 200))
    max_rew = int(eco.get("eco_bounty_max_reward", 50000))
    fee_pct = int(eco.get("eco_bounty_fee_percent", 10))
    bal = int(user["balance"] or 0)

    await state.update_data(target_nick=canonical)
    await state.set_state(CreateBountyFSM.wait_reward)
    await message.answer(
        f"🎯 Цель: <b>{html.escape(canonical)}</b>\n"
        f"💰 Ваш баланс: <b>{bal} 🪙</b>\n\n"
        f"<b>Шаг 2/3.</b> Введите сумму награды для охотника (от <b>{min_rew}</b> до <b>{max_rew}</b> 🪙).\n"
        f"<i>Сверх награды будет удержана комиссия сервера: {fee_pct}%.</i>",
        reply_markup=cancel_kb("bounty:menu"),
        parse_mode="HTML",
    )


@router.message(CreateBountyFSM.wait_reward)
async def bounty_new_reward(message: Message, db, state: FSMContext):
    raw = (message.text or "").strip()
    if raw.lower() == "/cancel":
        await state.clear()
        text, enabled = await _build_bounty_board_text(db)
        await message.answer(
            f"❌ Создание заказа отменено.\n\n{text}",
            reply_markup=_bounty_main_kb(enabled),
            parse_mode="HTML",
        )
        return

    try:
        reward = int(raw)
    except ValueError:
        await message.answer(
            "❌ Введите целое число монет:",
            reply_markup=cancel_kb("bounty:menu"),
            parse_mode="HTML",
        )
        return

    eco = await db.get_economy_config()
    min_rew = int(eco.get("eco_bounty_min_reward", 200))
    max_rew = int(eco.get("eco_bounty_max_reward", 50000))
    fee_pct = max(0, int(eco.get("eco_bounty_fee_percent", 10)))

    if reward < min_rew or reward > max_rew:
        await message.answer(
            f"❌ Сумма награды должна быть от <b>{min_rew}</b> до <b>{max_rew}</b> 🪙. Попробуйте снова:",
            reply_markup=cancel_kb("bounty:menu"),
            parse_mode="HTML",
        )
        return

    fee = (reward * fee_pct + 99) // 100 if fee_pct > 0 else 0
    total_cost = reward + fee

    user = await db.get_user(message.from_user.id)
    if not user:
        await state.clear()
        await message.answer("❌ Профиль не найден. Нажмите /start.")
        return

    bal = int(user["balance"] or 0)
    if bal < total_cost:
        await message.answer(
            f"❌ Недостаточно монет!\n"
            f"Награда: <b>{reward}</b> + комиссия ({fee_pct}%): <b>{fee}</b> = <b>{total_cost} 🪙</b>.\n"
            f"Ваш баланс: <b>{bal} 🪙</b>. Введите меньшую сумму:",
            reply_markup=cancel_kb("bounty:menu"),
            parse_mode="HTML",
        )
        return

    data = await state.get_data()
    target_nick = str(data.get("target_nick", "")).strip()
    if not target_nick:
        await state.clear()
        await message.answer("❌ Данные сессии устарели. Начните создание заказа заново.")
        return

    await state.update_data(reward=reward)
    await state.set_state(CreateBountyFSM.wait_anonymity)

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="👤 Публично (указать мой ник)", callback_data="bounty:confirm:0")],
        [InlineKeyboardButton(text="🕵️ Анонимно (скрыть заказчика)", callback_data="bounty:confirm:1")],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="bounty:menu")],
    ])
    await message.answer(
        f"📋 <b>Подтверждение контракта (Шаг 3/3)</b>\n\n"
        f"• Цель: <b>{html.escape(target_nick)}</b>\n"
        f"• Награда охотнику: <b>{reward} 🪙</b>\n"
        f"• Комиссия сервера ({fee_pct}%): <b>{fee} 🪙</b>\n"
        f"• Итого к списанию: <b>{total_cost} 🪙</b>\n\n"
        f"Как опубликовать заказ в общем канале?",
        reply_markup=kb,
        parse_mode="HTML",
    )
@router.callback_query(CreateBountyFSM.wait_anonymity, F.data.startswith("bounty:confirm:"))
async def bounty_new_confirm(callback: CallbackQuery, bot: Bot, db, settings, state: FSMContext):
    is_anon = callback.data.split(":")[2] == "1"
    data = await state.get_data()
    await state.clear()

    target_nick = str(data.get("target_nick", "")).strip()
    reward = int(data.get("reward", 0))
    if not target_nick or reward <= 0:
        await callback.answer("Данные заказа устарели. Начните заново.", show_alert=True)
        return

    ok, msg_text, info = await db.create_player_bounty(
        issuer_tg_id=callback.from_user.id,
        target_nick=target_nick,
        reward=reward,
        is_anonymous=is_anon,
    )
    if not ok or not info:
        await safe_render_menu(
            callback,
            msg_text,
            InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="⬅️ К доске заказов", callback_data="bounty:menu")]
            ]),
        )
        await callback.answer()
        return

    dest_chat, dest_thread = _resolve_bounty_destination(settings)
    if dest_chat:
        issuer_label = "🕵️ <i>Анонимный заказчик</i>" if is_anon else f"<b>{html.escape(info['issuer_nick'])}</b>"
        announce_text = (
            f"🎯 <b>НОВЫЙ ЗАКАЗ НА ГОЛОВУ!</b>\n\n"
            f"👤 <b>Цель:</b> {html.escape(info['target_nick'])}\n"
            f"💰 <b>Награда по контракту:</b> +{info['reward']} 🪙\n"
            f"🏦 <b>Общий банк за цель:</b> {info['total_pool']} 🪙\n"
            f"📝 <b>Заказчик:</b> {issuer_label}"
        )
        with contextlib.suppress(TelegramAPIError):
            await bot.send_message(
                chat_id=dest_chat,
                message_thread_id=dest_thread,
                text=announce_text,
                parse_mode="HTML",
            )

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📜 Мои заказы", callback_data="bounty:mine")],
        [InlineKeyboardButton(text="⬅️ К доске заказов", callback_data="bounty:menu")],
    ])
    await safe_render_menu(
        callback,
        f"{msg_text}\n\n"
        f"• Списано: <b>{info['total_cost']} 🪙</b> (вкл. комиссию {info['fee']} 🪙)\n"
        f"• Остаток на балансе: <b>{info['new_balance']} 🪙</b>\n"
        f"• Общий банк за голову <b>{html.escape(info['target_nick'])}</b>: <b>{info['total_pool']} 🪙</b>",
        kb,
    )
    await callback.answer("✅ Контракт размещён!")


# ==================== МОИ ЗАКАЗЫ И ОТМЕНА ====================


@router.callback_query(F.data == "bounty:mine")
async def bounty_my_list(callback: CallbackQuery, db):
    rows = await db.get_user_active_bounties(callback.from_user.id)
    if not rows:
        await safe_render_menu(
            callback,
            "📜 <b>Мои активные заказы</b>\n\n<i>У вас сейчас нет активных контрактов.</i>",
            InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="➕ Назначить награду", callback_data="bounty:new")],
                [InlineKeyboardButton(text="⬅️ К доске заказов", callback_data="bounty:menu")],
            ]),
        )
        await callback.answer()
        return

    lines = ["📜 <b>Мои активные заказы</b>\n"]
    kb_rows: list[list[InlineKeyboardButton]] = []
    for r in rows:
        bid = int(r["id"])
        tnick = html.escape(str(r["target_nick"]))
        rew = int(r["reward"] or 0)
        anon_tag = " (Анонимно)" if int(r["is_anonymous"] or 0) == 1 else ""
        lines.append(f"• <b>#{bid}</b> на <b>{tnick}</b> — <b>{rew} 🪙</b>{anon_tag}")
        kb_rows.append([
            InlineKeyboardButton(
                text=f"❌ Отозвать #{bid} ({r['target_nick']} — {rew} 🪙)",
                callback_data=f"bounty:cancel_ask:{bid}",
            )
        ])

    lines.append("\n<i>При отзыве заказа возвращается сумма награды (комиссия сервера не возвращается).</i>")
    kb_rows.append([InlineKeyboardButton(text="⬅️ К доске заказов", callback_data="bounty:menu")])

    await safe_render_menu(callback, "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=kb_rows))
    await callback.answer()


@router.callback_query(F.data.startswith("bounty:cancel_ask:"))
async def bounty_cancel_ask(callback: CallbackQuery, db):
    try:
        bid = int(callback.data.split(":")[2])
    except (IndexError, ValueError):
        await callback.answer("Некорректный ID контракта.", show_alert=True)
        return

    b = await db.get_bounty_by_id(bid)
    if not b or str(b["status"]) != "active" or int(b["issuer_tg_id"] or 0) != callback.from_user.id:
        await callback.answer("Контракт не найден или уже закрыт.", show_alert=True)
        return

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"✅ Да, отозвать (+{b['reward']} 🪙)", callback_data=f"bounty:cancel_yes:{bid}")],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="bounty:mine")],
    ])
    await safe_render_menu(
        callback,
        f"⚠️ Отозвать контракт <b>#{bid}</b> на игрока <b>{html.escape(str(b['target_nick']))}</b>?\n\n"
        f"На ваш баланс вернётся <b>{b['reward']} 🪙</b>.",
        kb,
    )
    await callback.answer()


@router.callback_query(F.data.startswith("bounty:cancel_yes:"))
async def bounty_cancel_yes(callback: CallbackQuery, db):
    try:
        bid = int(callback.data.split(":")[2])
    except (IndexError, ValueError):
        await callback.answer("Некорректный ID контракта.", show_alert=True)
        return

    b = await db.get_bounty_by_id(bid)
    if not b or str(b["status"]) != "active" or int(b["issuer_tg_id"] or 0) != callback.from_user.id:
        await callback.answer("Контракт не найден или уже закрыт.", show_alert=True)
        return

    ok, msg_text, info = await db.cancel_bounty(bid, refund_issuer=True, reason_status="cancelled")
    if ok and info:
        await callback.answer(f"Возвращено +{info['refunded_amount']} 🪙", show_alert=True)
    else:
        await callback.answer(msg_text, show_alert=True)

    await bounty_my_list(callback, db)
