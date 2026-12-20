import hashlib
import math
import re
from typing import Any

# Паттерн времени в начале строки .ADM лога
ADM_TIME_PREFIX = re.compile(r"^\s*(?P<time>\d{2}:\d{2}:\d{2})(?:\s*\||$)")

# Паттерны для поиска ID и ника игрока в логах подключения (.ADM)
CONNECT_PATTERNS = [
    re.compile(r'Player\s+"(?P<nick>[^"]+)"\s*\(id=(?P<id>[^,\s)]+)'),
    re.compile(r'Player\s+"(?P<nick>[^"]+)"\s+is\s+connected\s*\(id=(?P<id>[^,\s)]+)'),
    re.compile(r'Player\s+"(?P<nick>[^"]+)"\s*\[id=(?P<id>[^,\s\]]+)'),
]

# Паттерн отключения игрока от сервера
DISCONNECT_PATTERN = re.compile(
    r'Player\s+"(?P<nick>[^"]+)"(?:\s*\(id=(?P<id>[^,\s)]+)[^)]*\))?\s+has\s+been\s+disconnected',
    re.IGNORECASE,
)

# Паттерн отключения игрока с координатами для гео-автобана за выход из игры в запретной зоне
DISCONNECT_POS_PATTERN = re.compile(
    r'^(?P<time>\d{2}:\d{2}:\d{2})\s*\|\s*Player\s+"(?P<nick>[^"]+)"'
    r'\s*\(id=(?P<id>[^,\s)]+)\s*,?\s*pos=<(?P<x>-?\d+(?:\.\d+)?)\s*,\s*(?P<z>-?\d+(?:\.\d+)?)\s*,\s*(?P<y>-?\d+(?:\.\d+)?)>\)'
    r'\s+has\s+been\s+disconnected\b',
    re.IGNORECASE,
)

# Паттерн координат игрока в .ADM (формат DayZ PS4: (id=XXXX= pos=<X, Z_север_юг, Y_высота>))
PLAYER_POS_PATTERN = re.compile(
    r'Player\s+"(?P<nick>[^"]+)"\s*\(id=(?P<id>[^,\s)]+)'
    r'(?:\s*,?\s*pos=<(?P<x>-?\d+(?:\.\d+)?)\s*,\s*(?P<z>-?\d+(?:\.\d+)?)\s*,\s*(?P<y>-?\d+(?:\.\d+)?)>)?\)',
    re.IGNORECASE,
)

# Паттерны для парсинга PvP-убийств в DayZ .ADM логах (с поддержкой + и / в Base64 ID)
KILL_PATTERN = re.compile(
    r'^(?P<time>\d{2}:\d{2}:\d{2})\s*\|\s*Player\s+"(?P<victim>[^"]+)"\s*\(DEAD\)'
    r'(?:\s*\(id=(?P<victim_id>[^,\s)]+)'
    r'(?:\s*,?\s*pos=<(?P<vx>-?\d+(?:\.\d+)?)\s*,\s*(?P<vz>-?\d+(?:\.\d+)?)\s*,\s*(?P<vy>-?\d+(?:\.\d+)?)>)?\))?'
    r'.*?killed\s+by\s+Player\s+"(?P<killer>[^"]+)"'
    r'(?:\s*\(id=(?P<killer_id>[^,\s)]+)'
    r'(?:\s*,?\s*pos=<(?P<kx>-?\d+(?:\.\d+)?)\s*,\s*(?P<kz>-?\d+(?:\.\d+)?)\s*,\s*(?P<ky>-?\d+(?:\.\d+)?)>)?\))?'
    r'(?:\s+with\s+(?P<weapon>.*?))?(?:\s+from\s+(?P<distance>\d+(?:\.\d+)?)\s*meters)?\s*$',
    re.IGNORECASE,
)

