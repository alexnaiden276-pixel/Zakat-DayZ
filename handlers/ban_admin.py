import contextlib
from datetime import datetime, timezone
import html
import logging
import re

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from filters.admin import is_user_admin
from keyboards.menus import MenuBtn

router = Router()
logger = logging.getLogger(__name__)


class BanAdminStates(StatesGroup):
    wait_ban_nick = State()
    wait_manual_ban_hours = State()
    wait_zone_name = State()
    wait_zone_coords = State()
    wait_zone_radius = State()
    wait_zone_reason = State()
    wait_zone_ban_hours = State()
    wait_clan_sec_val = State()


async def _is_admin(db, user_id: int, settings) -> bool:
    """Проверяет права администратора как по ADMIN_IDS из .env, так и по роли в базе данных."""
    if user_id in getattr(settings, "admin_ids", ()):
        return True
    user = await db.fetchone("SELECT * FROM users WHERE telegram_id = ?", (user_id,))
    return is_user_admin(user, settings, user_id) if user else False


def parse_ban_hours_input(raw: str) -> int | None:
    """
    Парсит срок бана в часах.
    Поддерживает: '0' (перманентно), '6' / '6ч' / '6h' (часы), '2д' / '2d' (дни -> *24).
    """
    s = raw.strip().lower()
    if s in ("0", "перм", "перманент", "перманентно", "навсегда"):
        return 0
    if s.isdigit():
        val = int(s)
        return val if 0 <= val <= 87600 else None

    m = re.fullmatch(r"(\d+)\s*(ч|час|часа|часов|h|hr|hrs|д|дн|дня|дней|d|day|days)", s)
    if not m:
        return None
    num = int(m.group(1))
    unit = m.group(2)
    hours = num * 24 if unit.startswith(("д", "d")) else num
    return hours if 0 <= hours <= 87600 else None


def format_ban_hours(hours: int) -> str:
    """Красиво форматирует срок бана из часов."""
    h = int(hours or 0)
    if h <= 0:
        return "Перманентно"
    if h % 24 == 0:
        days = h // 24
        if days == 1:
            return "1 день (24 ч.)"
        if 2 <= days <= 4:
            return f"{days} дня ({h} ч.)"
        return f"{days} дней ({h} ч.)"
    return f"{h} ч."
def _main_ban_markup() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="🚫 Забанить игрока", callback_data="ban:add"),
            InlineKeyboardButton(text="✅ Список банов / Разбан", callback_data="ban:list"),
        ],
        [
            InlineKeyboardButton(text="🛡 Охрана клановых баз", callback_data="ban:clan_sec"),
        ],
        [
            InlineKeyboardButton(text="🏗 Зоны автобана: Стройка", callback_data="aban:list:build"),
            InlineKeyboardButton(text="⚔️ Зоны автобана: Убийство", callback_data="aban:list:kill"),
        ],
        [
            InlineKeyboardButton(text="🚪 Зоны автобана: Выход из игры", callback_data="aban:list:logout"),
        ],
        [
            InlineKeyboardButton(text="⬅️ В админ-панель", callback_data="adm:menu"),
        ],
    ])


async def _notify_ban_everywhere(
    bot,
    db,
    settings,
    nick: str,
    zone_name: str,
    reason_text: str,
) -> None:
    """Публикует бан в отдельную тему группы и отправляет ЛС игроку."""
    ban_chat_id = getattr(settings, "ban_chat_id", None)
    ban_thread_id = getattr(settings, "ban_thread_id", None)
    if ban_chat_id:
        with contextlib.suppress(Exception):
            await bot.send_message(
                chat_id=ban_chat_id,
                message_thread_id=ban_thread_id or None,
                text=(
                    f"🚨 <b>БЛОКИРОВКА НА СЕРВЕРЕ</b>\n\n"
                    f"👤 <b>Игрок:</b> <code>{html.escape(nick)}</code>\n"
                    f"📍 <b>Локация:</b> {html.escape(zone_name)}\n"
                    f"📋 <b>Причина:</b> {html.escape(reason_text)}"
                ),
                parse_mode="HTML",
            )

    user = await db.get_user_by_nick(nick)
    if user and user["telegram_id"]:
        with contextlib.suppress(Exception):
            await bot.send_message(
                chat_id=int(user["telegram_id"]),
                text=(
                    f"⛔ <b>Ваш игровой аккаунт заблокирован!</b>\n\n"
                    f"👤 <b>Игровой ник:</b> <code>{html.escape(nick)}</code>\n"
                    f"📍 <b>Локация:</b> {html.escape(zone_name)}\n"
                    f"📋 <b>Причина:</b> {html.escape(reason_text)}\n\n"
                    f"<i>Если вы считаете блокировку ошибочной — обратитесь в поддержку через меню бота.</i>"
                ),
                parse_mode="HTML",
            )


@router.message(F.text == MenuBtn.ADMIN_BANS)
async def ban_admin_menu_msg(message: Message, db, settings, state: FSMContext):
    if not await _is_admin(db, message.from_user.id, settings):
        return
    await state.set_state(None)
    await message.answer(
        "🔨 <b>Управление банами и гео-автобаном</b>\n\n"
        "• <b>Ручной бан / разбан</b> — управление бан-листом Nitrado (в часах/днях или навсегда).\n"
        "• <b>Охрана клановых баз</b> — настройка сигнализации, анти-релога и защиты от разбора.\n"
        "• <b>Зоны автобана</b> — круговые зоны (X, Z, радиус), где запрещена постройка, PvP-убийства или выход из игры.",
        reply_markup=_main_ban_markup(),
        parse_mode="HTML",
    )


