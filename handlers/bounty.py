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
    await state.set_state(None)
    text, enabled = await _build_bounty_board_text(db)
    await message.answer(text, reply_markup=_bounty_main_kb(enabled), parse_mode="HTML")


@router.callback_query(F.data == "bounty:menu")
async def bounty_menu_cb(callback: CallbackQuery, db, state: FSMContext):
    await state.set_state(None)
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
        await state.set_state(None)
        await message.answer("❌ Создание заказа отменено.")
        return

    canonical = await db.resolve_bounty_target_nick(raw_nick)
    if not canonical:
        await message.answer(
            "❌ Игрок с таким ником не найден на сервере.\n"
            "Проверьте правильность написания ника и попробуйте снова:",
            reply_markup=cancel_kb("bounty:menu"),
        )
        return

    user = await db.get_user(message.from_user.id)
    if user and str(user["game_nick"]).lower() == canonical.lower():
        await message.answer(
            "❌ Нельзя назначить награду за самого себя! Введите ник другого игрока:",
            reply_markup=cancel_kb("bounty:menu"),
        )
        return

    eco = await db.get_economy_config()
    min_rew = int(eco.get("eco_bounty_min_reward", 200))
    max_rew = int(eco.get("eco_bounty_max_reward", 50000))
    fee_pct = int(eco.get("eco_bounty_fee_percent", 10))
    bal = int(user["balance"] or 0) if user else 0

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
        await state.set_state(None)
        await message.answer("❌ Создание заказа отменено.")
        return

    try:
        reward = int(raw)
    except ValueError:
        await message.answer(
            "❌ Введите целое число монет:",
            reply_markup=cancel_kb("bounty:menu"),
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
    bal = int(user["balance"] or 0) if user else 0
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
    target_nick = str(data.get("target_nick", ""))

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
    await state.set_state(None)

    target_nick = str(data.get("target_nick", ""))
    reward = int(data.get("reward", 0))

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

    if getattr(settings, "kill_chat_id", 0):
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
                chat_id=settings.kill_chat_id,
                message_thread_id=getattr(settings, "kill_thread_id", None) or None,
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
    bid = int(callback.data.split(":")[2])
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
    bid = int(callback.data.split(":")[2])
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
import contextlib
import html
import logging

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from filters.admin import IsAdmin
from keyboards.menus import MenuBtn
from utils.ui import cancel_kb, notify_balance_change, safe_render_menu

router = Router(name="bounty_admin")
router.message.filter(IsAdmin())
router.callback_query.filter(IsAdmin())

logger = logging.getLogger(__name__)

BOUNTY_SETTING_LABELS: dict[str, tuple[str, str, int, int]] = {
    "eco_bounty_min_reward": ("💵 Мин. награда", "целое число ≥ 1", 1, 1_000_000),
    "eco_bounty_max_reward": ("💎 Макс. награда", "целое число ≥ 10", 10, 10_000_000),
    "eco_bounty_fee_percent": ("🏛 Комиссия сервера (%)", "от 0 до 90%", 0, 90),
    "eco_bounty_expire_hours": ("⏳ Срок контракта (часов)", "0 = бессрочно, макс. 720", 0, 720),
    "eco_bounty_auto_streak": ("🔥 Авто-розыск за серию", "кол-во киллов подряд (0 = выкл)", 0, 100),
    "eco_bounty_auto_reward": ("👑 Награда авто-розыска", "монет от Синдиката (≥ 10)", 10, 1_000_000),
}


class AdminBountyFSM(StatesGroup):
    wait_sys_nick = State()
    wait_sys_reward = State()
    wait_setting_val = State()


async def _render_admin_bounty_menu(target: Message | CallbackQuery, db) -> None:
    eco = await db.get_economy_config()
    enabled = int(eco.get("eco_bounty_enabled", 1)) == 1
    block_clan = int(eco.get("eco_bounty_block_clan", 1)) == 1
    min_rew = int(eco.get("eco_bounty_min_reward", 200))
    max_rew = int(eco.get("eco_bounty_max_reward", 50000))
    fee_pct = int(eco.get("eco_bounty_fee_percent", 10))
    exp_hrs = int(eco.get("eco_bounty_expire_hours", 72))
    auto_str = int(eco.get("eco_bounty_auto_streak", 5))
    auto_rew = int(eco.get("eco_bounty_auto_reward", 500))

    active_list = await db.get_active_bounties_list()
    total_pool = sum(int(r["reward"] or 0) for r in active_list)

    text = (
        "🎯 <b>Управление системой Bounty (Заказы на головы)</b>\n\n"
        f"• Статус системы: <b>{'🟢 Включена' if enabled else '🔴 Выключена'}</b>\n"
        f"• Активных контрактов: <b>{len(active_list)}</b> (банк: <b>{total_pool} 🪙</b>)\n"
        f"• Лимиты награды: <b>{min_rew} – {max_rew} 🪙</b>\n"
        f"• Комиссия сервера: <b>{fee_pct}%</b>\n"
        f"• Срок действия: <b>{f'{exp_hrs} ч.' if exp_hrs > 0 else 'Бессрочно'}</b>\n"
        f"• Запрет для соклановцев: <b>{'Да' if block_clan else 'Нет'}</b>\n"
        f"• Авто-розыск Синдиката: <b>{f'от {auto_str} киллов ({auto_rew} 🪙)' if auto_str > 0 else 'Выкл'}</b>"
    )

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(
                text="🔴 Выключить систему" if enabled else "🟢 Включить систему",
                callback_data="abounty:toggle:eco_bounty_enabled",
            ),
            InlineKeyboardButton(
                text=f"🛡 Анти-клан: {'ВКЛ' if block_clan else 'ВЫКЛ'}",
                callback_data="abounty:toggle:eco_bounty_block_clan",
            ),
        ],
        [
            InlineKeyboardButton(text="👑 Назначить системный заказ", callback_data="abounty:sys_add"),
            InlineKeyboardButton(text=f"📋 Активные ({len(active_list)})", callback_data="abounty:list"),
        ],
        [
            InlineKeyboardButton(text="💵 Мин. награда", callback_data="abounty:set:eco_bounty_min_reward"),
            InlineKeyboardButton(text="💎 Макс. награда", callback_data="abounty:set:eco_bounty_max_reward"),
        ],
        [
            InlineKeyboardButton(text="🏛 Комиссия %", callback_data="abounty:set:eco_bounty_fee_percent"),
            InlineKeyboardButton(text="⏳ Срок (часы)", callback_data="abounty:set:eco_bounty_expire_hours"),
        ],
        [
            InlineKeyboardButton(text="🔥 Серия авто-розыска", callback_data="abounty:set:eco_bounty_auto_streak"),
            InlineKeyboardButton(text="👑 Сумма авто-розыска", callback_data="abounty:set:eco_bounty_auto_reward"),
        ],
        [InlineKeyboardButton(text="⬅️ В админ-панель", callback_data="menu")],
    ])

    if isinstance(target, Message):
        await target.answer(text, reply_markup=kb, parse_mode="HTML")
    else:
        await safe_render_menu(target, text, kb)


