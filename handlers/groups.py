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
    wait_ally_nick = State()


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

    rows.append([InlineKeyboardButton(text="🛡 Охрана базы", callback_data="group:alarm")])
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
# ЕДИНАЯ ОХРАННАЯ СИСТЕМА БАЗЫ (ФЛАГШТОК)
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
        days = total_mins // 1440
        hours = (total_mins % 1440) // 60
        mins = total_mins % 60
        exp_msk = exp_utc.astimezone(msk).strftime("%d.%m %H:%M")
        if days > 0:
            return True, f"осталось {days} дн. {hours} ч. (до {exp_msk} МСК)"
        return True, f"осталось {hours} ч. {mins} мин. (до {exp_msk} МСК)"
    except ValueError:
        return True, str(expires_at_str)


def _format_warmup_status(activates_at_str: str | None) -> tuple[bool, str]:
    """Возвращает (прогрев_завершён, строка_статуса_прогрева)."""
    if not activates_at_str:
        return True, ""
    try:
        msk = timezone(timedelta(hours=3))
        act_utc = datetime.strptime(str(activates_at_str)[:19], "%Y-%m-%d %H:%M:%S").replace(
            tzinfo=timezone.utc
        )
        now_utc = datetime.now(timezone.utc)
        if act_utc <= now_utc:
            return True, ""
        mins_left = max(1, int((act_utc - now_utc).total_seconds() // 60) + 1)
        act_msk = act_utc.astimezone(msk).strftime("%H:%M")
        return False, f"⏳ Прогрев (активируется в {act_msk} МСК, через ~{mins_left} мин.)"
    except ValueError:
        return True, ""


def _format_duration_label(hours: int) -> str:
    return f"{hours // 24} дн." if hours % 24 == 0 else f"{hours} ч."


def _format_ban_hours_short(ban_hours: int) -> str:
    h = int(ban_hours or 0)
    if h <= 0:
        return "перманентный бан"
    if h % 24 == 0:
        d = h // 24
        if d == 1:
            return "бан на 1 день (24 ч.)"
        if 2 <= d <= 4:
            return f"бан на {d} дня ({h} ч.)"
        return f"бан на {d} дней ({h} ч.)"
    return f"бан на {h} ч."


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
    sec_enabled = int(eco.get("eco_group_sec_enabled", 1)) == 1
    alarm_on_srv = int(eco.get("eco_group_sec_alarm_on", 1)) == 1
    antilog_on_srv = int(eco.get("eco_group_sec_antilog_on", 1)) == 1
    dismantle_on_srv = int(eco.get("eco_group_sec_dismantle_on", 1)) == 1
    raid_off_srv = int(eco.get("eco_group_sec_disable_dismantle_on_raid", 1)) == 1

    setup_cost = int(eco.get("eco_group_sec_setup_cost", 3000))
    extend_cost = int(eco.get("eco_group_sec_extend_cost", 2500))
    duration_hours = int(eco.get("eco_group_sec_hours", 168))
    dur_str = _format_duration_label(duration_hours)
    radius = int(eco.get("eco_group_sec_radius", 100))
    return_min = int(eco.get("eco_group_sec_return_min", 15))
    ban_hours = int(eco.get("eco_group_sec_ban_hours", 0))
    ban_str = _format_ban_hours_short(ban_hours)

    modules_lines = [f"<b>Что входит в единую охрану (радиус {radius} м):</b>"]
    if alarm_on_srv:
        modules_lines.append(
            f"• 🚨 <b>Сигнализация:</b> мгновенное ЛС всем бойцам клана при входе чужака в радиус {radius} м."
        )
    if antilog_on_srv:
        modules_lines.append(
            f"• 🚪 <b>Защита от выхода:</b> если чужак вышел из игры на базе и не вернулся за <b>{return_min} мин.</b> — <b>{ban_str}</b>."
        )
    if dismantle_on_srv:
        raid_note = " <i>(автоматически отключается во время рейд-тайма)</i>" if raid_off_srv else ""
        modules_lines.append(
            f"• 🪓 <b>Защита от разбора:</b> мгновенный <b>{ban_str}</b> посторонним за демонтаж ворот, вышек и заборов{raid_note}."
        )
    features_block = "\n".join(modules_lines)

    alarm = await db.get_group_alarm(group_id)
    rows: list[list[InlineKeyboardButton]] = []

    if not alarm:
        pending = await db.get_pending_base_security(group_id)
        if pending:
            text = (
                "🛡 <b>Охранная система базы группировки</b>\n\n"
                "Статус: <b>⏳ Ожидается поднятие флага в игре...</b>\n\n"
                f"🚩 Глава <code>{html.escape(str(pending['leader_nick']))}</code> должен подойти к построенному "
                "<b>флагштоку</b> на базе и поднять флаг (или приспустить и поднять заново).\n"
                f"После появления записи в логах сервера спишется <b>{setup_cost} 🪙</b>, и охрана "
                f"привяжется к координатам флагштока на <b>{dur_str}</b>.\n\n"
                f"{features_block}"
            )
            if is_leader:
                rows.append([
                    InlineKeyboardButton(text="📖 Показать инструкцию", callback_data="galarm:set"),
                ])
                rows.append([
                    InlineKeyboardButton(text="❌ Отменить ожидание флага", callback_data="galarm:cancel_wait"),
                ])
        else:
            text = (
                "🛡 <b>Охранная система базы группировки</b>\n\n"
                "Статус: <b>Не подключена ❌</b>\n\n"
                f"{features_block}\n\n"
                f"💰 <b>Подключение (только Глава, через флагшток):</b> <b>{setup_cost} 🪙</b> ({dur_str})\n"
                f"⏳ <b>Продление (любой боец клана):</b> <b>{extend_cost} 🪙</b> (+{dur_str})"
            )
            if is_leader:
                if sec_enabled:
                    btn_label = (
                        f"🚩 Подключить охрану на {dur_str} ({setup_cost} 🪙)"
                        if setup_cost > 0
                        else f"🚩 Подключить охрану ({dur_str})"
                    )
                    rows.append([InlineKeyboardButton(text=btn_label, callback_data="galarm:set")])
                else:
                    text += "\n\n🔴 <i>Подключение охраны временно отключено администратором.</i>"
            else:
                text += "\n\n👑 <i>Подключить охрану к флагштоку базы может только Глава группировки.</i>"
    else:
        is_valid_time, time_label = _format_alarm_remaining(alarm["expires_at"])
        is_warmed, warmup_str = _format_warmup_status(alarm["activates_at"])
        is_on = int(alarm["is_enabled"]) == 1

        if not sec_enabled:
            status_str = "🔴 Отключена администратором"
        elif not is_valid_time:
            status_str = "🔴 Истёк срок оплаты (требуется продление)"
        elif not is_on:
            status_str = "⏸ На паузе (отключена Главой)"
        elif not is_warmed:
            status_str = warmup_str
        else:
            status_str = "🟢 Активна (все модули работают)"

        text = (
            "🛡 <b>Охранная система базы группировки</b>\n\n"
            f"• Статус: <b>{status_str}</b>\n"
            f"• Координаты флагштока: <code>X: {alarm['x']:.1f} | Z: {alarm['z']:.1f}</code>\n"
            f"• Срок действия: <b>{time_label}</b>\n\n"
            f"{features_block}"
        )

        if sec_enabled:
            ext_label = (
                f"⏳ Продлить охрану на +{dur_str} ({extend_cost} 🪙)"
                if extend_cost > 0
                else f"⏳ Продлить охрану на +{dur_str}"
            )
            rows.append([InlineKeyboardButton(text=ext_label, callback_data="galarm:extend")])

        rows.append([InlineKeyboardButton(text="📜 Лог охраны", callback_data="galarm:logs")])

        if is_leader:
            toggle_label = "⏸ Пауза" if is_on else "▶️ Включить"
            rows.append([
                InlineKeyboardButton(text="🤝 Союзники базы", callback_data="galarm:allies"),
            ])
            rows.append([
                InlineKeyboardButton(text=toggle_label, callback_data="galarm:toggle"),
                InlineKeyboardButton(text="🗑 Сбросить базу", callback_data="galarm:del_ask"),
            ])

    rows.append([InlineKeyboardButton(text="⬅️ В меню группировки", callback_data="group")])
    markup = InlineKeyboardMarkup(inline_keyboard=rows)

    if callback.id == "0":
        await callback.message.answer(text, reply_markup=markup, parse_mode="HTML")
    else:
        with contextlib.suppress(TelegramAPIError):
            await callback.message.edit_text(text, reply_markup=markup, parse_mode="HTML")
        await callback.answer()
@router.callback_query(F.data == "galarm:set")
async def group_alarm_set_instruction(callback: CallbackQuery, db):
    user = await db.get_user(callback.from_user.id)
    if not user or not user["group_id"] or user["role"] != "leader":
        await callback.answer("Подключать охрану может только Глава клана.", show_alert=True)
        return

    gid = int(user["group_id"])
    if await db.get_group_alarm(gid):
        await callback.answer("Охрана базы уже подключена!", show_alert=True)
        return

    eco = await db.get_economy_config()
    if int(eco.get("eco_group_sec_enabled", 1)) == 0:
        await callback.answer("Подключение охраны временно отключено администратором.", show_alert=True)
        return

    setup_cost = int(eco.get("eco_group_sec_setup_cost", 3000))
    duration_hours = int(eco.get("eco_group_sec_hours", 168))
    dur_str = _format_duration_label(duration_hours)
    radius = int(eco.get("eco_group_sec_radius", 100))
    warmup_min = int(eco.get("eco_group_sec_warmup_min", 15))
    balance = int(user["balance"] or 0)

    if setup_cost > 0 and balance < setup_cost:
        await callback.answer(
            f"❌ Недостаточно монет! Для подключения нужно {setup_cost} 🪙 (у вас {balance} 🪙).",
            show_alert=True,
        )
        return

    await db.create_pending_base_security(
        group_id=gid,
        leader_user_id=int(user["id"]),
        leader_telegram_id=int(user["telegram_id"]),
        leader_nick=str(user["game_nick"]),
    )

    instruction_text = (
        "🚩 <b>Инструкция по подключению охраны базы</b>\n\n"
        "Вам не нужно искать координаты вручную — бот привяжет охрану к вашему <b>флагштоку</b>!\n\n"
        "<b>Выполните 3 простых шага:</b>\n"
        f"1️⃣ Зайдите в игру персонажем <code>{html.escape(str(user['game_nick']))}</code> и подойдите к построенному <b>флагштоку</b> на вашей базе.\n"
        "2️⃣ Повесьте флаг и <b>поднимите его</b> (если флаг уже висит наверху — немного опустите его и поднимите снова, чтобы действие записалось в лог сервера).\n"
        "3️⃣ Подождите <b>1–2 минуты</b>, пока сервер обновит лог.\n\n"
        "<b>Что произойдёт дальше:</b>\n"
        f"• Бот автоматически считает координаты флагштока и установит радиус охраны <b>{radius} м</b>.\n"
        f"• С вашего баланса спишется <b>{setup_cost} 🪙</b> (срок работы: <b>{dur_str}</b>).\n"
        f"• Через <b>{warmup_min} мин.</b> прогрева защита активируется, и вам придёт уведомление в ЛС.\n\n"
        "⏳ <i>Бот уже ожидает ваше действие с флагом в игре...</i>"
    )

    markup = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="❌ Отменить ожидание флага", callback_data="galarm:cancel_wait")],
        [InlineKeyboardButton(text="⬅️ В меню охраны", callback_data="group:alarm")],
    ])
    with contextlib.suppress(TelegramAPIError):
        await callback.message.edit_text(instruction_text, reply_markup=markup, parse_mode="HTML")
    await callback.answer("⏳ Ожидаем поднятие флага в игре!")