@router.callback_query(F.data == "ban:menu")
async def ban_admin_menu(callback: CallbackQuery, db, settings, state: FSMContext):
    if not await _is_admin(db, callback.from_user.id, settings):
        return
    await state.set_state(None)
    with contextlib.suppress(TelegramBadRequest):
        await callback.message.edit_text(
            "🔨 <b>Управление банами и гео-автобаном</b>\n\n"
            "• <b>Ручной бан / разбан</b> — управление бан-листом Nitrado (в часах/днях или навсегда).\n"
            "• <b>Охрана клановых баз</b> — настройка сигнализации, анти-релога и защиты от разбора.\n"
            "• <b>Зоны автобана</b> — круговые зоны (X, Z, радиус), где запрещена постройка, PvP-убийства или выход из игры.",
            reply_markup=_main_ban_markup(),
            parse_mode="HTML",
        )
    await callback.answer()
# ==================== РУЧНОЙ БАН И РАЗБАН ====================

@router.callback_query(F.data == "ban:add")
async def ban_add_start(callback: CallbackQuery, db, settings, state: FSMContext):
    if not await _is_admin(db, callback.from_user.id, settings):
        return
    await state.set_state(BanAdminStates.wait_ban_nick)
    await callback.message.edit_text(
        "🚫 <b>Ручной бан игрока</b>\n\n"
        "Введите <b>точный игровой ник</b> (PSN / Gamertag), который нужно забанить\n"
        "(или <code>/cancel</code> для отмены):",
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(BanAdminStates.wait_ban_nick)
async def ban_add_process(message: Message, db, settings, state: FSMContext):
    if not await _is_admin(db, message.from_user.id, settings):
        await state.set_state(None)
        return

    nick = (message.text or "").strip()
    if nick.lower() == "/cancel":
        await state.set_state(None)
        await message.answer("Отменено.", reply_markup=_main_ban_markup())
        return

    if not nick:
        await message.answer("❌ Ник не может быть пустым. Введите игровой ник:")
        return

    user_row = await db.get_user_by_nick(nick)
    canonical_nick = str(user_row["game_nick"]).strip() if user_row else nick

    await state.update_data(manual_ban_nick=canonical_nick)
    await state.set_state(BanAdminStates.wait_manual_ban_hours)

    markup = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="1 час", callback_data="ban:mhours:1"),
            InlineKeyboardButton(text="6 часов", callback_data="ban:mhours:6"),
            InlineKeyboardButton(text="12 часов", callback_data="ban:mhours:12"),
        ],
        [
            InlineKeyboardButton(text="1 день (24ч)", callback_data="ban:mhours:24"),
            InlineKeyboardButton(text="2 дня (48ч)", callback_data="ban:mhours:48"),
            InlineKeyboardButton(text="7 дней (168ч)", callback_data="ban:mhours:168"),
        ],
        [
            InlineKeyboardButton(text="⛔ Перманентно (навсегда)", callback_data="ban:mhours:0"),
        ],
    ])
    await message.answer(
        f"🚫 Игрок: <code>{html.escape(canonical_nick)}</code>\n\n"
        "Выберите <b>срок блокировки</b> или введите своё значение (например: <code>3</code>, <code>6ч</code>, <code>2д</code>, <code>0</code> = навсегда):",
        reply_markup=markup,
        parse_mode="HTML",
    )


async def _execute_manual_ban(
    target: Message | CallbackQuery,
    db,
    nitrado_api,
    settings,
    state: FSMContext,
    ban_hours: int,
) -> None:
    data = await state.get_data()
    canonical_nick = str(data.get("manual_ban_nick") or "").strip()
    await state.set_state(None)

    if not canonical_nick:
        return

    ok = await nitrado_api.ban_player(canonical_nick)
    dur_label = format_ban_hours(ban_hours)
    reason_text = f"Блокировка администратором | Срок: {dur_label}"

    if ok:
        if ban_hours > 0:
            await db.add_temp_ban(canonical_nick, reason_text, ban_hours)
        else:
            await db.remove_temp_ban(canonical_nick)
        await _notify_ban_everywhere(
            bot=target.bot,
            db=db,
            settings=settings,
            nick=canonical_nick,
            zone_name="Администрирование сервера",
            reason_text=reason_text,
        )
        res_text = (
            f"✅ Игрок <code>{html.escape(canonical_nick)}</code> успешно добавлен в бан-лист Nitrado!\n"
            f"⏳ Срок: <b>{dur_label}</b>"
        )
    else:
        res_text = f"❌ Не удалось забанить <code>{html.escape(canonical_nick)}</code> через Nitrado API."

    if isinstance(target, Message):
        await target.answer(res_text, reply_markup=_main_ban_markup(), parse_mode="HTML")
    else:
        with contextlib.suppress(TelegramBadRequest):
            await target.message.edit_text(res_text, reply_markup=_main_ban_markup(), parse_mode="HTML")


@router.callback_query(BanAdminStates.wait_manual_ban_hours, F.data.startswith("ban:mhours:"))
async def ban_add_hours_cb(callback: CallbackQuery, db, nitrado_api, settings, state: FSMContext):
    if not await _is_admin(db, callback.from_user.id, settings):
        return
    hours = max(0, int(callback.data.split(":", 2)[2]))
    await _execute_manual_ban(callback, db, nitrado_api, settings, state, hours)
    await callback.answer()


