import asyncio
import contextlib
from datetime import datetime, timedelta, timezone
import html
import logging
import re
from typing import Any
from zoneinfo import ZoneInfo

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramRetryAfter

from config.settings import Settings
from database.db import Database
from services.nitrado_api import NitradoAPI
from services.raid_scheduler import format_days_list, is_raid_active_at, load_raid_config
from services.season_scheduler import SEASON_META, get_next_season_key, load_season_config
from services.territory_war import TerritoryWarService
from services.wipe_scheduler import format_ts_msk, load_wipe_config

logger = logging.getLogger(__name__)
MSK = timezone(timedelta(hours=3))
BERLIN_TZ = ZoneInfo("Europe/Berlin")
POLL_INTERVAL_SECONDS = 60  # Опрос раз в минуту для точного перехвата рестарта
POST_RESTART_CLEANUP_DELAY_SECONDS = 480
DEFAULT_UPTIME_RESTART_MINUTES = 120  # Интервал аптайма (в минутах), если messages.xml недоступен

ADM_FILENAME_RE = re.compile(r"(\d{4}-\d{2}-\d{2})[_-](\d{2})-(\d{2})-(\d{2})\.adm$", re.IGNORECASE)
ADM_HEADER_RE = re.compile(r"AdminLog started on (\d{4}-\d{2}-\d{2}) at (\d{2}:\d{2}:\d{2})")

STATUS_MAP = {
    "started": "🟢 Онлайн",
    "restarting": "🟡 Перезагрузка",
    "stopping": "🟠 Выключается",
    "stopped": "🔴 Выключен",
    "installing": "🔵 Установка / Обновление",
    "suspended": "⛔ Приостановлен",
}


def parse_adm_naive_dt(adm_filename: str | None, first_lines: str | None = None) -> datetime | None:
    """
    Извлекает наивное локальное время старта лога:
    1) Приоритетно из первой строки внутри .ADM ('AdminLog started on YYYY-MM-DD at HH:MM:SS').
    2) Резервно из имени файла (если в нём есть метка даты/времени).
    """
    if first_lines:
        m_head = ADM_HEADER_RE.search(first_lines)
        if m_head:
            try:
                return datetime.strptime(f"{m_head.group(1)} {m_head.group(2)}", "%Y-%m-%d %H:%M:%S")
            except ValueError:
                pass

    if adm_filename:
        m_file = ADM_FILENAME_RE.search(adm_filename.strip())
        if m_file:
            try:
                dt_str = f"{m_file.group(1)} {m_file.group(2)}:{m_file.group(3)}:{m_file.group(4)}"
                return datetime.strptime(dt_str, "%Y-%m-%d %H:%M:%S")
            except ValueError:
                pass

    return None
def resolve_adm_started_ts(
    adm_naive_dt: datetime,
    now_utc: datetime,
    saved_offset_sec: int | None = None,
    calibrate_now: bool = False,
    expected_cycle_minutes: int = DEFAULT_UPTIME_RESTART_MINUTES,
) -> tuple[float, int]:
    """
    Переводит наивное время старта из .ADM в Unix timestamp (UTC).
    При живом перехвате рестарта (calibrate_now=True) точно калибрует часовой пояс сервера,
    а при холодном старте проверяет сохранённый пояс на попадание в допустимое окно аптайма.
    """
    now_ts = now_utc.timestamp()
    max_uptime_sec = max(3600, (expected_cycle_minutes + 30) * 60)

    def _is_plausible(ts: float) -> bool:
        age = now_ts - ts
        return -180 <= age <= max_uptime_sec

    if calibrate_now:
        raw_diff = (adm_naive_dt.replace(tzinfo=timezone.utc) - now_utc).total_seconds()
        offset_sec = int(round(raw_diff / 1800) * 1800)
        if -43200 <= offset_sec <= 50400:
            tz = timezone(timedelta(seconds=offset_sec))
            return adm_naive_dt.replace(tzinfo=tz).timestamp(), offset_sec

    if saved_offset_sec is not None:
        tz = timezone(timedelta(seconds=saved_offset_sec))
        candidate_ts = adm_naive_dt.replace(tzinfo=tz).timestamp()
        if _is_plausible(candidate_ts):
            return candidate_ts, saved_offset_sec

    # Проверяем типичные часовые пояса серверов Nitrado (Берлин, UTC, Москва)
    berlin_offset = int(adm_naive_dt.replace(tzinfo=BERLIN_TZ).utcoffset().total_seconds())
    for candidate_offset in dict.fromkeys((berlin_offset, 0, 10800)):
        tz = timezone(timedelta(seconds=candidate_offset))
        candidate_ts = adm_naive_dt.replace(tzinfo=tz).timestamp()
        if _is_plausible(candidate_ts):
            return candidate_ts, candidate_offset

    # Резерв: подбираем ближайший 30-минутный пояс так, чтобы старт был в прошлом
    raw_diff = (adm_naive_dt.replace(tzinfo=timezone.utc) - now_utc).total_seconds()
    offset_sec = int(round(raw_diff / 1800) * 1800)
    tz = timezone(timedelta(seconds=offset_sec))
    candidate_ts = adm_naive_dt.replace(tzinfo=tz).timestamp()
    if candidate_ts > now_ts + 120:
        offset_sec += 3600
        tz = timezone(timedelta(seconds=offset_sec))
        candidate_ts = adm_naive_dt.replace(tzinfo=tz).timestamp()
    return candidate_ts, offset_sec