@router.callback_query(F.data == "galarm:cancel_wait")
async def group_alarm_cancel_wait(callback: CallbackQuery, db):
    user = await db.get_user(callback.from_user.id)
    if not user or not user["group_id"] or user["role"] != "leader":
        return

    await db.remove_pending_base_security(int(user["group_id"]))
    await callback.answer("❌ Ожидание поднятия флага отменено.", show_alert=True)
    await group_alarm_menu(callback, db)


@router.callback_query(F.data == "galarm:extend")
async def group_alarm_extend(callback: CallbackQuery, db):
    user = await db.get_user(callback.from_user.id)
    if not user or not user["group_id"]:
        await callback.answer("Вы не состоите в группировке.", show_alert=True)
        return

    eco = await db.get_economy_config()
    if int(eco.get("eco_group_sec_enabled", 1)) == 0:
        await callback.answer("Охранная система временно отключена администратором.", show_alert=True)
        return

    extend_cost = int(eco.get("eco_group_sec_extend_cost", 2500))
    add_hours = int(eco.get("eco_group_sec_hours", 168))

    ok, msg_err, _ = await db.extend_group_alarm_with_payment(
        group_id=int(user["group_id"]),
        user_id=int(user["id"]),
        cost=extend_cost,
        add_hours=add_hours,
    )
    if not ok:
        await callback.answer(f"❌ {msg_err}", show_alert=True)
        return

    await callback.answer(f"✅ Охрана базы продлена на +{_format_duration_label(add_hours)}!", show_alert=True)
    await group_alarm_menu(callback, db)


