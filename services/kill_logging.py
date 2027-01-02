import asyncio
import contextlib
import html
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramRetryAfter

from config.settings import load_settings
from database.db import Database
from keyboards.menus import main_menu
from services.achievements_service import track_achievement_metric
from services.hotzone_service import HotzoneService
from services.nitrado_api import NitradoAPI
from utils.ui import notify_balance_change

logger = logging.getLogger(__name__)
MSK = timezone(timedelta(hours=3))
SERVER_TZ = ZoneInfo("Europe/Berlin")  # Франкфурт (автоучёт зимнего/летнего времени)
SERVER_NAME_CACHE_TTL = 1800  # Кэшируем имя сервера на 30 минут

ADM_DATE_PATTERN = re.compile(r"(\d{4}-\d{2}-\d{2})")


def _convert_kill_dt_to_msk(time_str: str, file_name: str | None) -> tuple[str, str]:
    """Переводит время и дату убийства из часового пояса сервера (Франкфурт) в МСК."""
    now_msk = datetime.now(MSK)
    try:
        h, m, s = map(int, time_str.split(":"))
        base_date = now_msk.astimezone(SERVER_TZ).date()

        if file_name:
            m_date = ADM_DATE_PATTERN.search(file_name)
            if m_date:
                base_date = datetime.strptime(m_date.group(1), "%Y-%m-%d").date()

        server_dt = datetime(
            base_date.year,
            base_date.month,
            base_date.day,
            h,
            m,
            s,
            tzinfo=SERVER_TZ,
        )
        # Если файл создан до полуночи (например, 23:50), а убийство произошло после (00:15)
        if file_name and server_dt.hour < 4:
            m_time = re.search(r"\d{4}-\d{2}-\d{2}_(\d{2})-", file_name)
            if m_time and int(m_time.group(1)) >= 20:
                server_dt += timedelta(days=1)

        msk_dt = server_dt.astimezone(MSK)
        return msk_dt.strftime("%H:%M:%S"), msk_dt.strftime("%Y-%m-%d")
    except Exception:
        return time_str, now_msk.strftime("%Y-%m-%d")


async def _send_telegram_safe(
    bot: Bot,
    chat_id: int,
    thread_id: int | None,
    text: str,
) -> bool:
    """Безопасная отправка сообщения с обработкой флуд-контроля."""
    if not chat_id:
        logger.warning("[KILL_LOG] KILL_CHAT_ID не задан (0/None), сообщение не отправлено.")
        return False

    for _ in range(2):
        try:
            await bot.send_message(
                chat_id=chat_id,
                message_thread_id=thread_id or None,
                text=text,
                parse_mode="HTML",
            )
            return True
        except TelegramRetryAfter as retry_err:
            logger.warning("[KILL_LOG] Флуд-контроль ТГ, ждём %s сек...", retry_err.retry_after)
            await asyncio.sleep(retry_err.retry_after + 0.5)
        except TelegramAPIError as tg_err:
            logger.error(
                "[KILL_LOG] Ошибка Telegram API при отправке в chat_id=%s (thread_id=%s): %s",
                chat_id,
                thread_id,
                tg_err,
            )
            return False
        except Exception as err:
            logger.error("[KILL_LOG] Непредвиденная ошибка при отправке килл-лога: %s", err)
            return False
    return False
def _calculate_kill_reward(
    victim_rank: int | None,
    victim_streak: int,
    eco: dict[str, int],
) -> tuple[int, str, bool]:
    """Возвращает (награда, титул_жертвы, это_топ_цель) на основе актуального конфига экономики."""
    is_top3 = victim_rank is not None and 1 <= victim_rank <= 3
    if is_top3 or victim_streak >= 10:
        return int(eco.get("eco_kill_tier4", 0)), "Цель №1", True

    if (victim_rank is not None and 4 <= victim_rank <= 10) or 6 <= victim_streak <= 9:
        return int(eco.get("eco_kill_tier3", 0)), "Ветеран", False

    if (victim_rank is not None and 11 <= victim_rank <= 20) or 3 <= victim_streak <= 5:
        return int(eco.get("eco_kill_tier2", 0)), "Опытный боец", False

    return int(eco.get("eco_kill_tier1", 0)), "Обычный выживший", False