@router.message(F.text == MenuBtn.ADMIN_BOUNTY)
async def admin_bounty_msg(message: Message, db, state: FSMContext):
    await state.set_state(None)
    await _render_admin_bounty_menu(message, db)


@router.callback_query(F.data == "abounty:menu")
async def admin_bounty_cb(callback: CallbackQuery, db, state: FSMContext):
    await state.set_state(None)
    await _render_admin_bounty_menu(callback, db)
    await callback.answer()


@router.callback_query(F.data.startswith("abounty:toggle:"))
async def admin_bounty_toggle(callback: CallbackQuery, db):
    key = callback.data.split(":", 2)[2]
    if key not in ("eco_bounty_enabled", "eco_bounty_block_clan"):
        await callback.answer("Неизвестный параметр", show_alert=True)
        return

    eco = await db.get_economy_config()
    new_val = 0 if int(eco.get(key, 1)) == 1 else 1
    await db.set_setting(key, str(new_val))
    await _render_admin_bounty_menu(callback, db)
    await callback.answer("✅ Настройка обновлена")
# ==================== ИЗМЕНЕНИЕ ЧИСЛОВЫХ НАСТРОЕК ====================

@router.callback_query(F.data.startswith("abounty:set:"))
async def admin_bounty_set_start(callback: CallbackQuery, db, state: FSMContext):
    key = callback.data.split(":", 2)[2]
    meta = BOUNTY_SETTING_LABELS.get(key)
    if not meta:
        await callback.answer("Неизвестный параметр", show_alert=True)
        return

    eco = await db.get_economy_config()
    cur_val = eco.get(key, 0)
    title, hint, _, _ = meta

    await state.update_data(edit_bounty_key=key)
    await state.set_state(AdminBountyFSM.wait_setting_val)
    await safe_render_menu(
        callback,
        f"⚙️ <b>{title}</b>\n"
        f"Текущее значение: <b>{cur_val}</b>\n\n"
        f"Введите новое значение ({hint}):",
        cancel_kb("abounty:menu"),
    )
    await callback.answer()