# Паттерн любой смерти игрока (зомби, падение, голод, суицид и т.д.)
ANY_DEATH_PATTERN = re.compile(
    r'^(?P<time>\d{2}:\d{2}:\d{2})\s*\|\s*Player\s+"(?P<victim>[^"]+)"\s*\(DEAD\)',
    re.IGNORECASE,
)

# Паттерн попаданий для определения хедшотов (с поддержкой [HP: ...] перед hit by)
HIT_PATTERN = re.compile(
    r'^(?P<time>\d{2}:\d{2}:\d{2})\s*\|\s*Player\s+"(?P<victim>[^"]+)"\s*\(id=[^)]+\)'
    r'(?:\s*\[[^\]]*\])?\s*'
    r'hit\s+by\s+Player\s+"(?P<attacker>[^"]+)"\s*\(id=[^)]+\)'
    r'.*?\binto\s+(?P<zone>[^(]+)\(',
    re.IGNORECASE,
)

# Паттерн добивания животного игроком в DayZ PS4 .ADM логах
ANIMAL_KILL_PATTERN = re.compile(
    r'^(?P<time>\d{2}:\d{2}:\d{2})\s*\|\s*(?P<animal_raw>Animal_[A-Za-z0-9_<>-]+)'
    r'(?:\s*\([^)]*\))?'
    r'(?:\s*\[HP:\s*(?P<hp_before>-?\d+(?:\.\d+)?)\])?\s*'
    r'(?:hit|killed)\s+by\s+Player\s+"(?P<killer>[^"]+)"'
    r'(?:\s*\(id=(?P<killer_id>[^,\s)]+)'
    r'(?:\s*,?\s*pos=<(?P<kx>-?\d+(?:\.\d+)?)\s*,\s*(?P<kz>-?\d+(?:\.\d+)?)\s*,\s*(?P<ky>-?\d+(?:\.\d+)?)>)?\))?'
    r'(?:.*?\binto\s+(?P<zone>[^(]+)\([^)]*\)\s+for\s+(?P<dmg>\d+(?:\.\d+)?)\s+damage)?',
    re.IGNORECASE,
)

# Паттерн постройки/установки объектов игроком (с поддержкой слитного ")Built" и "has built/placed/deployed")
BUILD_ACTION_PATTERN = re.compile(
    r'^(?P<time>\d{2}:\d{2}:\d{2})\s*\|\s*Player\s+"(?P<nick>[^"]+)"'
    r'\s*\(id=(?P<id>[^,\s)]+)\s*,?\s*pos=<(?P<x>-?\d+(?:\.\d+)?)\s*,\s*(?P<z>-?\d+(?:\.\d+)?)\s*,\s*(?P<y>-?\d+(?:\.\d+)?)>\)'
    r'\s*:?\s*(?:has\s+)?(?:placed|built|deployed)\s+(?P<item>.+?)\s*$',
    re.IGNORECASE,
)

# Паттерн разбора/демонтажа построек игроком (с поддержкой ")Dismantled" и "has dismantled/folded/unmounted")
DISMANTLE_ACTION_PATTERN = re.compile(
    r'^(?P<time>\d{2}:\d{2}:\d{2})\s*\|\s*Player\s+"(?P<nick>[^"]+)"'
    r'\s*\(id=(?P<id>[^,\s)]+)\s*,?\s*pos=<(?P<x>-?\d+(?:\.\d+)?)\s*,\s*(?P<z>-?\d+(?:\.\d+)?)\s*,\s*(?P<y>-?\d+(?:\.\d+)?)>\)'
    r'\s*:?\s*(?:has\s+)?(?:dismantled|folded|unmounted|packed|torn\s+down)\s+(?P<item>.+?)\s*$',
    re.IGNORECASE,
)

