from datetime import datetime, timedelta, timezone
from io import BytesIO
import logging
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from services.raid_scheduler import format_days_list, is_raid_active_at
from services.season_scheduler import SEASON_META, get_next_season_key
from services.wipe_scheduler import format_ts_msk

logger = logging.getLogger(__name__)
MSK = timezone(timedelta(hours=3))

WIDTH = 1280
HEIGHT = 720
CHERNARUS_MAX_COORD = 15360.0

FONT_REGULAR_CANDIDATES = (
    "assets/fonts/font_regular.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
    "C:/Windows/Fonts/arial.ttf",
)

FONT_BOLD_CANDIDATES = (
    "assets/fonts/font_bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
)

MAP_BG_CANDIDATES = (
    Path("data/chernarus_map.png"),
    Path("data/chernarus_map.jpg"),
    Path("data/chernarus_map.webp"),
)

_FONT_CACHE: dict[tuple[bool, int], ImageFont.FreeTypeFont | ImageFont.ImageFont] = {}
_MAP_CACHE: dict[int, Image.Image | None] = {}


def _get_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    key = (bold, size)
    if key in _FONT_CACHE:
        return _FONT_CACHE[key]

    candidates = FONT_BOLD_CANDIDATES if bold else FONT_REGULAR_CANDIDATES
    for path_str in candidates:
        p = Path(path_str)
        if p.exists():
            try:
                font = ImageFont.truetype(str(p), size=size)
                _FONT_CACHE[key] = font
                return font
            except Exception:
                continue

    try:
        font = ImageFont.load_default(size=size)
    except TypeError:
        font = ImageFont.load_default()
    _FONT_CACHE[key] = font
    return font


def _load_radar_map(radar_size: int) -> Image.Image | None:
    if radar_size in _MAP_CACHE:
        return _MAP_CACHE[radar_size]

    for path in MAP_BG_CANDIDATES:
        if path.exists():
            try:
                img = Image.open(path).convert("RGBA")
                img = img.resize((radar_size, radar_size), Image.Resampling.LANCZOS)
                dark_overlay = Image.new("RGBA", (radar_size, radar_size), (8, 13, 18, 145))
                img = Image.alpha_composite(img, dark_overlay)
                _MAP_CACHE[radar_size] = img
                return img
            except Exception as err:
                logger.warning("[MONITOR_CARD] Не удалось загрузить фон карты %s: %s", path, err)

    _MAP_CACHE[radar_size] = None
    return None
def _truncate_text(draw: ImageDraw.ImageDraw, text: str, font: Any, max_width: int) -> str:
    if draw.textlength(text, font=font) <= max_width:
        return text
    trimmed = text
    while len(trimmed) > 1 and draw.textlength(trimmed + "…", font=font) > max_width:
        trimmed = trimmed[:-1]
    return trimmed + "…"


def _draw_panel(
    draw: ImageDraw.ImageDraw,
    box: tuple[int, int, int, int],
    fill: tuple[int, int, int, int] = (15, 22, 30, 235),
    outline: tuple[int, int, int, int] = (38, 56, 74, 255),
    accent: tuple[int, int, int, int] | None = None,
    radius: int = 16,
) -> None:
    draw.rounded_rectangle(box, radius=radius, fill=fill, outline=outline, width=2)
    if accent:
        x1, y1, x2, y2 = box
        corner = 16
        draw.line([(x1, y1 + corner), (x1, y1), (x1 + corner, y1)], fill=accent, width=3)
        draw.line([(x2 - corner, y1), (x2, y1), (x2, y1 + corner)], fill=accent, width=3)
        draw.line([(x1, y2 - corner), (x1, y2), (x1 + corner, y2)], fill=accent, width=3)
        draw.line([(x2 - corner, y2), (x2, y2), (x2, y2 - corner)], fill=accent, width=3)