@router.callback_query(F.data == "galarm:toggle")
async def group_alarm_toggle(callback: CallbackQuery, db):
    user = await db.get_user(callback.from_user.id)
    if not user or not user["group_id"] or user["role"] != "leader":
        await callback.answer("Управлять охраной может только Глава.", show_alert=True)
        return

    new_state = await db.toggle_group_alarm(int(user["group_id"]))
    if new_state is None:
        await callback.answer("Охрана базы не найдена.", show_alert=True)
        return

    await callback.answer(
        "🟢 Охрана базы включена!" if new_state else "⏸ Охрана базы поставлена на паузу.",
        show_alert=True,
    )
    await group_alarm_menu(callback, db)


@router.callback_query(F.data == "galarm:del_ask")
async def group_alarm_delete_confirm(callback: CallbackQuery, db):
    user = await db.get_user(callback.from_user.id)
    if not user or not user["group_id"] or user["role"] != "leader":
        await callback.answer("Сбросить охрану может только Глава.", show_alert=True)
        return

    markup = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🗑 Да, сбросить", callback_data="galarm:del_yes"),
        InlineKeyboardButton(text="❌ Отмена", callback_data="group:alarm"),
    ]])
    await callback.message.edit_text(
        "⚠️ <b>Сбросить координаты и охрану базы?</b>\nОставшееся оплаченное время сгорит.",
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
    await callback.answer("🗑 Охрана базы сброшена.", show_alert=True)
    await group_alarm_menu(callback, db)


@router.callback_query(F.data == "galarm:logs")
async def group_alarm_logs_view(callback: CallbackQuery, db):
    user = await db.get_user(callback.from_user.id)
    if not user or not user["group_id"]:
        return

    logs = await db.get_group_alarm_logs(int(user["group_id"]), limit=15)
    msk = timezone(timedelta(hours=3))
    ev_titles = {
        "intruder": "🚨 Обнаружен чужак",
        "logout_warn": "🚪 Выход из игры (таймер)",
        "ban_dismantle": "🪓 Бан за разбор базы",
        "ban_logout": "⛔ Бан за невозврат в игру",
    }

    lines = ["📜 <b>Журнал срабатываний охраны (последние 15):</b>\n"]
    if not logs:
        lines.append("<i>Записей пока нет — периметр чист.</i>")
    else:
        for row in logs:
            try:
                dt_msk = datetime.strptime(str(row["created_at"])[:19], "%Y-%m-%d %H:%M:%S").replace(
                    tzinfo=timezone.utc
                ).astimezone(msk).strftime("%d.%m %H:%M")
            except ValueError:
                dt_msk = str(row["created_at"])[:16]
            title = ev_titles.get(str(row["event_type"]), str(row["event_type"]))
            nick = html.escape(str(row["intruder_nick"]))
            det = f" — <i>{html.escape(str(row['details']))}</i>" if row["details"] else ""
            lines.append(f"• <code>{dt_msk}</code> | {title}: <code>{nick}</code>{det}")

    markup = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⬅️ Назад к охране", callback_data="group:alarm")]
    ])
    with contextlib.suppress(TelegramAPIError):
        await callback.message.edit_text("\n".join(lines), reply_markup=markup, parse_mode="HTML")
    await callback.answer()
