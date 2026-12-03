import asyncio
import contextlib
import html
import logging

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from filters.admin import IsAdmin
from keyboards.menus import MenuBtn
from services.group_topic import (
    release_or_delete_topic_post,
    sync_all_groups_with_flag,
    sync_group_topic_post,
)

router = Router(name="groups_admin")
router.message.filter(IsAdmin())
router.callback_query.filter(IsAdmin())

logger = logging.getLogger(__name__)
PAGE_SIZE = 10


class AdminFlags(StatesGroup):
    add_name = State()
    add_photo = State()
    rename_name = State()
    replace_photo = State()


class AdminGroups(StatesGroup):
    edit_cost = State()
    edit_default_limit = State()
    edit_alarm_setup_cost = State()
    edit_alarm_extend_cost = State()
    edit_alarm_hours = State()
    edit_alarm_radius = State()
    rename_group = State()
    retag_group = State()
    edit_group_limit = State()
    add_member_nick = State()
# ==========================================
# ГЛАВНОЕ МЕНЮ АДМИНКИ КЛАНОВ И ФЛАГОВ
# ==========================================

@router.message(F.text == MenuBtn.ADMIN_CLANS)
@router.message(F.text == "🏳️ Управление флагами")
@router.message(Command("flags", "clans"))
@router.callback_query(F.data == "agroups:menu")
async def admin_clans_menu(
    event: Message | CallbackQuery,
    db,
    state: FSMContext | None = None,
) -> None:
    if state:
        await state.clear()

    eco = await db.get_economy_config()
    create_cost = int(eco.get("eco_group_create_cost", 0))
    max_members = int(eco.get("eco_group_max_members", 10))
    alarm_setup = int(eco.get("eco_group_alarm_setup_cost", 1000))
    alarm_extend = int(eco.get("eco_group_alarm_extend_cost", 300))
    alarm_hours = int(eco.get("eco_group_alarm_hours", 24))
    alarm_radius = int(eco.get("eco_group_alarm_radius", 100))

    cnt_row = await db.fetchone("SELECT COUNT(*) AS cnt FROM groups")
    total_groups = int(cnt_row["cnt"]) if cnt_row else 0

    text = (
        "🛡 <b>Управление группировками и флагами</b>\n\n"
        f"• Всего кланов на сервере: <b>{total_groups}</b>\n"
        f"• Стоимость создания клана: <b>{create_cost} 🪙</b>\n"
        f"• Стандартный лимит бойцов: <b>{max_members} чел.</b>\n\n"
        "🚨 <b>Настройки клановой сигнализации:</b>\n"
        f"• Установка точки: <b>{alarm_setup} 🪙</b>\n"
        f"• Продление: <b>{alarm_extend} 🪙</b> за <b>{alarm_hours} ч.</b>\n"
        f"• Радиус срабатывания: <b>{alarm_radius} м</b>\n\n"
        "Выберите раздел для настройки:"
    )
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"📋 Список кланов ({total_groups})", callback_data="agroups:list:0")],
        [InlineKeyboardButton(text="🏳️ Управление флагами", callback_data="aflags:menu")],
        [
            InlineKeyboardButton(text="💰 Цена клана", callback_data="agroups:set_cost"),
            InlineKeyboardButton(text="👥 Лимит бойцов", callback_data="agroups:set_limit"),
        ],
        [
            InlineKeyboardButton(text="🚨 Установка сигн.", callback_data="agroups:alarm_setup_cost"),
            InlineKeyboardButton(text="⏳ Продление сигн.", callback_data="agroups:alarm_extend_cost"),
        ],
        [
            InlineKeyboardButton(text="🕒 Срок сигн. (ч.)", callback_data="agroups:alarm_hours"),
            InlineKeyboardButton(text="📡 Радиус сигн. (м)", callback_data="agroups:alarm_radius"),
        ],
    ])

    if isinstance(event, Message):
        await event.answer(text, reply_markup=markup, parse_mode="HTML")
    else:
        with contextlib.suppress(TelegramAPIError):
            await event.message.edit_text(text, reply_markup=markup, parse_mode="HTML")
        await event.answer()


# ==========================================
# ГЛОБАЛЬНЫЕ НАСТРОЙКИ КЛАНОВ И СИГНАЛИЗАЦИИ
# ==========================================

