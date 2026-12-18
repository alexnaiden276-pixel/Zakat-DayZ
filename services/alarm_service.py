import asyncio
from datetime import datetime, timezone
import html
import logging
import math

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramRetryAfter

from config.settings import Settings
from database.db import Database
from filters.admin import is_user_admin

logger = logging.getLogger(__name__)


async def check_group_alarms(
    bot: Bot | None,
    db: Database,
    settings: Settings | None,
    player_coords: dict[str, tuple[float, float]],
) -> None:
    """
    Проверяет координаты игроков онлайн на попадание в охраняемые зоны кланов.
    Если в радиусе обнаружен посторонний игрок (не участник, не админ и не союзник) —
    записывает событие в журнал клана и уведомляет всех участников в ЛС.
    """
    if not bot or not player_coords:
        return

    eco = await db.get_economy_config()
    if int(eco.get("eco_group_sec_enabled", 1)) == 0 or int(eco.get("eco_group_sec_alarm_on", 1)) == 0:
        return

    cooldown_sec = max(30, int(eco.get("eco_group_sec_cooldown_sec", 300)))
    radius = float(eco.get("eco_group_sec_radius", 100))

    alarms = await db.get_all_active_group_alarms()
    if not alarms:
        return

    now_utc = datetime.now(timezone.utc)

    # Список кортежей: (nick, px, pz, user_db_id, group_id, is_admin)
    players_info: list[tuple[str, float, float, int | None, int | None, bool]] = []
    for raw_nick, (px, pz) in player_coords.items():
        nick = raw_nick.strip()
        if not nick:
            continue
        user = await db.get_user_by_nick(nick)
        user_id = int(user["id"]) if user else None
        group_id = int(user["group_id"]) if (user and user["group_id"]) else None
        is_adm = (
            is_user_admin(user, settings, int(user["telegram_id"]))
            if (user and settings)
            else bool(user and user["role"] == "admin")
        )
        players_info.append((nick, float(px), float(pz), user_id, group_id, is_adm))

    if not players_info:
        return
    for alarm in alarms:
        alarm_gid = int(alarm["group_id"])
        ax = float(alarm["x"])
        az = float(alarm["z"])

        last_trig_str = alarm["last_triggered_at"]
        if last_trig_str:
            try:
                last_dt = datetime.strptime(str(last_trig_str)[:19], "%Y-%m-%d %H:%M:%S").replace(
                    tzinfo=timezone.utc
                )
                if (now_utc - last_dt).total_seconds() < cooldown_sec:
                    continue
            except ValueError:
                pass

        intruder: tuple[str, float, float] | None = None
        for nick, px, pz, u_id, p_gid, is_adm in players_info:
            if is_adm:
                continue
            if math.hypot(px - ax, pz - az) > radius:
                continue
            if await db.is_player_allied_to_group(alarm_gid, u_id, p_gid):
                continue
            intruder = (nick, px, pz)
            break

        if not intruder:
            continue

        intruder_nick, ix, iz = intruder

        await db.execute(
            "UPDATE group_alarms SET last_triggered_at = ? WHERE group_id = ?",
            (now_utc.strftime("%Y-%m-%d %H:%M:%S"), alarm_gid),
        )
        await db.add_group_alarm_log(
            group_id=alarm_gid,
            intruder_nick=intruder_nick,
            event_type="intruder",
            details=f"Замечен на координатах X: {ix:.0f} | Z: {iz:.0f}",
        )

        members = await db.get_group_members(alarm_gid)
        if not members:
            continue

        group_name = html.escape(str(alarm["group_name"]))
        alert_text = (
            f"🚨 <b>ТРЕВОГА! Сигнализация базы «{group_name}»</b>\n\n"
            f"⚠️ <b>На территории вашей базы обнаружен посторонний игрок!</b>\n"
            f"👤 <b>Игрок:</b> <code>{html.escape(intruder_nick)}</code>\n"
            f"📍 <b>Точка охраны (флагшток):</b> <code>X: {ax:.0f} | Z: {az:.0f}</code> (радиус {int(radius)} м)\n"
            f"🎯 <b>Координаты цели:</b> <code>X: {ix:.0f} | Z: {iz:.0f}</code>"
        )

        for m in members:
            tg_id = m["telegram_id"]
            if not tg_id:
                continue
            try:
                await bot.send_message(chat_id=int(tg_id), text=alert_text, parse_mode="HTML")
            except TelegramRetryAfter as e:
                await asyncio.sleep(e.retry_after + 0.5)
            except TelegramAPIError:
                pass
            await asyncio.sleep(0.05)