@router.message(BanAdminStates.wait_manual_ban_hours)
async def ban_add_hours_msg(message: Message, db, nitrado_api, settings, state: FSMContext):
    if not await _is_admin(db, message.from_user.id, settings):
        await state.set_state(None)
        return

    raw = (message.text or "").strip()
    if raw.lower() == "/cancel":
        await state.set_state(None)
        await message.answer("Отменено.", reply_markup=_main_ban_markup())
        return

    hours = parse_ban_hours_input(raw)
    if hours is None:
        await message.answer(
            "❌ Неверный формат. Введите часы или дни (например: <code>6</code>, <code>12ч</code>, <code>2д</code>, <code>0</code> = навсегда):",
            parse_mode="HTML",
        )
        return

    await _execute_manual_ban(message, db, nitrado_api, settings, state, hours)
def _format_temp_ban_remaining(expires_at_str: str) -> str:
    try:
        exp_dt = datetime.fromisoformat(str(expires_at_str))
        if exp_dt.tzinfo is None:
            exp_dt = exp_dt.replace(tzinfo=timezone.utc)
        now_utc = datetime.now(timezone.utc)
        if exp_dt <= now_utc:
            return "истекает..."
        total_mins = int((exp_dt - now_utc).total_seconds() // 60)
        hours = total_mins // 60
        mins = total_mins % 60
        if hours >= 24:
            return f"ост. {hours // 24}д {hours % 24}ч"
        if hours > 0:
            return f"ост. {hours}ч {mins}м"
        return f"ост. {max(1, mins)}м"
    except ValueError:
        return "временный"


async def _render_ban_list(target: Message | CallbackQuery, db, nitrado_api, state: FSMContext) -> None:
    banned = await nitrado_api.get_banned_players()
    await state.update_data(ban_list_cache=banned)

    temp_rows = await db.get_all_temp_bans()
    temp_map = {str(r["game_nick"]).strip().lower(): str(r["expires_at"]) for r in temp_rows}

    if not banned:
        text = "✅ <b>Список забаненных игроков пуст.</b>"
        markup = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="⬅️ Назад", callback_data="ban:menu")]
        ])
    else:
        text = (
            f"🚫 <b>Забаненные игроки ({len(banned)}):</b>\n\n"
            "Нажмите на игрока, чтобы <b>разбанить</b> его:"
        )
        rows = []
        for idx, raw_entry in enumerate(banned[:40]):
            clean_entry = raw_entry.strip()
            resolved_nick = None
            if len(clean_entry) >= 30 and hasattr(db, "get_known_player_nick_by_full_id"):
                resolved_nick = await db.get_known_player_nick_by_full_id(clean_entry)

            display_name = resolved_nick or (
                f"{clean_entry[:8]}…{clean_entry[-6:]}" if len(clean_entry) >= 30 else clean_entry
            )
            lookup_key = (resolved_nick or clean_entry).lower()
            exp_str = temp_map.get(lookup_key)
            suffix = f" ({_format_temp_ban_remaining(exp_str)})" if exp_str else " (навсегда)"
            rows.append([
                InlineKeyboardButton(text=f"🔓 {display_name}{suffix}", callback_data=f"ban:unban_idx:{idx}")
            ])
        rows.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="ban:menu")])
        markup = InlineKeyboardMarkup(inline_keyboard=rows)

    if isinstance(target, Message):
        await target.answer(text, reply_markup=markup, parse_mode="HTML")
    else:
        with contextlib.suppress(TelegramBadRequest):
            await target.message.edit_text(text, reply_markup=markup, parse_mode="HTML")


@router.callback_query(F.data == "ban:list")
async def ban_list_show(callback: CallbackQuery, db, nitrado_api, settings, state: FSMContext):
    if not await _is_admin(db, callback.from_user.id, settings):
        return
    await callback.answer("Загружаю бан-лист...")
    await _render_ban_list(callback, db, nitrado_api, state)


@router.callback_query(F.data.startswith("ban:unban_idx:"))
async def ban_unban_by_index(callback: CallbackQuery, db, nitrado_api, settings, state: FSMContext):
    if not await _is_admin(db, callback.from_user.id, settings):
        return

    idx = int(callback.data.split(":", 2)[2])
    data = await state.get_data()
    cached: list[str] = data.get("ban_list_cache") or []

    if idx < 0 or idx >= len(cached):
        await callback.answer("Список устарел, обновляю...", show_alert=True)
        await _render_ban_list(callback, db, nitrado_api, state)
        return

    target = cached[idx].strip()
    resolved_nick = None
    if len(target) >= 30 and hasattr(db, "get_known_player_nick_by_full_id"):
        resolved_nick = await db.get_known_player_nick_by_full_id(target)

    ok = await nitrado_api.unban_player(target, db=db)
    if ok:
        await db.remove_temp_ban(target)
        if resolved_nick:
            await db.remove_temp_ban(resolved_nick)
        label = resolved_nick or target
        await callback.answer(f"✅ Игрок {label} разбанен!", show_alert=True)
    else:
        await callback.answer(f"❌ Ошибка разбана {resolved_nick or target}.", show_alert=True)

    await _render_ban_list(callback, db, nitrado_api, state)


@router.callback_query(F.data.startswith("ban:unban_direct:"))
async def ban_unban_direct(callback: CallbackQuery, db, nitrado_api, settings):
    if not await _is_admin(db, callback.from_user.id, settings):
        return

    target = callback.data.split(":", 2)[2].strip()
    if not target:
        return

    ok = await nitrado_api.unban_player(target, db=db)
    if ok:
        await db.remove_temp_ban(target)
        await callback.answer(f"✅ Игрок {target} разбанен!", show_alert=True)
        with contextlib.suppress(TelegramBadRequest):
            old_html = callback.message.html_text or callback.message.text or ""
            await callback.message.edit_text(
                f"{old_html}\n\n✅ <b>Разбанен администратором.</b>",
                parse_mode="HTML",
            )
    else:
        await callback.answer(f"❌ Не удалось разбанить {target}.", show_alert=True)