# Паттерн поднятия/опускания флага на флагштоке ("has raised Flag_... on TerritoryFlag at <X, Y, Z>")
FLAG_ACTION_PATTERN = re.compile(
    r'^(?P<time>\d{2}:\d{2}:\d{2})\s*\|\s*Player\s+"(?P<nick>[^"]+)"'
    r'\s*\(id=(?P<id>[^,\s)]+)\s*,?\s*pos=<(?P<x>-?\d+(?:\.\d+)?)\s*,\s*(?P<z>-?\d+(?:\.\d+)?)\s*,\s*(?P<y>-?\d+(?:\.\d+)?)>\)'
    r'\s*:?\s*(?:has\s+)?(?:raised|lowered|mounted|attached)\s+.*?(?:flag|territoryflag)'
    r'(?:.*?\bat\s*<(?P<fx>-?\d+(?:\.\d+)?)\s*,\s*(?P<fy>-?\d+(?:\.\d+)?)\s*,\s*(?P<fz>-?\d+(?:\.\d+)?)>)?.*$',
    re.IGNORECASE,
)
def line_hash(line: str) -> str:
    return hashlib.sha1(line.strip().encode("utf-8", errors="ignore")).hexdigest()


def parse_adm_seconds(time_or_line: str) -> int | None:
    """Извлекает количество секунд с начала суток из строки вида 'HH:MM:SS' или полной строки .ADM лога."""
    if not time_or_line:
        return None
    m = ADM_TIME_PREFIX.match(time_or_line)
    if not m:
        return None
    try:
        h, minute, sec = map(int, m.group("time").split(":"))
        if not (0 <= h <= 23 and 0 <= minute <= 59 and 0 <= sec <= 59):
            return None
        return h * 3600 + minute * 60 + sec
    except ValueError:
        return None


def adm_elapsed_seconds(older_time: str, newer_time: str) -> int | None:
    """Возвращает разницу в секундах от older_time до newer_time с учётом перехода через полночь."""
    s_old = parse_adm_seconds(older_time)
    s_new = parse_adm_seconds(newer_time)
    if s_old is None or s_new is None:
        return None
    diff = s_new - s_old
    if diff < -43200:
        diff += 86400
    return max(0, diff)


def is_within_seconds(t1: str, t2: str, max_diff: int = 3) -> bool:
    s1 = parse_adm_seconds(t1)
    s2 = parse_adm_seconds(t2)
    if s1 is None or s2 is None:
        return False
    diff = abs(s2 - s1)
    if diff > 43200:
        diff = 86400 - diff
    return diff <= max_diff


def calc_distance_2d(
    kx: str | None,
    kz: str | None,
    vx: str | None,
    vz: str | None,
) -> float:
    """Считает 2D-дистанцию на карте DayZ PS4 (горизонтальные оси X и Z; Y — это высота)."""
    if None in (kx, kz, vx, vz):
        return 0.0
    try:
        dx = float(kx) - float(vx)
        dz = float(kz) - float(vz)
        return round(math.hypot(dx, dz), 1)
    except (TypeError, ValueError):
        return 0.0


def extract_new_lines(lines: list[str], stop_at_hash: str | None) -> list[str]:
    """Возвращает только новые строки лога после строки с хэшем stop_at_hash."""
    if not stop_at_hash:
        return lines
    for idx in range(len(lines) - 1, -1, -1):
        if line_hash(lines[idx]) == stop_at_hash:
            return lines[idx + 1:]
    return lines


