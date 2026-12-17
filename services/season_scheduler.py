import asyncio
import copy
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from aiogram import Bot

from database.db import Database
from services.nitrado_api import NitradoAPI
from services.wipe_scheduler import format_ts_msk

logger = logging.getLogger(__name__)
MSK = timezone(timedelta(hours=3))

# Единый лок для защиты чтения/записи конфига и смены сезона от гонки данных
SEASON_CONFIG_LOCK = asyncio.Lock()

SEASON_ORDER = ("spring", "summer", "autumn", "winter")

SEASON_META: dict[str, dict[str, str]] = {
    "spring": {"emoji": "🌸", "name": "Весна", "genitive": "Весны"},
    "summer": {"emoji": "☀️", "name": "Лето", "genitive": "Лета"},
    "autumn": {"emoji": "🍂", "name": "Осень", "genitive": "Осени"},
    "winter": {"emoji": "❄️", "name": "Зима", "genitive": "Зимы"},
}

DEFAULT_SEASON_PRESETS: dict[str, dict[str, Any]] = {
    "spring": {
        "server_date": "2024/04/15",
        "temp_c": 12,
        "rain_chance": 35,
        "fog_density": 25,
        "wind_max": 10.0,
        "night_darkness": 1,
        "night_accel": 4.0,
        "christmas_events": False,
    },
    "summer": {
        "server_date": "2024/07/15",
        "temp_c": 26,
        "rain_chance": 15,
        "fog_density": 10,
        "wind_max": 7.0,
        "night_darkness": 0,
        "night_accel": 5.0,
        "christmas_events": False,
    },
    "autumn": {
        "server_date": "2024/10/18",
        "temp_c": 6,
        "rain_chance": 65,
        "fog_density": 55,
        "wind_max": 14.0,
        "night_darkness": 1,
        "night_accel": 4.0,
        "christmas_events": False,
    },
    "winter": {
        "server_date": "2024/01/15",
        "temp_c": -14,
        "rain_chance": 40,
        "fog_density": 35,
        "wind_max": 16.0,
        "night_darkness": 1,
        "night_accel": 3.5,
        "christmas_events": True,
    },
}


def compute_next_monday_ts(now_msk: datetime | None = None, switch_hour: int = 6) -> int:
    """Вычисляет Unix timestamp ближайшего понедельника в заданный час по МСК."""
    current = now_msk or datetime.now(MSK)
    days_ahead = (0 - current.weekday()) % 7
    candidate = current.replace(hour=switch_hour, minute=0, second=0, microsecond=0) + timedelta(days=days_ahead)
    if candidate <= current:
        candidate += timedelta(days=7)
    return int(candidate.timestamp())


def get_next_season_key(current_key: str) -> str:
    if current_key not in SEASON_ORDER:
        return "spring"
    idx = SEASON_ORDER.index(current_key)
    return SEASON_ORDER[(idx + 1) % len(SEASON_ORDER)]


def build_default_season_config() -> dict[str, Any]:
    return {
        "current_season": "summer",
        "auto_switch": True,
        "switch_hour": 6,
        "next_switch_ts": compute_next_monday_ts(switch_hour=6),
        "restart_on_switch": True,
        "announce_public": True,
        "presets": copy.deepcopy(DEFAULT_SEASON_PRESETS),
    }


async def load_season_config(db: Database) -> dict[str, Any]:
    raw = await db.get_setting("dayz_season_config")
    cfg = build_default_season_config()
    if raw:
        try:
            loaded = json.loads(raw)
            if isinstance(loaded, dict):
                presets = loaded.pop("presets", None)
                cfg.update(loaded)
                if isinstance(presets, dict):
                    for k, default_p in DEFAULT_SEASON_PRESETS.items():
                        merged = dict(default_p)
                        if isinstance(presets.get(k), dict):
                            merged.update(presets[k])
                        cfg["presets"][k] = merged
        except Exception as e:
            logger.warning("[SEASON] Не удалось прочитать dayz_season_config: %s", e)

    if int(cfg.get("next_switch_ts") or 0) <= 0:
        cfg["next_switch_ts"] = compute_next_monday_ts(switch_hour=int(cfg.get("switch_hour", 6)))
    return cfg


