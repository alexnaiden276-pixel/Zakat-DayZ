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
        await callback.answer(f"Неизвестный параметр: {key}", show_alert=True)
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

    eco = await db.get_economy_config()
    if key == "eco_bounty_min_reward" and val > int(eco.get("eco_bounty_max_reward", 50000)):
        await message.answer(
            "❌ Минимальная награда не может быть больше максимальной:",
            reply_markup=cancel_kb("abounty:menu"),
        )
        return
    if key == "eco_bounty_max_reward" and val < int(eco.get("eco_bounty_min_reward", 200)):
        await message.answer(
            "❌ Максимальная награда не может быть меньше минимальной:",
            reply_markup=cancel_kb("abounty:menu"),
        )
        return

    await db.set_setting(key, str(val))
    await state.set_state(None)
    await message.answer(
        f"✅ Параметр <b>{title}</b> обновлён: <b>{val}</b>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="⬅️ В управление Bounty", callback_data="abounty:menu")]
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
    if ok and info and getattr(settings, "bounty_chat_id", 0):
        with contextlib.suppress(TelegramAPIError):
            await bot.send_message(
                chat_id=settings.bounty_chat_id,
                message_thread_id=settings.bounty_thread_id or None,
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