def _get_hotzone_kill_mult(hotzone_service: HotzoneService | None, kill: dict) -> int:
    """Безопасно вычисляет максимальный множитель Опасной зоны по координатам убийцы и жертвы."""
    if hotzone_service is None:
        return 1

    hz_mult = 1
    coord_pairs = (
        ("kx", "kz"),
        ("vx", "vz"),
        ("killer_x", "killer_z"),
        ("victim_x", "victim_z"),
    )
    for key_x, key_z in coord_pairs:
        raw_x, raw_z = kill.get(key_x), kill.get(key_z)
        if raw_x is None or raw_z is None:
            continue
        try:
            mult = int(round(hotzone_service.get_kill_multiplier(float(raw_x), float(raw_z))))
            if mult > hz_mult:
                hz_mult = mult
        except (TypeError, ValueError):
            continue
    return hz_mult


async def _record_battle_stats(
    db: Database,
    killer_raw: str,
    victim_raw: str,
    weapon_raw: str,
    dist: float,
    is_headshot: bool,
) -> None:
    """Атомарно обновляет боевую статистику игроков и записывает факт убийства в pvp_kills."""
    async with db.connect() as conn:
        await conn.execute("BEGIN IMMEDIATE")
        try:
            await conn.execute(
                "UPDATE users SET kills = COALESCE(kills, 0) + 1 WHERE game_nick = ? COLLATE NOCASE",
                (killer_raw,),
            )
            await conn.execute(
                """
                UPDATE users
                SET max_kill_distance = ?
                WHERE game_nick = ? COLLATE NOCASE
                  AND COALESCE(max_kill_distance, 0) < ?
                """,
                (dist, killer_raw, dist),
            )
            if is_headshot:
                await conn.execute(
                    "UPDATE users SET headshots = COALESCE(headshots, 0) + 1 WHERE game_nick = ? COLLATE NOCASE",
                    (killer_raw,),
                )
            await conn.execute(
                "UPDATE users SET deaths = COALESCE(deaths, 0) + 1 WHERE game_nick = ? COLLATE NOCASE",
                (victim_raw,),
            )
            await conn.execute(
                """INSERT INTO pvp_kills (killer_nick, victim_nick, weapon, distance, is_headshot)
                   VALUES (?, ?, ?, ?, ?)""",
                (
                    killer_raw,
                    victim_raw,
                    weapon_raw,
                    dist,
                    1 if is_headshot else 0,
                ),
            )
            await conn.commit()
        except Exception:
            await conn.rollback()
            raise


async def _process_pending_registrations(
    bot: Bot,
    db: Database,
    nitrado: NitradoAPI,
    admin_ids: set[int],
) -> None:
    """Постоянно кэширует игроков из логов в БД на 14 дней и завершает ожидающие регистрации."""
    recent_players = await nitrado.collect_recent_players_from_adm(limit=3)
    if recent_players:
        await db.cache_known_players_batch(recent_players)

    await db.cleanup_expired_known_players(days=14)
    await db.cleanup_expired_pending_registrations(hours=24)

    pending_rows = await db.get_all_pending_registrations()
    if not pending_rows or not recent_players:
        return

    by_short_id = {
        full_id.strip()[-8:].lower(): (full_id.strip(), nick.strip())
        for full_id, nick in recent_players
        if full_id and len(full_id.strip()) >= 8 and nick and nick.strip()
    }

    for row in pending_rows:
        tg_id = int(row["telegram_id"])
        short_id = str(row["short_id"]).strip()[-8:].lower()

        found = by_short_id.get(short_id)
        if not found:
            continue

        _, nick = found

        if await db.get_user(tg_id):
            await db.remove_pending_registration(tg_id)
            continue

        if await db.get_user_by_nick(nick):
            await db.remove_pending_registration(tg_id)
            with contextlib.suppress(TelegramAPIError):
                await bot.send_message(
                    chat_id=tg_id,
                    text=(
                        f"❌ Логи обновились, но игровой аккаунт <b>{html.escape(nick)}</b> "
                        "уже привязан к другому профилю Telegram."
                    ),
                    parse_mode="HTML",
                )
            continue

        role = "admin" if tg_id in admin_ids else "player"
        try:
            await db.create_user(tg_id, nick, role)
            await db.remove_pending_registration(tg_id)
        except Exception as reg_err:
            logger.error("[KILL_LOG] Не удалось авто-зарегистрировать tg_id=%s (%s): %s", tg_id, nick, reg_err)
            continue

        with contextlib.suppress(TelegramAPIError):
            await bot.send_message(
                chat_id=tg_id,
                text=(
                    f"🎉 <b>Логи сервера Nitrado обновились!</b>\n"
                    f"Ваш аккаунт <b>{html.escape(nick)}</b> успешно верифицирован и зарегистрирован!"
                ),
                reply_markup=main_menu(role == "admin"),
                parse_mode="HTML",
            )
