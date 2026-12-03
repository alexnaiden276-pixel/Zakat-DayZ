import contextlib
from datetime import datetime, timedelta, timezone
import html
import logging

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    Message,
)

from services.group_topic import release_or_delete_topic_post, sync_group_topic_post

router = Router(name="groups")
logger = logging.getLogger(__name__)


class CreateGroup(StatesGroup):
    name = State()
    tag = State()
    description = State()
    flag = State()


class GroupManage(StatesGroup):
    wait_invite_nick = State()
    wait_new_desc = State()
    wait_alarm_coords = State()


# ==========================================
# КАРУСЕЛЬ ВЫБОРА ФЛАГА С ПРЕДПРОСМОТРОМ КАРТИНОК
# ==========================================

async def _get_flag_carousel_items(db) -> list[dict]:
    """Собирает список флагов из БД + вариант 'Без флага' в конец."""
    db_flags = await db.get_group_flags_list()
    items = [
        {
            "id": int(fl["id"]),
            "name": str(fl["name"]),
            "photo_file_id": fl["photo_file_id"],
        }
        for fl in db_flags
    ]
    items.append({"id": 0, "name": "Без флага", "photo_file_id": None})
    return items
def _build_flag_carousel_markup(
    items: list[dict], index: int, callback_prefix: str, back_callback: str
) -> InlineKeyboardMarkup:
    total = len(items)
    current = items[index]
    prev_idx = (index - 1) % total
    next_idx = (index + 1) % total

    rows = []
    if total > 1:
        rows.append([
            InlineKeyboardButton(text="⬅️", callback_data=f"{callback_prefix}:page:{prev_idx}"),
            InlineKeyboardButton(text=f"{index + 1} / {total}", callback_data=f"{callback_prefix}:noop"),
            InlineKeyboardButton(text="➡️", callback_data=f"{callback_prefix}:page:{next_idx}"),
        ])

    rows.append([
        InlineKeyboardButton(
            text=f"✅ Выбрать: {current['name']}",
            callback_data=f"{callback_prefix}:pick:{current['id']}",
        )
    ])
    rows.append([
        InlineKeyboardButton(text="❌ Отмена / Назад", callback_data=back_callback)
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _send_or_update_flag_carousel(
    target: Message | CallbackQuery,
    db,
    index: int,
    callback_prefix: str,
    back_callback: str,
    title: str = "🏳️ <b>Выберите флаг вашей группировки:</b>",
) -> None:
    items = await _get_flag_carousel_items(db)
    index = index % len(items)
    current = items[index]
    markup = _build_flag_carousel_markup(items, index, callback_prefix, back_callback)

    photo_id = current["photo_file_id"]
    photo_status = (
        "🖼 <i>Изображение флага прикреплено</i>"
        if photo_id
        else "ℹ️ <i>Флаг без изображения</i>"
    )
    caption = (
        f"{title}\n\n"
        f"Текущий вариант: <b>{html.escape(current['name'])}</b>\n"
        f"{photo_status}"
    )

    if isinstance(target, Message):
        if photo_id:
            await target.answer_photo(photo=photo_id, caption=caption, reply_markup=markup, parse_mode="HTML")
        else:
            await target.answer(text=caption, reply_markup=markup, parse_mode="HTML")
        return

    msg = target.message
    had_photo = bool(msg.photo)

    try:
        if photo_id and had_photo:
            await msg.edit_media(
                media=InputMediaPhoto(media=photo_id, caption=caption, parse_mode="HTML"),
                reply_markup=markup,
            )
            return
        if not photo_id and not had_photo:
            await msg.edit_text(text=caption, reply_markup=markup, parse_mode="HTML")
            return
    except TelegramAPIError as e:
        if "message is not modified" in str(e).lower():
            return

    with contextlib.suppress(Exception):
        await msg.delete()

    if photo_id:
        await msg.answer_photo(photo=photo_id, caption=caption, reply_markup=markup, parse_mode="HTML")
    else:
        await msg.answer(text=caption, reply_markup=markup, parse_mode="HTML")
# ==========================================
# ГЛАВНОЕ МЕНЮ ГРУППИРОВКИ И СПИСОК КЛАНОВ
# ==========================================

async def _get_group_member_limit(db, group_row) -> int:
    """Возвращает индивидуальный или глобальный лимит участников для клана."""
    if group_row and group_row["max_members"]:
        return int(group_row["max_members"])
    eco = await db.get_economy_config()
    return int(eco.get("eco_group_max_members", 10))


@router.callback_query(F.data == "group")
async def group_menu(callback: CallbackQuery, db, state: FSMContext | None = None):
    if state:
        await state.clear()

    user = await db.get_user(callback.from_user.id)
    if not user:
        return

    if not user["group_id"]:
        eco = await db.get_economy_config()
        create_cost = int(eco.get("eco_group_create_cost", 0))
        cost_line = (
            f"\n💰 Стоимость создания клана: <b>{create_cost} 🪙</b>"
            if create_cost > 0
            else "\n🆓 Создание клана: <b>бесплатно</b>"
        )
        btn_text = f"➕ Создать группировку ({create_cost} 🪙)" if create_cost > 0 else "➕ Создать группировку"

        markup = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text=btn_text, callback_data="group:create")],
            [InlineKeyboardButton(text="📋 Список группировок сервера", callback_data="group:list")],
            [InlineKeyboardButton(text="⬅️ Назад", callback_data="menu")],
        ])
        text = (
            "👥 <b>Группировки</b>\n\n"
            "Вы пока не состоите ни в одной группировке.\n"
            f"Вы можете создать свой клан или посмотреть список существующих:{cost_line}"
        )

        if callback.id == "0":
            await callback.message.answer(text, reply_markup=markup, parse_mode="HTML")
        else:
            await callback.message.edit_text(text, reply_markup=markup, parse_mode="HTML")
            await callback.answer()
        return

    group = await db.fetchone("SELECT * FROM groups WHERE id = ?", (user["group_id"],))
    if not group:
        await db.execute("UPDATE users SET group_id = NULL, role = 'player' WHERE id = ?", (user["id"],))
        await group_menu(callback, db, state)
        return

    members = await db.get_group_members(user["group_id"])
    max_members = await _get_group_member_limit(db, group)
    safe_name = html.escape(group["name"])
    safe_tag = html.escape(group["tag"])
    safe_flag = html.escape(group["flag_name"] or "Без флага")
    safe_desc = html.escape(group["description"] or "Описание не задано.")

    lines = [
        f"🏴 <b>{safe_name} [{safe_tag}]</b>",
        f"🏳️ Флаг: <b>{safe_flag}</b>",
        f"<i>{safe_desc}</i>",
        "",
        f"<b>Состав ({len(members)} / {max_members} чел.):</b>",
    ]
    for member in members:
        role_badge = {
            "leader": "👑 Глава",
            "officer": "🎖 Заместитель",
            "player": "👤 Боец",
        }.get(member["role"], "👤 Боец")
        lines.append(f"• <code>{html.escape(member['game_nick'])}</code> — {role_badge}")

    rows = []
    if user["role"] in ("leader", "officer"):
        rows.append([
            InlineKeyboardButton(text="➕ Пригласить игрока", callback_data="group:add"),
            InlineKeyboardButton(text="🗑 Исключить", callback_data="group:remove"),
        ])
    if user["role"] == "leader":
        rows.append([
            InlineKeyboardButton(text="🎖 Должности", callback_data="group:promote"),
            InlineKeyboardButton(text="✏️ Описание", callback_data="group:edit_desc"),
        ])
        rows.append([
            InlineKeyboardButton(text="🏳️ Сменить флаг", callback_data="group:change_flag"),
            InlineKeyboardButton(text="👑 Передать лидера", callback_data="group:transfer_lead"),
        ])
        rows.append([
            InlineKeyboardButton(text="💥 Распустить клан", callback_data="group:dissolve_ask"),
        ])
    else:
        rows.append([InlineKeyboardButton(text="🚪 Покинуть группировку", callback_data="group:leave_ask")])

    rows.append([InlineKeyboardButton(text="🚨 Сигнализация", callback_data="group:alarm")])
    rows.append([InlineKeyboardButton(text="📋 Все группировки сервера", callback_data="group:list")])
    rows.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="menu")])

    text_content = "\n".join(lines)
    reply_markup = InlineKeyboardMarkup(inline_keyboard=rows)

    if callback.id == "0":
        await callback.message.answer(text_content, reply_markup=reply_markup, parse_mode="HTML")
    else:
        await callback.message.edit_text(text_content, reply_markup=reply_markup, parse_mode="HTML")
        await callback.answer()