async def save_season_config(db: Database, cfg: dict[str, Any]) -> None:
    await db.set_setting("dayz_season_config", json.dumps(cfg, ensure_ascii=False))


def temp_to_server_date(season_key: str, temp_c: int) -> str:
    """Подбирает реалистичную календарную дату DayZ под заданную температуру сезона."""
    if season_key == "winter":
        if temp_c <= -15:
            return "2024/01/15"
        if temp_c <= -5:
            return "2024/02/05"
        return "2024/02/25"
    if season_key == "spring":
        return "2024/03/25" if temp_c < 10 else "2024/04/22"
    if season_key == "summer":
        return "2024/07/18" if temp_c >= 22 else "2024/06/10"
    # autumn
    return "2024/11/10" if temp_c <= 3 else "2024/10/12"
async def apply_season_and_notify(
    bot: Bot,
    db: Database,
    nitrado: NitradoAPI,
    target_season: str,
    cfg: dict[str, Any],
    admin_chat_id: int | None,
    public_chat_id: int | None,
    public_thread_id: int | None,
    advance_schedule: bool = True,
    notify_admin_on_error: bool = True,
) -> tuple[bool, str]:
    """Применяет выбранный сезон на сервере, при необходимости делает рестарт и оповещает игроков."""
    meta = SEASON_META.get(target_season, SEASON_META["summer"])
    preset = dict(cfg["presets"].get(target_season, DEFAULT_SEASON_PRESETS[target_season]))
    is_winter = target_season == "winter"
    preset["is_winter"] = is_winter

    ok, details = await nitrado.apply_season_settings(preset)
    now_msk = datetime.now(MSK)
    switch_hour = int(cfg.get("switch_hour", 6))

    if ok:
        cfg["current_season"] = target_season
        if advance_schedule:
            cfg["next_switch_ts"] = compute_next_monday_ts(
                now_msk + timedelta(minutes=2),
                switch_hour=switch_hour,
            )
        await save_season_config(db, cfg)

        restart_note = ""
        if cfg.get("restart_on_switch", True):
            # Даём Nitrado 3 секунды зафиксировать записанные по FTP файлы перед рестартом
            await asyncio.sleep(3)
            if await nitrado.restart_server():
                restart_note = "\n🔄 Отправлена команда планового рестарта для применения погоды и событий."
            else:
                restart_note = "\n⚠️ Конфиги записаны, но не удалось автоматически перезапустить сервер."

        if admin_chat_id:
            precip_admin_label = "Снег" if is_winter else "Осадки"
            try:
                await bot.send_message(
                    admin_chat_id,
                    f"{meta['emoji']} <b>Сезон изменён на: {meta['name']}</b>\n"
                    f"• Температура: <code>{preset['temp_c']:+d}°C</code> (дата: <code>{preset['server_date']}</code>)\n"
                    f"• {precip_admin_label}: <code>{preset['rain_chance']}%</code> | Туман: <code>{preset['fog_density']}%</code> | Ветер: <code>{preset['wind_max']} м/с</code>\n"
                    f"• Ночь: <code>{'Тёмная (реализм)' if preset['night_darkness'] else 'Светлая'}</code> (x{preset['night_accel']})\n"
                    f"• {details}{restart_note}",
                    parse_mode="HTML",
                )
            except Exception as err:
                logger.warning("[SEASON] Не удалось отправить отчёт в admin_chat_id: %s", err)

        if cfg.get("announce_public", True) and public_chat_id:
            xmas_pub = (
                "\n🎄 <b>Новогодний ивент активен:</b> в городах появились наряженные ёлки с подарками, "
                "а по карте разбиваются сани Санта-Клауса!"
                if preset.get("christmas_events")
                else ""
            )
            precip_pub_line = (
                f"❄️ <b>Вероятность снега:</b> <code>{preset['rain_chance']}%</code>\n"
                if is_winter
                else f"🌧 <b>Вероятность осадков:</b> <code>{preset['rain_chance']}%</code>\n"
            )
            next_key = get_next_season_key(target_season)
            next_meta = SEASON_META[next_key]
            pub_text = (
                f"{meta['emoji']} <b>На сервере наступил новый сезон — {meta['name'].upper()}!</b>\n\n"
                f"🌡 <b>Температура воздуха:</b> около <code>{preset['temp_c']:+d}°C</code>\n"
                f"{precip_pub_line}"
                f"🌑 <b>Ночи:</b> {'тёмные (берите ПНВ и фонарики)' if preset['night_darkness'] else 'светлые лунные'}"
                f"{xmas_pub}\n\n"
                f"📅 <b>Следующий сезон ({next_meta['emoji']} {next_meta['name']}):</b> "
                f"<code>{format_ts_msk(int(cfg['next_switch_ts']))}</code>"
            )
            try:
                await bot.send_message(
                    chat_id=public_chat_id,
                    message_thread_id=public_thread_id,
                    text=pub_text,
                    parse_mode="HTML",
                )
            except Exception as err:
                logger.warning("[SEASON] Не удалось отправить публичный анонс сезона: %s", err)
    else:
        if admin_chat_id and notify_admin_on_error:
            try:
                await bot.send_message(
                    admin_chat_id,
                    f"❌ <b>Ошибка при смене сезона на {meta['name']}:</b>\n{details}",
                    parse_mode="HTML",
                )
            except Exception as err:
                logger.warning("[SEASON] Не удалось отправить ошибку в admin_chat_id: %s", err)

    return ok, details