@router.callback_query(F.data == "agroups:set_cost")
async def agroups_set_cost_prompt(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(AdminGroups.edit_cost)
    await callback.message.edit_text(
        "Введите новую <b>стоимость создания группировки</b> в монетах (<code>0</code> — бесплатно) или /cancel:",
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(AdminGroups.edit_cost)
async def agroups_set_cost_save(message: Message, state: FSMContext, db) -> None:
    raw = (message.text or "").strip()
    if raw.lower() == "/cancel":
        await state.clear()
        await admin_clans_menu(message, db, state)
        return
    if not raw.isdigit():
        await message.answer(
            "❌ Введите целое неотрицательное число (например: <code>500</code> или <code>0</code>):",
            parse_mode="HTML",
        )
        return

    val = int(raw)
    await db.update_economy_setting("eco_group_create_cost", val)
    await state.clear()
    await message.answer(f"✅ Стоимость создания группировки установлена: <b>{val} 🪙</b>", parse_mode="HTML")
    await admin_clans_menu(message, db, state)


@router.callback_query(F.data == "agroups:set_limit")
async def agroups_set_limit_prompt(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(AdminGroups.edit_default_limit)
    await callback.message.edit_text(
        "Введите <b>стандартный лимит участников</b> в клане (от 2 до 100) или /cancel:",
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(AdminGroups.edit_default_limit)
async def agroups_set_limit_save(message: Message, state: FSMContext, db) -> None:
    raw = (message.text or "").strip()
    if raw.lower() == "/cancel":
        await state.clear()
        await admin_clans_menu(message, db, state)
        return
    if not raw.isdigit() or not (2 <= int(raw) <= 100):
        await message.answer("❌ Введите число от 2 до 100:")
        return

    val = int(raw)
    await db.update_economy_setting("eco_group_max_members", val)
    await state.clear()
    await message.answer(f"✅ Стандартный лимит участников установлен: <b>{val} чел.</b>", parse_mode="HTML")
    await admin_clans_menu(message, db, state)
@router.callback_query(F.data == "agroups:alarm_setup_cost")
async def agroups_alarm_setup_cost_prompt(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(AdminGroups.edit_alarm_setup_cost)
    await callback.message.edit_text(
        "Введите <b>стоимость установки / переноса сигнализации</b> в монетах (<code>0</code> — бесплатно) или /cancel:",
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(AdminGroups.edit_alarm_setup_cost)
async def agroups_alarm_setup_cost_save(message: Message, state: FSMContext, db) -> None:
    raw = (message.text or "").strip()
    if raw.lower() == "/cancel":
        await state.clear()
        await admin_clans_menu(message, db, state)
        return
    if not raw.isdigit():
        await message.answer("❌ Введите целое неотрицательное число:")
        return

    val = int(raw)
    await db.update_economy_setting("eco_group_alarm_setup_cost", val)
    await state.clear()
    await message.answer(f"✅ Цена установки сигнализации: <b>{val} 🪙</b>", parse_mode="HTML")
    await admin_clans_menu(message, db, state)


@router.callback_query(F.data == "agroups:alarm_extend_cost")
async def agroups_alarm_extend_cost_prompt(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(AdminGroups.edit_alarm_extend_cost)
    await callback.message.edit_text(
        "Введите <b>стоимость продления сигнализации</b> в монетах (<code>0</code> — бесплатно) или /cancel:",
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(AdminGroups.edit_alarm_extend_cost)
async def agroups_alarm_extend_cost_save(message: Message, state: FSMContext, db) -> None:
    raw = (message.text or "").strip()
    if raw.lower() == "/cancel":
        await state.clear()
        await admin_clans_menu(message, db, state)
        return
    if not raw.isdigit():
        await message.answer("❌ Введите целое неотрицательное число:")
        return

    val = int(raw)
    await db.update_economy_setting("eco_group_alarm_extend_cost", val)
    await state.clear()
    await message.answer(f"✅ Цена продления сигнализации: <b>{val} 🪙</b>", parse_mode="HTML")
    await admin_clans_menu(message, db, state)


@router.callback_query(F.data == "agroups:alarm_hours")
async def agroups_alarm_hours_prompt(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(AdminGroups.edit_alarm_hours)
    await callback.message.edit_text(
        "Введите <b>срок действия сигнализации в часах</b> за одну оплату (от 1 до 720) или /cancel:",
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(AdminGroups.edit_alarm_hours)
async def agroups_alarm_hours_save(message: Message, state: FSMContext, db) -> None:
    raw = (message.text or "").strip()
    if raw.lower() == "/cancel":
        await state.clear()
        await admin_clans_menu(message, db, state)
        return
    if not raw.isdigit() or not (1 <= int(raw) <= 720):
        await message.answer("❌ Введите число часов от 1 до 720:")
        return

    val = int(raw)
    await db.update_economy_setting("eco_group_alarm_hours", val)
    await state.clear()
    await message.answer(f"✅ Срок действия сигнализации установлен: <b>{val} ч.</b>", parse_mode="HTML")
    await admin_clans_menu(message, db, state)


@router.callback_query(F.data == "agroups:alarm_radius")
async def agroups_alarm_radius_prompt(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(AdminGroups.edit_alarm_radius)
    await callback.message.edit_text(
        "Введите <b>радиус срабатывания сигнализации в метрах</b> (от 10 до 1000) или /cancel:",
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(AdminGroups.edit_alarm_radius)
async def agroups_alarm_radius_save(message: Message, state: FSMContext, db) -> None:
    raw = (message.text or "").strip()
    if raw.lower() == "/cancel":
        await state.clear()
        await admin_clans_menu(message, db, state)
        return
    if not raw.isdigit() or not (10 <= int(raw) <= 1000):
        await message.answer("❌ Введите число метров от 10 до 1000:")
        return

    val = int(raw)
    await db.update_economy_setting("eco_group_alarm_radius", val)
    await state.clear()
    await message.answer(f"✅ Радиус сигнализации установлен: <b>{val} м</b>", parse_mode="HTML")
    await admin_clans_menu(message, db, state)
# ==========================================
# СПИСОК КЛАНОВ И КАРТОЧКА КЛАНА
# ==========================================

@router.callback_query(F.data.startswith("agroups:list:"))
async def agroups_list(callback: CallbackQuery, db) -> None:
    page = max(0, int(callback.data.split(":")[2]))
    offset = page * PAGE_SIZE

    total_row = await db.fetchone("SELECT COUNT(*) AS cnt FROM groups")
    total = int(total_row["cnt"]) if total_row else 0

    rows_db = await db.fetchall(
        """SELECT g.id, g.name, g.tag, g.flag_name,
                  (SELECT COUNT(*) FROM users WHERE group_id = g.id) AS members_cnt
           FROM groups g
           ORDER BY members_cnt DESC, g.name ASC
           LIMIT ? OFFSET ?""",
        (PAGE_SIZE, offset),
    )

    kb_rows: list[list[InlineKeyboardButton]] = []
    for g in rows_db:
        kb_rows.append([
            InlineKeyboardButton(
                text=f"🏴 {g['name']} [{g['tag']}] ({g['members_cnt']} чел.)",
                callback_data=f"agroups:item:{g['id']}",
            )
        ])

    nav: list[InlineKeyboardButton] = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="⬅️ Пред.", callback_data=f"agroups:list:{page - 1}"))
    if offset + PAGE_SIZE < total:
        nav.append(InlineKeyboardButton(text="След. ➡️", callback_data=f"agroups:list:{page + 1}"))
    if nav:
        kb_rows.append(nav)

    kb_rows.append([InlineKeyboardButton(text="⬅️ В меню кланов", callback_data="agroups:menu")])

    text = (
        f"📋 <b>Список группировок (стр. {page + 1})</b>\n"
        "Выберите клан для управления:"
        if rows_db
        else "📋 <b>Список группировок</b>\n\n<i>На сервере пока нет ни одного клана.</i>"
    )
    await callback.message.edit_text(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=kb_rows), parse_mode="HTML")
    await callback.answer()


async def _render_admin_group_detail(callback: CallbackQuery, db, group_id: int) -> bool:
    group = await db.fetchone("SELECT * FROM groups WHERE id = ?", (group_id,))
    if not group:
        await callback.answer("Группировка не найдена.", show_alert=True)
        return False

    eco = await db.get_economy_config()
    default_limit = int(eco.get("eco_group_max_members", 10))
    cur_limit = int(group["max_members"] or default_limit)
    limit_note = f"{cur_limit} (индив.)" if group["max_members"] else f"{cur_limit} (общий)"

    alarm = await db.get_group_alarm(group_id)
    if alarm:
        st_alarm = "🟢 Вкл" if int(alarm["is_enabled"]) == 1 else "🔴 Выкл"
        exp_str = f" | до <code>{alarm['expires_at']}</code> UTC" if alarm["expires_at"] else ""
        alarm_line = (
            f"🚨 Сигнализация: <b>{st_alarm}</b> "
            f"(<code>X: {alarm['x']:.0f} | Z: {alarm['z']:.0f}</code>, R={int(alarm['radius'])} м{exp_str})"
        )
    else:
        alarm_line = "🚨 Сигнализация: <i>не установлена</i>"

    members = await db.get_group_members(group_id)
    lines = [
        f"🏴 <b>{html.escape(str(group['name']))} [{html.escape(str(group['tag']))}]</b> (ID: <code>{group_id}</code>)",
        f"🏳️ Флаг: <b>{html.escape(str(group['flag_name'] or 'Без флага'))}</b>",
        f"👥 Участников: <b>{len(members)} / {limit_note}</b>",
        alarm_line,
        f"📝 Описание: <i>{html.escape(str(group['description'] or 'Нет'))}</i>",
        "",
        "<b>Состав:</b>",
    ]
    for m in members:
        badge = {"leader": "👑", "officer": "🎖", "player": "👤"}.get(m["role"], "👤")
        lines.append(f"• {badge} <code>{html.escape(str(m['game_nick']))}</code> (TG: <code>{m['telegram_id']}</code>)")

    markup = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="✏️ Название", callback_data=f"agroups:rename:{group_id}"),
            InlineKeyboardButton(text="🏷 Тег", callback_data=f"agroups:retag:{group_id}"),
        ],
        [
            InlineKeyboardButton(text="🏳️ Сменить флаг", callback_data=f"agroups:flag:{group_id}"),
            InlineKeyboardButton(text="👥 Лимит мест", callback_data=f"agroups:limit:{group_id}"),
        ],
        [
            InlineKeyboardButton(text="➕ Добавить игрока", callback_data=f"agroups:add_m:{group_id}"),
            InlineKeyboardButton(text="👤 Участники / Лидер", callback_data=f"agroups:members:{group_id}"),
        ],
        [InlineKeyboardButton(text="🔄 Обновить пост в теме", callback_data=f"agroups:sync:{group_id}")],
        [InlineKeyboardButton(text="💥 Распустить клан", callback_data=f"agroups:del_ask:{group_id}")],
        [InlineKeyboardButton(text="⬅️ К списку кланов", callback_data="agroups:list:0")],
    ])

    await callback.message.edit_text("\n".join(lines), reply_markup=markup, parse_mode="HTML")
    return True


@router.callback_query(F.data.startswith("agroups:item:"))
async def agroups_item_detail(callback: CallbackQuery, db) -> None:
    group_id = int(callback.data.split(":")[2])
    if await _render_admin_group_detail(callback, db, group_id):
        await callback.answer()


@router.callback_query(F.data.startswith("agroups:sync:"))
async def agroups_force_sync(callback: CallbackQuery, db, bot: Bot, settings) -> None:
    group_id = int(callback.data.split(":")[2])
    await sync_group_topic_post(bot, db, settings, group_id)
    await callback.answer("✅ Карточка в теме сервера синхронизирована!", show_alert=True)
# --- Переименование / Тег / Лимит ---

@router.callback_query(F.data.startswith("agroups:rename:"))
async def agroups_rename_prompt(callback: CallbackQuery, state: FSMContext) -> None:
    group_id = int(callback.data.split(":")[2])
    await state.update_data(ag_id=group_id)
    await state.set_state(AdminGroups.rename_group)
    await callback.message.edit_text(
        "Введите <b>новое название группировки</b> (3–40 символов) или /cancel:",
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(AdminGroups.rename_group)
async def agroups_rename_save(message: Message, state: FSMContext, db, bot: Bot, settings) -> None:
    name = (message.text or "").strip()
    data = await state.get_data()
    group_id = data.get("ag_id")
    await state.clear()
    if name.lower() == "/cancel" or not group_id:
        await message.answer("Отменено.")
        return
    if not (3 <= len(name) <= 40):
        await message.answer("❌ Название должно быть от 3 до 40 символов.")
        return
    try:
        await db.execute("UPDATE groups SET name = ? WHERE id = ?", (name, group_id))
    except Exception:
        await message.answer("❌ Такое название уже занято другим кланом.")
        return
    await sync_group_topic_post(bot, db, settings, group_id)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⬅️ К клану", callback_data=f"agroups:item:{group_id}")]
    ])
    await message.answer(
        f"✅ Название изменено на <b>{html.escape(name)}</b>!",
        reply_markup=kb,
        parse_mode="HTML",
    )


@router.callback_query(F.data.startswith("agroups:retag:"))
async def agroups_retag_prompt(callback: CallbackQuery, state: FSMContext) -> None:
    group_id = int(callback.data.split(":")[2])
    await state.update_data(ag_id=group_id)
    await state.set_state(AdminGroups.retag_group)
    await callback.message.edit_text(
        "Введите <b>новый тег группировки</b> (2–8 букв/цифр) или /cancel:",
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(AdminGroups.retag_group)
async def agroups_retag_save(message: Message, state: FSMContext, db, bot: Bot, settings) -> None:
    tag = (message.text or "").strip().upper()
    data = await state.get_data()
    group_id = data.get("ag_id")
    await state.clear()
    if tag.lower() == "/cancel" or not group_id:
        await message.answer("Отменено.")
        return
    if not (2 <= len(tag) <= 8) or not tag.isalnum():
        await message.answer("❌ Тег должен содержать 2–8 букв или цифр.")
        return
    try:
        await db.execute("UPDATE groups SET tag = ? WHERE id = ?", (tag, group_id))
    except Exception:
        await message.answer("❌ Такой тег уже занят другим кланом.")
        return
    await sync_group_topic_post(bot, db, settings, group_id)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⬅️ К клану", callback_data=f"agroups:item:{group_id}")]
    ])
    await message.answer(
        f"✅ Тег изменён на <b>[{html.escape(tag)}]</b>!",
        reply_markup=kb,
        parse_mode="HTML",
    )


@router.callback_query(F.data.startswith("agroups:limit:"))
async def agroups_limit_prompt(callback: CallbackQuery, state: FSMContext) -> None:
    group_id = int(callback.data.split(":")[2])
    await state.update_data(ag_id=group_id)
    await state.set_state(AdminGroups.edit_group_limit)
    await callback.message.edit_text(
        "Введите <b>индивидуальный лимит участников</b> для этого клана (2–100, или <code>0</code> — сбросить к общему) или /cancel:",
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(AdminGroups.edit_group_limit)
async def agroups_limit_save(message: Message, state: FSMContext, db, bot: Bot, settings) -> None:
    raw = (message.text or "").strip()
    data = await state.get_data()
    group_id = data.get("ag_id")
    await state.clear()
    if raw.lower() == "/cancel" or not group_id:
        await message.answer("Отменено.")
        return
    if not raw.isdigit() or not (int(raw) == 0 or 2 <= int(raw) <= 100):
        await message.answer("❌ Введите число от 2 до 100 (или 0 для сброса).")
        return
    val = None if int(raw) == 0 else int(raw)
    await db.execute("UPDATE groups SET max_members = ? WHERE id = ?", (val, group_id))
    await sync_group_topic_post(bot, db, settings, group_id)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⬅️ К клану", callback_data=f"agroups:item:{group_id}")]
    ])
    await message.answer("✅ Индивидуальный лимит обновлён!", reply_markup=kb)


# --- Смена флага клану ---

@router.callback_query(F.data.startswith("agroups:flag:"))
async def agroups_flag_menu(callback: CallbackQuery, db) -> None:
    group_id = int(callback.data.split(":")[2])
    flags = await db.get_group_flags_list()
    rows = [
        [InlineKeyboardButton(text=f"🏳️ {fl['name']}", callback_data=f"agroups:setflag:{group_id}:{fl['id']}")]
        for fl in flags
    ]
    rows.append([InlineKeyboardButton(text="🚫 Без флага", callback_data=f"agroups:setflag:{group_id}:0")])
    rows.append([InlineKeyboardButton(text="⬅️ Назад", callback_data=f"agroups:item:{group_id}")])
    await callback.message.edit_text(
        "Выберите новый флаг для клана:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("agroups:setflag:"))
async def agroups_flag_save(callback: CallbackQuery, db, bot: Bot, settings) -> None:
    _, _, gid_s, fid_s = callback.data.split(":")
    group_id, flag_id = int(gid_s), int(fid_s)
    if flag_id == 0:
        flag_name = "Без флага"
    else:
        fl = await db.get_group_flag_by_id(flag_id)
        flag_name = str(fl["name"]) if fl else "Без флага"

    await db.execute("UPDATE groups SET flag_name = ? WHERE id = ?", (flag_name, group_id))
    await sync_group_topic_post(bot, db, settings, group_id)
    await callback.answer(f"✅ Флаг изменён на «{flag_name}»!", show_alert=True)
    await _render_admin_group_detail(callback, db, group_id)
# --- Управление участниками, смена Главы, добавление игрока ---

@router.callback_query(F.data.startswith("agroups:add_m:"))
async def agroups_add_member_prompt(callback: CallbackQuery, state: FSMContext) -> None:
    group_id = int(callback.data.split(":")[2])
    await state.update_data(ag_id=group_id)
    await state.set_state(AdminGroups.add_member_nick)
    await callback.message.edit_text(
        "Введите <b>игровой ник</b> игрока для принудительного добавления в клан (или /cancel):",
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(AdminGroups.add_member_nick)
async def agroups_add_member_save(message: Message, state: FSMContext, db, bot: Bot, settings) -> None:
    nick = (message.text or "").strip()
    data = await state.get_data()
    group_id = data.get("ag_id")
    await state.clear()
    if nick.lower() == "/cancel" or not group_id:
        await message.answer("Отменено.")
        return

    target = await db.get_user_by_nick(nick)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⬅️ К клану", callback_data=f"agroups:item:{group_id}")]
    ])
    if not target:
        await message.answer("❌ Игрок с таким ником не зарегистрирован в боте.", reply_markup=kb)
        return
    if target["group_id"]:
        await message.answer("❌ Игрок уже состоит в группировке. Сначала исключите его оттуда.", reply_markup=kb)
        return

    await db.admin_add_user_to_group(group_id, int(target["id"]), role="player")
    await sync_group_topic_post(bot, db, settings, group_id)
    await message.answer(
        f"✅ Игрок <code>{html.escape(str(target['game_nick']))}</code> добавлен в клан!",
        reply_markup=kb,
        parse_mode="HTML",
    )


@router.callback_query(F.data.startswith("agroups:members:"))
async def agroups_members_list(callback: CallbackQuery, db) -> None:
    group_id = int(callback.data.split(":")[2])
    members = await db.get_group_members(group_id)
    rows: list[list[InlineKeyboardButton]] = []
    for m in members:
        badge = {"leader": "👑", "officer": "🎖", "player": "👤"}.get(m["role"], "👤")
        if m["role"] != "leader":
            rows.append([
                InlineKeyboardButton(
                    text=f"👑 Сделать Главой: {m['game_nick']}",
                    callback_data=f"agroups:mklead:{group_id}:{m['id']}",
                ),
                InlineKeyboardButton(
                    text=f"🗑 Кик ({badge})",
                    callback_data=f"agroups:kick:{group_id}:{m['id']}",
                ),
            ])
    rows.append([InlineKeyboardButton(text="⬅️ Назад к клану", callback_data=f"agroups:item:{group_id}")])
    await callback.message.edit_text(
        "👥 <b>Управление составом клана</b>\nВыберите действие для участника:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(F.data.startswith("agroups:mklead:"))
async def agroups_make_leader(callback: CallbackQuery, db, bot: Bot, settings) -> None:
    _, _, gid_s, uid_s = callback.data.split(":")
    group_id, target_uid = int(gid_s), int(uid_s)
    ok = await db.transfer_group_leadership(group_id, target_uid)
    if ok:
        await sync_group_topic_post(bot, db, settings, group_id)
        await callback.answer("👑 Новый Глава клана назначен!", show_alert=True)
    else:
        await callback.answer("Не удалось сменить Главу.", show_alert=True)
    await _render_admin_group_detail(callback, db, group_id)


@router.callback_query(F.data.startswith("agroups:kick:"))
async def agroups_kick_member(callback: CallbackQuery, db, bot: Bot, settings) -> None:
    _, _, gid_s, uid_s = callback.data.split(":")
    group_id, target_uid = int(gid_s), int(uid_s)
    await db.execute(
        "UPDATE users SET group_id = NULL, role = 'player' WHERE id = ? AND group_id = ? AND role != 'leader'",
        (target_uid, group_id),
    )
    await sync_group_topic_post(bot, db, settings, group_id)
    await callback.answer("🗑 Участник исключён из клана.", show_alert=True)
    await _render_admin_group_detail(callback, db, group_id)


# --- Роспуск клана админом ---

@router.callback_query(F.data.startswith("agroups:del_ask:"))
async def agroups_dissolve_ask(callback: CallbackQuery, db) -> None:
    group_id = int(callback.data.split(":")[2])
    group = await db.fetchone("SELECT name, tag FROM groups WHERE id = ?", (group_id,))
    if not group:
        return
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="💥 Да, распустить", callback_data=f"agroups:del_yes:{group_id}"),
        InlineKeyboardButton(text="❌ Отмена", callback_data=f"agroups:item:{group_id}"),
    ]])
    await callback.message.edit_text(
        f"⚠️ Принудительно распустить клан <b>{html.escape(group['name'])} [{html.escape(group['tag'])}]</b>?",
        reply_markup=kb,
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(F.data.startswith("agroups:del_yes:"))
async def agroups_dissolve_exec(callback: CallbackQuery, db, bot: Bot, settings) -> None:
    group_id = int(callback.data.split(":")[2])
    msg_id, has_photo = await db.dissolve_group_by_id(group_id)
    chat_id = getattr(settings, "groups_chat_id", None)
    if chat_id and msg_id:
        await release_or_delete_topic_post(bot, db, chat_id, msg_id, has_photo)
    await callback.answer("💥 Клан распущен!", show_alert=True)
    await agroups_list(callback.model_copy(update={"data": "agroups:list:0"}), db)
# ==========================================
# АДМИН-ПАНЕЛЬ УПРАВЛЕНИЯ ФЛАГАМИ
# ==========================================

@router.callback_query(F.data == "aflags:menu")
async def admin_flags_menu(
    event: Message | CallbackQuery,
    db,
    state: FSMContext | None = None,
) -> None:
    if state:
        await state.clear()

    flags = await db.get_group_flags_list()
    rows = [[InlineKeyboardButton(text="➕ Добавить новый флаг", callback_data="aflags:add")]]
    for fl in flags:
        icon = "🖼" if fl["photo_file_id"] else "🏳️"
        rows.append([InlineKeyboardButton(text=f"{icon} {fl['name']}", callback_data=f"aflags:item:{fl['id']}")])
    rows.append([InlineKeyboardButton(text="⬅️ В меню кланов", callback_data="agroups:menu")])

    markup = InlineKeyboardMarkup(inline_keyboard=rows)
    text = (
        "🏳️ <b>Управление флагами группировок</b>\n\n"
        "• 🖼 — флаг с привязанной картинкой\n"
        "• 🏳️ — флаг без картинки\n\n"
        "Нажмите на флаг, чтобы переименовать его, загрузить картинку или удалить:"
    )

    if isinstance(event, Message):
        await event.answer(text, reply_markup=markup, parse_mode="HTML")
    else:
        await event.message.edit_text(text, reply_markup=markup, parse_mode="HTML")
        await event.answer()


@router.callback_query(F.data == "aflags:add")
async def aflags_add_start(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(AdminFlags.add_name)
    await callback.message.edit_text(
        "Введите <b>название нового флага</b> (например: <code>Бандиты</code>, <code>Орёл</code>) или /cancel:",
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(AdminFlags.add_name)
async def aflags_add_name(message: Message, state: FSMContext, db) -> None:
    name = (message.text or "").strip()
    if name.lower() == "/cancel":
        await state.clear()
        await message.answer("Добавление флага отменено.")
        return
    if not name or len(name) > 32 or name.lower() == "без флага":
        await message.answer("❌ Введите корректное название флага (от 1 до 32 символов):")
        return

    existing = await db.fetchone("SELECT id FROM group_flags WHERE name = ? COLLATE NOCASE", (name,))
    if existing:
        await message.answer("❌ Флаг с таким названием уже существует. Введите другое название:")
        return

    await state.update_data(new_flag_name=name)
    await state.set_state(AdminFlags.add_photo)
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⏭ Создать без картинки", callback_data="aflags:add_skip_photo")],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="aflags:menu")],
    ])
    await message.answer(
        f"Теперь отправьте <b>картинку (фото)</b> для флага <b>«{html.escape(name)}»</b> "
        "или нажмите кнопку ниже, чтобы создать без картинки:",
        reply_markup=markup,
        parse_mode="HTML",
    )


@router.callback_query(AdminFlags.add_photo, F.data == "aflags:add_skip_photo")
async def aflags_add_skip_photo(callback: CallbackQuery, state: FSMContext, db) -> None:
    data = await state.get_data()
    name = data.get("new_flag_name")
    await state.clear()
    if not name:
        await callback.answer("Сессия устарела, попробуйте снова.", show_alert=True)
        return

    try:
        await db.add_group_flag(name, photo_file_id=None)
    except Exception:
        await callback.answer("Ошибка: флаг уже существует.", show_alert=True)
        return

    markup = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⬅️ К списку флагов", callback_data="aflags:menu")]
    ])
    await callback.message.edit_text(
        f"✅ Флаг <b>«{html.escape(name)}»</b> добавлен (без картинки)!",
        reply_markup=markup,
        parse_mode="HTML",
    )
    await callback.answer()