@router.callback_query(F.data == "group:list")
async def group_list(callback: CallbackQuery, db):
    eco = await db.get_economy_config()
    default_limit = int(eco.get("eco_group_max_members", 10))

    groups = await db.fetchall(
        """SELECT g.id, g.name, g.tag, g.flag_name, g.max_members, u.game_nick AS leader_nick,
                  (SELECT COUNT(*) FROM users WHERE group_id = g.id) AS members_count
           FROM groups g
           LEFT JOIN users u ON g.leader_id = u.id
           ORDER BY members_count DESC, g.name ASC
           LIMIT 50"""
    )

    if not groups:
        text = "📋 <b>Группировки сервера</b>\n\n<i>На сервере пока не создано ни одной группировки.</i>"
    else:
        lines = ["📋 <b>Группировки сервера:</b>\n"]
        for idx, g in enumerate(groups, start=1):
            leader = html.escape(g["leader_nick"] or "Неизвестно")
            flag = html.escape(g["flag_name"] or "Без флага")
            limit = int(g["max_members"] or default_limit)
            lines.append(
                f"{idx}. <b>{html.escape(g['name'])} [{html.escape(g['tag'])}]</b> — "
                f"{g['members_count']}/{limit} чел. | 🏳️ {flag} (Глава: <code>{leader}</code>)"
            )
        text = "\n".join(lines)

    markup = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="group")]
    ])
    await callback.message.edit_text(text, reply_markup=markup, parse_mode="HTML")
    await callback.answer()


# ==========================================
# СОЗДАНИЕ ГРУППИРОВКИ И ВЫБОР ФЛАГА
# ==========================================

@router.callback_query(F.data == "group:create")
async def create_start(callback: CallbackQuery, state: FSMContext, db):
    user = await db.get_user(callback.from_user.id)
    if not user:
        return
    if user["group_id"]:
        await callback.answer("Вы уже состоите в группировке!", show_alert=True)
        return

    eco = await db.get_economy_config()
    create_cost = int(eco.get("eco_group_create_cost", 0))
    balance = int(user["balance"] or 0)
    if create_cost > 0 and balance < create_cost:
        await callback.answer(
            f"❌ Недостаточно монет! Для создания клана нужно {create_cost} 🪙 (у вас {balance} 🪙).",
            show_alert=True,
        )
        return

    await state.set_state(CreateGroup.name)
    cost_note = (
        f"\n💰 При завершении создания с баланса спишется <b>{create_cost} 🪙</b>."
        if create_cost > 0
        else ""
    )
    await callback.message.answer(
        f"Введите <b>название группировки</b> (от 3 до 40 символов) или /cancel для отмены:{cost_note}",
        parse_mode="HTML",
    )
    if callback.id != "0":
        await callback.answer()
@router.message(CreateGroup.name)
async def create_name(message: Message, state: FSMContext, db):
    name = (message.text or "").strip()
    if name.lower() == "/cancel":
        await state.clear()
        await message.answer("Создание группировки отменено.")
        return
    if not 3 <= len(name) <= 40:
        await message.answer("❌ Название должно содержать от 3 до 40 символов. Введите другое название:")
        return

    exists = await db.fetchone("SELECT id FROM groups WHERE name = ? COLLATE NOCASE LIMIT 1", (name,))
    if exists:
        await message.answer("❌ Группировка с таким названием уже существует. Введите другое название:")
        return

    await state.update_data(name=name)
    await state.set_state(CreateGroup.tag)
    await message.answer(
        "Введите <b>тег группировки</b> (2–8 букв или цифр, например: <code>RUSH</code>):",
        parse_mode="HTML",
    )