# ==========================================
# БЕЛЫЙ СПИСОК СОЮЗНИКОВ ОХРАНЯЕМОЙ БАЗЫ
# ==========================================

@router.callback_query(F.data == "galarm:allies")
async def group_alarm_allies_menu(callback: CallbackQuery, db, state: FSMContext | None = None):
    if state:
        await state.clear()
    user = await db.get_user(callback.from_user.id)
    if not user or not user["group_id"] or user["role"] != "leader":
        await callback.answer("Управлять союзниками базы может только Глава клана.", show_alert=True)
        return

    gid = int(user["group_id"])
    allies = await db.get_group_alarm_allies(gid)
    rows: list[list[InlineKeyboardButton]] = []

    for a in allies:
        icon = "🏴" if a["ally_type"] == "clan" else "👤"
        rows.append([
            InlineKeyboardButton(
                text=f"🗑 {icon} {a['ally_label']}",
                callback_data=f"galarm:ally_del:{a['id']}",
            )
        ])

    rows.append([
        InlineKeyboardButton(text="🏴 Добавить клан", callback_data="galarm:ally_add_clan"),
        InlineKeyboardButton(text="👤 Добавить игрока", callback_data="galarm:ally_add_player"),
    ])
    rows.append([InlineKeyboardButton(text="⬅️ Назад к охране", callback_data="group:alarm")])

    text = (
        "🤝 <b>Белый список союзников базы</b>\n\n"
        "На союзников не срабатывает сигнализация и автобаны охраны.\n"
        + ("Нажмите на запись, чтобы удалить:" if allies else "\n<i>Список союзников пока пуст.</i>")
    )
    with contextlib.suppress(TelegramAPIError):
        await callback.message.edit_text(
            text,
            reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
            parse_mode="HTML",
        )
    await callback.answer()