@router.message(AdminFlags.add_photo)
async def aflags_add_photo_save(message: Message, state: FSMContext, db) -> None:
    if (message.text or "").strip().lower() == "/cancel":
        await state.clear()
        await message.answer("Добавление флага отменено.")
        return

    if not message.photo:
        await message.answer(
            "❌ Пожалуйста, отправьте именно <b>фотографию</b> флага (или нажмите «Создать без картинки»):",
            parse_mode="HTML",
        )
        return

    data = await state.get_data()
    name = data.get("new_flag_name")
    await state.clear()
    if not name:
        await message.answer("❌ Сессия устарела. Откройте /flags и начните заново.")
        return

    photo_id = message.photo[-1].file_id
    try:
        await db.add_group_flag(name, photo_file_id=photo_id)
    except Exception:
        await message.answer("❌ Не удалось добавить флаг (возможно, такое название уже занято).")
        return

    markup = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⬅️ К списку флагов", callback_data="aflags:menu")]
    ])
    await message.answer(
        f"✅ Флаг <b>«{html.escape(name)}»</b> с картинкой успешно добавлен!",
        reply_markup=markup,
        parse_mode="HTML",
    )


async def _render_flag_detail(callback: CallbackQuery, db, flag_id: int) -> bool:
    fl = await db.get_group_flag_by_id(flag_id)
    if not fl:
        await callback.answer("Флаг не найден.", show_alert=True)
        return False

    has_photo = "Привязана ✅" if fl["photo_file_id"] else "Нет ❌"
    text = (
        f"🏳️ <b>Управление флагом</b>\n\n"
        f"Название: <b>{html.escape(fl['name'])}</b>\n"
        f"Картинка: <b>{has_photo}</b>"
    )
    rows = [
        [InlineKeyboardButton(text="✏️ Переименовать флаг", callback_data=f"aflags:rename:{flag_id}")],
        [InlineKeyboardButton(text="🖼 Загрузить / заменить картинку", callback_data=f"aflags:photo:{flag_id}")],
    ]
    if fl["photo_file_id"]:
        rows.append([
            InlineKeyboardButton(text="🧹 Убрать картинку (оставить текст)", callback_data=f"aflags:clear_photo:{flag_id}")
        ])
    rows.append([InlineKeyboardButton(text="🗑 Удалить флаг", callback_data=f"aflags:del_ask:{flag_id}")])
    rows.append([InlineKeyboardButton(text="⬅️ К списку флагов", callback_data="aflags:menu")])

    await callback.message.edit_text(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=rows), parse_mode="HTML")
    return True