async def start_season_scheduler(
    bot: Bot,
    db: Database,
    nitrado: NitradoAPI,
    admin_chat_id: int | None,
    public_chat_id: int | None,
    public_thread_id: int | None,
) -> None:
    """Фоновая задача еженедельной смены сезонов по понедельникам."""
    logger.info("[SEASON] Планировщик смены сезонов запущен.")
    fail_streak = 0
    retry_after_ts = 0

    while True:
        try:
            async with SEASON_CONFIG_LOCK:
                cfg = await load_season_config(db)
                now_ts = int(datetime.now(MSK).timestamp())
                next_ts = int(cfg.get("next_switch_ts") or 0)

                if (
                    cfg.get("auto_switch", True)
                    and next_ts > 0
                    and now_ts >= next_ts
                    and now_ts >= retry_after_ts
                ):
                    next_season = get_next_season_key(str(cfg.get("current_season", "summer")))
                    # Уведомляем админа на 1-й ошибке и далее каждую 5-ю попытку, чтобы не спамить
                    notify_err = fail_streak == 0 or (fail_streak + 1) % 5 == 0

                    ok, _ = await apply_season_and_notify(
                        bot=bot,
                        db=db,
                        nitrado=nitrado,
                        target_season=next_season,
                        cfg=cfg,
                        admin_chat_id=admin_chat_id,
                        public_chat_id=public_chat_id,
                        public_thread_id=public_thread_id,
                        advance_schedule=True,
                        notify_admin_on_error=notify_err,
                    )

                    if ok:
                        fail_streak = 0
                        retry_after_ts = 0
                    else:
                        fail_streak += 1
                        # Пауза перед повтором: 5, 10, 15... максимум 30 минут
                        backoff_sec = min(300 * fail_streak, 1800)
                        retry_after_ts = now_ts + backoff_sec
                        logger.warning(
                            "[SEASON] Попытка #%d провалилась, повтор через %d сек.",
                            fail_streak,
                            backoff_sec,
                        )

        except asyncio.CancelledError:
            logger.info("[SEASON] Планировщик сезонов остановлен.")
            raise
        except Exception as e:
            logger.error("[SEASON] Ошибка в цикле планировщика сезонов: %s", e, exc_info=True)

        await asyncio.sleep(60)