async def start_kill_logging(
    bot: Bot,
    db: Database,
    nitrado: NitradoAPI,
    chat_id: int,
    thread_id: int | None = None,
    poll_interval: int = 60,
    hotzone_service: HotzoneService | None = None,
) -> None:
    """Фовое отслеживание убийств, смертей, контрактов Bounty, ачивок и отложенных регистраций."""
    logger.info(
        "[KILL_LOG] Задача логирования убийств запущена (chat_id=%s, thread_id=%s).",
        chat_id,
        thread_id,
    )

    settings = load_settings()
    admin_ids = set(settings.admin_ids)

    try:
        await db.cleanup_expired_known_players(days=14)
        initial_players = await nitrado.collect_recent_players_from_adm(limit=10)
        if initial_players:
            await db.cache_known_players_batch(initial_players)
            logger.info("[KILL_LOG] Предварительно закешировано игроков при старте: %d", len(initial_players))
    except Exception as init_err:
        logger.warning("[KILL_LOG] Не удалось выполнить стартовый прогрев кэша игроков: %s", init_err)

    last_file_name = (await db.get_setting("last_kill_log_file")) or None
    last_line_hash = (await db.get_setting("last_kill_log_hash")) or None

    # Защита от двойного списания штрафа за одну смерть на стыке циклов или ротации .ADM
    recent_death_penalties: dict[str, float] = {}
    DEATH_PENALTY_COOLDOWN = 15.0

    cached_server_name = "Zakat Dayz"
    last_name_fetch = 0.0

    while True:
        try:
            new_kills, updated_file, updated_hash = await nitrado.get_new_kills(
                last_file_name=last_file_name,
                last_line_hash=last_line_hash,
            )

            messages_to_send: list[str] = []
            pm_notifications: list[tuple[int, int, str, int]] = []

            if new_kills:
                logger.info("[KILL_LOG] Обнаружено новых событий в логах: %d", len(new_kills))

                now_mono = time.monotonic()
                if now_mono - last_name_fetch > SERVER_NAME_CACHE_TTL:
                    server_status = await nitrado.get_server_status()
                    if server_status:
                        raw_name = (
                            server_status.get("query", {}).get("server_name")
                            or cached_server_name
                        )
                        cached_server_name = html.escape(str(raw_name))
                        last_name_fetch = now_mono

                # Периодически чистим устаревшие записи защиты от дублей
                if len(recent_death_penalties) > 200:
                    cutoff = now_mono - DEATH_PENALTY_COOLDOWN
                    recent_death_penalties = {
                        k: ts for k, ts in recent_death_penalties.items() if ts > cutoff
                    }

                eco = await db.get_economy_config()
                for kill in new_kills:
                    event_type = kill.get("type") or kill.get("event_type") or "pvp_kill"
                    if event_type == "animal_kill":
                        continue

                    killer_raw = str(kill.get("killer") or "").strip()
                    victim_raw = str(kill.get("victim") or "").strip()
                    if not victim_raw:
                        continue

                    # 1. PvE-смерть или суицид (без убийцы-игрока)
                    if (
                        event_type == "pve_death"
                        or not killer_raw
                        or killer_raw.lower() == victim_raw.lower()
                    ):
                        check_ts = time.monotonic()
                        victim_key = victim_raw.lower()
                        last_penalty_ts = recent_death_penalties.get(victim_key, 0.0)
                        if check_ts - last_penalty_ts < DEATH_PENALTY_COOLDOWN:
                            logger.info(
                                "[KILL_LOG] Пропущен дубль смерти/суицида для %s (прошло %.1f сек).",
                                victim_raw,
                                check_ts - last_penalty_ts,
                            )
                            continue
                        recent_death_penalties[victim_key] = check_ts

                        try:
                            victim_before = await db.get_user_by_nick(victim_raw)
                            bal_before = int(victim_before["balance"] or 0) if victim_before else 0

                            await db.execute(
                                "UPDATE users SET deaths = COALESCE(deaths, 0) + 1 WHERE game_nick = ? COLLATE NOCASE",
                                (victim_raw,),
                            )
                            await db.apply_death_penalty(
                                victim_raw,
                                penalty=int(eco.get("eco_death_penalty", 0)),
                                floor=int(eco.get("eco_debt_floor", 0)),
                            )

                            if victim_before and victim_before["telegram_id"]:
                                victim_after = await db.get_user_by_nick(victim_raw)
                                bal_after = int(victim_after["balance"] or 0) if victim_after else bal_before
                                actual_loss = max(0, bal_before - bal_after)
                                if actual_loss > 0:
                                    pm_notifications.append((
                                        int(victim_before["telegram_id"]),
                                        -actual_loss,
                                        "Смерть на сервере (PvE / суицид)",
                                        bal_after,
                                    ))
                        except Exception as pve_err:
                            logger.error("[KILL_LOG] Ошибка обработки PvE-смерти в БД: %s", pve_err)
                        continue
                    # 2. Обработка PvP-убийства
                    weapon_raw = str(kill.get("weapon") or "").strip()
                    killer_safe = html.escape(killer_raw)
                    victim_safe = html.escape(victim_raw)
                    weapon_safe = html.escape(weapon_raw) if weapon_raw else "неизвестного оружия"
                    is_headshot = bool(kill.get("is_headshot", False))

                    try:
                        dist = float(kill.get("distance") or 0.0)
                    except (TypeError, ValueError):
                        dist = 0.0

                    reward_line = ""
                    bounty_announcement = None

                    try:
                        victim_key = victim_raw.lower()
                        recent_death_penalties[victim_key] = time.monotonic()

                        victim_before = await db.get_user_by_nick(victim_raw)
                        victim_bal_before = int(victim_before["balance"] or 0) if victim_before else 0

                        victim_rank, victim_streak = await db.get_player_rank_and_streak(victim_raw)

                        await db.apply_death_penalty(
                            victim_raw,
                            penalty=int(eco.get("eco_death_penalty", 0)),
                            floor=int(eco.get("eco_debt_floor", 0)),
                        )

                        if victim_before and victim_before["telegram_id"]:
                            victim_after = await db.get_user_by_nick(victim_raw)
                            victim_bal_after = int(victim_after["balance"] or 0) if victim_after else victim_bal_before
                            actual_loss = max(0, victim_bal_before - victim_bal_after)
                            if actual_loss > 0:
                                pm_notifications.append((
                                    int(victim_before["telegram_id"]),
                                    -actual_loss,
                                    f"Смерть в бою от игрока {killer_raw}",
                                    victim_bal_after,
                                ))

                        cooldown_hrs = int(eco.get("eco_kill_cooldown_hrs", 0))
                        is_farm_abuse = await db.has_recent_kill_pair(
                            killer_raw,
                            victim_raw,
                            hours=cooldown_hrs,
                        )
                        hz_mult = 1

                        if is_farm_abuse:
                            reward_amount = 0
                            tier_title = f"Кулдаун фарма ({cooldown_hrs} ч.)"
                            is_top_target = False
                        else:
                            reward_amount, tier_title, is_top_target = _calculate_kill_reward(
                                victim_rank,
                                victim_streak,
                                eco,
                            )
                            hz_mult = _get_hotzone_kill_mult(hotzone_service, kill)
                            if hz_mult > 1:
                                reward_amount *= hz_mult
                                tier_title = f"{tier_title} • ☢️ Опасная зона x{hz_mult}"

                        await _record_battle_stats(
                            db=db,
                            killer_raw=killer_raw,
                            victim_raw=victim_raw,
                            weapon_raw=weapon_raw,
                            dist=dist,
                            is_headshot=is_headshot,
                        )

                        new_streak = await db.reward_pvp_kill(killer_raw, reward_amount)

                        killer_after = await db.get_user_by_nick(killer_raw)
                        if killer_after and killer_after["telegram_id"] and reward_amount > 0:
                            killer_bal_after = int(killer_after["balance"] or 0)
                            pm_notifications.append((
                                int(killer_after["telegram_id"]),
                                reward_amount,
                                f"Убийство игрока {victim_raw} ({tier_title} | Серия: {new_streak})",
                                killer_bal_after,
                            ))

                        if reward_amount > 0:
                            reward_line = f"\n💰 <b>Награда:</b> +{reward_amount} 🪙 ({tier_title} | Серия: {new_streak})"
                        else:
                            reward_line = f"\n⚠️ <b>Награда:</b> 0 🪙 ({tier_title})"

                        if is_top_target and reward_amount > 0:
                            bounty_announcement = f"\n🏆 <b>ОХОТА ЗА ГОЛОВАМИ:</b> повержена {tier_title}!"

                        # 3. Проверяем и выплачиваем контракты на голову жертвы (Bounty)
                        block_same_clan = int(eco.get("eco_bounty_block_clan", 1)) == 1
                        bounty_res = await db.process_bounty_kill(
                            killer_nick=killer_raw,
                            victim_nick=victim_raw,
                            block_same_clan=block_same_clan,
                        )
                        if bounty_res:
                            b_payout = int(bounty_res["total_payout"])
                            b_cnt = int(bounty_res["contracts_closed"])
                            bounty_announcement = (
                                f"\n🎯 <b>КОНТРАКТ ВЫПОЛНЕН:</b> охотник забрал награду "
                                f"<b>+{b_payout} 🪙</b> (закрыто заказов: {b_cnt})!"
                            )
                            if bounty_res.get("killer_tg_id"):
                                pm_notifications.append((
                                    int(bounty_res["killer_tg_id"]),
                                    b_payout,
                                    f"Выполнен заказ на голову игрока {bounty_res['victim_nick']}",
                                    int(bounty_res["killer_new_balance"]),
                                ))
                            for issuer_tg_id, t_nick, c_rew in bounty_res.get("issuers_to_notify", []):
                                if issuer_tg_id != bounty_res.get("killer_tg_id"):
                                    with contextlib.suppress(TelegramAPIError):
                                        await bot.send_message(
                                            chat_id=issuer_tg_id,
                                            text=(
                                                f"🎯 <b>Ваш заказ выполнен!</b>\n"
                                                f"Охотник <b>{killer_safe}</b> устранил цель <b>{html.escape(t_nick)}</b> "
                                                f"и забрал награду <b>{c_rew} 🪙</b>."
                                            ),
                                            parse_mode="HTML",
                                        )
                        # 4. Проверяем достижения убийцы (без учёта фарма)
                        if killer_after and not is_farm_abuse:
                            killer_uid = int(killer_after["id"])
                            await track_achievement_metric(bot, db, settings, killer_uid, "kills", 0, mode="sync")
                            if dist > 0:
                                await track_achievement_metric(
                                    bot, db, settings, killer_uid, "max_kill_distance", dist, mode="max"
                                )
                            if new_streak > 0:
                                await track_achievement_metric(
                                    bot, db, settings, killer_uid, "best_killstreak", new_streak, mode="max"
                                )
                            if hz_mult > 1:
                                await track_achievement_metric(
                                    bot, db, settings, killer_uid, "hotzone_kills", 1, mode="add"
                                )
                            if bounty_res:
                                closed_cnt = max(1, int(bounty_res.get("contracts_closed") or 1))
                                await track_achievement_metric(
                                    bot, db, settings, killer_uid, "bounties_completed", closed_cnt, mode="add"
                                )

                        # 5. Авто-розыск от Синдиката за высокую серию убийств
                        auto_streak = int(eco.get("eco_bounty_auto_streak", 0))
                        auto_reward = int(eco.get("eco_bounty_auto_reward", 0))
                        if (
                            int(eco.get("eco_bounty_enabled", 1)) == 1
                            and auto_streak > 0
                            and auto_reward > 0
                            and new_streak >= auto_streak
                            and not await db.has_active_system_bounty(killer_raw)
                        ):
                            ok_auto, _, auto_info = await db.create_system_bounty(
                                target_nick=killer_raw,
                                reward=auto_reward,
                            )
                            if ok_auto and auto_info and getattr(settings, "bounty_chat_id", 0):
                                await _send_telegram_safe(
                                    bot=bot,
                                    chat_id=settings.bounty_chat_id,
                                    thread_id=settings.bounty_thread_id,
                                    text=(
                                        f"🚨 <b>СИНДИКАТ ОБЪЯВИЛ РОЗЫСК!</b>\n\n"
                                        f"Игрок <b>{killer_safe}</b> совершил серию из <b>{new_streak}</b> убийств!\n"
                                        f"💰 Награда за его голову: <b>{auto_reward} 🪙</b>\n"
                                        f"📊 Общий банк за цель: <b>{auto_info['total_pool']} 🪙</b>"
                                    ),
                                )

                    except Exception as pvp_err:
                        logger.error("[KILL_LOG] Ошибка обработки PvP-экономики: %s", pvp_err)

                    raw_time = str(kill.get("time") or "")
                    source_file = str(kill.get("file") or updated_file or last_file_name or "")
                    msk_time, msk_date = _convert_kill_dt_to_msk(raw_time, source_file)

                    hs_badge = " 🎯 <b>HEADSHOT!</b>" if is_headshot else ""
                    dist_line = f"\n📏 <b>Дистанция:</b> {dist:.1f} м" if dist > 0 else ""

                    card = (
                        f"💀 <b>УБИЙСТВО НА СЕРВЕРЕ {cached_server_name}</b>\n\n"
                        f"🔫 <b>Убийца:</b> {killer_safe}\n"
                        f"⚰️ <b>Жертва:</b> {victim_safe}\n"
                        f"🛠 <b>Оружие:</b> {weapon_safe}{hs_badge}"
                        f"{dist_line}"
                        f"{reward_line}"
                        f"{bounty_announcement or ''}\n\n"
                        f"🕒 <i>{msk_date} {msk_time} (МСК)</i>"
                    )
                    messages_to_send.append(card)

            for msg_text in messages_to_send:
                sent = await _send_telegram_safe(
                    bot=bot,
                    chat_id=chat_id,
                    thread_id=thread_id,
                    text=msg_text,
                )
                if sent:
                    await asyncio.sleep(0.35)

            if updated_file and updated_file != last_file_name:
                last_file_name = updated_file
                await db.set_setting("last_kill_log_file", last_file_name)

            if updated_hash and updated_hash != last_line_hash:
                last_line_hash = updated_hash
                await db.set_setting("last_kill_log_hash", last_line_hash)

            for target_tg_id, delta, reason, new_bal in pm_notifications:
                await notify_balance_change(
                    bot=bot,
                    telegram_id=target_tg_id,
                    delta=delta,
                    reason=reason,
                    new_balance=new_bal,
                )
                await asyncio.sleep(0.05)

            await _process_pending_registrations(
                bot=bot,
                db=db,
                nitrado=nitrado,
                admin_ids=admin_ids,
            )

            expired_bounties = await db.expire_outdated_bounties()
            for exp_b in expired_bounties:
                if exp_b.get("issuer_tg_id") and int(exp_b.get("refunded_amount") or 0) > 0:
                    await notify_balance_change(
                        bot=bot,
                        telegram_id=int(exp_b["issuer_tg_id"]),
                        delta=int(exp_b["refunded_amount"]),
                        reason=f"Истёк срок контракта #{exp_b['bounty_id']} на {exp_b['target_nick']} (возврат)",
                        new_balance=int(exp_b["new_balance"] or 0),
                    )

        except asyncio.CancelledError:
            logger.info("[KILL_LOG] Задача логирования убийств остановлена.")
            raise
        except Exception as e:
            logger.error("[KILL_LOG] Ошибка в цикле мониторинга убийств: %s", e, exc_info=True)

        await asyncio.sleep(poll_interval)