def calculate_next_restart_msk(
    started_ts: float | None,
    deadline_minutes: int,
    now_msk: datetime | None = None,
) -> datetime | None:
    """
    Берёт зафиксированный момент старта миссии и прибавляет длительность цикла.
    """
    if not started_ts or started_ts <= 0:
        return None

    started_dt = datetime.fromtimestamp(started_ts, tz=MSK)
    return started_dt + timedelta(minutes=deadline_minutes)


def format_restart_line(status_raw: str, next_restart_msk: datetime | None) -> str:
    """Формирует строку с обратным отсчётом и точным временем рестарта по МСК."""
    if status_raw == "restarting":
        return "⏳ <b>Рестарт:</b> <i>идёт прямо сейчас...</i>\n"
    if status_raw in {"stopped", "stopping"}:
        return "⏳ <b>До рестарта:</b> <i>сервер остановлен</i>\n"
    if not next_restart_msk:
        return "⏳ <b>До рестарта:</b> <i>уточняется (до ближайшего рестарта)...</i>\n"

    now_msk = datetime.now(MSK)
    delta = next_restart_msk - now_msk
    total_seconds = int(round(delta.total_seconds()))

    rounded_restart_dt = next_restart_msk + timedelta(seconds=30)
    exact_time_str = rounded_restart_dt.strftime("%H:%M МСК")

    if total_seconds <= 0:
        return f"⏳ <b>До рестарта:</b> <code>ожидается со секунды на секунду...</code> (план: <code>{exact_time_str}</code>)\n"

    total_minutes = total_seconds // 60
    if total_minutes <= 0:
        return f"⏳ <b>До рестарта:</b> <code>менее 1 мин.</code> (в <code>{exact_time_str}</code>)\n"

    hours, minutes = divmod(total_minutes, 60)
    if hours > 0 and minutes > 0:
        countdown_str = f"{hours} ч. {minutes} мин."
    elif hours > 0:
        countdown_str = f"{hours} ч."
    else:
        countdown_str = f"{minutes} мин."

    return f"⏳ <b>До рестарта:</b> <code>{countdown_str}</code> (в <code>{exact_time_str}</code>)\n"