@router.callback_query(F.data.startswith("galarm:ally_del:"))
async def group_alarm_ally_delete(callback: CallbackQuery, db):
    user = await db.get_user(callback.from_user.id)
    if not user or not user["group_id"] or user["role"] != "leader":
        return
    ally_id = int(callback.data.split(":", 2)[2])
    await db.remove_group_alarm_ally(int(user["group_id"]), ally_id)
    await callback.answer("🗑 Удалено из списка союзников.", show_alert=True)
    await group_alarm_allies_menu(callback, db)


@router.callback_query(F.data == "galarm:ally_add_clan")
async def group_alarm_ally_pick_clan(callback: CallbackQuery, db):
    user = await db.get_user(callback.from_user.id)
    if not user or not user["group_id"] or user["role"] != "leader":
        return
    gid = int(user["group_id"])
    clans = await db.fetchall(
        "SELECT id, name, tag FROM groups WHERE id != ? ORDER BY name ASC LIMIT 30",
        (gid,),
    )
    if not clans:
        await callback.answer("На сервере пока нет других кланов.", show_alert=True)
        return

    rows = [
        [InlineKeyboardButton(text=f"🏴 {c['name']} [{c['tag']}]", callback_data=f"galarm:ally_clan_ok:{c['id']}")]
        for c in clans
    ]
    rows.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="galarm:allies")])
    await callback.message.edit_text(
        "Выберите союзную группировку:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("galarm:ally_clan_ok:"))
async def group_alarm_ally_save_clan(callback: CallbackQuery, db):
    user = await db.get_user(callback.from_user.id)
    if not user or not user["group_id"] or user["role"] != "leader":
        return
    target_gid = int(callback.data.split(":", 2)[2])
    target_clan = await db.fetchone("SELECT id, name, tag FROM groups WHERE id = ?", (target_gid,))
    if not target_clan:
        await callback.answer("Клан не найден.", show_alert=True)
        return

    eco = await db.get_economy_config()
    max_allies = int(eco.get("eco_group_sec_max_allies", 5))
    ok, err = await db.add_group_alarm_ally(
        group_id=int(user["group_id"]),
        ally_type="clan",
        ally_target_id=target_gid,
        ally_label=f"{target_clan['name']} [{target_clan['tag']}]",
        max_allies=max_allies,
    )
    if not ok:
        await callback.answer(f"❌ {err}", show_alert=True)
        return
    await callback.answer("✅ Союзный клан добавлен!", show_alert=True)
    await group_alarm_allies_menu(callback, db)


@router.callback_query(F.data == "galarm:ally_add_player")
async def group_alarm_ally_prompt_player(callback: CallbackQuery, db, state: FSMContext):
    user = await db.get_user(callback.from_user.id)
    if not user or not user["group_id"] or user["role"] != "leader":
        return
    await state.set_state(GroupManage.wait_ally_nick)
    await callback.message.answer(
        "Введите <b>игровой ник</b> союзника (или <code>/cancel</code> для отмены):",
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(GroupManage.wait_ally_nick)
async def group_alarm_ally_save_player(message: Message, db, state: FSMContext):
    raw = (message.text or "").strip()
    if raw.lower() == "/cancel":
        await state.clear()
        await message.answer("Отменено.")
        return

    user = await db.get_user(message.from_user.id)
    if not user or not user["group_id"] or user["role"] != "leader":
        await state.clear()
        return

    target = await db.get_user_by_nick(raw)
    if not target:
        await message.answer("❌ Игрок не найден в базе бота. Введите точный игровой ник или /cancel:")
        return

    eco = await db.get_economy_config()
    max_allies = int(eco.get("eco_group_sec_max_allies", 5))
    ok, err = await db.add_group_alarm_ally(
        group_id=int(user["group_id"]),
        ally_type="player",
        ally_target_id=int(target["id"]),
        ally_label=str(target["game_nick"]),
        max_allies=max_allies,
    )
    await state.clear()
    if not ok:
        await message.answer(f"❌ {html.escape(err)}", parse_mode="HTML")
        return

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🤝 К списку союзников", callback_data="galarm:allies")]
    ])
    await message.answer(
        f"✅ Игрок <code>{html.escape(str(target['game_nick']))}</code> добавлен в союзники базы!",
        reply_markup=kb,
        parse_mode="HTML",
    )