# ==================== ЗОНЫ ГЕО-АВТОБАНА ====================

def _kind_title(kind: str) -> str:
    return {
        "build": "🏗 Стройка",
        "kill": "⚔️ Убийство (PvP)",
        "logout": "🚪 Выход из игры (15 мин.)",
    }.get(kind, kind)


def _default_zone_reason(kind: str) -> str:
    return {
        "build": "Запрещённая постройка в недопустимой зоне",
        "kill": "PvP-убийство в запретной зоне",
        "logout": "Выход из игры в запретной зоне (не вернулся за 15 мин.)",
    }.get(kind, "Нарушение правил сервера")


async def _render_zones_list(target: Message | CallbackQuery, db, kind: str) -> None:
    zones = await db.get_autoban_zones(kind)
    title = _kind_title(kind)

    rows = [
        [InlineKeyboardButton(text="➕ Добавить зону", callback_data=f"aban:add:{kind}")],
    ]
    for z in zones:
        b_hours = int(z["ban_hours"] or 0)
        b_short = "навсегда" if b_hours <= 0 else format_ban_hours(b_hours)
        rows.append([
            InlineKeyboardButton(
                text=f"🗑 {z['name']} (R:{float(z['radius']):.0f}м | {b_short})",
                callback_data=f"aban:del:{kind}:{z['id']}",
            )
        ])
    rows.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="ban:menu")])

    text = (
        f"📍 <b>Зоны автобана — {title}</b>\n\n"
        f"Активных зон: <b>{len(zones)}</b>\n"
        + ("Нажмите на зону ниже, чтобы удалить её:" if zones else "<i>Пока нет ни одной зоны.</i>")
    )

    markup = InlineKeyboardMarkup(inline_keyboard=rows)
    if isinstance(target, Message):
        await target.answer(text, reply_markup=markup, parse_mode="HTML")
    else:
        with contextlib.suppress(TelegramBadRequest):
            await target.message.edit_text(text, reply_markup=markup, parse_mode="HTML")


@router.callback_query(F.data.startswith("aban:list:"))
async def aban_list_zones(callback: CallbackQuery, db, settings, state: FSMContext):
    if not await _is_admin(db, callback.from_user.id, settings):
        return
    await state.set_state(None)
    kind = callback.data.split(":", 2)[2]
    await _render_zones_list(callback, db, kind)
    await callback.answer()


@router.callback_query(F.data.startswith("aban:del:"))
async def aban_delete_zone(callback: CallbackQuery, db, settings):
    if not await _is_admin(db, callback.from_user.id, settings):
        return
    _, _, kind, zone_id_str = callback.data.split(":", 3)
    await db.delete_autoban_zone(int(zone_id_str))
    await callback.answer("🗑 Зона удалена!", show_alert=True)
    await _render_zones_list(callback, db, kind)