@router.callback_query(F.data.startswith("aflags:item:"))
async def aflags_item_detail(callback: CallbackQuery, db) -> None:
    _, _, flag_id_str = callback.data.split(":", 2)
    if await _render_flag_detail(callback, db, int(flag_id_str)):
        await callback.answer()


@router.callback_query(F.data.startswith("aflags:rename:"))
async def aflags_rename_prompt(callback: CallbackQuery, state: FSMContext) -> None:
    _, _, flag_id_str = callback.data.split(":", 2)
    await state.update_data(edit_flag_id=int(flag_id_str))
    await state.set_state(AdminFlags.rename_name)
    await callback.message.edit_text("Введите <b>новое название флага</b> (или /cancel):", parse_mode="HTML")
    await callback.answer()


@router.message(AdminFlags.rename_name)
async def aflags_rename_save(message: Message, state: FSMContext, db, bot: Bot, settings) -> None:
    new_name = (message.text or "").strip()
    if new_name.lower() == "/cancel":
        await state.clear()
        await message.answer("Переименование отменено.")
        return
    if not new_name or len(new_name) > 32 or new_name.lower() == "без флага":
        await message.answer("❌ Введите корректное название (от 1 до 32 символов):")
        return

    data = await state.get_data()
    flag_id = data.get("edit_flag_id")
    await state.clear()
    if not flag_id:
        await message.answer("❌ Сессия устарела. Откройте /flags и попробуйте снова.")
        return

    try:
        old_name = await db.rename_group_flag(flag_id, new_name)
    except Exception:
        await message.answer("❌ Флаг с таким названием уже существует.")
        return

    if old_name:
        await sync_all_groups_with_flag(bot, db, settings, new_name)

    markup = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⬅️ К флагу", callback_data=f"aflags:item:{flag_id}")]
    ])
    await message.answer(
        f"✅ Флаг переименован в <b>«{html.escape(new_name)}»</b>!",
        reply_markup=markup,
        parse_mode="HTML",
    )


