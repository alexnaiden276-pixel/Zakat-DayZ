import asyncio
import contextlib
import html
import logging
from typing import Any, Literal

from aiogram import Bot
from aiogram.exceptions import TelegramRetryAfter

from config.settings import Settings
from database.db import Database

logger = logging.getLogger(__name__)

METRIC_LABELS: dict[str, str] = {
    "kills": "PvP-убийства",
    "max_kill_distance": "Макс. дистанция убийства (м)",
    "best_killstreak": "Лучшая серия убийств",
    "hotzone_kills": "Убийства в Опасной зоне",
    "online_minutes": "Онлайн на сервере (мин.)",
    "orders_count": "Заказы в магазине",
    "bounties_completed": "Выполненные контракты (Bounty)",
}

CATEGORY_LABELS: dict[str, str] = {
    "pvp": "⚔️ PvP и Снайпинг",
    "hotzone": "☢️ Опасные зоны",
    "online": "⏱ Выживание",
    "economy": "🛒 Экономика",
    "bounty": "🎯 Контракты (Bounty)",
}


async def _send_intel_report(bot: Bot, settings: Settings, text: str) -> None:
    """Отправляет рапорт о достижении в тему «Разведсводка» (raid_chat_id / raid_thread_id)."""
    chat_id = getattr(settings, "raid_chat_id", None)
    thread_id = getattr(settings, "raid_thread_id", None)
    if not chat_id:
        return

    for _ in range(2):
        try:
            await bot.send_message(
                chat_id=int(chat_id),
                message_thread_id=int(thread_id) if thread_id else None,
                text=text,
                parse_mode="HTML",
            )
            return
        except TelegramRetryAfter as e:
            await asyncio.sleep(e.retry_after + 0.5)
        except Exception as err:
            logger.warning("[ACHIEVEMENTS] Не удалось отправить рапорт в Разведсводку: %s", err)
            return


async def track_achievement_metric(
    bot: Bot,
    db: Database,
    settings: Settings,
    user_id: int,
    metric: str,
    value: int | float = 1,
    mode: Literal["add", "max", "sync"] = "add",
) -> list[dict[str, Any]]:
    """
    Обновляет статистику игрока и проверяет разблокировку достижений.
    - mode="add"  -> прибавляет value к счётчику игрока
    - mode="max"  -> записывает максимум из текущего и нового значения
    - mode="sync" -> не меняет счётчик (если он уже обновлён в БД), только проверяет ачивки
    Возвращает список только что разблокированных достижений.
    """
    if metric not in METRIC_LABELS:
        raise ValueError(f"Неизвестная метрика ачивок: {metric}")

    user = await db.fetchone("SELECT * FROM users WHERE id = ?", (int(user_id),))
    if not user:
        return []

    old_val = float(user[metric] or 0)
    if mode == "add":
        new_val = old_val + float(value)
    elif mode == "max":
        new_val = max(old_val, float(value))
    elif mode == "sync":
        new_val = old_val
    else:
        raise ValueError(f"Неподдерживаемый режим обновления метрики: {mode}")

    stored_val: int | float = round(new_val, 1) if metric == "max_kill_distance" else int(round(new_val))
    if mode != "sync" and stored_val != user[metric]:
        await db.execute(f"UPDATE users SET {metric} = ? WHERE id = ?", (stored_val, int(user_id)))

    eco = await db.get_economy_config()
    if int(eco.get("eco_ach_enabled", 1)) != 1:
        return []

    mult_pct = max(0, int(eco.get("eco_ach_reward_mult", 100)))
    announce_enabled = int(eco.get("eco_ach_announce_enabled", 1)) == 1

    candidates = await db.fetchall(
        """
        SELECT * FROM achievements
        WHERE is_enabled = 1 AND metric = ? AND target_value <= ?
        ORDER BY sort_order ASC, id ASC
        """,
        (metric, stored_val),
    )
    if not candidates:
        return []

    unlocked_ids = await db.get_user_unlocked_ids(int(user_id))
    newly_unlocked: list[dict[str, Any]] = []

    for row in candidates:
        ach = dict(row)
        ach_id = int(ach["id"])
        if ach_id in unlocked_ids:
            continue

        base_reward = int(ach.get("reward_coins") or 0)
        final_reward = int(round(base_reward * (mult_pct / 100.0)))

        granted = await db.grant_achievement_manual(
            user_id=int(user_id),
            ach_id=ach_id,
            reward_coins=final_reward,
        )
        if granted:
            ach["final_reward"] = final_reward
            newly_unlocked.append(ach)

    if not newly_unlocked:
        return []

    nick = html.escape(str(user["game_nick"]))
    tg_id = user["telegram_id"]

    for ach in newly_unlocked:
        icon = html.escape(str(ach.get("icon") or "🏆"))
        title = html.escape(str(ach["title"]))
        desc = html.escape(str(ach.get("description") or ""))
        reward = int(ach["final_reward"])
        reward_line = f"\n💰 Награда: <b>+{reward} 🪙</b>" if reward > 0 else ""

        # 1. Личное сообщение игроку
        if tg_id:
            with contextlib.suppress(Exception):
                await bot.send_message(
                    chat_id=int(tg_id),
                    text=(
                        f"{icon} <b>ДОСТИЖЕНИЕ РАЗБЛОКИРОВАНО!</b>\n\n"
                        f"🏅 <b>{title}</b>\n"
                        f"<i>{desc}</i>"
                        f"{reward_line}"
                    ),
                    parse_mode="HTML",
                )

        # 2. Публичный рапорт в тему «Разведсводка»
        if announce_enabled:
            intel_text = (
                f"🎖 <b>РАЗВЕДСВОДКА: НОВОЕ ДОСТИЖЕНИЕ</b>\n\n"
                f"👤 Боец <code>{nick}</code> открыл звание {icon} <b>«{title}»</b>\n"
                f"📋 <i>{desc}</i>"
                f"{reward_line}"
            )
            await _send_intel_report(bot, settings, intel_text)

    return newly_unlocked