@router.callback_query(F.data.startswith("aban:add:"))
async def aban_add_start(callback: CallbackQuery, db, settings, state: FSMContext):
    if not await _is_admin(db, callback.from_user.id, settings):
        return
    kind = callback.data.split(":", 2)[2]
    await state.update_data(zone_kind=kind)
    await state.set_state(BanAdminStates.wait_zone_name)

    await callback.message.edit_text(
        f"➕ <b>Новая зона автобана ({_kind_title(kind)})</b>\n\n"
        "Шаг 1/5: Введите <b>название зоны</b> (например: <code>Трейд-зона Зеленогорск</code>)\n"
        "или <code>/cancel</code> для отмены:",
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(BanAdminStates.wait_zone_name)
async def aban_process_name(message: Message, db, settings, state: FSMContext):
    if not await _is_admin(db, message.from_user.id, settings):
        await state.set_state(None)
        return

    name = (message.text or "").strip()
    if name.lower() == "/cancel":
        await state.set_state(None)
        await message.answer("Добавление зоны отменено.", reply_markup=_main_ban_markup())
        return

    if not name or len(name) > 80:
        await message.answer("❌ Название должно быть от 1 до 80 символов. Введите снова:")
        return

    await state.update_data(zone_name=name)
    await state.set_state(BanAdminStates.wait_zone_coords)
    await message.answer(
        "Шаг 2/5: Введите координаты центра зоны <b>X</b> и <b>Z</b> через пробел\n"
        "(например: <code>3715 5980</code>):",
        parse_mode="HTML",
    )


@router.message(BanAdminStates.wait_zone_coords)
async def aban_process_coords(message: Message, db, settings, state: FSMContext):
    if not await _is_admin(db, message.from_user.id, settings):
        await state.set_state(None)
        return

    raw = (message.text or "").strip()
    if raw.lower() == "/cancel":
        await state.set_state(None)
        await message.answer("Добавление зоны отменено.", reply_markup=_main_ban_markup())
        return

    parts = raw.replace(",", " ").split()
    if len(parts) != 2:
        await message.answer("❌ Нужно ввести ровно два числа: <code>X Z</code> (например: <code>3715 5980</code>):", parse_mode="HTML")
        return

    try:
        x_val = float(parts[0])
        z_val = float(parts[1])
    except ValueError:
        await message.answer("❌ Координаты должны быть числами. Попробуйте снова:")
        return

    await state.update_data(zone_x=x_val, zone_z=z_val)
    await state.set_state(BanAdminStates.wait_zone_radius)
    await message.answer(
        "Шаг 3/5: Введите <b>радиус зоны в метрах</b> (например: <code>300</code>):",
        parse_mode="HTML",
    )


@router.message(BanAdminStates.wait_zone_radius)
async def aban_process_radius(message: Message, db, settings, state: FSMContext):
    if not await _is_admin(db, message.from_user.id, settings):
        await state.set_state(None)
        return

    raw = (message.text or "").strip()
    if raw.lower() == "/cancel":
        await state.set_state(None)
        await message.answer("Добавление зоны отменено.", reply_markup=_main_ban_markup())
        return

    try:
        radius = float(raw.replace(",", "."))
        if radius <= 0 or radius > 20000:
            raise ValueError
    except ValueError:
        await message.answer("❌ Радиус должен быть числом от 1 до 20000 метров. Введите снова:")
        return

    data = await state.get_data()
    kind = data["zone_kind"]
    default_reason = _default_zone_reason(kind)

    await state.update_data(zone_radius=radius)
    await state.set_state(BanAdminStates.wait_zone_reason)
    await message.answer(
        "Шаг 4/5: Введите <b>причину бана</b>, которая будет указана в посте и ЛС нарушителю\n"
        f"(или отправьте <code>-</code>, чтобы оставить стандартную: <i>«{html.escape(default_reason)}»</i>):",
        parse_mode="HTML",
    )


@router.message(BanAdminStates.wait_zone_reason)
async def aban_process_reason(message: Message, db, settings, state: FSMContext):
    if not await _is_admin(db, message.from_user.id, settings):
        await state.set_state(None)
        return

    raw_reason = (message.text or "").strip()
    if raw_reason.lower() == "/cancel":
        await state.set_state(None)
        await message.answer("Добавление зоны отменено.", reply_markup=_main_ban_markup())
        return

    data = await state.get_data()
    kind = data["zone_kind"]
    reason = _default_zone_reason(kind) if raw_reason in ("-", "") else raw_reason[:200]

    await state.update_data(zone_reason=reason)
    await state.set_state(BanAdminStates.wait_zone_ban_hours)

    markup = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="1 час", callback_data="aban:bhours:1"),
            InlineKeyboardButton(text="6 часов", callback_data="aban:bhours:6"),
            InlineKeyboardButton(text="12 часов", callback_data="aban:bhours:12"),
        ],
        [
            InlineKeyboardButton(text="1 день (24ч)", callback_data="aban:bhours:24"),
            InlineKeyboardButton(text="2 дня (48ч)", callback_data="aban:bhours:48"),
            InlineKeyboardButton(text="7 дней (168ч)", callback_data="aban:bhours:168"),
        ],
        [
            InlineKeyboardButton(text="⛔ Перманентно (навсегда)", callback_data="aban:bhours:0"),
        ],
    ])
    await message.answer(
        "Шаг 5/5: Выберите <b>срок бана</b> для нарушителей в этой зоне\n"
        "(или введите своё значение в часах/днях, например: <code>3</code>, <code>6ч</code>, <code>2д</code>, <code>0</code> = навсегда):",
        reply_markup=markup,
        parse_mode="HTML",
    )

async def _finalize_autoban_zone(target: Message | CallbackQuery, db, state: FSMContext, ban_hours: int) -> None:
    data = await state.get_data()
    kind = data["zone_kind"]
    name = data["zone_name"]
    x_val = data["zone_x"]
    z_val = data["zone_z"]
    radius = data["zone_radius"]
    reason = data["zone_reason"]

    await db.add_autoban_zone(
        kind=kind,
        name=name,
        x=x_val,
        z=z_val,
        radius=radius,
        reason=reason,
        ban_hours=ban_hours,
    )
    await state.set_state(None)

    markup = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📋 К списку зон", callback_data=f"aban:list:{kind}")],
        [InlineKeyboardButton(text="⬅️ В меню банов", callback_data="ban:menu")],
    ])
    text = (
        f"✅ <b>Зона автобана создана!</b>\n\n"
        f"• <b>Тип:</b> {_kind_title(kind)}\n"
        f"• <b>Название:</b> {html.escape(name)}\n"
        f"• <b>Центр:</b> <code>X: {x_val} | Z: {z_val}</code>\n"
        f"• <b>Радиус:</b> <code>{radius:.0f} м</code>\n"
        f"• <b>Срок бана:</b> <b>{format_ban_hours(ban_hours)}</b>\n"
        f"• <b>Причина бана:</b> {html.escape(reason)}"
    )
    if isinstance(target, Message):
        await target.answer(text, reply_markup=markup, parse_mode="HTML")
    else:
        with contextlib.suppress(TelegramBadRequest):
            await target.message.edit_text(text, reply_markup=markup, parse_mode="HTML")


@router.callback_query(BanAdminStates.wait_zone_ban_hours, F.data.startswith("aban:bhours:"))
async def aban_process_ban_hours_cb(callback: CallbackQuery, db, settings, state: FSMContext):
    if not await _is_admin(db, callback.from_user.id, settings):
        return
    hours = max(0, int(callback.data.split(":", 2)[2]))
    await _finalize_autoban_zone(callback, db, state, hours)
    await callback.answer()