def parse_adm_kills_and_deaths(
    file_name: str,
    content: str,
    stop_at_hash: str | None = None,
) -> tuple[list[dict[str, Any]], str | None]:
    """
    Парсит один .ADM файл, возвращает список событий (pvp_kill, pve_death, animal_kill)
    в хронологическом порядке и хэш самой последней (нижней) непустой строки файла.
    """
    lines = [ln.strip() for ln in content.splitlines() if ln.strip()]
    if not lines:
        return [], None

    newest_hash = line_hash(lines[-1])
    new_lines = extract_new_lines(lines, stop_at_hash)

    events: list[dict[str, Any]] = []
    last_headshots: dict[tuple[str, str], str] = {}
    recent_pvp_deaths: dict[str, str] = {}
    recent_animal_kills: dict[str, str] = {}

    for line in new_lines:
        hit_match = HIT_PATTERN.match(line)
        if hit_match:
            zone = hit_match.group("zone").strip().lower()
            if "head" in zone or "brain" in zone:
                key = (
                    hit_match.group("attacker").strip().lower(),
                    hit_match.group("victim").strip().lower(),
                )
                last_headshots[key] = hit_match.group("time")
            continue

        animal_match = ANIMAL_KILL_PATTERN.match(line)
        if animal_match:
            ad = animal_match.groupdict()
            low_line = line.lower()

            is_dead_line = " killed by " in f" {low_line} " or "(dead)" in low_line
            hp_before = float(ad["hp_before"]) if ad.get("hp_before") is not None else None
            dmg = float(ad["dmg"]) if ad.get("dmg") is not None else None

            is_lethal_hit = (
                hp_before is not None
                and dmg is not None
                and (hp_before - dmg) <= 0.05
            )

            if is_dead_line or is_lethal_hit:
                raw_entity = ad["animal_raw"].strip()
                clean_classname = raw_entity.split("\x3c", 1)[0].strip()
                dedup_key = raw_entity.lower()

                prev_t = recent_animal_kills.get(dedup_key)
                if not (prev_t and is_within_seconds(prev_t, ad["time"], max_diff=2)):
                    recent_animal_kills[dedup_key] = ad["time"]
                    events.append({
                        "type": "animal_kill",
                        "file": file_name,
                        "time": ad["time"],
                        "killer": ad["killer"].strip(),
                        "killer_id": ad.get("killer_id"),
                        "animal_classname": clean_classname,
                        "kx": float(ad["kx"]) if ad.get("kx") is not None else None,
                        "kz": float(ad["kz"]) if ad.get("kz") is not None else None,
                    })
            continue
        match = KILL_PATTERN.match(line)
        if match:
            data = match.groupdict()
            weapon_raw = (data.get("weapon") or "").strip()
            weapon_clean = re.sub(r'\s*\([^)]*\)\s*$', '', weapon_raw).strip()
            if not weapon_clean:
                weapon_clean = "Неизвестно"

            dist_val = float(data["distance"]) if data.get("distance") else 0.0
            if dist_val <= 0:
                dist_val = calc_distance_2d(
                    data.get("kx"), data.get("kz"), data.get("vx"), data.get("vz")
                )

            pair_key = (data["killer"].strip().lower(), data["victim"].strip().lower())
            hs_time = last_headshots.pop(pair_key, None)
            is_headshot = bool(hs_time and is_within_seconds(hs_time, data["time"], max_diff=3))
            recent_pvp_deaths[data["victim"].strip().lower()] = data["time"]

            events.append({
                "type": "pvp_kill",
                "file": file_name,
                "time": data["time"],
                "killer": data["killer"],
                "killer_id": data.get("killer_id"),
                "victim": data["victim"],
                "victim_id": data.get("victim_id"),
                "weapon": weapon_clean,
                "distance": dist_val,
                "is_headshot": is_headshot,
                "kx": float(data["kx"]) if data.get("kx") is not None else None,
                "ky": float(data["ky"]) if data.get("ky") is not None else None,
                "kz": float(data["kz"]) if data.get("kz") is not None else None,
                "vx": float(data["vx"]) if data.get("vx") is not None else None,
                "vy": float(data["vy"]) if data.get("vy") is not None else None,
                "vz": float(data["vz"]) if data.get("vz") is not None else None,
            })
            continue

        death_match = ANY_DEATH_PATTERN.match(line)
        if death_match:
            victim_nick = death_match.group("victim")
            prev_pvp_time = recent_pvp_deaths.get(victim_nick.strip().lower())
            if prev_pvp_time and is_within_seconds(prev_pvp_time, death_match.group("time"), max_diff=3):
                continue
            events.append({
                "type": "pve_death",
                "file": file_name,
                "time": death_match.group("time"),
                "victim": victim_nick,
            })

    return events, newest_hash


