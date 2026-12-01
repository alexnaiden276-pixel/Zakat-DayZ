import asyncio
import logging
import math

from aiogram import Bot

from database.db import Database
from services.hotzone_service import HotzoneService
from services.nitrado_api import NitradoAPI
from utils.ui import notify_balance_change

logger = logging.getLogger(__name__)

# Проверяем онлайн каждые 10 минут, начисляем зарплату при накоплении 60 минут
CHECK_INTERVAL_SECONDS = 600
CHECK_INTERVAL_MINUTES = 10
PAYOUT_THRESHOLD_MINUTES = 60


async def start_online_salary(
    db: Database,
    nitrado: NitradoAPI,
    hotzone_service: HotzoneService | None = None,
    poll_interval: int = CHECK_INTERVAL_SECONDS,
    bot: Bot | None = None,
) -> None:
    """
    Фоновая служба начисления зарплаты игрокам онлайн на сервере DayZ.
    Опрашивает сервер каждые 10 минут, накапливает сыгранные минуты в БД
    и при достижении 60 минут начисляет eco_online_reward с уведомлением в Telegram.
    """
    logger.info(
        "[ONLINE_SALARY] Служба зарплаты запущена (опрос: %d сек, выплата каждые %d мин).",
        poll_interval,
        PAYOUT_THRESHOLD_MINUTES,
    )

    while True:
        try:
            await asyncio.sleep(poll_interval)
            eco = await db.get_economy_config()
            base_reward = int(eco.get("eco_online_reward", 15))

            if base_reward <= 0:
                logger.debug("[ONLINE_SALARY] Базовая награда за онлайн равна 0 — пропуск.")
                continue

            # Проверяем, активна ли Опасная зона
            hz = None
            if (
                hotzone_service is not None
                and hotzone_service.active_zone is not None
                and hotzone_service.active_zone.get("status") == "active"
            ):
                hz = hotzone_service.active_zone

            # Если зона активна — берём онлайн сразу с координатами за один FTP-запрос
            if hz is not None:
                _, pos_map = await nitrado.get_online_players_with_positions()
                online_nicks = list(pos_map.keys())
            else:
                _, online_nicks = await nitrado.get_online_players()
                pos_map = {}

            if not online_nicks:
                logger.info("[ONLINE_SALARY] Проверка онлайна: игроков на сервере нет.")
                continue

            inside_hotzone_lower: set[str] = set()
            zone_mult = 1.0
            if hz is not None:
                hz_x = float(hz["x"])
                hz_z = float(hz["z"])
                hz_r = float(hz["radius"])
                zone_mult = float(hz.get("salary_mult", 3.0))

                for nick, coords in pos_map.items():
                    if coords is not None:
                        px, pz = coords
                        if math.hypot(px - hz_x, pz - hz_z) <= hz_r:
                            inside_hotzone_lower.add(nick.strip().lower())

            rewards_map: dict[str, int] = {}
            boosted_nicks: set[str] = set()

            for nick in online_nicks:
                clean_nick = nick.strip()
                if not clean_nick:
                    continue

                user = await db.get_user_by_nick(clean_nick)
                if not user:
                    continue

                nick_key = f"online_mins:{clean_nick.lower()}"
                raw_mins = await db.get_setting(nick_key)
                accumulated = int(raw_mins) if (raw_mins and raw_mins.isdigit()) else 0
                accumulated += CHECK_INTERVAL_MINUTES

                if accumulated >= PAYOUT_THRESHOLD_MINUTES:
                    accumulated -= PAYOUT_THRESHOLD_MINUTES
                    is_boosted = clean_nick.lower() in inside_hotzone_lower and zone_mult > 1.0
                    if is_boosted:
                        rewards_map[clean_nick] = int(round(base_reward * zone_mult))
                        boosted_nicks.add(clean_nick.lower())
                    else:
                        rewards_map[clean_nick] = base_reward

                await db.set_setting(nick_key, str(accumulated))

            if not rewards_map:
                logger.info(
                    "[ONLINE_SALARY] Онлайн: %d игроков — минуты засчитаны, порог 60 мин пока не достигнут.",
                    len(online_nicks),
                )
                continue

            rewarded_count = await db.reward_online_players_map(rewards_map)
            logger.info(
                "[ONLINE_SALARY] Начислена зарплата %d игрокам (база: %d 🪙, буст x%g: %d).",
                rewarded_count,
                base_reward,
                zone_mult,
                len(boosted_nicks),
            )

            if bot:
                for nick, reward in rewards_map.items():
                    if reward <= 0:
                        continue
                    user = await db.get_user_by_nick(nick)
                    if not user or not user["telegram_id"]:
                        continue

                    is_boosted = nick.strip().lower() in boosted_nicks
                    reason = (
                        f"Зарплата за 1 час онлайн в ☢️ Опасной зоне (x{zone_mult:g})"
                        if is_boosted
                        else "Зарплата за 1 час онлайн на сервере"
                    )
                    await notify_balance_change(
                        bot=bot,
                        telegram_id=int(user["telegram_id"]),
                        delta=reward,
                        reason=reason,
                        new_balance=int(user["balance"] or 0),
                    )
                    await asyncio.sleep(0.05)

        except asyncio.CancelledError:
            logger.info("[ONLINE_SALARY] Служба зарплаты остановлена.")
            raise
        except Exception as e:
            logger.error("[ONLINE_SALARY] Ошибка при начислении зарплаты за онлайн: %s", e, exc_info=True)