def format_raid_block(raid_cfg: dict | None, now_msk: datetime | None = None) -> str:
    """Формирует блок со статусом и расписанием рейд-тайма по МСК."""
    cfg = raid_cfg or {}
    current_msk = now_msk or datetime.now(MSK)

    raid_active = is_raid_active_at(current_msk, cfg)
    raid_mode = cfg.get("mode", "auto")
    raid_days = [int(d) for d in cfg.get("days", ())]
    start_h = int(cfg.get("start_hour", 18))
    end_h = int(cfg.get("end_hour", 22))

    if raid_active:
        if raid_mode == "force_on":
            status_line = "💥 <b>Рейд-тайм:</b> ВКЛ (урон по стенам и палаткам активен)"
        else:
            status_line = f"💥 <b>Рейд-тайм:</b> ВКЛ (до <code>{end_h:02d}:00 МСК</code>)"
    else:
        status_line = "🛡 <b>Рейд-тайм:</b> ВЫКЛ (стены и палатки защищены)"

    if raid_mode == "auto" and raid_days:
        days_str = format_days_list(raid_days)
        schedule_line = (
            f"📅 <b>Расписание рейдов:</b> {days_str} | "
            f"с <code>{start_h:02d}:00</code> до <code>{end_h:02d}:00</code> МСК"
        )
    elif raid_mode == "auto":
        schedule_line = "📅 <b>Расписание рейдов:</b> <i>дни не заданы</i>"
    else:
        schedule_line = "📅 <b>Расписание рейдов:</b> <i>ручной режим администрации</i>"

    return f"{status_line}\n{schedule_line}\n"


def format_wipe_block(wipe_cfg: dict | None) -> str:
    """Формирует блок со временем следующего вайпа сервера и транспорта."""
    cfg = wipe_cfg or {}
    lines: list[str] = []

    if cfg.get("full_enabled") and int(cfg.get("full_next_ts") or 0) > 0:
        lines.append(f"🔥 <b>Следующий вайп сервера:</b> <code>{format_ts_msk(int(cfg['full_next_ts']))}</code>")

    if cfg.get("car_enabled") and int(cfg.get("car_next_ts") or 0) > 0:
        lines.append(f"🚗 <b>Следующий вайп авто:</b> <code>{format_ts_msk(int(cfg['car_next_ts']))}</code>")

    return ("\n".join(lines) + "\n") if lines else ""


def format_season_block(season_cfg: dict | None, now_msk: datetime | None = None) -> str:
    """Формирует блок с текущим сезоном, временем до смены и названием следующего сезона."""
    cfg = season_cfg or {}
    current_msk = now_msk or datetime.now(MSK)

    cur_key = str(cfg.get("current_season", "summer"))
    cur_meta = SEASON_META.get(cur_key, SEASON_META["summer"])
    next_key = get_next_season_key(cur_key)
    next_meta = SEASON_META[next_key]

    presets = cfg.get("presets") or {}
    cur_preset = presets.get(cur_key) or {}
    temp_str = f" (<code>{int(cur_preset['temp_c']):+d}°C</code>)" if "temp_c" in cur_preset else ""
    xmas_tag = " | 🎄 <i>Новогодний ивент</i>" if cur_preset.get("christmas_events") else ""

    lines = [
        f"{cur_meta['emoji']} <b>Текущий сезон:</b> {cur_meta['name']}{temp_str}{xmas_tag}"
    ]

    next_ts = int(cfg.get("next_switch_ts") or 0)
    if cfg.get("auto_switch", True) and next_ts > 0:
        delta_sec = max(0, next_ts - int(current_msk.timestamp()))
        days, rem = divmod(delta_sec, 86400)
        hours = rem // 3600
        if days > 0:
            left_str = f"{days} дн. {hours} ч."
        elif hours > 0:
            left_str = f"{hours} ч."
        else:
            left_str = "менее 1 ч."

        lines.append(
            f"⏭ <b>Следующий сезон ({next_meta['emoji']} {next_meta['name']}):</b> "
            f"через <code>{left_str}</code> (<code>{format_ts_msk(next_ts)}</code>)"
        )
    else:
        lines.append(
            f"⏭ <b>Следующий сезон:</b> {next_meta['emoji']} {next_meta['name']} <i>(автосмена отключена)</i>"
        )

    return "\n".join(lines) + "\n"