@router.message(BanAdminStates.wait_zone_ban_hours)
async def aban_process_ban_hours_msg(message: Message, db, settings, state: FSMContext):
    if not await _is_admin(db, message.from_user.id, settings):
        await state.set_state(None)
        return

    raw = (message.text or "").strip()
    if raw.lower() == "/cancel":
        await state.set_state(None)
        await message.answer("Добавление зоны отменено.", reply_markup=_main_ban_markup())
        return

    hours = parse_ban_hours_input(raw)
    if hours is None:
        await message.answer(
            "❌ Неверный формат. Введите часы или дни (например: <code>6</code>, <code>12ч</code>, <code>2д</code>, <code>0</code> = навсегда):",
            parse_mode="HTML",
        )
        return

    await _finalize_autoban_zone(message, db, state, hours)


# ==================== АДМИН-НАСТРОЙКИ: ОХРАНА КЛАНОВЫХ БАЗ ====================

_CLAN_SEC_PARAMS: dict[str, tuple[str, int, int]] = {
    "eco_group_sec_radius": ("Радиус охраны базы (в метрах, например 100)", 10, 2000),
    "eco_group_sec_hours": ("Срок действия подписки в ЧАСАХ (168 = 7 дней)", 1, 8760),
    "eco_group_sec_return_min": ("Время на возврат в игру при выходе (в минутах, например 15)", 1, 180),
    "eco_group_sec_cooldown_sec": ("Кулдаун повторной тревоги сигнализации (в секундах, например 300)", 30, 86400),
    "eco_group_sec_setup_cost": ("Единая цена подключения охраны (монет)", 0, 1000000),
    "eco_group_sec_extend_cost": ("Единая цена продления охраны (монет)", 0, 1000000),
    "eco_group_sec_ban_hours": ("Срок бана нарушителей охраны (в часах/днях, 0 = перманентно)", 0, 87600),
    "eco_group_sec_warmup_min": ("Прогрев после поднятия флага (в минутах, например 15)", 0, 240),
    "eco_group_sec_min_clan_dist": ("Мин. дистанция до охраны другого клана (в метрах, например 250)", 0, 5000),
    "eco_group_sec_min_zone_dist": ("Мин. дистанция до запретных/опасных зон сервера (в метрах, например 300)", 0, 5000),
    "eco_group_sec_max_allies": ("Макс. записей в белом списке союзников базы", 0, 50),
}


async def _render_clan_sec_admin(target: Message | CallbackQuery, db) -> None:
    eco = await db.get_economy_config()
    sec_on = int(eco.get("eco_group_sec_enabled", 1)) == 1
    alarm_on = int(eco.get("eco_group_sec_alarm_on", 1)) == 1
    antilog_on = int(eco.get("eco_group_sec_antilog_on", 1)) == 1
    dismantle_on = int(eco.get("eco_group_sec_dismantle_on", 1)) == 1
    raid_off = int(eco.get("eco_group_sec_disable_dismantle_on_raid", 1)) == 1

    radius = int(eco.get("eco_group_sec_radius", 100))
    hours = int(eco.get("eco_group_sec_hours", 168))
    days_hint = f" ({hours // 24} дн.)" if hours % 24 == 0 else ""
    ret_min = int(eco.get("eco_group_sec_return_min", 15))
    cd_sec = int(eco.get("eco_group_sec_cooldown_sec", 300))
    setup_cost = int(eco.get("eco_group_sec_setup_cost", 3000))
    extend_cost = int(eco.get("eco_group_sec_extend_cost", 2500))
    ban_hours = int(eco.get("eco_group_sec_ban_hours", 0))
    warmup_min = int(eco.get("eco_group_sec_warmup_min", 15))
    min_clan_dist = int(eco.get("eco_group_sec_min_clan_dist", 250))
    min_zone_dist = int(eco.get("eco_group_sec_min_zone_dist", 300))
    max_allies = int(eco.get("eco_group_sec_max_allies", 5))

    text = (
        "🛡 <b>Настройки единой охраны клановых баз</b>\n\n"
        f"• 🛡 <b>Общий статус:</b> {'🟢 Включена' if sec_on else '🔴 Отключена'} | "
        f"🚨 <b>Сигн.:</b> {'🟢' if alarm_on else '🔴'} | "
        f"🚪 <b>Выход:</b> {'🟢' if antilog_on else '🔴'} | "
        f"🪓 <b>Разбор:</b> {'🟢' if dismantle_on else '🔴'}\n"
        f"• 💥 <b>Отключать бан за разбор в рейд-тайм:</b> {'🟢 Да' if raid_off else '🔴 Нет'}\n\n"
        f"• 📏 <b>Радиус охраны:</b> <code>{radius} м</code> | 🔥 <b>Прогрев:</b> <code>{warmup_min} мин.</code>\n"
        f"• 📅 <b>Срок подписки:</b> <code>{hours} ч.{days_hint}</code> | ⏱ <b>Возврат:</b> <code>{ret_min} мин.</code>\n"
        f"• 🔕 <b>Кулдаун тревоги:</b> <code>{cd_sec} сек.</code> | 🤝 <b>Союзников:</b> <code>до {max_allies}</code>\n"
        f"• 📐 <b>Мин. дистанция (кланы / зоны):</b> <code>{min_clan_dist} м</code> / <code>{min_zone_dist} м</code>\n"
        f"• 💰 <b>Подключение / продление:</b> <code>{setup_cost} 🪙</code> / <code>{extend_cost} 🪙</code>\n"
        f"• ⛔ <b>Срок бана нарушителей:</b> <b>{format_ban_hours(ban_hours)}</b>\n\n"
        "<i>Нажмите на параметр ниже, чтобы изменить его:</i>"
    )
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(
                text=f"🛡 Система: {'ВКЛ 🟢' if sec_on else 'ВЫКЛ 🔴'}",
                callback_data="csec:toggle:eco_group_sec_enabled",
            ),
            InlineKeyboardButton(
                text=f"🚨 Сигн.: {'ВКЛ' if alarm_on else 'ВЫКЛ'}",
                callback_data="csec:toggle:eco_group_sec_alarm_on",
            ),
        ],
        [
            InlineKeyboardButton(
                text=f"🚪 Анти-выход: {'ВКЛ' if antilog_on else 'ВЫКЛ'}",
                callback_data="csec:toggle:eco_group_sec_antilog_on",
            ),
            InlineKeyboardButton(
                text=f"🪓 Разбор: {'ВКЛ' if dismantle_on else 'ВЫКЛ'}",
                callback_data="csec:toggle:eco_group_sec_dismantle_on",
            ),
        ],
        [
            InlineKeyboardButton(
                text=f"💥 Разбор в рейд-тайм: {'ОТКЛ 🟢' if raid_off else 'БАНИТЬ 🔴'}",
                callback_data="csec:toggle:eco_group_sec_disable_dismantle_on_raid",
            ),
        ],
        [
            InlineKeyboardButton(text=f"📏 Радиус ({radius} м)", callback_data="csec:edit:eco_group_sec_radius"),
            InlineKeyboardButton(text=f"📅 Срок ({hours} ч.)", callback_data="csec:edit:eco_group_sec_hours"),
        ],
        [
            InlineKeyboardButton(text=f"⏱ Возврат ({ret_min} м)", callback_data="csec:edit:eco_group_sec_return_min"),
            InlineKeyboardButton(text=f"🔥 Прогрев ({warmup_min} м)", callback_data="csec:edit:eco_group_sec_warmup_min"),
        ],
        [
            InlineKeyboardButton(text=f"🔕 Кулдаун ({cd_sec} с)", callback_data="csec:edit:eco_group_sec_cooldown_sec"),
            InlineKeyboardButton(text=f"🤝 Союзники ({max_allies})", callback_data="csec:edit:eco_group_sec_max_allies"),
        ],
        [
            InlineKeyboardButton(text=f"📐 До кланов ({min_clan_dist} м)", callback_data="csec:edit:eco_group_sec_min_clan_dist"),
            InlineKeyboardButton(text=f"🚧 До зон ({min_zone_dist} м)", callback_data="csec:edit:eco_group_sec_min_zone_dist"),
        ],
        [
            InlineKeyboardButton(text=f"💰 Подкл. ({setup_cost} 🪙)", callback_data="csec:edit:eco_group_sec_setup_cost"),
            InlineKeyboardButton(text=f"⏳ Продл. ({extend_cost} 🪙)", callback_data="csec:edit:eco_group_sec_extend_cost"),
        ],
        [
            InlineKeyboardButton(text=f"⛔ Срок бана: {format_ban_hours(ban_hours)}", callback_data="csec:ban_term"),
        ],
        [
            InlineKeyboardButton(text="📋 Базы кланов под охраной", callback_data="csec:bases"),
        ],
        [
            InlineKeyboardButton(text="⬅️ Назад в меню банов", callback_data="ban:menu"),
        ],
    ])
    if isinstance(target, Message):
        await target.answer(text, reply_markup=markup, parse_mode="HTML")
    else:
        with contextlib.suppress(TelegramBadRequest):
            await target.message.edit_text(text, reply_markup=markup, parse_mode="HTML")
