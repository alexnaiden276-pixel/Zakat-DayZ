import asyncio
import logging
import math

from aiogram import Bot

from database.db import Database
from services.hotzone_service import HotzoneService
from services.nitrado_api import NitradoAPI
from utils.ui import notify_balance_change

logger = logging.getLogger(__name__)

# Проверяем лог каждые 5 минут, начисляем зарплату при накоплении 60 минут
CHECK_INTERVAL_SECONDS = 300
PAYOUT_THRESHOLD_MINUTES = 60.0


async def start_online_salary(
    db: Database,
    nitrado: NitradoAPI,
    hotzone_service: HotzoneService | None = None,
    poll_interval: int = CHECK_INTERVAL_SECONDS,
    bot: Bot | None = None,
) -> None:
    """
    Фоновая служба начисления зарплаты игрокам онлайн на сервере DayZ.
    Считает фактическое время в игре по .ADM логам с сохранением курсора в БД,
    учитывая задержку сброса буфера логов и переход через рестарт сервера.
    """
    logger.info(
        "[ONLINE_SALARY] Служба зарплаты запущена (опрос: %d сек, выплата каждые %d мин).",
        poll_interval,
        int(PAYOUT_THRESHOLD_MINUTES),
    )

    last_file = (await db.get_setting("last_salary_log_file")) or None
    last_hash = (await db.get_setting("last_salary_log_hash")) or None

    while True:
        try:
            await asyncio.sleep(poll_interval)
            eco = await db.get_economy_config()
            base_reward = int(eco.get("eco_online_reward", 15))

            if base_reward <= 0:
                logger.debug("[ONLINE_SALARY] Базовая награда за онлайн равна 0 — пропуск.")
                continue

            session_data, updated_file, updated_hash = await nitrado.get_salary_session_minutes(
                last_file=last_file,
                last_hash=last_hash,
            )

            if updated_file and updated_file != last_file:
                last_file = updated_file
                await db.set_setting("last_salary_log_file", last_file)

            if updated_hash and updated_hash != last_hash:
                last_hash = updated_hash
                await db.set_setting("last_salary_log_hash", last_hash)

            if not session_data:
                logger.info("[ONLINE_SALARY] Проверка логов: новых минут онлайна пока нет.")
                continue

            hz = None
            if (
                hotzone_service is not None
                and hotzone_service.active_zone is not None
                and hotzone_service.active_zone.get("status") == "active"
            ):
                hz = hotzone_service.active_zone

            hz_x = float(hz["x"]) if hz else 0.0
            hz_z = float(hz["z"]) if hz else 0.0
            hz_r = float(hz["radius"]) if hz else 0.0
            zone_mult = float(hz.get("salary_mult", 3.0)) if hz else 1.0

            rewards_map: dict[str, int] = {}
            boosted_nicks: set[str] = set()
            processed_players = 0

            for nick, (earned_mins, coords) in session_data.items():
                clean_nick = nick.strip()
                if not clean_nick or earned_mins <= 0:
                    continue

                user = await db.get_user_by_nick(clean_nick)
                if not user:
                    continue

                processed_players += 1
                nick_key = f"online_mins:{clean_nick.lower()}"
                raw_mins = await db.get_setting(nick_key)
                try:
                    accumulated = float(raw_mins) if raw_mins else 0.0
                except ValueError:
                    accumulated = 0.0

                accumulated = round(accumulated + earned_mins, 2)

                if accumulated >= PAYOUT_THRESHOLD_MINUTES:
                    payout_cycles = int(accumulated // PAYOUT_THRESHOLD_MINUTES)
                    accumulated = round(accumulated - payout_cycles * PAYOUT_THRESHOLD_MINUTES, 2)

                    in_zone = False
                    if hz is not None and coords is not None:
                        px, pz = coords
                        if math.hypot(px - hz_x, pz - hz_z) <= hz_r:
                            in_zone = True

                    if in_zone and zone_mult > 1.0:
                        rewards_map[clean_nick] = int(round(base_reward * zone_mult)) * payout_cycles
                        boosted_nicks.add(clean_nick.lower())
                    else:
                        rewards_map[clean_nick] = base_reward * payout_cycles

                await db.set_setting(nick_key, f"{accumulated:.2f}")

            if not rewards_map:
                logger.info(
                    "[ONLINE_SALARY] Засчитаны минуты для %d игроков (порог 60 мин пока не достигнут).",
                    processed_players,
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