def format_territory_block(
    territory_presets: list[dict[str, Any]],
    territory_owners: list[dict[str, Any]],
    territory_event: dict[str, Any] | None,
    scheduled_launch: dict[str, Any] | None = None,
) -> str:
    """Формирует блок со статусом 3 территорий, их владельцами и активным/запланированным захватом."""
    owners_by_pid = {
        int(o["preset_id"]): o
        for o in (territory_owners or [])
        if o.get("group_id") and o.get("group_name")
    }

    lines: list[str] = []
    if territory_presets:
        for p in territory_presets[:3]:
            pid = int(p["id"])
            loc_name = html.escape(str(p["name"]))
            own = owners_by_pid.get(pid)
            if own:
                gname = html.escape(str(own["group_name"]))
                bonus_pct = int(own.get("bonus_salary_pct") or 0)
                bonus_tag = f" (+{bonus_pct}% ЗП)" if bonus_pct > 0 else ""
                lines.append(f"• <b>{loc_name}:</b> 👑 «{gname}»{bonus_tag}")
            else:
                lines.append(f"• <b>{loc_name}:</b> <i>нейтральна</i>")
    else:
        lines.append("• <i>Территории пока не настроены</i>")

    if territory_event:
        st = str(territory_event.get("status") or "")
        ev_name = html.escape(str(territory_event["name"]))
        ex = int(round(float(territory_event["x"])))
        ez = int(round(float(territory_event["z"])))
        if st == "active":
            holder = territory_event.get("holder_group_name")
            holder_str = (
                f" | Флаг: <b>«{html.escape(str(holder))}»</b> (<b>x3 ЗП</b>)"
                if holder
                else " | Флаг пока не поднят"
            )
            lines.append(f"🔥 <b>Захват сейчас:</b> {ev_name} (<code>X={ex}, Z={ez}</code>){holder_str}")
        elif st in ("prepared", "announced"):
            start_hhmm = datetime.fromisoformat(str(territory_event["starts_at"])).strftime("%H:%M")
            lines.append(
                f"📣 <b>Подготовка захвата:</b> {ev_name} (<code>X={ex}, Z={ez}</code>) — старт после рестарта в <code>{start_hhmm} МСК</code>"
            )
        elif st == "closing":
            lines.append(f"⏳ <b>Подсчёт итогов:</b> {ev_name} (дочитка логов штабом...)")
    elif scheduled_launch:
        sched_name = html.escape(str(scheduled_launch.get("preset_name") or "Локация"))
        launch_dt: datetime = scheduled_launch["launch_at"]
        lines.append(
            f"🗓 <b>Запланирован захват:</b> {sched_name} — <code>{launch_dt.strftime('%d.%m.%Y в %H:%M МСК')}</code>"
        )

    return ("\n".join(lines) + "\n") if lines else ""