@router.callback_query(F.data.startswith("aflags:photo:"))
async def aflags_photo_prompt(callback: CallbackQuery, state: FSMContext) -> None:
    _, _, flag_id_str = callback.data.split(":", 2)
    await state.update_data(edit_flag_id=int(flag_id_str))
    await state.set_state(AdminFlags.replace_photo)
    await callback.message.edit_text("Отправьте <b>новую картинку (фото)</b> для этого флага (или /cancel):", parse_mode="HTML")
    await callback.answer()


@router.message(AdminFlags.replace_photo)
async def aflags_photo_save(message: Message, state: FSMContext, db, bot: Bot, settings) -> None:
    if (message.text or "").strip().lower() == "/cancel":
        await state.clear()
        await message.answer("Загрузка картинки отменена.")
        return

    if not message.photo:
        await message.answer("❌ Пожалуйста, отправьте именно <b>фотографию</b> флага (или /cancel):", parse_mode="HTML")
        return

    data = await state.get_data()
    flag_id = data.get("edit_flag_id")
    await state.clear()
    if not flag_id:
        await message.answer("❌ Сессия устарела. Откройте /flags и попробуйте снова.")
        return

    photo_id = message.photo[-1].file_id
    await db.update_group_flag_photo(flag_id, photo_id)

    fl = await db.get_group_flag_by_id(flag_id)
    if fl:
        await sync_all_groups_with_flag(bot, db, settings, fl["name"])

    markup = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⬅️ К флагу", callback_data=f"aflags:item:{flag_id}")]
    ])
    await message.answer("✅ Картинка флага обновлена!", reply_markup=markup)