@router.message(CreateGroup.tag)
async def create_tag(message: Message, state: FSMContext, db):
    tag = (message.text or "").strip().upper()
    if tag.lower() == "/cancel":
        await state.clear()
        await message.answer("Создание группировки отменено.")
        return
    if not 2 <= len(tag) <= 8 or not tag.isalnum():
        await message.answer("❌ Тег должен содержать 2–8 букв или цифр без пробелов и спецсимволов:")
        return

    exists = await db.fetchone("SELECT id FROM groups WHERE tag = ? COLLATE NOCASE LIMIT 1", (tag,))
    if exists:
        await message.answer("❌ Этот тег уже занят другой группировкой. Введите другой тег:")
        return

    await state.update_data(tag=tag)
    await state.set_state(CreateGroup.description)
    await message.answer("Введите <b>описание группировки</b> (до 500 символов):", parse_mode="HTML")


@router.message(CreateGroup.description)
async def create_description(message: Message, state: FSMContext, db):
    raw = (message.text or "").strip()
    if raw.lower() == "/cancel":
        await state.clear()
        await message.answer("Создание группировки отменено.")
        return

    await state.update_data(description=raw[:500])
    await state.set_state(CreateGroup.flag)

    await _send_or_update_flag_carousel(
        target=message,
        db=db,
        index=0,
        callback_prefix="gflag",
        back_callback="gflag:cancel",
    )
@router.callback_query(CreateGroup.flag, F.data.startswith("gflag:"))
async def create_choose_flag(callback: CallbackQuery, state: FSMContext, db, bot: Bot, settings):
    _, raw_tail = callback.data.split(":", 1)

    if raw_tail == "noop":
        await callback.answer()
        return

    if raw_tail.startswith("page:"):
        _, page_str = raw_tail.split(":", 1)
        await _send_or_update_flag_carousel(
            target=callback,
            db=db,
            index=int(page_str),
            callback_prefix="gflag",
            back_callback="gflag:cancel",
        )
        await callback.answer()
        return

    async def _reply_clean(text: str, markup: InlineKeyboardMarkup | None = None):
        if callback.message.photo:
            with contextlib.suppress(Exception):
                await callback.message.delete()
            await callback.message.answer(text, reply_markup=markup, parse_mode="HTML")
        else:
            await callback.message.edit_text(text, reply_markup=markup, parse_mode="HTML")

    if raw_tail == "cancel":
        await state.clear()
        await _reply_clean("❌ Создание группировки отменено.")
        await callback.answer()
        return

    if not raw_tail.startswith("pick:"):
        await callback.answer()
        return

    data = await state.get_data()
    if not all(k in data for k in ("name", "tag", "description")):
        await state.clear()
        await _reply_clean("❌ Сессия создания группировки устарела. Начните заново через меню.")
        await callback.answer()
        return

    _, flag_id_str = raw_tail.split(":", 1)
    flag_id = int(flag_id_str)
    if flag_id == 0:
        flag_name = "Без флага"
    else:
        fl = await db.get_group_flag_by_id(flag_id)
        flag_name = str(fl["name"]) if fl else "Без флага"

    user = await db.get_user(callback.from_user.id)
    if not user:
        await state.clear()
        await callback.answer()
        return

    eco = await db.get_economy_config()
    create_cost = int(eco.get("eco_group_create_cost", 0))

    try:
        ok, msg_err, group_id = await db.create_group_with_payment(
            user_id=int(user["id"]),
            name=data["name"],
            tag=data["tag"],
            description=data["description"],
            flag_name=flag_name,
            cost=create_cost,
        )
    except Exception:
        logger.exception("Ошибка создания группировки")
        await state.clear()
        await _reply_clean("❌ Произошла ошибка при создании группировки. Попробуйте позже.")
        await callback.answer()
        return

    await state.clear()
    if not ok or not group_id:
        await _reply_clean(f"❌ {html.escape(msg_err)}")
        await callback.answer()
        return

    await sync_group_topic_post(bot, db, settings, group_id)

    paid_note = f"\n💰 Списано с баланса: <b>{create_cost} 🪙</b>" if create_cost > 0 else ""
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="👥 Открыть меню группировки", callback_data="group")]
    ])
    await _reply_clean(
        f"🎉 Группировка <b>{html.escape(data['name'])} [{html.escape(data['tag'])}]</b> создана!\n"
        f"🏳️ Выбранный флаг: <b>{html.escape(flag_name)}</b>{paid_note}\n"
        f"📢 Информация о группировке опубликована в теме сервера.",
        markup=markup,
    )
    await callback.answer()
# ==========================================
# ПРИГЛАШЕНИЕ В ГРУППИРОВКУ (С ПРОВЕРКОЙ ЛИМИТА)
# ==========================================

