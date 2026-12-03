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

ALARM_COOLDOWN_SECONDS = 300  # Не чаще 1 срабатывания в 5 минут на один клан


async def check_group_alarms(
    bot: Bot | None,
    db: Database,
    settings: Settings | None,
    player_coords: dict[str, tuple[float, float]],
) -> None:
    """
    Проверяет координаты игроков онлайн на попадание в охраняемые зоны кланов.
    Если в радиусе обнаружен посторонний игрок — уведомляет всех участников клана.
    """
    if not bot or not player_coords:
        return

    alarms = await db.get_all_active_group_alarms()
    if not alarms:
        return

    now_utc = datetime.now(timezone.utc)

    players_info: list[tuple[str, float, float, int | None, bool]] = []
    for raw_nick, (px, pz) in player_coords.items():
        nick = raw_nick.strip()
        if not nick:
            continue
        user = await db.get_user_by_nick(nick)
        group_id = int(user["group_id"]) if (user and user["group_id"]) else None
        is_adm = (
            is_user_admin(user, settings, int(user["telegram_id"]))
            if (user and settings)
            else bool(user and user["role"] == "admin")
        )
        players_info.append((nick, float(px), float(pz), group_id, is_adm))

    if not players_info:
        return

    for alarm in alarms:
        alarm_gid = int(alarm["group_id"])
        ax = float(alarm["x"])
        az = float(alarm["z"])
        radius = float(alarm["radius"] or 100.0)

        last_trig_str = alarm["last_triggered_at"]
        if last_trig_str:
            try:
                last_dt = datetime.strptime(str(last_trig_str)[:19], "%Y-%m-%d %H:%M:%S").replace(
                    tzinfo=timezone.utc
                )
                if (now_utc - last_dt).total_seconds() < ALARM_COOLDOWN_SECONDS:
                    continue
            except ValueError:
                pass

        intruder: tuple[str, float, float] | None = None
        for nick, px, pz, p_gid, is_adm in players_info:
            if is_adm:
                continue
            if p_gid == alarm_gid:
                continue
            if math.hypot(px - ax, pz - az) <= radius:
                intruder = (nick, px, pz)
                break

        if not intruder:
            continue

        await db.execute(
            "UPDATE group_alarms SET last_triggered_at = ? WHERE group_id = ?",
            (now_utc.strftime("%Y-%m-%d %H:%M:%S"), alarm_gid),
        )

        members = await db.get_group_members(alarm_gid)
        if not members:
            continue

        _, ix, iz = intruder
        group_name = html.escape(str(alarm["group_name"]))
        alert_text = (
            f"🚨 <b>ТРЕВОГА! Сигнализация клана «{group_name}»</b>\n\n"
            f"⚠️ <b>Замечено движение в охраняемой зоне!</b>\n"
            f"📍 Точка охраны: <code>X: {ax:.0f} | Z: {az:.0f}</code> (радиус {int(radius)} м)\n"
            f"🎯 Зафиксирована цель в районе: <code>X: {ix:.0f} | Z: {iz:.0f}</code>"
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

