import asyncio
import html
import logging
from datetime import datetime, timedelta, timezone

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import InputMediaPhoto

logger = logging.getLogger(__name__)
MSK = timezone(timedelta(hours=3))


def _format_msk_dt(dt_str: str | None) -> str:
    """Переводит SQLite UTC строку 'YYYY-MM-DD HH:MM:SS' в 'ДД.ММ.ГГГГ ЧЧ:ММ' по МСК."""
    if not dt_str:
        return datetime.now(MSK).strftime("%d.%m.%Y %H:%M")
    try:
        dt_utc = datetime.strptime(dt_str[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
        return dt_utc.astimezone(MSK).strftime("%d.%m.%Y %H:%M")
    except ValueError:
        return str(dt_str)


async def ensure_topic_slots_table(db) -> None:
    """Создаёт таблицу пула переиспользуемых постов в теме, если её ещё нет."""
    await db.execute(
        """CREATE TABLE IF NOT EXISTS group_topic_slots (
               message_id INTEGER PRIMARY KEY,
               has_photo INTEGER NOT NULL DEFAULT 0,
               freed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
           )"""
    )


async def build_group_topic_card(db, settings, group_id: int) -> tuple[str, str | None] | None:
    """Формирует текст карточки группировки и возвращает (text, photo_file_id)."""
    group = await db.fetchone("SELECT * FROM groups WHERE id = ?", (group_id,))
    if not group:
        return None

    members = await db.get_group_members(group_id)
    safe_name = html.escape(str(group["name"]))
    safe_tag = html.escape(str(group["tag"]))
    server_title = html.escape(getattr(settings, "server_display_name", "! Zakat Dayz"))
    flag_name = str(group["flag_name"] or "Без флага")
    safe_flag = html.escape(flag_name)

    created_str = _format_msk_dt(group["created_at"])
    updated_str = _format_msk_dt(group["updated_at"] or group["created_at"])

    photo_id = await db.get_group_flag_photo(flag_name)
    max_len = 1000 if photo_id else 4000

    eco = await db.get_economy_config()
    default_limit = int(eco.get("eco_group_max_members", 10))
    max_members = int(group["max_members"] or default_limit)

    desc_block = ""
    if group["description"]:
        desc_block = f"📝 <i>{html.escape(str(group['description']))}</i>\n"

    header = (
        f"🏴 <b>Группировка:</b> {safe_name} [{safe_tag}]\n"
        f"🎮 {server_title}\n"
        f"👥 Участников: {len(members)} / {max_members}\n"
        f"🏳️ Флаг: {safe_flag}\n"
        f"{desc_block}\n"
        f"<b>Состав:</b>\n"
    )
    footer = f"\n\nСоздан: {created_str} / Изменён: {updated_str}"

    if not members:
        return f"{header}• <i>Нет участников</i>{footer}", photo_id

    member_lines: list[str] = []
    for idx, m in enumerate(members):
        role_title = {
            "leader": "Глава",
            "officer": "Заместитель",
            "player": "Боец",
        }.get(m["role"], "Боец")
        line = f"• {html.escape(str(m['game_nick']))} — {role_title}"

        candidate_lines = member_lines + [line]
        remaining = len(members) - (idx + 1)
        overflow_note = f"\n<i>...и ещё {remaining} бойцов</i>" if remaining > 0 else ""
        candidate_text = header + "\n".join(candidate_lines) + overflow_note + footer

        if len(candidate_text) > max_len and member_lines:
            left_count = len(members) - idx
            member_lines.append(f"<i>...и ещё {left_count} бойцов</i>")
            break
        member_lines.append(line)

    return header + "\n".join(member_lines) + footer, photo_id


async def release_or_delete_topic_post(
    bot: Bot, db, chat_id: int | str, msg_id: int, has_photo: bool
) -> None:
    """Удаляет пост из темы, а если прошло >48ч — переводит его в пул свободных слотов."""
    try:
        await bot.delete_message(chat_id=chat_id, message_id=msg_id)
        return
    except TelegramAPIError as del_err:
        logger.info("[GROUPS] Пост #%s нельзя удалить (%s), освобождаем слот...", msg_id, del_err)

    placeholder_text = (
        "🏴 <b>Свободный слот группировки</b>\n"
        "<i>Место освободилось и будет занято при создании нового клана.</i>"
    )
    try:
        if has_photo:
            await bot.edit_message_caption(
                chat_id=chat_id, message_id=msg_id, caption=placeholder_text, parse_mode="HTML"
            )
        else:
            await bot.edit_message_text(
                chat_id=chat_id, message_id=msg_id, text=placeholder_text, parse_mode="HTML"
            )
        await ensure_topic_slots_table(db)
        await db.execute(
            "INSERT OR REPLACE INTO group_topic_slots (message_id, has_photo) VALUES (?, ?)",
            (msg_id, 1 if has_photo else 0),
        )
    except TelegramAPIError as edit_err:
        logger.warning("[GROUPS] Не удалось освободить слот #%s: %s", msg_id, edit_err)


async def _try_edit_topic_post(
    bot: Bot, chat_id: int | str, msg_id: int, has_photo: bool, text: str, photo_id: str | None
) -> bool:
    """Пытается отредактировать существующий пост в теме под новые данные."""
    if not ((photo_id and has_photo) or (not photo_id and not has_photo)):
        return False
    try:
        if photo_id:
            await bot.edit_message_media(
                chat_id=chat_id,
                message_id=msg_id,
                media=InputMediaPhoto(media=photo_id, caption=text, parse_mode="HTML"),
            )
        else:
            await bot.edit_message_text(
                chat_id=chat_id, message_id=msg_id, text=text, parse_mode="HTML"
            )
        return True
    except TelegramAPIError as e:
        if "message is not modified" in str(e).lower():
            return True
        logger.warning("[GROUPS] Не удалось отредактировать пост #%s: %s", msg_id, e)
        return False


async def sync_group_topic_post(bot: Bot, db, settings, group_id: int) -> None:
    """Публикует новую или редактирует существующую карточку группировки в теме Telegram-группы."""
    chat_id = getattr(settings, "groups_chat_id", None)
    thread_id = getattr(settings, "groups_thread_id", None)
    if not chat_id:
        return

    await db.execute("UPDATE groups SET updated_at = CURRENT_TIMESTAMP WHERE id = ?", (group_id,))
    built = await build_group_topic_card(db, settings, group_id)
    if not built:
        return
    text, photo_id = built

    group = await db.fetchone(
        "SELECT topic_message_id, topic_has_photo FROM groups WHERE id = ?", (group_id,)
    )
    msg_id = group["topic_message_id"] if group else None
    had_photo = bool(group["topic_has_photo"]) if group else False

    if msg_id and await _try_edit_topic_post(bot, chat_id, msg_id, had_photo, text, photo_id):
        return

    if msg_id:
        await release_or_delete_topic_post(bot, db, chat_id, msg_id, had_photo)

    await ensure_topic_slots_table(db)
    want_photo_flag = 1 if photo_id else 0
    free_slot = await db.fetchone(
        "SELECT message_id FROM group_topic_slots WHERE has_photo = ? ORDER BY freed_at ASC LIMIT 1",
        (want_photo_flag,),
    )
    if free_slot:
        slot_msg_id = int(free_slot["message_id"])
        await db.execute("DELETE FROM group_topic_slots WHERE message_id = ?", (slot_msg_id,))
        if await _try_edit_topic_post(bot, chat_id, slot_msg_id, bool(want_photo_flag), text, photo_id):
            await db.execute(
                "UPDATE groups SET topic_message_id = ?, topic_has_photo = ? WHERE id = ?",
                (slot_msg_id, want_photo_flag, group_id),
            )
            return

    try:
        if photo_id:
            sent = await bot.send_photo(
                chat_id=chat_id,
                message_thread_id=thread_id,
                photo=photo_id,
                caption=text,
                parse_mode="HTML",
            )
            has_photo_flag = 1
        else:
            sent = await bot.send_message(
                chat_id=chat_id,
                message_thread_id=thread_id,
                text=text,
                parse_mode="HTML",
            )
            has_photo_flag = 0

        await db.execute(
            "UPDATE groups SET topic_message_id = ?, topic_has_photo = ? WHERE id = ?",
            (sent.message_id, has_photo_flag, group_id),
        )
    except Exception as send_err:
        logger.error("[GROUPS] Ошибка публикации карточки клана #%s в тему: %s", group_id, send_err)


async def sync_all_groups_with_flag(bot: Bot, db, settings, flag_name: str) -> None:
    """Обновляет карточки в теме у всех группировок, использующих указанный флаг."""
    affected = await db.fetchall(
        "SELECT id FROM groups WHERE flag_name = ? COLLATE NOCASE", (flag_name,)
    )
    for idx, row in enumerate(affected):
        await sync_group_topic_post(bot, db, settings, int(row["id"]))
        if idx + 1 < len(affected):
            await asyncio.sleep(0.4)