@router.callback_query(F.data == "ban:clan_sec")
async def ban_clan_sec_menu(callback: CallbackQuery, db, settings, state: FSMContext):
    if not await _is_admin(db, callback.from_user.id, settings):
        return
    await state.set_state(None)
    await _render_clan_sec_admin(callback, db)
    await callback.answer()


@router.callback_query(F.data == "csec:ban_term")
async def ban_clan_sec_ban_term_menu(callback: CallbackQuery, db, settings):
    if not await _is_admin(db, callback.from_user.id, settings):
        return
    eco = await db.get_economy_config()
    cur_hours = int(eco.get("eco_group_sec_ban_hours", 0))

    markup = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="1 час", callback_data="csec:set_banhours:1"),
            InlineKeyboardButton(text="6 часов", callback_data="csec:set_banhours:6"),
            InlineKeyboardButton(text="12 часов", callback_data="csec:set_banhours:12"),
        ],
        [
            InlineKeyboardButton(text="1 день (24ч)", callback_data="csec:set_banhours:24"),
            InlineKeyboardButton(text="2 дня (48ч)", callback_data="csec:set_banhours:48"),
            InlineKeyboardButton(text="7 дней (168ч)", callback_data="csec:set_banhours:168"),
        ],
        [
            InlineKeyboardButton(text="⛔ Перманентно (навсегда)", callback_data="csec:set_banhours:0"),
        ],
        [
            InlineKeyboardButton(text="✏️ Ввести свой срок (часы / дни)", callback_data="csec:edit:eco_group_sec_ban_hours"),
        ],
        [
            InlineKeyboardButton(text="⬅️ Назад", callback_data="ban:clan_sec"),
        ],
    ])
    with contextlib.suppress(TelegramBadRequest):
        await callback.message.edit_text(
            f"⛔ <b>Срок бана за нарушение охраны клановой базы</b>\n\n"
            f"Текущее значение: <b>{format_ban_hours(cur_hours)}</b>\n\n"
            "Выберите готовый вариант или введите свой срок (например: <code>3ч</code>, <code>12</code> или <code>2д</code>):",
            reply_markup=markup,
            parse_mode="HTML",
        )
    await callback.answer()


