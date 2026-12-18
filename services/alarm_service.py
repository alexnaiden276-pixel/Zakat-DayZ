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

# Хранит {(group_id, nick_lower): (round_x, round_z)} — последние координаты, по которым уже было оповещение.
# Позволяет отправлять новое оповещение только при появлении новой координаты игрока в радиусе базы.
_last_alerted_coords: dict[tuple[int, str], tuple[float, float]] = {}


def clear_intruder_presence(nick: str, group_id: int | None = None) -> None:
    """Сбрасывает запомненную координату игрока (при бане, выходе или снятии охраны)."""
    key = nick.strip().lower()
    if not key:
        return
    for pair in list(_last_alerted_coords.keys()):
        gid, n_low = pair
        if n_low == key and (group_id is None or gid == group_id):
            _last_alerted_coords.pop(pair, None)


async def check_group_alarms(
    bot: Bot | None,
    db: Database,
    settings: Settings | None,
    player_coords: dict[str, tuple[float, float]],
    online_nicks_lower: set[str] | None = None,
) -> None:
    """
    Проверяет координаты игроков онлайн на попадание в охраняемые зоны кланов.
    Правило срабатывания: каждая новая координата постороннего внутри радиуса =
    1 запись в журнал клана и 1 оповещение участникам в ЛС.
    Если координата в .ADM логе не менялась с прошлого цикла — повторное оповещение не отправляется.
    """
    if not bot:
        return

    eco = await db.get_economy_config()
    if int(eco.get("eco_group_sec_enabled", 1)) == 0 or int(eco.get("eco_group_sec_alarm_on", 1)) == 0:
        _last_alerted_coords.clear()
        return

    radius = float(eco.get("eco_group_sec_radius", 100))

    alarms = await db.get_all_active_group_alarms()
    if not alarms:
        _last_alerted_coords.clear()
        return

    active_gids = {int(a["group_id"]) for a in alarms}
    for pair in list(_last_alerted_coords.keys()):
        if pair[0] not in active_gids:
            _last_alerted_coords.pop(pair, None)

    now_utc = datetime.now(timezone.utc)

    # Список кортежей: (nick, nick_lower, px, pz, user_db_id, group_id, is_admin)
    players_info: list[tuple[str, str, float, float, int | None, int | None, bool]] = []
    known_online_keys: set[str] = set(online_nicks_lower) if online_nicks_lower is not None else set()

    for raw_nick, (px, pz) in (player_coords or {}).items():
        nick = raw_nick.strip()
        if not nick:
            continue
        nick_low = nick.lower()
        known_online_keys.add(nick_low)

        user = await db.get_user_by_nick(nick)
        user_id = int(user["id"]) if user else None
        group_id = int(user["group_id"]) if (user and user["group_id"]) else None
        is_adm = (
            is_user_admin(user, settings, int(user["telegram_id"]))
            if (user and settings)
            else bool(user and user["role"] == "admin")
        )
        players_info.append((nick, nick_low, float(px), float(pz), user_id, group_id, is_adm))

    # Удаляем записи игроков, которые вышли с сервера
    if online_nicks_lower is not None:
        for pair in list(_last_alerted_coords.keys()):
            if pair[1] not in known_online_keys:
                _last_alerted_coords.pop(pair, None)

    for alarm in alarms:
        alarm_gid = int(alarm["group_id"])
        ax = float(alarm["x"])
        az = float(alarm["z"])

        new_alerts: list[tuple[str, float, float]] = []

        for nick, nick_low, px, pz, u_id, p_gid, is_adm in players_info:
            pair_key = (alarm_gid, nick_low)

            if is_adm:
                _last_alerted_coords.pop(pair_key, None)
                continue

            # Если игрок вышел за пределы радиуса базы — сбрасываем его последнюю точку
            if math.hypot(px - ax, pz - az) > radius:
                _last_alerted_coords.pop(pair_key, None)
                continue

            if await db.is_player_allied_to_group(alarm_gid, u_id, p_gid):
                _last_alerted_coords.pop(pair_key, None)
                continue

            coord_sig = (round(px, 1), round(pz, 1))
            if _last_alerted_coords.get(pair_key) == coord_sig:
                # Старая координата из .ADM лога — игрок не двигался или уже ушёл с базы
                continue

            _last_alerted_coords[pair_key] = coord_sig
            new_alerts.append((nick, px, pz))

        if not new_alerts:
            continue

        members = await db.get_group_members(alarm_gid)
        group_name = html.escape(str(alarm["group_name"]))

        await db.execute(
            "UPDATE group_alarms SET last_triggered_at = ? WHERE group_id = ?",
            (now_utc.strftime("%Y-%m-%d %H:%M:%S"), alarm_gid),
        )

        for intruder_nick, ix, iz in new_alerts:
            await db.add_group_alarm_log(
                group_id=alarm_gid,
                intruder_nick=intruder_nick,
                event_type="intruder",
                details=f"Замечен на координатах X: {ix:.0f} | Z: {iz:.0f}",
            )

            if not members:
                continue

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