def parse_adm_autoban_events(
    file_name: str,
    content: str,
    stop_at_hash: str | None = None,
) -> tuple[list[dict[str, Any]], str | None]:
    """Парсит события постройки, разбора, поднятия флага, PvP-убийств, выхода из игры и входа/онлайна игроков."""
    lines = [ln.strip() for ln in content.splitlines() if ln.strip()]
    if not lines:
        return [], None

    newest_hash = line_hash(lines[-1])
    new_lines = extract_new_lines(lines, stop_at_hash)

    events: list[dict[str, Any]] = []
    for line in new_lines:
        build_m = BUILD_ACTION_PATTERN.match(line)
        if build_m:
            d = build_m.groupdict()
            events.append({
                "type": "build",
                "file": file_name,
                "time": d["time"],
                "nick": d["nick"],
                "player_id": d["id"],
                "x": float(d["x"]),
                "y": float(d["y"]),
                "z": float(d["z"]),
                "item": d["item"].strip(),
            })
            continue

        dismantle_m = DISMANTLE_ACTION_PATTERN.match(line)
        if dismantle_m:
            d = dismantle_m.groupdict()
            events.append({
                "type": "dismantle",
                "file": file_name,
                "time": d["time"],
                "nick": d["nick"],
                "player_id": d["id"],
                "x": float(d["x"]),
                "y": float(d["y"]),
                "z": float(d["z"]),
                "item": d["item"].strip(),
            })
            continue

        flag_m = FLAG_ACTION_PATTERN.match(line)
        if flag_m:
            d = flag_m.groupdict()
            flag_x = float(d["fx"]) if d.get("fx") is not None else float(d["x"])
            flag_z = float(d["fz"]) if d.get("fz") is not None else float(d["z"])
            flag_y = float(d["fy"]) if d.get("fy") is not None else float(d["y"])
            events.append({
                "type": "flag_raise",
                "file": file_name,
                "time": d["time"],
                "nick": d["nick"],
                "player_id": d["id"],
                "x": flag_x,
                "y": flag_y,
                "z": flag_z,
            })
            continue

        kill_m = KILL_PATTERN.match(line)
        if kill_m:
            d = kill_m.groupdict()
            has_killer = d.get("kx") is not None and d.get("kz") is not None
            has_victim = d.get("vx") is not None and d.get("vz") is not None
            if has_killer or has_victim:
                events.append({
                    "type": "kill",
                    "file": file_name,
                    "time": d["time"],
                    "killer": d["killer"],
                    "killer_id": d.get("killer_id"),
                    "victim": d["victim"],
                    "kx": float(d["kx"]) if d.get("kx") is not None else None,
                    "ky": float(d["ky"]) if d.get("ky") is not None else None,
                    "kz": float(d["kz"]) if d.get("kz") is not None else None,
                    "vx": float(d["vx"]) if d.get("vx") is not None else None,
                    "vy": float(d["vy"]) if d.get("vy") is not None else None,
                    "vz": float(d["vz"]) if d.get("vz") is not None else None,
                })
            continue

        disc_m = DISCONNECT_POS_PATTERN.match(line)
        if disc_m:
            d = disc_m.groupdict()
            events.append({
                "type": "logout",
                "file": file_name,
                "time": d["time"],
                "nick": d["nick"],
                "player_id": d["id"],
                "x": float(d["x"]),
                "y": float(d["y"]),
                "z": float(d["z"]),
            })
            continue

        if "disconnected" not in line.lower():
            pos_m = PLAYER_POS_PATTERN.search(line)
            if pos_m:
                events.append({
                    "type": "login",
                    "file": file_name,
                    "nick": pos_m.group("nick"),
                })
                continue

            for pat in CONNECT_PATTERNS:
                conn_m = pat.search(line)
                if conn_m:
                    events.append({
                        "type": "login",
                        "file": file_name,
                        "nick": conn_m.group("nick"),
                    })
                    break

    return events, newest_hash