@router.callback_query(F.data.startswith("aflags:clear_photo:"))
async def aflags_clear_photo(callback: CallbackQuery, db, bot: Bot, settings) -> None:
    _, _, flag_id_str = callback.data.split(":", 2)
    flag_id = int(flag_id_str)
    await db.update_group_flag_photo(flag_id, None)

    fl = await db.get_group_flag_by_id(flag_id)
    if fl:
        await sync_all_groups_with_flag(bot, db, settings, fl["name"])

    await callback.answer("🧹 Картинка отвязана от флага.", show_alert=True)
    await _render_flag_detail(callback, db, flag_id)


@router.callback_query(F.data.startswith("aflags:del_ask:"))
async def aflags_delete_confirm(callback: CallbackQuery, db) -> None:
    _, _, flag_id_str = callback.data.split(":", 2)
    flag_id = int(flag_id_str)
    fl = await db.get_group_flag_by_id(flag_id)
    if not fl:
        return

    markup = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🗑 Да, удалить", callback_data=f"aflags:del_yes:{flag_id}"),
        InlineKeyboardButton(text="❌ Отмена", callback_data=f"aflags:item:{flag_id}"),
    ]])
    await callback.message.edit_text(
        f"⚠️ Удалить флаг <b>«{html.escape(fl['name'])}»</b>?\n"
        "У группировок с этим флагом он автоматически изменится на «Без флага».",
        reply_markup=markup,
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(F.data.startswith("aflags:del_yes:"))
async def aflags_delete_execute(callback: CallbackQuery, db, bot: Bot, settings, state: FSMContext) -> None:
    _, _, flag_id_str = callback.data.split(":", 2)
    flag_id = int(flag_id_str)
    fl = await db.get_group_flag_by_id(flag_id)
    affected_ids = []
    if fl:
        rows = await db.fetchall(
            "SELECT id FROM groups WHERE flag_name = ? COLLATE NOCASE",
            (fl["name"],),
        )
        affected_ids = [int(r["id"]) for r in rows]

    old_name = await db.delete_group_flag(flag_id)
    if old_name:
        for idx, gid in enumerate(affected_ids):
            await sync_group_topic_post(bot, db, settings, gid)
            if idx + 1 < len(affected_ids):
                await asyncio.sleep(0.4)

    await callback.answer("🗑 Флаг удалён!", show_alert=True)
    await admin_flags_menu(callback, db, state)