@router.message(AdminBountyFSM.wait_setting_val)
async def admin_bounty_set_save(message: Message, db, state: FSMContext):
    raw = (message.text or "").strip()
    if raw.lower() == "/cancel":
        await state.set_state(None)
        await message.answer("❌ Изменение отменено.")
        return

    data = await state.get_data()
    key = str(data.get("edit_bounty_key", ""))
    meta = BOUNTY_SETTING_LABELS.get(key)
    if not meta:
        await state.set_state(None)
        return

    title, hint, min_v, max_v = meta
    try:
        val = int(raw)
        if val < min_v or val > max_v:
            raise ValueError
    except ValueError:
        await message.answer(
            f"❌ Некорректное число. Введите целое число ({hint}):",
            reply_markup=cancel_kb("abounty:menu"),
        )
        return

    await db.set_setting(key, str(val))
    await state.set_state(None)
    await message.answer(
        f"✅ Параметр <b>{title}</b> обновлён: <b>{val}</b>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="⬅️ В настройки Bounty", callback_data="abounty:menu")]
        ]),
        parse_mode="HTML",
    )


# ==================== СИСТЕМНЫЙ ЗАКАЗ ОТ АДМИНИСТРАЦИИ ====================

@router.callback_query(F.data == "abounty:sys_add")
async def admin_bounty_sys_start(callback: CallbackQuery, state: FSMContext):
    await state.set_state(AdminBountyFSM.wait_sys_nick)
    await safe_render_menu(
        callback,
        "👑 <b>Системный заказ от Синдиката (Шаг 1/2)</b>\n\n"
        "Введите игровой никнейм цели (средства с вашего баланса не списываются):",
        cancel_kb("abounty:menu"),
    )
    await callback.answer()


@router.message(AdminBountyFSM.wait_sys_nick)
async def admin_bounty_sys_nick(message: Message, db, state: FSMContext):
    raw_nick = (message.text or "").strip()
    if raw_nick.lower() == "/cancel":
        await state.set_state(None)
        await message.answer("❌ Создание системного заказа отменено.")
        return

    canonical = await db.resolve_bounty_target_nick(raw_nick)
    if not canonical:
        await message.answer(
            "❌ Игрок с таким ником не найден в базе или логах сервера. Попробуйте снова:",
            reply_markup=cancel_kb("abounty:menu"),
        )
        return

    await state.update_data(sys_target_nick=canonical)
    await state.set_state(AdminBountyFSM.wait_sys_reward)
    await message.answer(
        f"🎯 Цель: <b>{html.escape(canonical)}</b>\n\n"
        f"<b>Шаг 2/2.</b> Введите сумму награды в монетах (целое число > 0):",
        reply_markup=cancel_kb("abounty:menu"),
        parse_mode="HTML",
    )
@router.message(AdminBountyFSM.wait_sys_reward)
async def admin_bounty_sys_save(message: Message, bot: Bot, db, settings, state: FSMContext):
    raw = (message.text or "").strip()
    if raw.lower() == "/cancel":
        await state.set_state(None)
        await message.answer("❌ Создание системного заказа отменено.")
        return

    try:
        reward = int(raw)
        if reward <= 0:
            raise ValueError
    except ValueError:
        await message.answer(
            "❌ Введите положительное целое число монет:",
            reply_markup=cancel_kb("abounty:menu"),
        )
        return

    data = await state.get_data()
    target_nick = str(data.get("sys_target_nick", ""))
    await state.set_state(None)

    ok, msg_text, info = await db.create_system_bounty(target_nick=target_nick, reward=reward)
    if ok and info and getattr(settings, "kill_chat_id", 0):
        with contextlib.suppress(TelegramAPIError):
            await bot.send_message(
                chat_id=settings.kill_chat_id,
                message_thread_id=getattr(settings, "kill_thread_id", None) or None,
                text=(
                    f"👑 <b>ОСОБЫЙ КОНТРАКТ ОТ СИНДИКАТА!</b>\n\n"
                    f"👤 <b>Цель:</b> {html.escape(info['target_nick'])}\n"
                    f"💰 <b>Награда за голову:</b> +{info['reward']} 🪙\n"
                    f"🏦 <b>Общий банк за цель:</b> {info['total_pool']} 🪙"
                ),
                parse_mode="HTML",
            )

    await message.answer(
        msg_text,
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="⬅️ В управление Bounty", callback_data="abounty:menu")]
        ]),
        parse_mode="HTML",
    )