@router.callback_query(F.data == "group:add")
async def group_add_prompt(callback: CallbackQuery, db, state: FSMContext):
    user = await db.get_user(callback.from_user.id)
    if not user or not user["group_id"] or user["role"] not in ("leader", "officer"):
        await callback.answer("Недостаточно прав.", show_alert=True)
        return

    group = await db.fetchone("SELECT * FROM groups WHERE id = ?", (user["group_id"],))
    members = await db.get_group_members(user["group_id"])
    max_members = await _get_group_member_limit(db, group)
    if len(members) >= max_members:
        await callback.answer(
            f"❌ В группировке достигнут лимит участников ({len(members)}/{max_members}).",
            show_alert=True,
        )
        return

    await state.set_state(GroupManage.wait_invite_nick)
    await callback.message.answer(
        "Введите <b>игровой ник</b> игрока, которого хотите пригласить (или /cancel):",
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(GroupManage.wait_invite_nick)
async def group_add_process(message: Message, state: FSMContext, db, bot: Bot):
    nick = (message.text or "").strip()
    if nick.lower() == "/cancel":
        await state.clear()
        await message.answer("Приглашение отменено.")
        return

    actor = await db.get_user(message.from_user.id)
    if not actor or not actor["group_id"] or actor["role"] not in ("leader", "officer"):
        await state.clear()
        return

    group = await db.fetchone("SELECT * FROM groups WHERE id = ?", (actor["group_id"],))
    members = await db.get_group_members(actor["group_id"])
    max_members = await _get_group_member_limit(db, group)
    if len(members) >= max_members:
        await state.clear()
        await message.answer(f"❌ Достигнут лимит участников ({len(members)}/{max_members}).")
        return

    target = await db.get_user_by_nick(nick)
    if not target:
        await message.answer("❌ Игрок с таким ником не зарегистрирован в боте. Попробуйте снова или /cancel:")
        return
    if target["id"] == actor["id"]:
        await message.answer("❌ Нельзя пригласить самого себя.")
        return
    if target["group_id"]:
        await state.clear()
        await message.answer(
            f"❌ Игрок <code>{html.escape(target['game_nick'])}</code> уже состоит в группировке.",
            parse_mode="HTML",
        )
        return

    await state.clear()

    invite_markup = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Вступить", callback_data=f"ginv:accept:{group['id']}"),
        InlineKeyboardButton(text="❌ Отклонить", callback_data=f"ginv:decline:{group['id']}"),
    ]])
    back_markup = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⬅️ В группировку", callback_data="group")]
    ])

    try:
        await bot.send_message(
            chat_id=target["telegram_id"],
            text=(
                f"📩 <b>Приглашение в группировку!</b>\n\n"
                f"Игрок <code>{html.escape(actor['game_nick'])}</code> приглашает вас в клан "
                f"<b>{html.escape(group['name'])} [{html.escape(group['tag'])}]</b>."
            ),
            reply_markup=invite_markup,
            parse_mode="HTML",
        )
        await message.answer(
            f"✅ Приглашение отправлено игроку <code>{html.escape(target['game_nick'])}</code>!",
            reply_markup=back_markup,
            parse_mode="HTML",
        )
    except Exception:
        await message.answer(
            "❌ Не удалось отправить приглашение (возможно, игрок заблокировал бота).",
            reply_markup=back_markup,
        )


@router.callback_query(F.data.startswith("ginv:"))
async def group_invite_response(callback: CallbackQuery, db, bot: Bot, settings):
    _, decision, group_id_str = callback.data.split(":", 2)
    group_id = int(group_id_str)
    user = await db.get_user(callback.from_user.id)
    if not user:
        return

    if decision == "decline":
        await callback.message.edit_text("❌ Вы отклонили приглашение в группировку.")
        await callback.answer()
        return

    if user["group_id"]:
        await callback.message.edit_text("❌ Вы уже состоите в другой группировке.")
        await callback.answer()
        return

    group = await db.fetchone("SELECT * FROM groups WHERE id = ?", (group_id,))
    if not group:
        await callback.message.edit_text("❌ Эта группировка уже распущена.")
        await callback.answer()
        return

    members = await db.get_group_members(group_id)
    max_members = await _get_group_member_limit(db, group)
    if len(members) >= max_members:
        await callback.message.edit_text(
            f"❌ В клане <b>{html.escape(group['name'])}</b> уже нет свободных мест ({len(members)}/{max_members}).",
            parse_mode="HTML",
        )
        await callback.answer()
        return

    await db.execute(
        "UPDATE users SET group_id = ?, role = 'player' WHERE id = ?",
        (group_id, user["id"]),
    )
    await sync_group_topic_post(bot, db, settings, group_id)

    await callback.message.edit_text(
        f"🎉 Вы вступили в группировку <b>{html.escape(group['name'])} [{html.escape(group['tag'])}]</b>!",
        parse_mode="HTML",
    )
    await callback.answer()
# ==========================================
# ИСКЛЮЧЕНИЕ И ДОЛЖНОСТИ (ЧЕРЕЗ КНОПКИ)
# ==========================================