def _draw_segmented_bar(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    width: int,
    height: int,
    ratio: float,
    fill_color: tuple[int, int, int, int],
    segments: int = 18,
    gap: int = 4,
) -> None:
    clamped = max(0.0, min(1.0, ratio))
    active_count = int(round(clamped * segments))
    seg_w = max(4, (width - gap * (segments - 1)) // segments)
    for i in range(segments):
        sx = x + i * (seg_w + gap)
        color = fill_color if i < active_count else (28, 39, 52, 255)
        draw.rounded_rectangle((sx, y, sx + seg_w, y + height), radius=3, fill=color)
def _draw_tactical_radar(
    canvas: Image.Image,
    draw: ImageDraw.ImageDraw,
    box: tuple[int, int, int, int],
    presets: list[dict[str, Any]],
    owners_by_pid: dict[int, dict[str, Any]],
    territory_event: dict[str, Any] | None,
    scheduled_launch: dict[str, Any] | None,
    accent: tuple[int, int, int, int],
) -> None:
    x1, y1, x2, y2 = box
    _draw_panel(draw, box, fill=(12, 18, 25, 245), outline=(36, 54, 72, 255), accent=accent)

    f_title = _get_font(17, bold=True)
    f_sub = _get_font(13, bold=False)
    f_tag = _get_font(13, bold=True)

    draw.text((x1 + 20, y1 + 16), "ТАКТИЧЕСКИЙ РАДАР • CHERNARUS", font=f_title, fill=(230, 240, 248, 255))
    draw.text((x1 + 20, y1 + 38), "СПУТНИКОВАЯ ТЕЛЕМЕТРИЯ ЗОН ЗАХВАТА", font=f_sub, fill=(120, 145, 168, 255))

    radar_size = min(x2 - x1 - 40, y2 - y1 - 125)
    rx = x1 + ((x2 - x1) - radar_size) // 2
    ry = y1 + 66

    map_bg = _load_radar_map(radar_size)
    if map_bg is not None:
        canvas.paste(map_bg, (rx, ry), map_bg)
    else:
        draw.rectangle((rx, ry, rx + radar_size, ry + radar_size), fill=(9, 15, 21, 255))

    # Тактическая координатная сетка (6x6 ячеек)
    grid_steps = 6
    step_px = radar_size / grid_steps
    for i in range(1, grid_steps):
        gx = int(round(rx + i * step_px))
        gy = int(round(ry + i * step_px))
        draw.line([(gx, ry), (gx, ry + radar_size)], fill=(26, 42, 56, 255), width=1)
        draw.line([(rx, gy), (rx + radar_size, gy)], fill=(26, 42, 56, 255), width=1)

    # Концентрические кольца радара и перекрестие в центре
    cx = rx + radar_size // 2
    cy = ry + radar_size // 2
    for mult in (0.28, 0.56, 0.86):
        rad = int((radar_size // 2) * mult)
        draw.ellipse((cx - rad, cy - rad, cx + rad, cy + rad), outline=(32, 56, 72, 255), width=1)
    draw.line([(cx - 12, cy), (cx + 12, cy)], fill=(55, 95, 120, 255), width=1)
    draw.line([(cx, cy - 12), (cx, cy + 12)], fill=(55, 95, 120, 255), width=1)

    draw.rectangle((rx, ry, rx + radar_size, ry + radar_size), outline=(48, 76, 102, 255), width=2)

    active_pid = int(territory_event["preset_id"]) if territory_event and territory_event.get("preset_id") else 0
    active_status = str(territory_event.get("status") or "") if territory_event else ""
    sched_pid = int(scheduled_launch["preset_id"]) if scheduled_launch and scheduled_launch.get("preset_id") else 0

    for idx, p in enumerate(presets[:3], start=1):
        pid = int(p["id"])
        px_world = max(0.0, min(CHERNARUS_MAX_COORD, float(p["x"])))
        pz_world = max(0.0, min(CHERNARUS_MAX_COORD, float(p["z"])))

        mx = int(round(rx + (px_world / CHERNARUS_MAX_COORD) * radar_size))
        my = int(round(ry + (1.0 - (pz_world / CHERNARUS_MAX_COORD)) * radar_size))

        own = owners_by_pid.get(pid)
        if pid == active_pid and active_status in ("active", "prepared", "announced", "closing"):
            m_color = (255, 68, 58, 255)
            pulse_r = 22
        elif pid == sched_pid and sched_pid > 0:
            m_color = (255, 184, 0, 255)
            pulse_r = 18
        elif own:
            m_color = (0, 224, 150, 255)
            pulse_r = 16
        else:
            m_color = (140, 165, 190, 255)
            pulse_r = 14

        draw.ellipse((mx - pulse_r, my - pulse_r, mx + pulse_r, my + pulse_r), outline=m_color, width=2)
        draw.ellipse((mx - 6, my - 6, mx + 6, my + 6), fill=m_color, outline=(10, 15, 20, 255), width=2)

        short_name = _truncate_text(draw, f"{idx}. {p['name']}", f_tag, 145)
        tw = int(draw.textlength(short_name, font=f_tag)) + 12
        th = 20
        lx = mx + 12 if (mx + 12 + tw) < (rx + radar_size - 4) else (mx - tw - 12)
        ly = max(ry + 4, min(ry + radar_size - th - 4, my - th // 2))

        draw.rounded_rectangle((lx, ly, lx + tw, ly + th), radius=5, fill=(10, 16, 24, 225), outline=m_color, width=1)
        draw.text((lx + 6, ly + 2), short_name, font=f_tag, fill=(240, 246, 252, 255))

    leg_y = ry + radar_size + 14
    legend_items = (
        ((255, 68, 58, 255), "Захват"),
        ((255, 184, 0, 255), "По распис."),
        ((0, 224, 150, 255), "Под кланом"),
        ((140, 165, 190, 255), "Блок"),
    )
    cur_lx = x1 + 20
    for dot_col, label in legend_items:
        draw.ellipse((cur_lx, leg_y + 4, cur_lx + 9, leg_y + 13), fill=dot_col)
        draw.text((cur_lx + 14, leg_y), label, font=f_sub, fill=(175, 195, 214, 255))
        cur_lx += int(draw.textlength(label, font=f_sub)) + 28
def render_monitor_card(
    server_data: dict[str, Any] | None,
    next_restart_msk: datetime | None = None,
    deadline_minutes: int = 120,
    raid_cfg: dict[str, Any] | None = None,
    wipe_cfg: dict[str, Any] | None = None,
    season_cfg: dict[str, Any] | None = None,
    territory_presets: list[dict[str, Any]] | None = None,
    territory_owners: list[dict[str, Any]] | None = None,
    territory_event: dict[str, Any] | None = None,
    scheduled_launch: dict[str, Any] | None = None,
) -> bytes:
    """Генерирует PNG-карточку тактического HUD-мониторинга (1280x720) и возвращает её байты."""
    now_msk = datetime.now(MSK)
    presets = list(territory_presets or [])
    owners_by_pid = {
        int(o["preset_id"]): o
        for o in (territory_owners or [])
        if o.get("group_id") and o.get("group_name")
    }

    settings = (server_data or {}).get("settings") or {}
    config = settings.get("config") or {}
    query = (server_data or {}).get("query") or {}

    raw_name = (
        query.get("server_name")
        or config.get("hostname")
        or "ZAKAT DAYZ PS • CHERNARUS"
    )
    server_name = str(raw_name).strip()
    status_raw = str((server_data or {}).get("status", "offline")).lower() if server_data else "offline"
    slots = int((server_data or {}).get("slots") or query.get("player_max") or 0)
    players_online = int(query.get("player_current") or 0)

    raid_active = is_raid_active_at(now_msk, raid_cfg or {})
    tw_status = str(territory_event.get("status") or "") if territory_event else ""
    is_combat_alert = raid_active or tw_status in ("active", "prepared", "announced")

    if status_raw in ("stopped", "stopping", "offline"):
        accent = (255, 75, 75, 255)
        status_badge_text = "SERVER OFFLINE"
    elif status_raw == "restarting":
        accent = (255, 184, 0, 255)
        status_badge_text = "RESTARTING..."
    elif is_combat_alert:
        accent = (255, 78, 56, 255)
        status_badge_text = "COMBAT ALERT • ONLINE"
    else:
        accent = (0, 230, 155, 255)
        status_badge_text = "SERVER ONLINE"

    canvas = Image.new("RGBA", (WIDTH, HEIGHT), (8, 12, 17, 255))
    draw = ImageDraw.Draw(canvas, "RGBA")

    # Фоновая микросетка всего экрана
    for gx in range(0, WIDTH, 40):
        draw.line([(gx, 0), (gx, HEIGHT)], fill=(14, 21, 29, 255), width=1)
    for gy in range(0, HEIGHT, 40):
        draw.line([(0, gy), (WIDTH, gy)], fill=(14, 21, 29, 255), width=1)

    f_header = _get_font(26, bold=True)
    f_badge = _get_font(15, bold=True)
    f_label = _get_font(14, bold=True)
    f_big_num = _get_font(34, bold=True)
    f_med = _get_font(18, bold=True)
    f_row = _get_font(16, bold=False)
    f_row_bold = _get_font(16, bold=True)
    f_small = _get_font(14, bold=False)

    # ==================== 1. ВЕРХНЯЯ ШАПКА ====================
    _draw_panel(draw, (24, 20, 1256, 92), fill=(13, 20, 28, 245), accent=accent, radius=14)
    safe_srv_title = _truncate_text(draw, server_name, f_header, 760)
    draw.text((46, 39), safe_srv_title, font=f_header, fill=(242, 248, 255, 255))

    time_chip = f"MSK {now_msk.strftime('%H:%M')}"
    badge_w = int(draw.textlength(status_badge_text, font=f_badge)) + 34
    bx2 = 1236
    bx1 = bx2 - badge_w
    draw.rounded_rectangle((bx1, 36, bx2, 74), radius=10, fill=(22, 34, 46, 255), outline=accent, width=2)
    draw.ellipse((bx1 + 12, 50, bx1 + 22, 60), fill=accent)
    draw.text((bx1 + 28, 46), status_badge_text, font=f_badge, fill=accent)

    tx1 = bx1 - int(draw.textlength(time_chip, font=f_badge)) - 22
    draw.text((tx1, 46), time_chip, font=f_badge, fill=(155, 180, 204, 255))

    # ==================== 2. ЛЕВЫЕ КАРТОЧКИ: ОНЛАЙН И РЕСТАРТ ====================
    _draw_panel(draw, (24, 108, 404, 264), accent=(0, 210, 255, 255))
    draw.text((44, 124), "ИГРОКИ НА СЕРВЕРЕ", font=f_label, fill=(130, 160, 188, 255))
    online_ratio = (players_online / slots) if slots > 0 else 0.0
    online_pct = int(round(online_ratio * 100))
    draw.text((44, 152), f"{players_online} / {slots}", font=f_big_num, fill=(245, 250, 255, 255))
    pct_txt = f"{online_pct}%"
    pct_w = int(draw.textlength(pct_txt, font=f_med))
    draw.text((384 - pct_w, 166), pct_txt, font=f_med, fill=(0, 210, 255, 255))
    _draw_segmented_bar(draw, 44, 208, 340, 16, online_ratio, (0, 210, 255, 255), segments=16)
    draw.text((44, 234), "СЛОТЫ PLAYSTATION NETWORK", font=f_small, fill=(115, 140, 165, 255))

    _draw_panel(draw, (420, 108, 800, 264), accent=accent)
    draw.text((440, 124), "ДО ПЛАНОВОГО РЕСТАРТА", font=f_label, fill=(130, 160, 188, 255))

    if status_raw == "restarting":
        restart_main = "ИДЁТ РЕСТАРТ"
        restart_sub = "Сервер перезагружается..."
        restart_ratio = 1.0
        r_color = (255, 184, 0, 255)
    elif status_raw in ("stopped", "stopping", "offline"):
        restart_main = "ОСТАНОВЛЕН"
        restart_sub = "Ожидание запуска миссии"
        restart_ratio = 0.0
        r_color = (255, 75, 75, 255)
    elif next_restart_msk:
        delta_sec = max(0, int((next_restart_msk - now_msk).total_seconds()))
        tot_min = delta_sec // 60
        hh, mm = divmod(tot_min, 60)
        restart_main = f"{hh} ч. {mm:02d} мин." if hh > 0 else f"{mm} мин."
        exact_dt = next_restart_msk + timedelta(seconds=30)
        restart_sub = f"Перезагрузка в {exact_dt.strftime('%H:%M')} МСК"
        cycle_sec = max(600, int(deadline_minutes) * 60)
        restart_ratio = 1.0 - min(1.0, delta_sec / cycle_sec)
        r_color = (255, 184, 0, 255) if tot_min <= 15 else (0, 230, 155, 255)
    else:
        restart_main = "УТОЧНЯЕТСЯ"
        restart_sub = "Синхронизация цикла ADM"
        restart_ratio = 0.5
        r_color = (130, 160, 188, 255)

    draw.text((440, 152), restart_main, font=f_big_num, fill=(245, 250, 255, 255))
    _draw_segmented_bar(draw, 440, 208, 340, 16, restart_ratio, r_color, segments=16)
    draw.text((440, 234), restart_sub, font=f_small, fill=(160, 185, 208, 255))

    # ==================== 3. КАРТОЧКА КОНТРОЛЯ ТЕРРИТОРИРИЙ ====================
    _draw_panel(draw, (24, 280, 800, 496), accent=(255, 196, 54, 255))
    draw.text((44, 296), "КОНТРОЛЬ ТЕРРИТОРИЙ (3 ЗОНЫ)", font=f_label, fill=(255, 204, 77, 255))

    if territory_event and tw_status == "active":
        ev_badge = f"ЗАХВАТ: {territory_event['name']} (x3 ЗП)"
        ev_col = (255, 78, 56, 255)
    elif territory_event and tw_status in ("prepared", "announced"):
        st_hm = datetime.fromisoformat(str(territory_event["starts_at"])).strftime("%H:%M")
        ev_badge = f"БЛОК СНЯТ • СТАРТ В {st_hm} МСК"
        ev_col = (255, 184, 0, 255)
    elif scheduled_launch:
        ldt: datetime = scheduled_launch["launch_at"]
        ev_badge = f"ЗАПЛАНИРОВАНО: {ldt.strftime('%d.%m %H:%M')} МСК"
        ev_col = (0, 210, 255, 255)
    else:
        ev_badge = "ОСНОВАНИЯ ЗАКРЫТЫ БЛОКАМИ"
        ev_col = (140, 165, 190, 255)

    ev_badge = _truncate_text(draw, ev_badge, f_small, 390)
    eb_w = int(draw.textlength(ev_badge, font=f_small))
    draw.text((780 - eb_w, 296), ev_badge, font=f_small, fill=ev_col)

    row_y = 332
    if presets:
        for idx, p in enumerate(presets[:3], start=1):
            pid = int(p["id"])
            own = owners_by_pid.get(pid)
            is_active_zone = territory_event and int(territory_event.get("preset_id") or 0) == pid

            draw.rounded_rectangle((44, row_y, 780, row_y + 44), radius=8, fill=(20, 30, 41, 255))
            loc_label = _truncate_text(draw, f"{idx}. {p['name']}", f_row_bold, 310)
            draw.text((58, row_y + 12), loc_label, font=f_row_bold, fill=(235, 244, 252, 255))

            if is_active_zone and tw_status == "active":
                holder = territory_event.get("holder_group_name")
                right_txt = f"🔥 Флаг: «{holder}» (x3 ЗП)" if holder else "🔥 Идёт бой за флаг!"
                right_col = (255, 92, 72, 255)
            elif own:
                gname = str(own["group_name"])
                bpct = int(own.get("bonus_salary_pct") or 0)
                right_txt = f"👑 «{gname}» (+{bpct}% ЗП)" if bpct > 0 else f"👑 «{gname}»"
                right_col = (0, 230, 155, 255)
            else:
                right_txt = "🪨 Нейтральна (блок)"
                right_col = (145, 168, 190, 255)

            right_txt = _truncate_text(draw, right_txt, f_row_bold, 370)
            rw = int(draw.textlength(right_txt, font=f_row_bold))
            draw.text((766 - rw, row_y + 12), right_txt, font=f_row_bold, fill=right_col)
            row_y += 52
    else:
        draw.text((44, 344), "Территории для захвата пока не добавлены в админ-панели", font=f_row, fill=(145, 168, 190, 255))

    # ==================== 4. КАРТОЧКА РЕЖИМА РЕЙДОВ, СЕЗОНА И ВАЙПОВ ====================
    _draw_panel(draw, (24, 512, 800, 696), accent=(110, 165, 255, 255))
    draw.text((44, 528), "ОБСТАНОВКА В МИРЕ И РАСПИСАНИЕ", font=f_label, fill=(130, 175, 255, 255))

    rcfg = raid_cfg or {}
    rmode = rcfg.get("mode", "auto")
    rdays = [int(d) for d in rcfg.get("days", ())]
    sh, eh = int(rcfg.get("start_hour", 18)), int(rcfg.get("end_hour", 22))
    if raid_active:
        raid_str = f"💥 Рейд-тайм: ВКЛ (до {eh:02d}:00 МСК)" if rmode != "force_on" else "💥 Рейд-тайм: ВКЛ (ручной режим)"
        raid_col = (255, 92, 72, 255)
    else:
        sched_s = f"{format_days_list(rdays)} {sh:02d}:00–{eh:02d}:00" if (rmode == "auto" and rdays) else "расписание не задано"
        raid_str = f"🛡 Рейд-тайм: ВЫКЛ ({sched_s})"
        raid_col = (210, 226, 240, 255)
    draw.text((44, 562), _truncate_text(draw, raid_str, f_row, 730), font=f_row, fill=raid_col)

    scfg = season_cfg or {}
    cur_s = str(scfg.get("current_season", "summer"))
    s_meta = SEASON_META.get(cur_s, SEASON_META["summer"])
    nxt_meta = SEASON_META[get_next_season_key(cur_s)]
    spresets = scfg.get("presets") or {}
    cur_sp = spresets.get(cur_s) or {}
    t_part = f" ({int(cur_sp['temp_c']):+d}°C)" if "temp_c" in cur_sp else ""
    next_ts = int(scfg.get("next_switch_ts") or 0)
    if scfg.get("auto_switch", True) and next_ts > 0:
        dsec = max(0, next_ts - int(now_msk.timestamp()))
        dd, rem = divmod(dsec, 86400)
        hh = rem // 3600
        left_s = f"{dd} дн. {hh} ч." if dd > 0 else f"{hh} ч."
        season_str = f"🌍 Сезон: {s_meta['name']}{t_part} • до сезона «{nxt_meta['name']}»: {left_s}"
    else:
        season_str = f"🌍 Сезон: {s_meta['name']}{t_part} • далее: {nxt_meta['name']}"
    draw.text((44, 598), _truncate_text(draw, season_str, f_row, 730), font=f_row, fill=(210, 226, 240, 255))

    wcfg = wipe_cfg or {}
    w_parts: list[str] = []
    if wcfg.get("full_enabled") and int(wcfg.get("full_next_ts") or 0) > 0:
        w_parts.append(f"🔥 Вайп мира: {format_ts_msk(int(wcfg['full_next_ts']))}")
    if wcfg.get("car_enabled") and int(wcfg.get("car_next_ts") or 0) > 0:
        w_parts.append(f"🚗 Вайп авто: {format_ts_msk(int(wcfg['car_next_ts']))}")
    wipe_str = "  |  ".join(w_parts) if w_parts else "♻️ Плановые вайпы мира и авто: не назначены"
    draw.text((44, 634), _truncate_text(draw, wipe_str, f_row, 730), font=f_row, fill=(175, 200, 224, 255))

    # ==================== 5. ПРАВАЯ ПАНЕЛЬ: ТАКТИЧЕСКИЙ РАДАР ====================
    _draw_tactical_radar(
        canvas=canvas,
        draw=draw,
        box=(816, 108, 1256, 696),
        presets=presets,
        owners_by_pid=owners_by_pid,
        territory_event=territory_event,
        scheduled_launch=scheduled_launch,
        accent=accent,
    )

    out = BytesIO()
    canvas.convert("RGB").save(out, format="PNG", optimize=True)
    return out.getvalue()


def format_monitor_caption(
    server_data: dict[str, Any] | None,
    territory_event: dict[str, Any] | None = None,
    scheduled_launch: dict[str, Any] | None = None,
) -> str:
    """Короткая HTML-подпись под графической карточкой мониторинга."""
    now_str = datetime.now(MSK).strftime("%H:%M:%S МСК")
    if not server_data:
        return f"❌ <b>Сервер временно недоступен</b> • <i>Обновлено: {now_str}</i>"

    lines: list[str] = []
    if territory_event:
        st = str(territory_event.get("status") or "")
        name = str(territory_event.get("name") or "")
        if st == "active":
            holder = territory_event.get("holder_group_name")
            h_txt = f" • Флаг держит: <b>«{holder}»</b> (<code>x3 ЗП</code>)" if holder else " • Флаг ещё не поднят"
            lines.append(f"🔥 <b>Идёт захват:</b> {name}{h_txt}")
        elif st in ("prepared", "announced"):
            st_hm = datetime.fromisoformat(str(territory_event["starts_at"])).strftime("%H:%M")
            lines.append(f"📣 <b>Каменный блок снят:</b> {name} • старт в <code>{st_hm} МСК</code>")
    elif scheduled_launch:
        ldt: datetime = scheduled_launch["launch_at"]
        lines.append(
            f"🗓 <b>Следующая битва:</b> {scheduled_launch.get('preset_name')} — <code>{ldt.strftime('%d.%m в %H:%M МСК')}</code>"
        )

    lines.append(f"📡 <i>Телеметрия обновлена: {now_str}</i>")
    return "\n".join(lines)