def format_server_info(
    server_data: dict | None,
    next_restart_msk: datetime | None = None,
    raid_cfg: dict | None = None,
    wipe_cfg: dict | None = None,
    season_cfg: dict | None = None,
    territory_presets: list[dict[str, Any]] | None = None,
    territory_owners: list[dict[str, Any]] | None = None,
    territory_event: dict[str, Any] | None = None,
    scheduled_launch: dict[str, Any] | None = None,
) -> str:
    now_msk = datetime.now(MSK)
    now_str = now_msk.strftime("%H:%M:%S МСК")
    interval_min = max(1, POLL_INTERVAL_SECONDS // 60)

    if not server_data:
        return (
            "❌ <b>Сервер DayZ временно недоступен (ошибка API)</b>\n\n"
            f"🕒 <i>Обновлено: {now_str}</i>"
        )

    settings = server_data.get("settings") or {}
    config = settings.get("config") or {}
    query = server_data.get("query") or {}

    raw_name = (
        query.get("server_name")
        or config.get("hostname")
        or "DayZ PlayStation Server"
    )
    server_name = html.escape(str(raw_name))

    status_raw = str(server_data.get("status", "unknown")).lower()
    status_display = STATUS_MAP.get(status_raw, f"⚪ Неизвестно ({html.escape(status_raw)})")
    slots = server_data.get("slots") or query.get("player_max", 0)
    players_online = query.get("player_current", 0)
    map_name = html.escape(str(query.get("map", "Chernarus")))

    restart_line = format_restart_line(status_raw, next_restart_msk).strip()
    raid_block = format_raid_block(raid_cfg, now_msk).strip()
    season_block = format_season_block(season_cfg, now_msk).strip()
    wipe_block = format_wipe_block(wipe_cfg).strip()
    territory_block = format_territory_block(
        territory_presets or [],
        territory_owners or [],
        territory_event,
        scheduled_launch=scheduled_launch,
    ).strip()

    sections: list[str] = [
        "🎮 <b>МОНИТОРИНГ СЕРВЕРА DAYZ (PS)</b>",
        (
            f"📛 <b>Сервер:</b> {server_name}\n"
            f"📊 <b>Статус:</b> {status_display}\n"
            f"🗺️ <b>Карта:</b> {map_name}\n"
            f"👥 <b>Онлайн:</b> <code>{players_online}/{slots}</code>\n"
            f"{restart_line}"
        ),
        f"🚩 <b>КОНТРОЛЬ ТЕРРИТОРИЙ (3 ЗОНЫ)</b>\n{territory_block}",
        f"⚔️ <b>РЕЖИМ РЕЙДОВ</b>\n{raid_block}",
        f"🌍 <b>СЕЗОН И ПОГОДА</b>\n{season_block}",
    ]

    if wipe_block:
        sections.append(f"♻️ <b>РАСПИСАНИЕ ВАЙПОВ</b>\n{wipe_block}")

    sections.append(f"🔄 <i>Обновлено: {now_str} (каждые {interval_min} мин.)</i>")

    return "\n\n".join(sections)


async def _process_post_restart_orders(
    bot: Bot,
    db: Database,
    nitrado: NitradoAPI,
    delay_seconds: int = POST_RESTART_CLEANUP_DELAY_SECONDS,
) -> None:
    """
    Ждёт полной прогрузки миссии DayZ после рестарта, очищает shop_spawns.json
    и рассылает уведомления игрокам, чьи заказы были оформлены до рестарта.
    """
    try:
        if delay_seconds > 0:
            await asyncio.sleep(delay_seconds)

        for _ in range(10):
            gs = await nitrado.get_server_status()
            query = (gs or {}).get("query") or {}
            if str((gs or {}).get("status", "")).lower() == "started" and query.get("server_name"):
                break
            logger.info("[MONITOR] Сервер ещё прогружает миссию, ждём 30 сек перед очисткой shop_spawns.json...")
            await asyncio.sleep(30)

        if await nitrado.clear_json_spawn_orders():
            await db.set_setting("monitor_pending_xml_cleanup", "0")
            orders_to_notify = await db.pop_pending_shop_orders()
            for order in orders_to_notify:
                try:
                    safe_summary = html.escape(str(order.get("items_summary", "")))
                    await bot.send_message(
                        chat_id=order["telegram_id"],
                        text=(
                            "📦 <b>Ваш заказ из магазина доставлен!</b>\n\n"
                            f"🛒 <b>Состав:</b>\n{safe_summary}\n"
                            f"📍 <b>Координаты спавна:</b> <code>X={order['x']} / Z={order['z']}</code>\n\n"
                            "<i>Предметы уже ждут вас на сервере в радиусе 4–6 м от точки.</i>"
                        ),
                        parse_mode="HTML",
                    )
                    await asyncio.sleep(0.2)
                except Exception as notify_err:
                    logger.warning(
                        "[MONITOR] Не удалось уведомить игрока %s о заказе #%s: %s",
                        order["telegram_id"],
                        order["id"],
                        notify_err,
                    )
        else:
            logger.warning("[MONITOR] Не удалось очистить shop_spawns.json после рестарта (флаг сохранён для повтора).")
    except asyncio.CancelledError:
        logger.info("[MONITOR] Фоновая обработка заказов после рестарта отменена.")
        raise
    except Exception as e:
        logger.error("[MONITOR] Ошибка при обработке заказов после рестарта: %s", e, exc_info=True)

async def start_server_monitoring(
    bot: Bot,
    db: Database,
    nitrado: NitradoAPI,
    chat_id: int,
    thread_id: int | None = None,
    initial_message_id: int | None = None,
    territory_service: TerritoryWarService | None = None,
    settings: Settings | None = None,
) -> None:
    """Фоновая задача для мониторинга статуса, времени рестарта, автоочистки заказов и Битвы за территорию."""
    logger.info("[MONITOR] Фоновая задача мониторинга запущена.")

    # Определяем чат/топик Разведсводки для публикаций Битвы за территорию
    tw_chat_id = (
        getattr(settings, "hotzone_chat_id", None)
        or getattr(settings, "raid_chat_id", None)
        or chat_id
    )
    tw_thread_id = (
        getattr(settings, "hotzone_thread_id", None)
        if getattr(settings, "hotzone_chat_id", None)
        else (getattr(settings, "raid_thread_id", None) if getattr(settings, "raid_chat_id", None) else thread_id)
    )

    message_id = initial_message_id
    if not message_id:
        try:
            saved_id = await db.get_setting("dayz_monitor_message_id")
            if saved_id and str(saved_id).strip().isdigit():
                message_id = int(str(saved_id).strip())
                logger.info("[MONITOR] Восстановлен ID сообщения из БД: %s", message_id)
        except Exception as db_err:
            logger.error("[MONITOR] Ошибка чтения ID сообщения из БД: %s", db_err)

    last_adm_file: str | None = await db.get_setting("monitor_last_adm_file")
    last_status: str = (await db.get_setting("monitor_last_status")) or ""

    raw_started_ts = await db.get_setting("monitor_server_started_ts")
    server_started_ts: float | None = float(raw_started_ts) if raw_started_ts else None

    raw_deadline = await db.get_setting("monitor_deadline_minutes")
    deadline_minutes: int = (
        int(raw_deadline) if raw_deadline and str(raw_deadline).isdigit() else DEFAULT_UPTIME_RESTART_MINUTES
    )

    raw_measured_cycle = await db.get_setting("monitor_measured_cycle_minutes")
    measured_cycle_minutes: int | None = (
        int(raw_measured_cycle) if raw_measured_cycle and str(raw_measured_cycle).isdigit() else None
    )

    post_restart_tasks: set[asyncio.Task] = set()

    def _schedule_xml_cleanup(tag: str, delay: int = POST_RESTART_CLEANUP_DELAY_SECONDS) -> None:
        if any(not t.done() for t in post_restart_tasks):
            return
        task = asyncio.create_task(
            _process_post_restart_orders(
                bot=bot,
                db=db,
                nitrado=nitrado,
                delay_seconds=delay,
            ),
            name=f"post_restart_{tag}",
        )
        post_restart_tasks.add(task)
        task.add_done_callback(post_restart_tasks.discard)

    if await db.get_setting("monitor_pending_xml_cleanup") == "1":
        logger.info("[MONITOR] Обнаружена незавершённая очистка JSON после перезапуска бота — возобновляем...")
        _schedule_xml_cleanup(tag="recovery", delay=120)

    try:
        while True:
            try:
                server_data = await nitrado.get_server_status()
                now_msk = datetime.now(MSK)
                now_utc = datetime.now(timezone.utc)
                raid_cfg = await load_raid_config(db)
                wipe_cfg = await load_wipe_config(db)
                season_cfg = await load_season_config(db)

                xml_deadline = await nitrado.get_restart_deadline_minutes(cache_ttl=1800)
                if xml_deadline and xml_deadline != deadline_minutes:
                    deadline_minutes = xml_deadline
                    await db.set_setting("monitor_deadline_minutes", str(deadline_minutes))
                    # Если в messages.xml изменилось значение, сбрасываем старый замер цикла
                    if measured_cycle_minutes and abs(measured_cycle_minutes - deadline_minutes) > 15:
                        measured_cycle_minutes = None
                        await db.set_setting("monitor_measured_cycle_minutes", "")

                effective_cycle_minutes = measured_cycle_minutes or deadline_minutes

                if server_data:
                    current_status = str(server_data.get("status", "")).lower()

                    if current_status in {"restarting", "stopping", "stopped"} and last_status == "started":
                        await db.set_setting("monitor_pending_xml_cleanup", "1")
                        logger.info(
                            "[MONITOR] Сервер перешёл в '%s', приём новых заказов в терминале заблокирован до очистки.",
                            current_status,
                        )

                    if current_status == "started":
                        current_adm_file, adm_head = await nitrado.get_latest_adm_header()

                        if current_adm_file:
                            adm_naive = parse_adm_naive_dt(current_adm_file, adm_head)
                            session_key = (
                                f"{current_adm_file}|{adm_naive.isoformat()}"
                                if adm_naive
                                else current_adm_file
                            )

                            if session_key != last_adm_file:
                                is_live_restart = last_adm_file is not None
                                prev_started_ts = server_started_ts
                                raw_offset = await db.get_setting("monitor_adm_tz_offset_sec")
                                saved_offset = (
                                    int(raw_offset)
                                    if raw_offset and raw_offset.lstrip("-").isdigit()
                                    else None
                                )

                                if adm_naive:
                                    server_started_ts, calibrated_offset = resolve_adm_started_ts(
                                        adm_naive_dt=adm_naive,
                                        now_utc=now_utc,
                                        saved_offset_sec=saved_offset,
                                        calibrate_now=is_live_restart,
                                        expected_cycle_minutes=effective_cycle_minutes,
                                    )
                                    if calibrated_offset != saved_offset:
                                        await db.set_setting("monitor_adm_tz_offset_sec", str(calibrated_offset))
                                else:
                                    server_started_ts = now_utc.timestamp()

                                await db.set_setting("monitor_server_started_ts", str(server_started_ts))

                                # Если это живой рестарт и известно прошлое время старта — замеряем реальный цикл
                                if is_live_restart and prev_started_ts and server_started_ts > prev_started_ts:
                                    actual_min = int(round((server_started_ts - prev_started_ts) / 60.0))
                                    if (deadline_minutes - 5) <= actual_min <= (deadline_minutes + 15):
                                        measured_cycle_minutes = actual_min
                                        effective_cycle_minutes = measured_cycle_minutes
                                        await db.set_setting(
                                            "monitor_measured_cycle_minutes",
                                            str(measured_cycle_minutes),
                                        )
                                        logger.info(
                                            "[MONITOR] Откалиброван фактический цикл рестарта: %d мин. (XML: %d мин.)",
                                            measured_cycle_minutes,
                                            deadline_minutes,
                                        )
                                if is_live_restart:
                                    logger.info(
                                        "[MONITOR] Зафиксирован новый лог/заголовок (%s) — старт сервера: %s МСК. "
                                        "Очистка shop_spawns.json через %d сек...",
                                        session_key,
                                        datetime.fromtimestamp(server_started_ts, tz=MSK).strftime("%H:%M:%S"),
                                        POST_RESTART_CLEANUP_DELAY_SECONDS,
                                    )
                                    await db.set_setting("monitor_pending_xml_cleanup", "1")
                                    _schedule_xml_cleanup(tag="restart", delay=POST_RESTART_CLEANUP_DELAY_SECONDS)

                                    if territory_service:
                                        est_next = calculate_next_restart_msk(
                                            started_ts=server_started_ts,
                                            deadline_minutes=effective_cycle_minutes,
                                            now_msk=now_msk,
                                        )
                                        closed = await territory_service.on_next_restart()
                                        if not closed:
                                            await territory_service.activate_after_restart(
                                                bot=bot,
                                                next_restart_msk=est_next,
                                                chat_id=tw_chat_id,
                                                thread_id=tw_thread_id,
                                            )
                                else:
                                    logger.info(
                                        "[MONITOR] Инициализирован лог (%s) — время старта восстановлено: %s МСК.",
                                        session_key,
                                        datetime.fromtimestamp(server_started_ts, tz=MSK).strftime("%H:%M:%S"),
                                    )

                                last_adm_file = session_key
                                await db.set_setting("monitor_last_adm_file", last_adm_file)

                    if current_status != last_status:
                        last_status = current_status
                        await db.set_setting("monitor_last_status", last_status)

                next_restart_msk = calculate_next_restart_msk(
                    started_ts=server_started_ts,
                    deadline_minutes=effective_cycle_minutes,
                    now_msk=now_msk,
                )

                # Автоматизация цикла Битвы за территорию перед плановым рестартом:
                # 1) Если идёт активная битва — за 10 мин до рестарта возвращаем каменный блок в JSON
                # 2) Если битва не запущена — за 20 мин до рестарта открываем выбранную территорию и анонсируем
                if (
                    territory_service
                    and server_data
                    and str(server_data.get("status", "")).lower() == "started"
                    and next_restart_msk is not None
                ):
                    seconds_to_restart = (next_restart_msk - now_msk).total_seconds()
                    cur_tw = territory_service.current_event

                    if cur_tw and cur_tw.get("status") == "active":
                        if 60 <= seconds_to_restart <= 600:
                            await territory_service.seal_before_restart()
                    elif not cur_tw:
                        tw_cfg = await db.get_territory_config()
                        prep_min = max(5, int(tw_cfg.get("tw_prep_min", 20)))
                        if 180 <= seconds_to_restart <= prep_min * 60:
                            await territory_service.prepare_before_restart(
                                bot=bot,
                                next_restart_msk=next_restart_msk,
                                chat_id=tw_chat_id,
                                thread_id=tw_thread_id,
                            )

                presets_rows = await db.get_territory_presets(only_enabled=False)
                territory_presets = [dict(r) for r in presets_rows]
                owners_rows = await db.get_all_territory_owners()
                territory_owners = [dict(r) for r in owners_rows]
                event_row = await db.get_current_territory_event()
                territory_event = dict(event_row) if event_row else None
                scheduled_launch = (
                    await territory_service.get_scheduled_launch()
                    if territory_service
                    else None
                )
                text = format_server_info(
                    server_data=server_data,
                    next_restart_msk=next_restart_msk,
                    raid_cfg=raid_cfg,
                    wipe_cfg=wipe_cfg,
                    season_cfg=season_cfg,
                    territory_presets=territory_presets,
                    territory_owners=territory_owners,
                    territory_event=territory_event,
                    scheduled_launch=scheduled_launch,
                )

                if message_id:
                    try:
                        await bot.edit_message_text(
                            text=text,
                            chat_id=chat_id,
                            message_id=message_id,
                            parse_mode="HTML",
                        )
                    except TelegramRetryAfter as e:
                        await asyncio.sleep(e.retry_after)
                        with contextlib.suppress(TelegramAPIError):
                            await bot.edit_message_text(
                                text=text,
                                chat_id=chat_id,
                                message_id=message_id,
                                parse_mode="HTML",
                            )
                    except TelegramAPIError as e:
                        err_text = str(e).lower()
                        if "message is not modified" in err_text:
                            pass
                        elif (
                            "message to edit not found" in err_text
                            or "message_id_invalid" in err_text
                            or "message can't be edited" in err_text
                            or "there is no text in the message" in err_text
                        ):
                            logger.warning("[MONITOR] Старое сообщение удалено или является фото, создаём текстовое...")
                            with contextlib.suppress(TelegramAPIError):
                                await bot.delete_message(chat_id=chat_id, message_id=message_id)
                            message_id = None
                        else:
                            logger.error("[MONITOR] Ошибка Telegram API при редактировании: %s", e)

                if not message_id:
                    try:
                        msg = await bot.send_message(
                            chat_id=chat_id,
                            message_thread_id=thread_id,
                            text=text,
                            parse_mode="HTML",
                        )
                        message_id = msg.message_id
                        await db.set_setting("dayz_monitor_message_id", str(message_id))
                    except TelegramRetryAfter as e:
                        await asyncio.sleep(e.retry_after)
                    except TelegramAPIError as e:
                        logger.error("[MONITOR] Не удалось отправить новое сообщение мониторинга: %s", e)

            except asyncio.CancelledError:
                raise
            except Exception as loop_err:
                logger.error("[MONITOR] Ошибка в цикле мониторинга: %s", loop_err, exc_info=True)

            await asyncio.sleep(POLL_INTERVAL_SECONDS)
    finally:
        for task in post_restart_tasks:
            task.cancel()
        if post_restart_tasks:
            await asyncio.gather(*post_restart_tasks, return_exceptions=True)
        logger.info("[MONITOR] Фоновая задача мониторинга остановлена.")