@router.callback_query(F.data == "group:remove")
async def group_remove_menu(callback: CallbackQuery, db):
    actor = await db.get_user(callback.from_user.id)
    if not actor or not actor["group_id"] or actor["role"] not in ("leader", "officer"):
        await callback.answer("Недостаточно прав.", show_alert=True)
        return

    members = await db.get_group_members(actor["group_id"])
    rows: list[list[InlineKeyboardButton]] = []
    for m in members:
        if m["id"] == actor["id"] or m["role"] == "leader":
            continue
        if actor["role"] == "officer" and m["role"] == "officer":
            continue
        badge = "🎖" if m["role"] == "officer" else "👤"
        rows.append([
            InlineKeyboardButton(
                text=f"🗑 {badge} {m['game_nick']}",
                callback_data=f"gkick:{m['id']}",
            )
        ])

    if not rows:
        await callback.answer("Нет участников, которых вы можете исключить.", show_alert=True)
        return

    rows.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="group")])
    await callback.message.edit_text(
        "🗑 <b>Исключение из группировки</b>\nВыберите бойца, которого хотите исключить:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(F.data.startswith("gkick:"))
async def group_remove_execute(callback: CallbackQuery, db, bot: Bot, settings):
    target_id = int(callback.data.split(":", 1)[1])
    actor = await db.get_user(callback.from_user.id)
    if not actor or not actor["group_id"] or actor["role"] not in ("leader", "officer"):
        await callback.answer("Недостаточно прав.", show_alert=True)
        return

    target = await db.fetchone("SELECT * FROM users WHERE id = ?", (target_id,))
    if not target or target["group_id"] != actor["group_id"] or target["id"] == actor["id"]:
        await callback.answer("Участник не найден.", show_alert=True)
        return
    if target["role"] == "leader" or (actor["role"] == "officer" and target["role"] == "officer"):
        await callback.answer("Недостаточно прав для исключения этого участника.", show_alert=True)
        return

    group_id = actor["group_id"]
    await db.execute("UPDATE users SET group_id = NULL, role = 'player' WHERE id = ?", (target_id,))
    await sync_group_topic_post(bot, db, settings, group_id)

    await callback.answer(f"🗑 Игрок {target['game_nick']} исключён!", show_alert=True)
    await group_menu(callback, db)


@router.callback_query(F.data == "group:promote")
async def group_promote_menu(callback: CallbackQuery, db):
    actor = await db.get_user(callback.from_user.id)
    if not actor or not actor["group_id"] or actor["role"] != "leader":
        await callback.answer("Назначать должности может только глава.", show_alert=True)
        return

    members = await db.get_group_members(actor["group_id"])
    rows: list[list[InlineKeyboardButton]] = []
    for m in members:
        if m["id"] == actor["id"]:
            continue
        badge = "🎖 Зам" if m["role"] == "officer" else "👤 Боец"
        rows.append([
            InlineKeyboardButton(
                text=f"{m['game_nick']} ({badge})",
                callback_data=f"gprom_pick:{m['id']}",
            )
        ])

    if not rows:
        await callback.answer("В группировке пока нет других участников.", show_alert=True)
        return

    rows.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="group")])
    await callback.message.edit_text(
        "🎖 <b>Управление должностями</b>\nВыберите участника:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(F.data.startswith("gprom_pick:"))
async def group_promote_choose_role(callback: CallbackQuery, db):
    target_id = int(callback.data.split(":", 1)[1])
    actor = await db.get_user(callback.from_user.id)
    if not actor or not actor["group_id"] or actor["role"] != "leader":
        await callback.answer("Недостаточно прав.", show_alert=True)
        return

    target = await db.fetchone("SELECT * FROM users WHERE id = ?", (target_id,))
    if not target or target["group_id"] != actor["group_id"]:
        await callback.answer("Участник не найден.", show_alert=True)
        return

    markup = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🎖 Заместитель", callback_data=f"role:officer:{target['id']}")],
        [InlineKeyboardButton(text="👤 Боец", callback_data=f"role:player:{target['id']}")],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="group:promote")],
    ])
    await callback.message.edit_text(
        f"Выберите новую должность для <code>{html.escape(target['game_nick'])}</code>:",
        reply_markup=markup,
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(F.data.startswith("role:"))
async def set_group_role(callback: CallbackQuery, db, bot: Bot, settings):
    _, role, target_id_str = callback.data.split(":", 2)
    actor = await db.get_user(callback.from_user.id)
    target_id = int(target_id_str)

    if not actor or actor["role"] != "leader":
        await callback.answer("Только глава может назначать должности.", show_alert=True)
        return

    target = await db.fetchone("SELECT * FROM users WHERE id = ?", (target_id,))
    if not target or target["group_id"] != actor["group_id"] or role not in ("officer", "player"):
        await callback.answer("Некорректный участник или должность.", show_alert=True)
        return

    await db.execute("UPDATE users SET role = ? WHERE id = ?", (role, target_id))
    await sync_group_topic_post(bot, db, settings, actor["group_id"])

    role_name = "Заместитель" if role == "officer" else "Боец"
    await callback.answer(f"✅ Назначена должность: {role_name}!", show_alert=True)
    await group_menu(callback, db)


# ==========================================
# ПЕРЕДАЧА ЛИДЕРСТВА И СМЕНА ФЛАГА
# ==========================================

@router.callback_query(F.data == "group:transfer_lead")
async def group_transfer_lead_menu(callback: CallbackQuery, db):
    actor = await db.get_user(callback.from_user.id)
    if not actor or not actor["group_id"] or actor["role"] != "leader":
        await callback.answer("Передать лидерство может только глава.", show_alert=True)
        return

    members = await db.get_group_members(actor["group_id"])
    rows: list[list[InlineKeyboardButton]] = []
    for m in members:
        if m["id"] == actor["id"]:
            continue
        badge = "🎖" if m["role"] == "officer" else "👤"
        rows.append([
            InlineKeyboardButton(
                text=f"👑 {badge} {m['game_nick']}",
                callback_data=f"glead_ask:{m['id']}",
            )
        ])

    if not rows:
        await callback.answer("В клане нет других участников для передачи прав.", show_alert=True)
        return

    rows.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="group")])
    await callback.message.edit_text(
        "👑 <b>Передача прав Главы группировки</b>\nВыберите участника, которому хотите передать клан:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(F.data.startswith("glead_ask:"))
async def group_transfer_lead_confirm(callback: CallbackQuery, db):
    target_id = int(callback.data.split(":", 1)[1])
    actor = await db.get_user(callback.from_user.id)
    if not actor or not actor["group_id"] or actor["role"] != "leader":
        await callback.answer("Недостаточно прав.", show_alert=True)
        return

    target = await db.fetchone("SELECT * FROM users WHERE id = ?", (target_id,))
    if not target or target["group_id"] != actor["group_id"]:
        await callback.answer("Участник не найден.", show_alert=True)
        return

    markup = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="👑 Да, передать права", callback_data=f"glead_yes:{target_id}"),
        InlineKeyboardButton(text="❌ Отмена", callback_data="group:transfer_lead"),
    ]])
    await callback.message.edit_text(
        f"⚠️ Вы уверены, что хотите передать права Главы игроку <code>{html.escape(target['game_nick'])}</code>?\n"
        "После передачи вы станете Заместителем.",
        reply_markup=markup,
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(F.data.startswith("glead_yes:"))
async def group_transfer_lead_execute(callback: CallbackQuery, db, bot: Bot, settings):
    target_id = int(callback.data.split(":", 1)[1])
    actor = await db.get_user(callback.from_user.id)
    if not actor or not actor["group_id"] or actor["role"] != "leader":
        await callback.answer("Недостаточно прав.", show_alert=True)
        return

    group_id = actor["group_id"]
    ok = await db.transfer_group_leadership(group_id, target_id)
    if not ok:
        await callback.answer("Не удалось передать права Главы.", show_alert=True)
        return

    await sync_group_topic_post(bot, db, settings, group_id)
    await callback.answer("👑 Права Главы успешно переданы!", show_alert=True)
    await group_menu(callback, db)
@router.callback_query(F.data == "group:change_flag")
async def group_change_flag_menu(callback: CallbackQuery, db):
    user = await db.get_user(callback.from_user.id)
    if not user or not user["group_id"] or user["role"] != "leader":
        await callback.answer("Сменить флаг может только глава группировки.", show_alert=True)
        return

    await _send_or_update_flag_carousel(
        target=callback,
        db=db,
        index=0,
        callback_prefix="gsetflag",
        back_callback="gsetflag:back",
        title="🏳️ <b>Выберите новый флаг для вашей группировки:</b>",
    )
    await callback.answer()


@router.callback_query(F.data.startswith("gsetflag:"))
async def group_change_flag_save(callback: CallbackQuery, db, state: FSMContext, bot: Bot, settings):
    user = await db.get_user(callback.from_user.id)
    if not user or not user["group_id"] or user["role"] != "leader":
        await callback.answer("Недостаточно прав.", show_alert=True)
        return

    _, raw_tail = callback.data.split(":", 1)

    if raw_tail == "noop":
        await callback.answer()
        return

    if raw_tail.startswith("page:"):
        _, page_str = raw_tail.split(":", 1)
        await _send_or_update_flag_carousel(
            target=callback,
            db=db,
            index=int(page_str),
            callback_prefix="gsetflag",
            back_callback="gsetflag:back",
            title="🏳️ <b>Выберите новый флаг для вашей группировки:</b>",
        )
        await callback.answer()
        return

    async def _return_to_group_menu():
        if callback.message.photo:
            with contextlib.suppress(Exception):
                await callback.message.delete()
            fake_cb = callback.model_copy(update={"id": "0"})
            await group_menu(fake_cb, db, state)
        else:
            await group_menu(callback, db, state)

    if raw_tail == "back":
        await callback.answer()
        await _return_to_group_menu()
        return

    if not raw_tail.startswith("pick:"):
        await callback.answer()
        return

    _, flag_id_str = raw_tail.split(":", 1)
    flag_id = int(flag_id_str)
    if flag_id == 0:
        new_flag = "Без флага"
    else:
        fl = await db.get_group_flag_by_id(flag_id)
        new_flag = str(fl["name"]) if fl else "Без флага"

    group_id = user["group_id"]
    await db.execute("UPDATE groups SET flag_name = ? WHERE id = ?", (new_flag, group_id))
    await sync_group_topic_post(bot, db, settings, group_id)

    await callback.answer(f"✅ Флаг изменён на «{new_flag}»!", show_alert=True)
    await _return_to_group_menu()


# ==========================================
# РЕДАКТИРОВАНИЕ ОПИСАНИЯ, ВЫХОД И РОСПУСК
# ==========================================

@router.callback_query(F.data == "group:edit_desc")
async def group_edit_desc_prompt(callback: CallbackQuery, db, state: FSMContext):
    user = await db.get_user(callback.from_user.id)
    if not user or not user["group_id"] or user["role"] != "leader":
        await callback.answer("Только глава может менять описание.", show_alert=True)
        return

    await state.set_state(GroupManage.wait_new_desc)
    await callback.message.answer(
        "Введите новое <b>описание группировки</b> (до 500 символов) или /cancel:",
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(GroupManage.wait_new_desc)
async def group_edit_desc_save(message: Message, state: FSMContext, db, bot: Bot, settings):
    raw = (message.text or "").strip()
    if raw.lower() == "/cancel":
        await state.clear()
        await message.answer("Изменение описания отменено.")
        return

    user = await db.get_user(message.from_user.id)
    if not user or not user["group_id"] or user["role"] != "leader":
        await state.clear()
        return

    await db.execute("UPDATE groups SET description = ? WHERE id = ?", (raw[:500], user["group_id"]))
    await state.clear()
    await sync_group_topic_post(bot, db, settings, user["group_id"])
    await message.answer("✅ Описание группировки обновлено!")


@router.callback_query(F.data == "group:leave_ask")
async def group_leave_confirm(callback: CallbackQuery, db):
    user = await db.get_user(callback.from_user.id)
    if not user or not user["group_id"] or user["role"] == "leader":
        await callback.answer("Глава не может покинуть клан — только распустить его или передать права.", show_alert=True)
        return

    markup = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Да, выйти", callback_data="group:leave_yes"),
        InlineKeyboardButton(text="❌ Отмена", callback_data="group"),
    ]])
    await callback.message.edit_text("🚪 Вы уверены, что хотите покинуть группировку?", reply_markup=markup)
    await callback.answer()