@router.callback_query(F.data.startswith("csec:set_banhours:"))
async def ban_clan_sec_set_banhours(callback: CallbackQuery, db, settings):
    if not await _is_admin(db, callback.from_user.id, settings):
        return
    hours = max(0, int(callback.data.split(":", 2)[2]))
    await db.set_setting("eco_group_sec_ban_hours", str(hours))
    await callback.answer(f"✅ Срок бана: {format_ban_hours(hours)}", show_alert=True)
    await _render_clan_sec_admin(callback, db)


@router.callback_query(F.data.startswith("csec:toggle:"))
async def ban_clan_sec_toggle(callback: CallbackQuery, db, settings):
    if not await _is_admin(db, callback.from_user.id, settings):
        return
    key = callback.data.split(":", 2)[2]
    allowed = {
        "eco_group_sec_enabled",
        "eco_group_sec_alarm_on",
        "eco_group_sec_antilog_on",
        "eco_group_sec_dismantle_on",
        "eco_group_sec_disable_dismantle_on_raid",
    }
    if key not in allowed:
        return
    eco = await db.get_economy_config()
    new_val = 0 if int(eco.get(key, 1)) == 1 else 1
    await db.set_setting(key, str(new_val))
    await callback.answer("✅ Настройка обновлена!")
    await _render_clan_sec_admin(callback, db)


@router.callback_query(F.data.startswith("csec:edit:"))
async def ban_clan_sec_edit_prompt(callback: CallbackQuery, db, settings, state: FSMContext):
    if not await _is_admin(db, callback.from_user.id, settings):
        return
    key = callback.data.split(":", 2)[2]
    if key not in _CLAN_SEC_PARAMS:
        return

    label, min_v, max_v = _CLAN_SEC_PARAMS[key]
    await state.update_data(csec_key=key)
    await state.set_state(BanAdminStates.wait_clan_sec_val)

    hint = (
        "Введите срок в часах или днях (например: <code>6</code>, <code>12ч</code>, <code>2д</code>, <code>0</code> = навсегда)"
        if key == "eco_group_sec_ban_hours"
        else f"Введите целое число от <code>{min_v}</code> до <code>{max_v}</code>"
    )
    await callback.message.edit_text(
        f"✏️ <b>Изменение параметра охраны</b>\n\n"
        f"Параметр: <b>{html.escape(label)}</b>\n"
        f"{hint} (или <code>/cancel</code> для отмены):",
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(BanAdminStates.wait_clan_sec_val)
async def ban_clan_sec_edit_save(message: Message, db, settings, state: FSMContext):
    if not await _is_admin(db, message.from_user.id, settings):
        await state.set_state(None)
        return

    raw = (message.text or "").strip()
    if raw.lower() == "/cancel":
        await state.set_state(None)
        await _render_clan_sec_admin(message, db)
        return

    data = await state.get_data()
    key = str(data.get("csec_key", ""))
    if key not in _CLAN_SEC_PARAMS:
        await state.set_state(None)
        return

    label, min_v, max_v = _CLAN_SEC_PARAMS[key]
    if key == "eco_group_sec_ban_hours":
        val = parse_ban_hours_input(raw)
        if val is None:
            await message.answer("❌ Неверный формат. Введите часы или дни (например: 6, 12ч, 2д, 0 = навсегда):")
            return
    else:
        try:
            val = int(raw)
            if not (min_v <= val <= max_v):
                raise ValueError
        except ValueError:
            await message.answer(f"❌ Введите целое число от {min_v} до {max_v} (или /cancel):")
            return

    await db.set_setting(key, str(val))
    await state.set_state(None)
    disp = format_ban_hours(val) if key == "eco_group_sec_ban_hours" else str(val)
    await message.answer(f"✅ Сохранено: <b>{html.escape(label)}</b> = <code>{disp}</code>", parse_mode="HTML")
    await _render_clan_sec_admin(message, db)


@router.callback_query(F.data == "csec:bases")
async def ban_clan_sec_bases_list(callback: CallbackQuery, db, settings):
    if not await _is_admin(db, callback.from_user.id, settings):
        return

    bases = await db.get_all_group_alarms_admin()
    rows = []
    lines = ["📋 <b>Клановые базы с установленной охраной:</b>\n"]

    if not bases:
        lines.append("<i>Ни одна группировка пока не установила охрану базы.</i>")
    else:
        for b in bases:
            gname = html.escape(str(b["group_name"]))
            gtag = html.escape(str(b["group_tag"]))
            lines.append(
                f"• <b>{gname} [{gtag}]</b> — <code>X:{float(b['x']):.0f} Z:{float(b['z']):.0f}</code>"
            )
            rows.append([
                InlineKeyboardButton(
                    text=f"🗑 Сбросить базу: {b['group_name']} [{b['group_tag']}]",
                    callback_data=f"csec:del_base:{b['group_id']}",
                )
            ])

    rows.append([InlineKeyboardButton(text="⬅️ Назад к настройкам охраны", callback_data="ban:clan_sec")])
    with contextlib.suppress(TelegramBadRequest):
        await callback.message.edit_text(
            "\n".join(lines),
            reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
            parse_mode="HTML",
        )
    await callback.answer()


@router.callback_query(F.data.startswith("csec:del_base:"))
async def ban_clan_sec_del_base(callback: CallbackQuery, db, settings):
    if not await _is_admin(db, callback.from_user.id, settings):
        return
    gid = int(callback.data.split(":", 2)[2])
    await db.delete_group_alarm(gid)
    await callback.answer("🗑 Охранная точка клана удалена.", show_alert=True)
    await ban_clan_sec_bases_list(callback, db, settings)
