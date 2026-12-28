import asyncio
import logging
import math
from typing import Any

from aiogram import Bot

from config.settings import Settings
from database.db import Database
from services.alarm_service import check_group_alarms
from services.hotzone_service import HotzoneService
from services.nitrado_api import NitradoAPI
from services.territory_war import TerritoryWarService
from utils.ui import notify_balance_change

logger = logging.getLogger(__name__)

# Проверяем лог каждые 5 минут, начисляем зарплату при накоплении 60 минут
CHECK_INTERVAL_SECONDS = 300
PAYOUT_THRESHOLD_MINUTES = 60.0


async def _commit_cursor(
    db: Database,
    last_file: str | None,
    last_hash: str | None,
    updated_file: str | None,
    updated_hash: str | None,
) -> tuple[str | None, str | None]:
    """Сохраняет новую позицию чтения логов в БД после успешной обработки тика."""
    if updated_file and updated_file != last_file:
        last_file = updated_file
        await db.set_setting("last_salary_log_file", last_file)

    if updated_hash and updated_hash != last_hash:
        last_hash = updated_hash
        await db.set_setting("last_salary_log_hash", last_hash)

    return last_file, last_hash


async def start_online_salary(
    db: Database,
    nitrado: NitradoAPI,
    hotzone_service: HotzoneService | None = None,
    territory_service: TerritoryWarService | None = None,
    poll_interval: int = CHECK_INTERVAL_SECONDS,
    bot: Bot | None = None,
    settings: Settings | None = None,
) -> None:
    """
    Фоновая служба начисления зарплаты игрокам онлайн на сервере DayZ,
    проверки клановых сигнализаций и расчёта бонусов за контроль территорий (включая x3 ЗП при удержании флага).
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

            session_data, updated_file, updated_hash = await nitrado.get_salary_session_minutes(
                last_file=last_file,
                last_hash=last_hash,
            )

            # Собираем свежие координаты и список игроков онлайн (даже если он пуст — для сброса тревог)
            live_coords: dict[str, tuple[float, float]] = {}
            active_nicks_lower: set[str] = set()
            for nick, (_, coords) in (session_data or {}).items():
                clean = (nick or "").strip()
                if not clean:
                    continue
                active_nicks_lower.add(clean.lower())
                if coords is not None:
                    live_coords[clean] = (float(coords[0]), float(coords[1]))

            try:
                await check_group_alarms(
                    bot=bot,
                    db=db,
                    settings=settings,
                    player_coords=live_coords,
                    online_nicks_lower=active_nicks_lower,
                )
            except Exception:
                logger.exception("[ONLINE_SALARY] Ошибка при проверке клановых сигнализаций:")

            if not session_data:
                last_file, last_hash = await _commit_cursor(
                    db, last_file, last_hash, updated_file, updated_hash
                )
                logger.info("[ONLINE_SALARY] Проверка логов: новых минут онлайна пока нет.")
                continue

            if base_reward <= 0:
                last_file, last_hash = await _commit_cursor(
                    db, last_file, last_hash, updated_file, updated_hash
                )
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

            # Проверяем активного держателя флага на Битве за территорию (x3 ЗП, пока висит флаг)
            holder_gid: int | None = None
            tw_hold_mult: float = 1.0
            if territory_service is not None:
                holder_gid, tw_hold_mult = territory_service.get_active_holder_bonus()
                if holder_gid and tw_hold_mult > 1.0:
                    tw_cfg = await db.get_territory_config()
                    tw_hold_mult = max(1.0, float(tw_cfg.get("tw_hold_salary_mult", 3)))

            # Собираем постоянные бонусы владения 3 территориями по кланам (group_id -> суммарный %)
            owners_rows = await db.get_all_territory_owners()
            owner_bonus_by_gid: dict[int, int] = {}
            for o in owners_rows:
                if o["group_id"] and int(o["bonus_salary_pct"] or 0) > 0:
                    gid_key = int(o["group_id"])
                    owner_bonus_by_gid[gid_key] = owner_bonus_by_gid.get(gid_key, 0) + int(o["bonus_salary_pct"])

            users_cache: dict[str, Any] = {}
            pending_mins_updates: dict[str, float] = {}
            rewards_map: dict[str, int] = {}
            cycles_map: dict[str, int] = {}
            boosted_nicks: set[str] = set()
            tw_hold_boosted_nicks: set[str] = set()
            owner_boosted_pct_by_nick: dict[str, int] = {}
            processed_players = 0
            # 1. Расчёт накопленных минут и выплат в памяти
            for nick, (earned_mins, coords) in session_data.items():
                clean_nick = nick.strip()
                if not clean_nick or earned_mins <= 0:
                    continue

                user = await db.get_user_by_nick(clean_nick)
                if not user:
                    continue

                users_cache[clean_nick] = user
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
                    accumulated = round(
                        accumulated - payout_cycles * PAYOUT_THRESHOLD_MINUTES, 2
                    )

                    in_zone = False
                    if hz is not None and coords is not None:
                        px, pz = coords
                        if math.hypot(px - hz_x, pz - hz_z) <= hz_r:
                            in_zone = True

                    total_mult = 1.0
                    if in_zone and zone_mult > 1.0:
                        total_mult *= zone_mult
                        boosted_nicks.add(clean_nick.lower())

                    player_gid = int(user["group_id"]) if user["group_id"] else None
                    if holder_gid is not None and player_gid == holder_gid and tw_hold_mult > 1.0:
                        total_mult *= tw_hold_mult
                        tw_hold_boosted_nicks.add(clean_nick.lower())

                    owner_bonus_pct = owner_bonus_by_gid.get(player_gid, 0) if player_gid is not None else 0
                    if owner_bonus_pct > 0:
                        total_mult *= 1.0 + (owner_bonus_pct / 100.0)
                        owner_boosted_pct_by_nick[clean_nick.lower()] = owner_bonus_pct

                    rewards_map[clean_nick] = int(round(base_reward * total_mult)) * payout_cycles
                    cycles_map[clean_nick] = payout_cycles

                pending_mins_updates[nick_key] = accumulated

            # 2. Сначала начисляем монеты в БД, затем обновляем остатки минут (защита от потери минут при рестарте)
            if rewards_map:
                rewarded_count = await db.reward_online_players_map(rewards_map)
                logger.info(
                    "[ONLINE_SALARY] Начислена зарплата %d игрокам (база: %d 🪙, буст зоны x%g: %d, удержание флага x%g: %d, контроль территорий: %d).",
                    rewarded_count,
                    base_reward,
                    zone_mult,
                    len(boosted_nicks),
                    tw_hold_mult,
                    len(tw_hold_boosted_nicks),
                    len(owner_boosted_pct_by_nick),
                )
            else:
                logger.info(
                    "[ONLINE_SALARY] Засчитаны минуты для %d игроков (порог %d мин пока не достигнут).",
                    processed_players,
                    int(PAYOUT_THRESHOLD_MINUTES),
                )

            for nick_key, new_mins in pending_mins_updates.items():
                await db.set_setting(nick_key, f"{new_mins:.2f}")

            # 3. Фиксируем курсор логов строго ПОСЛЕ успешной записи всех изменений в БД
            last_file, last_hash = await _commit_cursor(
                db, last_file, last_hash, updated_file, updated_hash
            )

            # 4. Отправка персональных уведомлений игрокам в ЛС
            if bot and rewards_map:
                for nick, reward in rewards_map.items():
                    if reward <= 0:
                        continue

                    user = users_cache.get(nick)
                    if not user or not user["telegram_id"]:
                        continue

                    hours = cycles_map.get(nick, 1)
                    lower_nick = nick.lower()
                    is_boosted = lower_nick in boosted_nicks
                    is_tw_hold = lower_nick in tw_hold_boosted_nicks
                    owner_pct = owner_boosted_pct_by_nick.get(lower_nick, 0)

                    tags: list[str] = []
                    if is_boosted:
                        tags.append(f"☢️ Опасная зона x{zone_mult:g}")
                    if is_tw_hold:
                        tags.append(f"🚩 Удержание флага x{tw_hold_mult:g}")
                    if owner_pct > 0:
                        tags.append(f"👑 Контроль территорий +{owner_pct}%")

                    if tags:
                        reason = f"Зарплата за {hours} ч. онлайн ({', '.join(tags)})"
                    else:
                        reason = f"Зарплата за {hours} ч. онлайн на сервере"

                    updated_balance = int(user["balance"] or 0) + reward

                    try:
                        await notify_balance_change(
                            bot=bot,
                            telegram_id=int(user["telegram_id"]),
                            delta=reward,
                            reason=reason,
                            new_balance=updated_balance,
                        )
                    except Exception as notify_err:
                        logger.debug(
                            "[ONLINE_SALARY] Не удалось отправить уведомление игроку %s: %s",
                            nick,
                            notify_err,
                        )

                    await asyncio.sleep(0.05)

        except asyncio.CancelledError:
            logger.info("[ONLINE_SALARY] Служба зарплаты остановлена.")
            raise
        except Exception as e:
            logger.error(
                "[ONLINE_SALARY] Ошибка при начислении зарплаты за онлайн: %s",
                e,
                exc_info=True,
            )