# ==================== МОДЕРАЦИЯ АКТИВНЫХ КОНТРАКТОВ ====================

@router.callback_query(F.data == "abounty:list")
async def admin_bounty_list(callback: CallbackQuery, db):
    rows = await db.get_active_bounties_list()
    if not rows:
        await safe_render_menu(
            callback,
            "📋 <b>Активные контракты</b>\n\n<i>Сейчас нет ни одного активного заказа.</i>",
            InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="⬅️ Назад", callback_data="abounty:menu")]
            ]),
        )
        await callback.answer()
        return

    lines = [f"📋 <b>Активные контракты ({len(rows)})</b>\nНажмите на заказ, чтобы отменить его:\n"]
    kb_rows: list[list[InlineKeyboardButton]] = []
    for r in rows[:20]:
        bid = int(r["id"])
        tnick = str(r["target_nick"])
        rew = int(r["reward"] or 0)
        is_sys = int(r["is_system"] or 0) == 1
        issuer = "👑 Синдикат" if is_sys else str(r["issuer_nick"] or "Игрок")
        lines.append(f"• <b>#{bid}</b> | Цель: <b>{html.escape(tnick)}</b> | {rew} 🪙 | От: {html.escape(issuer)}")
        kb_rows.append([
            InlineKeyboardButton(
                text=f"🗑 #{bid}: {tnick} ({rew} 🪙)",
                callback_data=f"abounty:view:{bid}",
            )
        ])

    kb_rows.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="abounty:menu")])
    await safe_render_menu(callback, "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=kb_rows))
    await callback.answer()


@router.callback_query(F.data.startswith("abounty:view:"))
async def admin_bounty_view(callback: CallbackQuery, db):
    bid = int(callback.data.split(":")[2])
    b = await db.get_bounty_by_id(bid)
    if not b or str(b["status"]) != "active":
        await callback.answer("Контракт уже закрыт или не найден.", show_alert=True)
        await admin_bounty_list(callback, db)
        return

    is_sys = int(b["is_system"] or 0) == 1
    issuer = "👑 Синдикат (системный)" if is_sys else html.escape(str(b["issuer_nick"] or "Неизвестно"))
    exp = str(b["expires_at"]) if b["expires_at"] else "Бессрочно"

    text = (
        f"🎯 <b>Контракт #{bid}</b>\n\n"
        f"• Цель: <b>{html.escape(str(b['target_nick']))}</b>\n"
        f"• Награда: <b>{b['reward']} 🪙</b>\n"
        f"• Заказчик: {issuer}\n"
        f"• Истекает (UTC): <code>{exp}</code>"
    )

    kb_rows: list[list[InlineKeyboardButton]] = []
    if is_sys:
        kb_rows.append([
            InlineKeyboardButton(text="🗑 Закрыть системный заказ", callback_data=f"abounty:del:{bid}:0")
        ])
    else:
        kb_rows.append([
            InlineKeyboardButton(
                text=f"↩️ Отменить с возвратом ({b['reward']} 🪙)",
                callback_data=f"abounty:del:{bid}:1",
            )
        ])
        kb_rows.append([
            InlineKeyboardButton(
                text="🚫 Аннулировать БЕЗ возврата",
                callback_data=f"abounty:del:{bid}:0",
            )
        ])
    kb_rows.append([InlineKeyboardButton(text="⬅️ К списку контрактов", callback_data="abounty:list")])

    await safe_render_menu(callback, text, InlineKeyboardMarkup(inline_keyboard=kb_rows))
    await callback.answer()


@router.callback_query(F.data.startswith("abounty:del:"))
async def admin_bounty_delete(callback: CallbackQuery, bot: Bot, db):
    _, _, bid_str, refund_str = callback.data.split(":", 3)
    bid = int(bid_str)
    refund = refund_str == "1"

    ok, msg_text, info = await db.cancel_bounty(bid, refund_issuer=refund, reason_status="admin_cancelled")
    if ok and info and refund and info.get("issuer_tg_id") and int(info.get("refunded_amount") or 0) > 0:
        await notify_balance_change(
            bot=bot,
            telegram_id=int(info["issuer_tg_id"]),
            delta=int(info["refunded_amount"]),
            reason=f"Отмена контракта #{bid} на {info['target_nick']} администратором",
            new_balance=int(info["new_balance"] or 0),
        )

    await callback.answer("✅ Контракт закрыт", show_alert=True)
    await admin_bounty_list(callback, db)