@router.callback_query(F.data == "group:leave_yes")
async def group_leave_execute(callback: CallbackQuery, db, bot: Bot, settings):
    user = await db.get_user(callback.from_user.id)
    if not user or not user["group_id"] or user["role"] == "leader":
        return

    group_id = user["group_id"]
    await db.execute("UPDATE users SET group_id = NULL, role = 'player' WHERE id = ?", (user["id"],))
    await sync_group_topic_post(bot, db, settings, group_id)

    await callback.message.edit_text("🚪 Вы покинули группировку.")
    await callback.answer()


@router.callback_query(F.data == "group:dissolve_ask")
async def group_dissolve_confirm(callback: CallbackQuery, db):
    user = await db.get_user(callback.from_user.id)
    if not user or not user["group_id"] or user["role"] != "leader":
        await callback.answer("Распустить клан может только глава.", show_alert=True)
        return

    markup = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="💥 Да, распустить навсегда", callback_data="group:dissolve_yes"),
        InlineKeyboardButton(text="❌ Отмена", callback_data="group"),
    ]])
    await callback.message.edit_text(
        "⚠️ <b>Вы уверены, что хотите распустить группировку?</b>\nВсе участники будут исключены, а клан удалён.",
        reply_markup=markup,
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(F.data == "group:dissolve_yes")
async def group_dissolve_execute(callback: CallbackQuery, db, bot: Bot, settings):
    user = await db.get_user(callback.from_user.id)
    if not user or not user["group_id"] or user["role"] != "leader":
        return

    group_id = user["group_id"]
    msg_id, has_photo = await db.dissolve_group_by_id(group_id)

    chat_id = getattr(settings, "groups_chat_id", None)
    if chat_id and msg_id:
        await release_or_delete_topic_post(bot, db, chat_id, msg_id, has_photo)

    await callback.message.edit_text("💥 Группировка распущена.")
    await callback.answer()
# ==========================================
# КЛАНОВАЯ СИГНАЛИЗАЦИЯ (УСТАНОВКА И ПРОДЛЕНИЕ)
# ==========================================

def _format_alarm_remaining(expires_at_str: str | None) -> tuple[bool, str]:
    """Возвращает (активна_ли_по_времени, читаемая_строка_остатка)."""
    if not expires_at_str:
        return True, "бессрочно"
    try:
        msk = timezone(timedelta(hours=3))
        exp_utc = datetime.strptime(str(expires_at_str)[:19], "%Y-%m-%d %H:%M:%S").replace(
            tzinfo=timezone.utc
        )
        now_utc = datetime.now(timezone.utc)
        if exp_utc <= now_utc:
            exp_msk = exp_utc.astimezone(msk).strftime("%d.%m.%Y %H:%M")
            return False, f"истёк ({exp_msk} МСК)"

        diff = exp_utc - now_utc
        total_mins = int(diff.total_seconds() // 60)
        hours = total_mins // 60
        mins = total_mins % 60
        exp_msk = exp_utc.astimezone(msk).strftime("%d.%m %H:%M")
        return True, f"осталось {hours} ч. {mins} мин. (до {exp_msk} МСК)"
    except ValueError:
        return True, str(expires_at_str)


@router.callback_query(F.data == "group:alarm")
async def group_alarm_menu(callback: CallbackQuery, db, state: FSMContext | None = None):
    if state:
        await state.clear()

    user = await db.get_user(callback.from_user.id)
    if not user or not user["group_id"]:
        await callback.answer("Вы не состоите в группировке.", show_alert=True)
        return

    group_id = int(user["group_id"])
    is_leader = user["role"] == "leader"

    eco = await db.get_economy_config()
    setup_cost = int(eco.get("eco_group_alarm_setup_cost", 1000))
    extend_cost = int(eco.get("eco_group_alarm_extend_cost", 300))
    duration_hours = int(eco.get("eco_group_alarm_hours", 24))
    default_radius = int(eco.get("eco_group_alarm_radius", 100))

    alarm = await db.get_group_alarm(group_id)
    rows: list[list[InlineKeyboardButton]] = []

    if not alarm:
        text = (
            "🚨 <b>Клановая сигнализация</b>\n\n"
            "Статус: <b>Не установлена ❌</b>\n\n"
            f"• Радиус охраны: <b>{default_radius} м</b>\n"
            f"• Стоимость установки: <b>{setup_cost} 🪙</b> (включает <b>{duration_hours} ч.</b> работы)\n"
            f"• Продление любым бойцом: <b>{extend_cost} 🪙</b> за <b>{duration_hours} ч.</b>\n\n"
            "<i>Когда посторонний игрок зайдёт в радиус охраняемой зоны, "
            "все участники клана получат тревожное уведомление в личные сообщения.</i>"
        )
        if is_leader:
            btn_label = (
                f"📍 Установить точку ({setup_cost} 🪙)"
                if setup_cost > 0
                else "📍 Установить точку"
            )
            rows.append([InlineKeyboardButton(text=btn_label, callback_data="galarm:set")])
        else:
            text += "\n\n👑 <i>Установить точку координат может только Глава группировки.</i>"
    else:
        is_valid_time, time_label = _format_alarm_remaining(alarm["expires_at"])
        is_on = int(alarm["is_enabled"]) == 1

        if not is_valid_time:
            status_str = "🔴 Истёк срок оплаты (требуется продление)"
        elif is_on:
            status_str = "🟢 Активна (охрана включена)"
        else:
            status_str = "⏸ На паузе (отключена Главой)"

        text = (
            "🚨 <b>Клановая сигнализация</b>\n\n"
            f"• Статус: <b>{status_str}</b>\n"
            f"• Координаты точки: <code>X: {alarm['x']:.1f} | Z: {alarm['z']:.1f}</code>\n"
            f"• Радиус охраны: <b>{int(alarm['radius'])} м</b>\n"
            f"• Срок действия: <b>{time_label}</b>\n"
        )

        ext_label = (
            f"⏳ Продлить на {duration_hours} ч. ({extend_cost} 🪙)"
            if extend_cost > 0
            else f"⏳ Продлить на {duration_hours} ч. (бесплатно)"
        )
        rows.append([InlineKeyboardButton(text=ext_label, callback_data="galarm:extend")])

        if is_leader:
            move_label = (
                f"📍 Перенести точку ({setup_cost} 🪙)"
                if setup_cost > 0
                else "📍 Перенести точку"
            )
            toggle_label = "⏸ Поставить на паузу" if is_on else "▶️ Включить охрану"
            rows.append([InlineKeyboardButton(text=move_label, callback_data="galarm:set")])
            rows.append([
                InlineKeyboardButton(text=toggle_label, callback_data="galarm:toggle"),
                InlineKeyboardButton(text="🗑 Удалить", callback_data="galarm:del_ask"),
            ])

    rows.append([InlineKeyboardButton(text="⬅️ В меню группировки", callback_data="group")])
    markup = InlineKeyboardMarkup(inline_keyboard=rows)

    if callback.id == "0":
        await callback.message.answer(text, reply_markup=markup, parse_mode="HTML")
    else:
        with contextlib.suppress(TelegramAPIError):
            await callback.message.edit_text(text, reply_markup=markup, parse_mode="HTML")
        await callback.answer()


@router.callback_query(F.data == "galarm:extend")
async def group_alarm_extend(callback: CallbackQuery, db):
    user = await db.get_user(callback.from_user.id)
    if not user or not user["group_id"]:
        await callback.answer("Вы не состоите в группировке.", show_alert=True)
        return

    eco = await db.get_economy_config()
    extend_cost = int(eco.get("eco_group_alarm_extend_cost", 300))
    add_hours = int(eco.get("eco_group_alarm_hours", 24))

    ok, msg_err, _ = await db.extend_group_alarm_with_payment(
        group_id=int(user["group_id"]),
        user_id=int(user["id"]),
        cost=extend_cost,
        add_hours=add_hours,
    )
    if not ok:
        await callback.answer(f"❌ {msg_err}", show_alert=True)
        return

    await callback.answer(f"✅ Сигнализация продлена на +{add_hours} ч.!", show_alert=True)
    await group_alarm_menu(callback, db)


@router.callback_query(F.data == "galarm:set")
async def group_alarm_set_prompt(callback: CallbackQuery, db, state: FSMContext):
    user = await db.get_user(callback.from_user.id)
    if not user or not user["group_id"] or user["role"] != "leader":
        await callback.answer("Устанавливать точку может только Глава клана.", show_alert=True)
        return

    eco = await db.get_economy_config()
    setup_cost = int(eco.get("eco_group_alarm_setup_cost", 1000))
    duration_hours = int(eco.get("eco_group_alarm_hours", 24))
    radius = int(eco.get("eco_group_alarm_radius", 100))
    balance = int(user["balance"] or 0)

    if setup_cost > 0 and balance < setup_cost:
        await callback.answer(
            f"❌ Недостаточно средств! Нужно {setup_cost} 🪙 (у вас {balance} 🪙).",
            show_alert=True,
        )
        return

    await state.set_state(GroupManage.wait_alarm_coords)
    cost_note = (
        f"\n💰 С вашего баланса спишется <b>{setup_cost} 🪙</b> (срок работы: <b>{duration_hours} ч.</b>, радиус: <b>{radius} м</b>)."
        if setup_cost > 0
        else f"\n🆓 Установка бесплатная (срок работы: <b>{duration_hours} ч.</b>, радиус: <b>{radius} м</b>)."
    )
    await callback.message.answer(
        "📍 <b>Установка точки сигнализации</b>\n\n"
        "Введите игровые координаты <b>X</b> и <b>Z</b> через пробел (например: <code>4550 10250</code>) "
        f"или /cancel для отмены:{cost_note}",
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(GroupManage.wait_alarm_coords)
async def group_alarm_set_save(message: Message, state: FSMContext, db):
    raw = (message.text or "").strip()
    if raw.lower() == "/cancel":
        await state.clear()
        await message.answer("Установка сигнализации отменена.")
        return

    user = await db.get_user(message.from_user.id)
    if not user or not user["group_id"] or user["role"] != "leader":
        await state.clear()
        return

    cleaned = raw.replace(",", " ").replace(";", " ")
    parts = [p for p in cleaned.split() if p]
    if len(parts) != 2:
        await message.answer(
            "❌ Неверный формат. Введите ровно два числа — координаты <b>X</b> и <b>Z</b> через пробел "
            "(например: <code>4550 10250</code>):",
            parse_mode="HTML",
        )
        return

    try:
        x = float(parts[0])
        z = float(parts[1])
    except ValueError:
        await message.answer("❌ Координаты должны быть числами (например: <code>4550 10250</code>):", parse_mode="HTML")
        return

    if not (0 <= x <= 16000 and 0 <= z <= 16000):
        await message.answer("❌ Координаты должны быть в пределах карты (от 0 до 16000).")
        return

    eco = await db.get_economy_config()
    setup_cost = int(eco.get("eco_group_alarm_setup_cost", 1000))
    duration_hours = int(eco.get("eco_group_alarm_hours", 24))
    radius = float(eco.get("eco_group_alarm_radius", 100))

    ok, msg_err = await db.set_group_alarm_with_payment(
        group_id=int(user["group_id"]),
        user_id=int(user["id"]),
        x=x,
        z=z,
        cost=setup_cost,
        radius=radius,
        duration_hours=duration_hours,
    )
    await state.clear()

    if not ok:
        await message.answer(f"❌ {html.escape(msg_err)}", parse_mode="HTML")
        return

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🚨 Открыть меню сигнализации", callback_data="group:alarm")]
    ])
    await message.answer(
        f"✅ <b>Сигнализация установлена!</b>\n"
        f"📍 Точка: <code>X: {x:.1f} | Z: {z:.1f}</code> (радиус {int(radius)} м)\n"
        f"⏳ Оплачено на <b>{duration_hours} ч.</b>",
        reply_markup=kb,
        parse_mode="HTML",
    )


@router.callback_query(F.data == "galarm:toggle")
async def group_alarm_toggle(callback: CallbackQuery, db):
    user = await db.get_user(callback.from_user.id)
    if not user or not user["group_id"] or user["role"] != "leader":
        await callback.answer("Управлять сигнализацией может только Глава.", show_alert=True)
        return

    new_state = await db.toggle_group_alarm(int(user["group_id"]))
    if new_state is None:
        await callback.answer("Сигнализация не найдена.", show_alert=True)
        return

    await callback.answer(
        "🟢 Сигнализация включена!" if new_state else "⏸ Сигнализация поставлена на паузу.",
        show_alert=True,
    )
    await group_alarm_menu(callback, db)


@router.callback_query(F.data == "galarm:del_ask")
async def group_alarm_delete_confirm(callback: CallbackQuery, db):
    user = await db.get_user(callback.from_user.id)
    if not user or not user["group_id"] or user["role"] != "leader":
        await callback.answer("Удалить сигнализацию может только Глава.", show_alert=True)
        return

    markup = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🗑 Да, удалить", callback_data="galarm:del_yes"),
        InlineKeyboardButton(text="❌ Отмена", callback_data="group:alarm"),
    ]])
    await callback.message.edit_text(
        "⚠️ <b>Удалить точку сигнализации?</b>\nОставшееся оплаченное время сгорит.",
        reply_markup=markup,
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(F.data == "galarm:del_yes")
async def group_alarm_delete_execute(callback: CallbackQuery, db):
    user = await db.get_user(callback.from_user.id)
    if not user or not user["group_id"] or user["role"] != "leader":
        return

    await db.delete_group_alarm(int(user["group_id"]))
    await callback.answer("🗑 Точка сигнализации удалена.", show_alert=True)
    await group_alarm_menu(callback, db)
