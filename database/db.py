import contextlib
import logging
import math
import os
import time
from datetime import datetime, timedelta, timezone

import aiosqlite

logger = logging.getLogger(__name__)
MSK_TZ = timezone(timedelta(hours=3))

# Значения экономики и настроек систем по умолчанию (можно менять в админ-панели бота)
DEFAULT_ECONOMY_CONFIG: dict[str, int] = {
    "eco_start_bonus": 100,                      # Стартовый баланс при регистрации
    "eco_online_reward": 15,                     # Награда за интервал онлайна
    "eco_daily_bonus": 50,                       # Ежедневный бонус раз в сутки (по МСК)
    "eco_death_penalty": 25,                     # Штраф за любую смерть
    "eco_debt_floor": -300,                      # Максимальный уход в минус
    "eco_kill_tier1": 40,                        # Обычный выживший (серия 0-2)
    "eco_kill_tier2": 75,                        # Опытный боец (серия 3-5 или Топ 11-20)
    "eco_kill_tier3": 120,                       # Ветеран (серия 6-9 или Топ 4-10)
    "eco_kill_tier4": 200,                       # Цель №1 (серия 10+ или Топ 1-3)
    "eco_kill_cooldown_hrs": 3,                  # Защита от фарма одного игрока (часов)

    # Настройки Опасных зон (Кровавый час)
    "eco_hotzone_enabled": 1,                    # Автозапуск (1 = вкл, 0 = выкл)
    "eco_hotzone_salary_mult": 3,                # Множитель онлайна внутри зоны (x3)
    "eco_hotzone_kill_mult": 2,                  # Множитель награды за убийство в зоне (x2)
    "eco_hotzone_duration_min": 60,              # Длительность ивента в минутах
    "eco_hotzone_announce_min": 15,              # За сколько минут предупреждать до старта
    "eco_hotzone_min_online": 0,                 # Мин. онлайн на сервере для старта (0 = любой)

    # Настройки группировок (кланов) и единой охранной системы базы
    "eco_group_create_cost": 0,                  # Стоимость создания клана (0 = бесплатно)
    "eco_group_max_members": 10,                 # Лимит бойцов в клане по умолчанию
    "eco_group_sec_enabled": 1,                  # Единая охрана клановых баз: 1 = вкл, 0 = выкл
    "eco_group_sec_alarm_on": 1,                 # Модуль сигнализации (чужак в радиусе): 1/0
    "eco_group_sec_antilog_on": 1,               # Модуль защиты от выхода (15 мин): 1/0
    "eco_group_sec_dismantle_on": 1,             # Модуль автобана за разбор базы: 1/0
    "eco_group_sec_disable_dismantle_on_raid": 1,# Отключать автобан за разбор во время рейд-тайма: 1/0
    "eco_group_sec_setup_cost": 3000,            # Единая цена подключения охраны (монет)
    "eco_group_sec_extend_cost": 2500,           # Единая цена продления охраны (монет)
    "eco_group_sec_hours": 168,                  # Срок действия подписки в часах (168 ч = 7 дней)
    "eco_group_sec_radius": 100,                 # Радиус охраны базы (метров)
    "eco_group_sec_return_min": 15,              # Время на возврат при выходе (минут)
    "eco_group_sec_cooldown_sec": 300,           # Кулдаун тревоги сигнализации (секунд)
    "eco_group_sec_ban_hours": 0,                # Срок бана нарушителей в часах (0 = перманентно)
    "eco_group_sec_warmup_min": 15,              # Прогрев после поднятия флага (минут)
    "eco_group_sec_min_clan_dist": 250,          # Мин. дистанция до охраны другого клана (метров)
    "eco_group_sec_min_zone_dist": 300,          # Мин. дистанция до запретных/опасных зон сервера (метров)
    "eco_group_sec_max_allies": 5,               # Макс. записей в белом списке союзников
}
DEFAULT_HOTZONE_PRESETS: list[tuple[str, float, float, float]] = [
    ("Северо-Западный Аэродром (СЗ)", 4550.0, 10250.0, 600.0),
    ("Тисы (Военная база)", 1650.0, 14150.0, 500.0),
    ("Зеленогорск (Военка)", 2750.0, 5300.0, 450.0),
    ("Старый Собор", 6050.0, 7750.0, 400.0),
    ("Военная база Павлово", 2150.0, 3350.0, 400.0),
    ("Выбор / Кабанино", 5300.0, 8600.0, 400.0),
]

DEFAULT_SHOP_CATEGORIES: list[tuple[str, str, int]] = [
    ("weapon", "🔫 Оружие", 10),
    ("ammo", "🧨 Патроны", 20),
    ("medical", "💊 Медицина", 30),
    ("food", "🥫 Еда", 40),
    ("resources", "🪵 Ресурсы", 50),
    ("gear", "🎒 Снаряжение", 60),
]

SCHEMA = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS group_flags (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    photo_file_id TEXT
);

CREATE TABLE IF NOT EXISTS groups (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    tag TEXT NOT NULL UNIQUE COLLATE NOCASE,
    description TEXT DEFAULT '',
    leader_id INTEGER NOT NULL,
    flag_name TEXT DEFAULT 'Без флага',
    max_members INTEGER,
    topic_message_id INTEGER,
    topic_has_photo INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS group_alarms (
    group_id INTEGER PRIMARY KEY REFERENCES groups(id) ON DELETE CASCADE,
    x REAL NOT NULL,
    z REAL NOT NULL,
    radius REAL NOT NULL DEFAULT 100.0,
    is_enabled INTEGER NOT NULL DEFAULT 1,
    activates_at TEXT,
    expires_at TEXT,
    reminded_24h INTEGER NOT NULL DEFAULT 0,
    reminded_2h INTEGER NOT NULL DEFAULT 0,
    last_triggered_at TEXT
);

CREATE TABLE IF NOT EXISTS pending_base_security (
    group_id INTEGER PRIMARY KEY REFERENCES groups(id) ON DELETE CASCADE,
    leader_user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    leader_telegram_id INTEGER NOT NULL,
    leader_nick TEXT NOT NULL COLLATE NOCASE,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS group_alarm_allies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id INTEGER NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
    ally_type TEXT NOT NULL,
    ally_target_id INTEGER NOT NULL,
    ally_label TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(group_id, ally_type, ally_target_id)
);

CREATE TABLE IF NOT EXISTS group_alarm_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id INTEGER NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
    intruder_nick TEXT NOT NULL,
    event_type TEXT NOT NULL,
    details TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    telegram_id INTEGER NOT NULL UNIQUE,
    game_nick TEXT NOT NULL UNIQUE COLLATE NOCASE,
    role TEXT NOT NULL DEFAULT 'player',
    group_id INTEGER REFERENCES groups(id) ON DELETE SET NULL,
    balance INTEGER NOT NULL DEFAULT 0,
    kills INTEGER NOT NULL DEFAULT 0,
    deaths INTEGER NOT NULL DEFAULT 0,
    headshots INTEGER NOT NULL DEFAULT 0,
    max_kill_distance REAL NOT NULL DEFAULT 0,
    killstreak INTEGER NOT NULL DEFAULT 0,
    last_daily_bonus TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS shop_categories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    slug TEXT NOT NULL UNIQUE COLLATE NOCASE,
    title TEXT NOT NULL,
    sort_order INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS shop_subcategories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    category TEXT NOT NULL,
    name TEXT NOT NULL,
    UNIQUE(category, name)
);

CREATE TABLE IF NOT EXISTS shop_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    category TEXT NOT NULL,
    subcategory_id INTEGER REFERENCES shop_subcategories(id) ON DELETE SET NULL,
    display_name TEXT NOT NULL,
    game_classname TEXT NOT NULL,
    price INTEGER NOT NULL CHECK(price >= 0),
    photo_file_id TEXT
);

CREATE TABLE IF NOT EXISTS shop_orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    telegram_id INTEGER NOT NULL,
    items_summary TEXT NOT NULL,
    x REAL NOT NULL,
    z REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS transactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sender_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    receiver_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    amount INTEGER NOT NULL,
    kind TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS tickets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    category TEXT NOT NULL DEFAULT 'other',
    status TEXT NOT NULL DEFAULT 'open',
    admin_card_message_id INTEGER,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    closed_at TEXT
);

CREATE TABLE IF NOT EXISTS ticket_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket_id INTEGER NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
    sender_id INTEGER NOT NULL,
    sender_role TEXT NOT NULL DEFAULT 'user',
    body TEXT NOT NULL,
    media_type TEXT,
    media_file_id TEXT,
    admin_message_id INTEGER,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS pvp_kills (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    killer_nick TEXT NOT NULL,
    victim_nick TEXT NOT NULL,
    weapon TEXT,
    distance REAL NOT NULL DEFAULT 0,
    is_headshot INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);


CREATE TABLE IF NOT EXISTS autoban_zones (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    x REAL NOT NULL,
    z REAL NOT NULL,
    radius REAL NOT NULL CHECK(radius > 0),
    reason TEXT NOT NULL DEFAULT '',
    ban_hours INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS autoban_logout_warnings (
    game_nick TEXT PRIMARY KEY COLLATE NOCASE,
    zone_name TEXT NOT NULL,
    x REAL NOT NULL,
    z REAL NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS temp_bans (
    game_nick TEXT PRIMARY KEY COLLATE NOCASE,
    reason TEXT NOT NULL DEFAULT '',
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS hotzone_presets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    x REAL NOT NULL,
    z REAL NOT NULL,
    radius REAL NOT NULL CHECK(radius > 0),
    is_enabled INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS hotzone_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    preset_id INTEGER NOT NULL REFERENCES hotzone_presets(id) ON DELETE CASCADE,
    status TEXT NOT NULL DEFAULT 'announced',
    salary_mult REAL NOT NULL DEFAULT 3.0,
    kill_mult REAL NOT NULL DEFAULT 2.0,
    starts_at TEXT NOT NULL,
    ends_at TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS known_players (
    short_id TEXT PRIMARY KEY COLLATE NOCASE,
    full_id TEXT,
    game_nick TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS pending_registrations (
    telegram_id INTEGER PRIMARY KEY,
    short_id TEXT NOT NULL COLLATE NOCASE,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_pvp_kills_created_at ON pvp_kills(created_at);
CREATE INDEX IF NOT EXISTS idx_pvp_kills_pair ON pvp_kills(killer_nick, victim_nick, created_at);
CREATE INDEX IF NOT EXISTS idx_shop_orders_status ON shop_orders(status);
CREATE INDEX IF NOT EXISTS idx_hotzone_events_status ON hotzone_events(status);
CREATE INDEX IF NOT EXISTS idx_pending_reg_short_id ON pending_registrations(short_id);
CREATE INDEX IF NOT EXISTS idx_tickets_user_status ON tickets(user_id, status);
CREATE INDEX IF NOT EXISTS idx_ticket_messages_admin_msg ON ticket_messages(admin_message_id);
CREATE INDEX IF NOT EXISTS idx_group_alarm_logs_gid ON group_alarm_logs(group_id, id);
"""


class Database:
    def __init__(self, path: str):
        self.path = path
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)

    @contextlib.asynccontextmanager
    async def connect(self):
        conn = await aiosqlite.connect(self.path, timeout=30.0)
        conn.row_factory = aiosqlite.Row
        await conn.execute("PRAGMA foreign_keys = ON;")
        await conn.execute("PRAGMA busy_timeout = 15000;")
        try:
            yield conn
        finally:
            await conn.close()
    async def init(self) -> None:
        async with self.connect() as db:
            await db.executescript(SCHEMA)
            await self._migrate_legacy_tables(db)

            for key, default_val in DEFAULT_ECONOMY_CONFIG.items():
                await db.execute(
                    "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                    (key, str(default_val)),
                )

            cur_c = await db.execute("SELECT COUNT(*) AS cnt FROM shop_categories")
            row_c = await cur_c.fetchone()
            if row_c and int(row_c["cnt"]) == 0:
                await db.executemany(
                    "INSERT OR IGNORE INTO shop_categories (slug, title, sort_order) VALUES (?, ?, ?)",
                    DEFAULT_SHOP_CATEGORIES,
                )

            cur = await db.execute("SELECT COUNT(*) AS cnt FROM hotzone_presets")
            row = await cur.fetchone()
            if row and int(row["cnt"]) == 0:
                await db.executemany(
                    "INSERT INTO hotzone_presets (name, x, z, radius, is_enabled) VALUES (?, ?, ?, ?, 1)",
                    DEFAULT_HOTZONE_PRESETS,
                )

            cur_f = await db.execute("SELECT COUNT(*) AS cnt FROM group_flags")
            row_f = await cur_f.fetchone()
            if row_f and int(row_f["cnt"]) == 0:
                default_flags = ["Красный", "Синий", "Зелёный", "Жёлтый", "Чёрный", "Белый"]
                await db.executemany(
                    "INSERT OR IGNORE INTO group_flags (name, photo_file_id) VALUES (?, NULL)",
                    [(name,) for name in default_flags],
                )

            await db.commit()

    async def _migrate_legacy_tables(self, db: aiosqlite.Connection) -> None:
        """Мягкое обновление старых таблиц без потери данных."""
        async def _get_columns(table: str) -> set[str]:
            cur = await db.execute(f"PRAGMA table_info({table})")
            rows = await cur.fetchall()
            return {r["name"] for r in rows}

        user_cols = await _get_columns("users")
        if "headshots" not in user_cols:
            await db.execute("ALTER TABLE users ADD COLUMN headshots INTEGER NOT NULL DEFAULT 0")
        if "max_kill_distance" not in user_cols:
            await db.execute("ALTER TABLE users ADD COLUMN max_kill_distance REAL NOT NULL DEFAULT 0")
        if "killstreak" not in user_cols:
            await db.execute("ALTER TABLE users ADD COLUMN killstreak INTEGER NOT NULL DEFAULT 0")
        if "last_daily_bonus" not in user_cols:
            await db.execute("ALTER TABLE users ADD COLUMN last_daily_bonus TEXT")

        group_cols = await _get_columns("groups")
        if "flag_name" not in group_cols:
            await db.execute("ALTER TABLE groups ADD COLUMN flag_name TEXT DEFAULT 'Без флага'")
        if "max_members" not in group_cols:
            await db.execute("ALTER TABLE groups ADD COLUMN max_members INTEGER")
        if "topic_message_id" not in group_cols:
            await db.execute("ALTER TABLE groups ADD COLUMN topic_message_id INTEGER")
        if "topic_has_photo" not in group_cols:
            await db.execute("ALTER TABLE groups ADD COLUMN topic_has_photo INTEGER NOT NULL DEFAULT 0")
        if "updated_at" not in group_cols:
            await db.execute("ALTER TABLE groups ADD COLUMN updated_at TEXT")
            await db.execute("UPDATE groups SET updated_at = created_at WHERE updated_at IS NULL")

        await db.execute(
            """CREATE TABLE IF NOT EXISTS group_alarms (
                   group_id INTEGER PRIMARY KEY REFERENCES groups(id) ON DELETE CASCADE,
                   x REAL NOT NULL,
                   z REAL NOT NULL,
                   radius REAL NOT NULL DEFAULT 100.0,
                   is_enabled INTEGER NOT NULL DEFAULT 1,
                   activates_at TEXT,
                   expires_at TEXT,
                   reminded_24h INTEGER NOT NULL DEFAULT 0,
                   reminded_2h INTEGER NOT NULL DEFAULT 0,
                   last_triggered_at TEXT
               )"""
        )

        alarm_cols = await _get_columns("group_alarms")
        if "activates_at" not in alarm_cols:
            await db.execute("ALTER TABLE group_alarms ADD COLUMN activates_at TEXT")
        if "expires_at" not in alarm_cols:
            await db.execute("ALTER TABLE group_alarms ADD COLUMN expires_at TEXT")
        if "reminded_24h" not in alarm_cols:
            await db.execute("ALTER TABLE group_alarms ADD COLUMN reminded_24h INTEGER NOT NULL DEFAULT 0")
        if "reminded_2h" not in alarm_cols:
            await db.execute("ALTER TABLE group_alarms ADD COLUMN reminded_2h INTEGER NOT NULL DEFAULT 0")

        await db.execute(
            """CREATE TABLE IF NOT EXISTS pending_base_security (
                   group_id INTEGER PRIMARY KEY REFERENCES groups(id) ON DELETE CASCADE,
                   leader_user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                   leader_telegram_id INTEGER NOT NULL,
                   leader_nick TEXT NOT NULL COLLATE NOCASE,
                   created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
               )"""
        )

        await db.execute(
            """CREATE TABLE IF NOT EXISTS group_alarm_allies (
                   id INTEGER PRIMARY KEY AUTOINCREMENT,
                   group_id INTEGER NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
                   ally_type TEXT NOT NULL,
                   ally_target_id INTEGER NOT NULL,
                   ally_label TEXT NOT NULL,
                   created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                   UNIQUE(group_id, ally_type, ally_target_id)
               )"""
        )

        await db.execute(
            """CREATE TABLE IF NOT EXISTS group_alarm_logs (
                   id INTEGER PRIMARY KEY AUTOINCREMENT,
                   group_id INTEGER NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
                   intruder_nick TEXT NOT NULL,
                   event_type TEXT NOT NULL,
                   details TEXT NOT NULL DEFAULT '',
                   created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
               )"""
        )

        await db.execute(
            """CREATE TABLE IF NOT EXISTS temp_bans (
                   game_nick TEXT PRIMARY KEY COLLATE NOCASE,
                   reason TEXT NOT NULL DEFAULT '',
                   expires_at TEXT NOT NULL,
                   created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
               )"""
        )

        item_cols = await _get_columns("shop_items")
        if "subcategory_id" not in item_cols:
            await db.execute(
                "ALTER TABLE shop_items ADD COLUMN subcategory_id INTEGER REFERENCES shop_subcategories(id) ON DELETE SET NULL"
            )
        if "photo_file_id" not in item_cols:
            await db.execute("ALTER TABLE shop_items ADD COLUMN photo_file_id TEXT")

        zone_cols = await _get_columns("autoban_zones")
        if "reason" not in zone_cols:
            await db.execute("ALTER TABLE autoban_zones ADD COLUMN reason TEXT NOT NULL DEFAULT ''")
        if "ban_hours" not in zone_cols:
            await db.execute("ALTER TABLE autoban_zones ADD COLUMN ban_hours INTEGER NOT NULL DEFAULT 0")
            if "ban_days" in zone_cols:
                await db.execute("UPDATE autoban_zones SET ban_hours = ban_days * 24 WHERE ban_days > 0")

        ticket_cols = await _get_columns("tickets")
        if "category" not in ticket_cols:
            await db.execute("ALTER TABLE tickets ADD COLUMN category TEXT NOT NULL DEFAULT 'other'")
        if "admin_card_message_id" not in ticket_cols:
            await db.execute("ALTER TABLE tickets ADD COLUMN admin_card_message_id INTEGER")
        if "updated_at" not in ticket_cols:
            await db.execute("ALTER TABLE tickets ADD COLUMN updated_at TEXT")
            await db.execute("UPDATE tickets SET updated_at = created_at WHERE updated_at IS NULL")
        if "closed_at" not in ticket_cols:
            await db.execute("ALTER TABLE tickets ADD COLUMN closed_at TEXT")

        tmsg_cols = await _get_columns("ticket_messages")
        if "sender_role" not in tmsg_cols:
            await db.execute("ALTER TABLE ticket_messages ADD COLUMN sender_role TEXT NOT NULL DEFAULT 'user'")
        if "media_type" not in tmsg_cols:
            await db.execute("ALTER TABLE ticket_messages ADD COLUMN media_type TEXT")
        if "media_file_id" not in tmsg_cols:
            await db.execute("ALTER TABLE ticket_messages ADD COLUMN media_file_id TEXT")
    async def execute(self, query: str, params: tuple = ()) -> int:
        async with self.connect() as db:
            cursor = await db.execute(query, params)
            await db.commit()
            return cursor.lastrowid or 0

    async def fetchone(self, query: str, params: tuple = ()) -> aiosqlite.Row | None:
        async with self.connect() as db:
            cursor = await db.execute(query, params)
            return await cursor.fetchone()

    async def fetchall(self, query: str, params: tuple = ()) -> list[aiosqlite.Row]:
        async with self.connect() as db:
            cursor = await db.execute(query, params)
            return await cursor.fetchall()

    # ==================== НАСТРОЙКИ И КОНФИГ ЭКОНОМИКИ ====================

    async def get_setting(self, key: str) -> str | None:
        row = await self.fetchone("SELECT value FROM settings WHERE key = ?", (key,))
        return str(row["value"]) if row else None

    async def set_setting(self, key: str, value: str) -> None:
        await self.execute(
            """INSERT INTO settings (key, value) VALUES (?, ?)
               ON CONFLICT(key) DO UPDATE SET value = excluded.value""",
            (key, str(value)),
        )

    async def get_economy_config(self) -> dict[str, int]:
        cfg = dict(DEFAULT_ECONOMY_CONFIG)
        rows = await self.fetchall("SELECT key, value FROM settings WHERE key LIKE 'eco_%'")
        for r in rows:
            k = str(r["key"])
            try:
                cfg[k] = int(r["value"])
            except (TypeError, ValueError):
                pass
        return cfg

    async def get_hotzone_hours(self) -> list[int]:
        raw = await self.get_setting("hotzone_prime_hours")
        if not raw:
            return [19]
        hours: list[int] = []
        for part in raw.split(","):
            part = part.strip()
            if part.isdigit():
                val = int(part)
                if 0 <= val <= 23:
                    hours.append(val)
        return sorted(set(hours)) or [19]

    async def set_hotzone_hours(self, hours: list[int]) -> None:
        clean = sorted({int(h) for h in hours if 0 <= int(h) <= 23})
        if not clean:
            clean = [19]
        await self.set_setting("hotzone_prime_hours", ",".join(str(h) for h in clean))

    # ==================== ПОЛЬЗОВАТЕЛИ И КЭШ РЕГИСТРАЦИИ ====================

    async def get_user(self, telegram_id: int) -> aiosqlite.Row | None:
        return await self.fetchone("SELECT * FROM users WHERE telegram_id = ?", (telegram_id,))

    async def get_user_by_nick(self, game_nick: str) -> aiosqlite.Row | None:
        return await self.fetchone(
            "SELECT * FROM users WHERE game_nick = ? COLLATE NOCASE",
            (game_nick.strip(),),
        )

    async def create_user(self, telegram_id: int, game_nick: str, role: str = "player") -> int:
        eco = await self.get_economy_config()
        start_bonus = int(eco.get("eco_start_bonus", DEFAULT_ECONOMY_CONFIG["eco_start_bonus"]))
        async with self.connect() as db:
            await db.execute("BEGIN IMMEDIATE")
            try:
                cur = await db.execute(
                    "INSERT INTO users (telegram_id, game_nick, role, balance) VALUES (?, ?, ?, ?)",
                    (telegram_id, game_nick.strip(), role, start_bonus),
                )
                uid = int(cur.lastrowid or 0)
                if start_bonus > 0:
                    await db.execute(
                        "INSERT INTO transactions (sender_id, receiver_id, amount, kind) VALUES (NULL, ?, ?, 'start_bonus')",
                        (uid, start_bonus),
                    )
                await db.commit()
                return uid
            except Exception:
                await db.rollback()
                raise

    async def cache_known_player(self, full_id: str, game_nick: str) -> None:
        if not full_id or len(full_id) < 8 or not game_nick:
            return
        short_id = full_id.strip()[-8:].lower()
        await self.execute(
            """
            INSERT INTO known_players (short_id, full_id, game_nick, updated_at)
            VALUES (?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(short_id) DO UPDATE SET
                full_id = excluded.full_id,
                game_nick = excluded.game_nick,
                updated_at = CURRENT_TIMESTAMP
            """,
            (short_id, full_id.strip(), game_nick.strip()),
        )

    async def cache_known_players_batch(self, players: list[tuple[str, str]]) -> None:
        """Пакетно сохраняет/обновляет игроков из логов в локальный кэш."""
        rows_to_insert = []
        for full_id, game_nick in players:
            if not full_id or len(full_id) < 8 or not game_nick:
                continue
            short_id = full_id.strip()[-8:].lower()
            rows_to_insert.append((short_id, full_id.strip(), game_nick.strip()))

        if not rows_to_insert:
            return

        async with self.connect() as db:
            await db.executemany(
                """
                INSERT INTO known_players (short_id, full_id, game_nick, updated_at)
                VALUES (?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(short_id) DO UPDATE SET
                    full_id = excluded.full_id,
                    game_nick = excluded.game_nick,
                    updated_at = CURRENT_TIMESTAMP
                """,
                rows_to_insert,
            )
            await db.commit()
    async def get_cached_player_by_short_id(self, short_id: str) -> tuple[str, str] | None:
        """Возвращает (game_nick, full_id) из локального кэша БД."""
        row = await self.fetchone(
            "SELECT game_nick, full_id FROM known_players WHERE short_id = ?",
            (short_id.strip().lower(),),
        )
        return (str(row["game_nick"]), str(row["full_id"])) if row else None

    async def get_known_player_full_id_by_nick(self, game_nick: str) -> str | None:
        """Возвращает сохранённый 44-символьный Bohemia/PSN ID игрока из кэша known_players."""
        row = await self.fetchone(
            """SELECT full_id FROM known_players
               WHERE game_nick = ? COLLATE NOCASE AND full_id IS NOT NULL AND full_id != ''
               ORDER BY updated_at DESC LIMIT 1""",
            (game_nick.strip(),),
        )
        return str(row["full_id"]).strip() if row else None

    async def get_known_player_nick_by_full_id(self, full_id: str) -> str | None:
        """Возвращает игровой ник по 44-символьному Bohemia/PSN ID из кэша known_players."""
        row = await self.fetchone(
            """SELECT game_nick FROM known_players
               WHERE full_id = ? COLLATE NOCASE LIMIT 1""",
            (full_id.strip(),),
        )
        return str(row["game_nick"]).strip() if row else None

    async def add_pending_registration(self, telegram_id: int, short_id: str) -> None:
        """Ставит заявку игрока в очередь ожидания обновления логов."""
        await self.execute(
            """
            INSERT INTO pending_registrations (telegram_id, short_id, created_at)
            VALUES (?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(telegram_id) DO UPDATE SET
                short_id = excluded.short_id,
                created_at = CURRENT_TIMESTAMP
            """,
            (telegram_id, short_id.strip().lower()),
        )

    async def get_all_pending_registrations(self) -> list[aiosqlite.Row]:
        """Возвращает все активные заявки в очереди ожидания."""
        return await self.fetchall("SELECT telegram_id, short_id FROM pending_registrations")

    async def remove_pending_registration(self, telegram_id: int) -> None:
        """Удаляет заявку из очереди после завершения или отмены."""
        await self.execute(
            "DELETE FROM pending_registrations WHERE telegram_id = ?",
            (telegram_id,),
        )

    async def cleanup_expired_pending_registrations(self, hours: int = 24) -> None:
        """Удаляет просроченные заявки на регистрацию старше N часов."""
        await self.execute(
            "DELETE FROM pending_registrations WHERE created_at <= datetime('now', ?)",
            (f"-{int(hours)} hours",),
        )

    async def wipe_all_players_data(self) -> tuple[int, int]:
        """Обнуляет статистику, серию киллов, историю убийств и сбрасывает баланс игроков до стартового."""
        eco = await self.get_economy_config()
        start_bonus = int(eco.get("eco_start_bonus", DEFAULT_ECONOMY_CONFIG["eco_start_bonus"]))

        async with self.connect() as db:
            await db.execute("BEGIN IMMEDIATE")
            try:
                cur = await db.execute(
                    """UPDATE users
                       SET balance = ?,
                           kills = 0,
                           deaths = 0,
                           headshots = 0,
                           max_kill_distance = 0,
                           killstreak = 0,
                           last_daily_bonus = NULL""",
                    (start_bonus,),
                )
                affected = cur.rowcount or 0
                await db.execute("DELETE FROM pvp_kills")
                await db.execute("DELETE FROM autoban_logout_warnings")
                await db.commit()
                return affected, start_bonus
            except Exception:
                await db.rollback()
                raise

    # ==================== ЭКОНОМИКА И ТРАНЗАКЦИИ ====================

    async def claim_daily_bonus(self, telegram_id: int) -> tuple[bool, str]:
        eco = await self.get_economy_config()
        bonus = int(eco.get("eco_daily_bonus", DEFAULT_ECONOMY_CONFIG["eco_daily_bonus"]))
        today_str = datetime.now(MSK_TZ).strftime("%Y-%m-%d")

        async with self.connect() as db:
            await db.execute("BEGIN IMMEDIATE")
            try:
                cur = await db.execute(
                    "SELECT id, last_daily_bonus FROM users WHERE telegram_id = ?",
                    (telegram_id,),
                )
                user = await cur.fetchone()
                if not user:
                    await db.rollback()
                    return False, "Пользователь не найден."

                if str(user["last_daily_bonus"] or "") == today_str:
                    await db.rollback()
                    return False, "Вы уже забирали ежедневный бонус сегодня! Возвращайтесь завтра."

                await db.execute(
                    "UPDATE users SET balance = balance + ?, last_daily_bonus = ? WHERE id = ?",
                    (bonus, today_str, user["id"]),
                )
                await db.execute(
                    "INSERT INTO transactions (sender_id, receiver_id, amount, kind) VALUES (NULL, ?, ?, 'daily_bonus')",
                    (user["id"], bonus),
                )
                await db.commit()
                return True, f"✅ Вы получили ежедневный бонус: +{bonus} 🪙!"
            except Exception:
                await db.rollback()
                raise

    async def transfer(
        self, sender_db_id: int, target_nick: str, amount: int
    ) -> tuple[bool, str]:
        amount = int(amount)
        if amount <= 0:
            return False, "Сумма перевода должна быть больше 0."

        async with self.connect() as db:
            await db.execute("BEGIN IMMEDIATE")
            try:
                cur_s = await db.execute("SELECT id, balance FROM users WHERE id = ?", (sender_db_id,))
                sender = await cur_s.fetchone()
                if not sender:
                    await db.rollback()
                    return False, "Отправитель не найден."

                if int(sender["balance"] or 0) < amount:
                    await db.rollback()
                    return False, f"Недостаточно средств (ваш баланс: {sender['balance']} 🪙)."

                cur_r = await db.execute(
                    "SELECT id, game_nick FROM users WHERE game_nick = ? COLLATE NOCASE",
                    (target_nick.strip(),),
                )
                receiver = await cur_r.fetchone()
                if not receiver:
                    await db.rollback()
                    return False, f"Игрок «{target_nick}» не найден."

                if int(receiver["id"]) == sender_db_id:
                    await db.rollback()
                    return False, "Нельзя переводить монеты самому себе."

                await db.execute("UPDATE users SET balance = balance - ? WHERE id = ?", (amount, sender_db_id))
                await db.execute("UPDATE users SET balance = balance + ? WHERE id = ?", (amount, receiver["id"]))
                await db.execute(
                    "INSERT INTO transactions (sender_id, receiver_id, amount, kind) VALUES (?, ?, ?, 'transfer')",
                    (sender_db_id, receiver["id"], amount),
                )
                await db.commit()
                return True, f"✅ Переведено {amount} 🪙 игроку {receiver['game_nick']}."
            except Exception:
                await db.rollback()
                raise

    async def adjust_user_balance(self, user_id: int, delta: int, kind: str = "admin_adjust") -> int:
        """Изменяет баланс пользователя на delta (может быть отрицательным) и возвращает новый баланс."""
        delta = int(delta)
        async with self.connect() as db:
            await db.execute("BEGIN IMMEDIATE")
            try:
                cur = await db.execute("SELECT balance FROM users WHERE id = ?", (user_id,))
                row = await cur.fetchone()
                if not row:
                    await db.rollback()
                    return 0
                new_bal = int(row["balance"] or 0) + delta
                await db.execute("UPDATE users SET balance = ? WHERE id = ?", (new_bal, user_id))
                if delta > 0:
                    await db.execute(
                        "INSERT INTO transactions (sender_id, receiver_id, amount, kind) VALUES (NULL, ?, ?, ?)",
                        (user_id, delta, kind),
                    )
                elif delta < 0:
                    await db.execute(
                        "INSERT INTO transactions (sender_id, receiver_id, amount, kind) VALUES (?, NULL, ?, ?)",
                        (user_id, abs(delta), kind),
                    )
                await db.commit()
                return new_bal
            except Exception:
                await db.rollback()
                raise

    async def reward_online_players_map(self, rewards_map: dict[str, int]) -> int:
        """Индивидуально начисляет зарплату за онлайн (с учётом буста x3 в Опасной зоне)."""
        if not rewards_map:
            return 0

        rewarded_count = 0
        async with self.connect() as db:
            await db.execute("BEGIN IMMEDIATE")
            try:
                for game_nick, raw_amount in rewards_map.items():
                    amount = int(raw_amount)
                    if amount <= 0:
                        continue
                    cur = await db.execute(
                        "SELECT id FROM users WHERE game_nick = ? COLLATE NOCASE",
                        (game_nick.strip(),),
                    )
                    row = await cur.fetchone()
                    if not row:
                        continue
                    uid = int(row["id"])
                    await db.execute("UPDATE users SET balance = balance + ? WHERE id = ?", (amount, uid))
                    await db.execute(
                        "INSERT INTO transactions (sender_id, receiver_id, amount, kind) VALUES (NULL, ?, ?, 'online_salary')",
                        (uid, amount),
                    )
                    rewarded_count += 1
                await db.commit()
                return rewarded_count
            except Exception:
                await db.rollback()
                raise

    # ==================== PVP-ЭКОНОМИКА И СТАТИСТИКА ====================

    async def get_player_rank_and_streak(self, game_nick: str) -> tuple[int | None, int]:
        """Возвращает (место_в_общем_топе_или_None, текущая_серия_убийств)."""
        clean_nick = game_nick.strip()
        user_row = await self.fetchone(
            "SELECT killstreak FROM users WHERE game_nick = ? COLLATE NOCASE",
            (clean_nick,),
        )
        streak = int(user_row["killstreak"] or 0) if user_row else 0

        top_rows = await self.fetchall(
            """
            WITH kills_agg AS (
                SELECT LOWER(TRIM(killer_nick)) AS nick_key, COUNT(*) AS kills
                FROM pvp_kills
                WHERE killer_nick IS NOT NULL AND victim_nick IS NOT NULL
                  AND LOWER(TRIM(killer_nick)) != LOWER(TRIM(victim_nick))
                  AND LOWER(TRIM(killer_nick)) != '__legacy_killer__'
                GROUP BY LOWER(TRIM(killer_nick))
            ),
            deaths_agg AS (
                SELECT LOWER(TRIM(victim_nick)) AS nick_key, COUNT(*) AS deaths
                FROM pvp_kills
                WHERE killer_nick IS NOT NULL AND victim_nick IS NOT NULL
                  AND LOWER(TRIM(killer_nick)) != LOWER(TRIM(victim_nick))
                  AND LOWER(TRIM(victim_nick)) != '__legacy_victim__'
                GROUP BY LOWER(TRIM(victim_nick))
            )
            SELECT k.nick_key
            FROM kills_agg k
            LEFT JOIN deaths_agg d ON d.nick_key = k.nick_key
            WHERE k.kills > 0
            ORDER BY k.kills DESC, COALESCE(d.deaths, 0) ASC, k.nick_key ASC
            LIMIT 20
            """
        )
        target_key = clean_nick.lower()
        rank: int | None = None
        for idx, r in enumerate(top_rows, start=1):
            if str(r["nick_key"]) == target_key:
                rank = idx
                break

        return rank, streak

    async def apply_death_penalty(self, victim_nick: str, penalty: int, floor: int) -> None:
        """Списывает штраф за смерть (не ниже floor) и обнуляет серию киллов жертвы."""
        async with self.connect() as db:
            await db.execute("BEGIN IMMEDIATE")
            try:
                cur = await db.execute(
                    "SELECT id, balance FROM users WHERE game_nick = ? COLLATE NOCASE",
                    (victim_nick.strip(),),
                )
                row = await cur.fetchone()
                if not row:
                    await db.rollback()
                    return

                uid = int(row["id"])
                cur_bal = int(row["balance"] or 0)
                new_bal = max(int(floor), cur_bal - max(0, int(penalty)))
                actual_loss = cur_bal - new_bal

                await db.execute(
                    "UPDATE users SET balance = ?, killstreak = 0 WHERE id = ?",
                    (new_bal, uid),
                )
                if actual_loss > 0:
                    await db.execute(
                        "INSERT INTO transactions (sender_id, receiver_id, amount, kind) VALUES (?, NULL, ?, 'death_penalty')",
                        (uid, actual_loss),
                    )
                await db.commit()
            except Exception:
                await db.rollback()
                raise

    async def has_recent_kill_pair(self, killer_nick: str, victim_nick: str, hours: int) -> bool:
        """Проверяет, убивал ли killer_nick игрока victim_nick за последние N часов."""
        if hours <= 0:
            return False
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=int(hours))).strftime("%Y-%m-%d %H:%M:%S")
        row = await self.fetchone(
            """SELECT id FROM pvp_kills
               WHERE killer_nick = ? COLLATE NOCASE
                 AND victim_nick = ? COLLATE NOCASE
                 AND created_at >= ?
               LIMIT 1""",
            (killer_nick.strip(), victim_nick.strip(), cutoff),
        )
        return row is not None

    async def reward_pvp_kill(self, killer_nick: str, reward_amount: int) -> int:
        """Начисляет награду убийце, увеличивает серию киллов и возвращает новую серию."""
        async with self.connect() as db:
            await db.execute("BEGIN IMMEDIATE")
            try:
                cur = await db.execute(
                    "SELECT id, killstreak FROM users WHERE game_nick = ? COLLATE NOCASE",
                    (killer_nick.strip(),),
                )
                row = await cur.fetchone()
                if not row:
                    await db.rollback()
                    return 0

                uid = int(row["id"])
                new_streak = int(row["killstreak"] or 0) + 1
                gain = max(0, int(reward_amount))

                await db.execute(
                    "UPDATE users SET balance = balance + ?, killstreak = ? WHERE id = ?",
                    (gain, new_streak, uid),
                )
                if gain > 0:
                    await db.execute(
                        "INSERT INTO transactions (sender_id, receiver_id, amount, kind) VALUES (NULL, ?, ?, 'pvp_kill')",
                        (uid, gain),
                    )
                await db.commit()
                return new_streak
            except Exception:
                await db.rollback()
                raise

    async def record_pvp_kill(
        self,
        killer_nick: str,
        victim_nick: str,
        weapon: str,
        distance: float,
        is_headshot: bool,
    ) -> None:
        """Записывает PvP-убийство в историю и обновляет статистику игроков."""
        clean_killer = killer_nick.strip()
        clean_victim = victim_nick.strip()
        hs_val = 1 if is_headshot else 0
        dist_val = float(distance or 0.0)

        async with self.connect() as db:
            await db.execute("BEGIN IMMEDIATE")
            try:
                await db.execute(
                    """INSERT INTO pvp_kills (killer_nick, victim_nick, weapon, distance, is_headshot)
                       VALUES (?, ?, ?, ?, ?)""",
                    (clean_killer, clean_victim, weapon.strip(), dist_val, hs_val),
                )
                await db.execute(
                    """UPDATE users
                       SET kills = kills + 1,
                           headshots = headshots + ?,
                           max_kill_distance = CASE WHEN ? > max_kill_distance THEN ? ELSE max_kill_distance END
                       WHERE game_nick = ? COLLATE NOCASE""",
                    (hs_val, dist_val, dist_val, clean_killer),
                )
                await db.execute(
                    """UPDATE users
                       SET deaths = deaths + 1,
                           killstreak = 0
                       WHERE game_nick = ? COLLATE NOCASE""",
                    (clean_victim,),
                )
                await db.commit()
            except Exception:
                await db.rollback()
                raise

    async def record_pve_death(self, victim_nick: str) -> None:
        """Увеличивает счётчик смертей и сбрасывает серию киллов при PvE-смерти."""
        await self.execute(
            "UPDATE users SET deaths = deaths + 1, killstreak = 0 WHERE game_nick = ? COLLATE NOCASE",
            (victim_nick.strip(),),
        )
    # ==================== МАГАЗИН, КАТЕГОРИИ И ЗАКАЗЫ ====================

    async def get_shop_categories(self) -> list[aiosqlite.Row]:
        return await self.fetchall(
            "SELECT * FROM shop_categories ORDER BY sort_order ASC, id ASC"
        )

    async def get_shop_category_by_id(self, cat_id: int) -> aiosqlite.Row | None:
        return await self.fetchone("SELECT * FROM shop_categories WHERE id = ?", (cat_id,))

    async def get_shop_category_by_slug(self, slug: str) -> aiosqlite.Row | None:
        return await self.fetchone(
            "SELECT * FROM shop_categories WHERE slug = ? COLLATE NOCASE",
            (slug.strip(),),
        )

    async def add_shop_category(self, title: str, slug: str | None = None) -> int:
        clean_title = title.strip()
        row = await self.fetchone("SELECT COALESCE(MAX(sort_order), 0) AS max_ord FROM shop_categories")
        next_ord = int(row["max_ord"] or 0) + 10
        if not slug:
            slug = f"cat_{int(time.time() * 1000)}"
        return await self.execute(
            "INSERT INTO shop_categories (slug, title, sort_order) VALUES (?, ?, ?)",
            (slug.strip(), clean_title, next_ord),
        )

    async def rename_shop_category(self, cat_id: int, new_title: str) -> None:
        await self.execute(
            "UPDATE shop_categories SET title = ? WHERE id = ?",
            (new_title.strip(), cat_id),
        )

    async def move_shop_category(self, cat_id: int, direction: str) -> None:
        """Меняет категорию местами с соседней ('up' или 'down')."""
        cats = await self.get_shop_categories()
        idx = next((i for i, c in enumerate(cats) if int(c["id"]) == cat_id), None)
        if idx is None:
            return
        swap_idx = idx - 1 if direction == "up" else idx + 1
        if swap_idx < 0 or swap_idx >= len(cats):
            return

        c1, c2 = cats[idx], cats[swap_idx]
        ord1, ord2 = int(c1["sort_order"]), int(c2["sort_order"])
        if ord1 == ord2:
            ord1, ord2 = idx * 10, swap_idx * 10

        async with self.connect() as db:
            await db.execute("UPDATE shop_categories SET sort_order = ? WHERE id = ?", (ord2, c1["id"]))
            await db.execute("UPDATE shop_categories SET sort_order = ? WHERE id = ?", (ord1, c2["id"]))
            await db.commit()

    async def count_category_contents(self, slug: str) -> tuple[int, int]:
        r_items = await self.fetchone(
            "SELECT COUNT(*) AS cnt FROM shop_items WHERE category = ? COLLATE NOCASE", (slug,)
        )
        r_subs = await self.fetchone(
            "SELECT COUNT(*) AS cnt FROM shop_subcategories WHERE category = ? COLLATE NOCASE", (slug,)
        )
        return int(r_items["cnt"] or 0), int(r_subs["cnt"] or 0)

    async def delete_shop_category(self, cat_id: int, cascade: bool = False) -> bool:
        cat = await self.get_shop_category_by_id(cat_id)
        if not cat:
            return False
        slug = str(cat["slug"])
        items_cnt, subs_cnt = await self.count_category_contents(slug)
        if (items_cnt > 0 or subs_cnt > 0) and not cascade:
            return False

        async with self.connect() as db:
            await db.execute("BEGIN IMMEDIATE")
            try:
                if cascade:
                    await db.execute("DELETE FROM shop_items WHERE category = ? COLLATE NOCASE", (slug,))
                    await db.execute("DELETE FROM shop_subcategories WHERE category = ? COLLATE NOCASE", (slug,))
                await db.execute("DELETE FROM shop_categories WHERE id = ?", (cat_id,))
                await db.commit()
                return True
            except Exception:
                await db.rollback()
                raise

    async def get_subcategories(self, category: str) -> list[aiosqlite.Row]:
        return await self.fetchall(
            "SELECT * FROM shop_subcategories WHERE category = ? COLLATE NOCASE ORDER BY name ASC",
            (category,),
        )

    async def get_subcategory(self, sub_id: int) -> aiosqlite.Row | None:
        return await self.fetchone("SELECT * FROM shop_subcategories WHERE id = ?", (sub_id,))

    async def add_subcategory(self, category: str, name: str) -> int:
        clean_name = name.strip()
        existing = await self.fetchone(
            "SELECT id FROM shop_subcategories WHERE category = ? COLLATE NOCASE AND name = ? COLLATE NOCASE",
            (category, clean_name),
        )
        if existing:
            return int(existing["id"])
        return await self.execute(
            "INSERT INTO shop_subcategories (category, name) VALUES (?, ?)",
            (category, clean_name),
        )

    async def rename_subcategory(self, sub_id: int, new_name: str) -> None:
        await self.execute(
            "UPDATE shop_subcategories SET name = ? WHERE id = ?",
            (new_name.strip(), sub_id),
        )

    async def delete_subcategory(self, sub_id: int) -> None:
        """Удаляет подкатегорию; товары из неё остаются в корне категории (subcategory_id = NULL)."""
        await self.execute("DELETE FROM shop_subcategories WHERE id = ?", (sub_id,))


    async def get_shop_items(self, category: str, subcategory_id: int | None = None) -> list[aiosqlite.Row]:
        if subcategory_id is None:
            return await self.fetchall(
                "SELECT * FROM shop_items WHERE category = ? COLLATE NOCASE AND subcategory_id IS NULL ORDER BY id ASC",
                (category,),
            )
        return await self.fetchall(
            "SELECT * FROM shop_items WHERE category = ? COLLATE NOCASE AND subcategory_id = ? ORDER BY id ASC",
            (category, subcategory_id),
        )

    async def get_all_category_items_with_sub(self, category: str) -> list[aiosqlite.Row]:
        """Возвращает все товары категории вместе с названием подкатегории (для админ-списка)."""
        return await self.fetchall(
            """
            SELECT i.*, s.name AS sub_name
            FROM shop_items i
            LEFT JOIN shop_subcategories s ON s.id = i.subcategory_id
            WHERE i.category = ? COLLATE NOCASE
            ORDER BY COALESCE(s.name, ''), i.id ASC
            """,
            (category,),
        )

    async def get_shop_item(self, item_id: int) -> aiosqlite.Row | None:
        return await self.fetchone("SELECT * FROM shop_items WHERE id = ?", (item_id,))

    async def add_shop_item(
        self,
        category: str,
        display_name: str,
        game_classname: str,
        price: int,
        subcategory_id: int | None = None,
        photo_file_id: str | None = None,
    ) -> int:
        return await self.execute(
            """INSERT INTO shop_items (category, subcategory_id, display_name, game_classname, price, photo_file_id)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (
                category.strip(),
                subcategory_id,
                display_name.strip(),
                game_classname.strip(),
                max(0, int(price)),
                photo_file_id,
            ),
        )

    async def duplicate_shop_item(self, item_id: int) -> int | None:
        item = await self.get_shop_item(item_id)
        if not item:
            return None
        return await self.add_shop_item(
            category=str(item["category"]),
            display_name=f"{item['display_name']} (копия)",
            game_classname=str(item["game_classname"]),
            price=int(item["price"]),
            subcategory_id=item["subcategory_id"],
            photo_file_id=item["photo_file_id"],
        )

    async def update_shop_item_field(self, item_id: int, field: str, value: str | int | None) -> None:
        if field not in ("category", "subcategory_id", "display_name", "game_classname", "price", "photo_file_id"):
            raise ValueError(f"Недопустимое поле товара: {field}")
        await self.execute(f"UPDATE shop_items SET {field} = ? WHERE id = ?", (value, item_id))

    async def delete_shop_item(self, item_id: int) -> None:
        await self.execute("DELETE FROM shop_items WHERE id = ?", (item_id,))

    async def create_shop_order(
        self,
        user_id: int,
        telegram_id: int,
        items_summary: str,
        x: float,
        z: float,
    ) -> int:
        return await self.execute(
            """INSERT INTO shop_orders (user_id, telegram_id, items_summary, x, z, status)
               VALUES (?, ?, ?, ?, ?, 'pending')""",
            (user_id, telegram_id, items_summary, x, z),
        )

    async def pop_pending_shop_orders(self) -> list[dict]:
        """Атомарно извлекает все pending-заказы и переводит их в статус delivered."""
        async with self.connect() as db:
            await db.execute("BEGIN IMMEDIATE")
            try:
                cur = await db.execute(
                    "SELECT * FROM shop_orders WHERE status = 'pending' ORDER BY id ASC"
                )
                rows = [dict(r) for r in await cur.fetchall()]
                if rows:
                    ids = [r["id"] for r in rows]
                    placeholders = ",".join("?" for _ in ids)
                    await db.execute(
                        f"UPDATE shop_orders SET status = 'delivered' WHERE id IN ({placeholders})",
                        tuple(ids),
                    )
                await db.commit()
                return rows
            except Exception:
                await db.rollback()
                raise

    # ==================== ПОДДЕРЖКА (ТИКЕТЫ) ====================

    async def get_open_ticket_by_user(self, user_id: int) -> aiosqlite.Row | None:
        """Возвращает активный (открытый) тикет игрока, если он есть."""
        return await self.fetchone(
            "SELECT * FROM tickets WHERE user_id = ? AND status = 'open' ORDER BY id DESC LIMIT 1",
            (user_id,),
        )

    async def create_ticket(
        self,
        user_id: int,
        body: str,
        category: str = "other",
        media_type: str | None = None,
        media_file_id: str | None = None,
    ) -> tuple[int, int]:
        """Создаёт тикет и первое сообщение игрока. Возвращает (ticket_id, msg_row_id)."""
        async with self.connect() as db:
            await db.execute("BEGIN IMMEDIATE")
            try:
                cur = await db.execute(
                    """INSERT INTO tickets (user_id, category, status, created_at, updated_at)
                       VALUES (?, ?, 'open', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)""",
                    (user_id, category.strip() or "other"),
                )
                ticket_id = int(cur.lastrowid or 0)
                cur_m = await db.execute(
                    """INSERT INTO ticket_messages (
                           ticket_id, sender_id, sender_role, body, media_type, media_file_id
                       ) VALUES (?, ?, 'user', ?, ?, ?)""",
                    (ticket_id, user_id, body, media_type, media_file_id),
                )
                msg_row_id = int(cur_m.lastrowid or 0)
                await db.commit()
                return ticket_id, msg_row_id
            except Exception:
                await db.rollback()
                raise

    async def add_ticket_message(
        self,
        ticket_id: int,
        sender_id: int,
        body: str,
        admin_message_id: int | None = None,
        sender_role: str = "user",
        media_type: str | None = None,
        media_file_id: str | None = None,
    ) -> int:
        """Добавляет сообщение в переписку по тикету и обновляет метку updated_at."""
        async with self.connect() as db:
            await db.execute("BEGIN IMMEDIATE")
            try:
                cur = await db.execute(
                    """INSERT INTO ticket_messages (
                           ticket_id, sender_id, sender_role, body, media_type, media_file_id, admin_message_id
                       ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (
                        ticket_id,
                        sender_id,
                        sender_role,
                        body,
                        media_type,
                        media_file_id,
                        admin_message_id,
                    ),
                )
                msg_id = int(cur.lastrowid or 0)
                await db.execute(
                    "UPDATE tickets SET updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (ticket_id,),
                )
                await db.commit()
                return msg_id
            except Exception:
                await db.rollback()
                raise

    async def set_ticket_card_message_id(
        self,
        ticket_id: int,
        admin_card_message_id: int,
        first_msg_row_id: int | None = None,
    ) -> None:
        """Привязывает ID сообщения карточки в админ-чате к тикету и первому сообщению."""
        async with self.connect() as db:
            await db.execute(
                "UPDATE tickets SET admin_card_message_id = ? WHERE id = ?",
                (admin_card_message_id, ticket_id),
            )
            if first_msg_row_id:
                await db.execute(
                    "UPDATE ticket_messages SET admin_message_id = ? WHERE id = ?",
                    (admin_card_message_id, first_msg_row_id),
                )
            await db.commit()

    async def set_ticket_message_admin_id(self, msg_row_id: int, admin_message_id: int) -> None:
        await self.execute(
            "UPDATE ticket_messages SET admin_message_id = ? WHERE id = ?",
            (admin_message_id, msg_row_id),
        )

    async def get_ticket(self, ticket_id: int) -> aiosqlite.Row | None:
        return await self.fetchone("SELECT * FROM tickets WHERE id = ?", (ticket_id,))

    async def get_ticket_by_admin_message(self, admin_message_id: int) -> aiosqlite.Row | None:
        """Находит тикет по ID карточки или любого реплая в админ-чате."""
        row = await self.fetchone(
            "SELECT * FROM tickets WHERE admin_card_message_id = ? LIMIT 1",
            (admin_message_id,),
        )
        if row:
            return row
        return await self.fetchone(
            """SELECT t.*
               FROM ticket_messages tm
               JOIN tickets t ON t.id = tm.ticket_id
               WHERE tm.admin_message_id = ?
               ORDER BY tm.id DESC LIMIT 1""",
            (admin_message_id,),
        )

    async def get_ticket_messages(self, ticket_id: int) -> list[aiosqlite.Row]:
        """Возвращает всю историю сообщений по тикету."""
        return await self.fetchall(
            """SELECT tm.*, u.game_nick AS sender_nick
               FROM ticket_messages tm
               LEFT JOIN users u ON u.id = tm.sender_id
               WHERE tm.ticket_id = ?
               ORDER BY tm.id ASC""",
            (ticket_id,),
        )

    async def close_ticket(self, ticket_id: int) -> None:
        await self.execute(
            """UPDATE tickets
               SET status = 'closed',
                   closed_at = CURRENT_TIMESTAMP,
                   updated_at = CURRENT_TIMESTAMP
               WHERE id = ?""",
            (ticket_id,),
        )

    async def reopen_ticket(self, ticket_id: int) -> None:
        await self.execute(
            """UPDATE tickets
               SET status = 'open',
                   closed_at = NULL,
                   updated_at = CURRENT_TIMESTAMP
               WHERE id = ?""",
            (ticket_id,),
        )
    async def get_player_support_context(self, user_id: int) -> dict:
        """Собирает досье игрока для отображения в админ-карточке тикета."""
        user = await self.fetchone(
            """SELECT u.*, g.name AS group_name, g.tag AS group_tag
               FROM users u
               LEFT JOIN groups g ON g.id = u.group_id
               WHERE u.id = ?""",
            (user_id,),
        )
        if not user:
            return {}

        nick = str(user["game_nick"])
        recent_pvp = await self.fetchall(
            """SELECT killer_nick, victim_nick, weapon, distance, created_at
               FROM pvp_kills
               WHERE killer_nick = ? COLLATE NOCASE OR victim_nick = ? COLLATE NOCASE
               ORDER BY id DESC LIMIT 5""",
            (nick, nick),
        )
        recent_orders = await self.fetchall(
            """SELECT id, items_summary, status, created_at
               FROM shop_orders
               WHERE user_id = ?
               ORDER BY id DESC LIMIT 3""",
            (user_id,),
        )
        warn = await self.fetchone(
            "SELECT zone_name, reason, expires_at FROM autoban_logout_warnings WHERE game_nick = ? COLLATE NOCASE",
            (nick,),
        )

        return {
            "user": dict(user),
            "recent_pvp": [dict(r) for r in recent_pvp],
            "recent_orders": [dict(r) for r in recent_orders],
            "logout_warning": dict(warn) if warn else None,
        }

    async def get_stale_open_tickets(self, inactive_hours: int = 48) -> list[aiosqlite.Row]:
        """Возвращает открытые тикеты, по которым не было активности дольше inactive_hours часов."""
        cutoff = f"-{max(1, int(inactive_hours))} hours"
        return await self.fetchall(
            """SELECT t.id, t.user_id, t.admin_card_message_id, u.telegram_id, u.game_nick
               FROM tickets t
               JOIN users u ON u.id = t.user_id
               WHERE t.status = 'open'
                 AND COALESCE(t.updated_at, t.created_at) <= datetime('now', ?)""",
            (cutoff,),
        )

    # ==================== ГРУППИРОВКИ И КЛАНОВЫЕ ФЛАГИ ====================

    async def get_group_members(self, group_id: int) -> list[aiosqlite.Row]:
        return await self.fetchall(
            """SELECT id, telegram_id, game_nick, role
               FROM users
               WHERE group_id = ?
               ORDER BY CASE role
                   WHEN 'leader' THEN 1
                   WHEN 'officer' THEN 2
                   ELSE 3
               END, game_nick ASC""",
            (group_id,),
        )

    async def get_group_flags_list(self) -> list[aiosqlite.Row]:
        return await self.fetchall("SELECT * FROM group_flags ORDER BY id ASC")

    async def get_group_flag_by_id(self, flag_id: int) -> aiosqlite.Row | None:
        return await self.fetchone("SELECT * FROM group_flags WHERE id = ?", (flag_id,))

    async def get_group_flag_photo(self, flag_name: str) -> str | None:
        if not flag_name or flag_name.strip().lower() == "без флага":
            return None
        row = await self.fetchone(
            "SELECT photo_file_id FROM group_flags WHERE name = ? COLLATE NOCASE",
            (flag_name.strip(),),
        )
        return str(row["photo_file_id"]) if row and row["photo_file_id"] else None

    async def add_group_flag(self, name: str, photo_file_id: str | None = None) -> int:
        return await self.execute(
            "INSERT INTO group_flags (name, photo_file_id) VALUES (?, ?)",
            (name.strip(), photo_file_id),
        )

    async def update_group_flag_photo(self, flag_id: int, photo_file_id: str | None) -> None:
        await self.execute(
            "UPDATE group_flags SET photo_file_id = ? WHERE id = ?",
            (photo_file_id, flag_id),
        )

    async def rename_group_flag(self, flag_id: int, new_name: str) -> str | None:
        clean_new = new_name.strip()
        async with self.connect() as db:
            await db.execute("BEGIN IMMEDIATE")
            try:
                cur = await db.execute("SELECT name FROM group_flags WHERE id = ?", (flag_id,))
                row = await cur.fetchone()
                if not row:
                    await db.rollback()
                    return None
                old_name = str(row["name"])
                await db.execute("UPDATE group_flags SET name = ? WHERE id = ?", (clean_new, flag_id))
                await db.execute(
                    "UPDATE groups SET flag_name = ? WHERE flag_name = ? COLLATE NOCASE",
                    (clean_new, old_name),
                )
                await db.commit()
                return old_name
            except Exception:
                await db.rollback()
                raise

    async def delete_group_flag(self, flag_id: int) -> str | None:
        async with self.connect() as db:
            await db.execute("BEGIN IMMEDIATE")
            try:
                cur = await db.execute("SELECT name FROM group_flags WHERE id = ?", (flag_id,))
                row = await cur.fetchone()
                if not row:
                    await db.rollback()
                    return None
                old_name = str(row["name"])
                await db.execute("DELETE FROM group_flags WHERE id = ?", (flag_id,))
                await db.execute(
                    "UPDATE groups SET flag_name = 'Без флага' WHERE flag_name = ? COLLATE NOCASE",
                    (old_name,),
                )
                await db.commit()
                return old_name
            except Exception:
                await db.rollback()
                raise

    async def create_group_with_payment(
        self,
        user_id: int,
        name: str,
        tag: str,
        description: str,
        flag_name: str,
        cost: int,
    ) -> tuple[bool, str, int | None]:
        """Атомарно проверяет баланс, списывает стоимость создания и создаёт клан."""
        clean_name = name.strip()
        clean_tag = tag.strip().upper()
        cost = max(0, int(cost))

        async with self.connect() as db:
            await db.execute("BEGIN IMMEDIATE")
            try:
                cur_u = await db.execute(
                    "SELECT id, balance, group_id FROM users WHERE id = ?", (user_id,)
                )
                user = await cur_u.fetchone()
                if not user:
                    await db.rollback()
                    return False, "Пользователь не найден.", None

                if user["group_id"]:
                    await db.rollback()
                    return False, "Вы уже состоите в группировке.", None

                cur_dup = await db.execute(
                    "SELECT id FROM groups WHERE name = ? COLLATE NOCASE OR tag = ? COLLATE NOCASE LIMIT 1",
                    (clean_name, clean_tag),
                )
                if await cur_dup.fetchone():
                    await db.rollback()
                    return False, "Группировка с таким названием или тегом уже существует.", None

                balance = int(user["balance"] or 0)
                if cost > 0 and balance < cost:
                    await db.rollback()
                    return (
                        False,
                        f"Недостаточно средств для создания клана (нужно {cost} 🪙, у вас {balance} 🪙).",
                        None,
                    )

                if cost > 0:
                    await db.execute(
                        "UPDATE users SET balance = balance - ? WHERE id = ?", (cost, user_id)
                    )
                    await db.execute(
                        "INSERT INTO transactions (sender_id, receiver_id, amount, kind) VALUES (?, NULL, ?, 'group_create')",
                        (user_id, cost),
                    )

                cur_g = await db.execute(
                    """INSERT INTO groups (name, tag, description, leader_id, flag_name)
                       VALUES (?, ?, ?, ?, ?)""",
                    (clean_name, clean_tag, description, user_id, flag_name),
                )
                group_id = int(cur_g.lastrowid)
                await db.execute(
                    "UPDATE users SET group_id = ?, role = 'leader' WHERE id = ?",
                    (group_id, user_id),
                )
                await db.commit()
                return True, "OK", group_id
            except Exception:
                await db.rollback()
                raise

    async def transfer_group_leadership(self, group_id: int, new_leader_user_id: int) -> bool:
        """Передаёт права Главы другому участнику группировки."""
        async with self.connect() as db:
            await db.execute("BEGIN IMMEDIATE")
            try:
                cur_g = await db.execute("SELECT leader_id FROM groups WHERE id = ?", (group_id,))
                group = await cur_g.fetchone()
                if not group:
                    await db.rollback()
                    return False

                cur_u = await db.execute(
                    "SELECT id, group_id FROM users WHERE id = ?", (new_leader_user_id,)
                )
                target = await cur_u.fetchone()
                if not target or int(target["group_id"] or 0) != group_id:
                    await db.rollback()
                    return False

                old_leader_id = int(group["leader_id"])
                await db.execute(
                    "UPDATE users SET role = 'officer' WHERE id = ? AND group_id = ?",
                    (old_leader_id, group_id),
                )
                await db.execute(
                    "UPDATE users SET role = 'leader' WHERE id = ?",
                    (new_leader_user_id,),
                )
                await db.execute(
                    "UPDATE groups SET leader_id = ? WHERE id = ?",
                    (new_leader_user_id, group_id),
                )
                await db.commit()
                return True
            except Exception:
                await db.rollback()
                raise

    async def admin_add_user_to_group(self, group_id: int, user_id: int, role: str = "player") -> None:
        """Принудительно добавляет игрока в клан (для админ-панели)."""
        async with self.connect() as db:
            await db.execute("BEGIN IMMEDIATE")
            try:
                await db.execute(
                    "UPDATE users SET group_id = ?, role = ? WHERE id = ?",
                    (group_id, role, user_id),
                )
                if role == "leader":
                    cur_g = await db.execute("SELECT leader_id FROM groups WHERE id = ?", (group_id,))
                    g = await cur_g.fetchone()
                    if g and int(g["leader_id"]) != user_id:
                        await db.execute(
                            "UPDATE users SET role = 'officer' WHERE id = ? AND group_id = ?",
                            (g["leader_id"], group_id),
                        )
                    await db.execute(
                        "UPDATE groups SET leader_id = ? WHERE id = ?", (user_id, group_id)
                    )
                await db.commit()
            except Exception:
                await db.rollback()
                raise
    async def dissolve_group_by_id(self, group_id: int) -> tuple[int | None, bool]:
        """Удаляет группу из БД и возвращает (topic_message_id, topic_has_photo)."""
        group = await self.fetchone(
            "SELECT topic_message_id, topic_has_photo FROM groups WHERE id = ?", (group_id,)
        )
        if not group:
            return None, False
        msg_id = int(group["topic_message_id"]) if group["topic_message_id"] else None
        has_photo = bool(group["topic_has_photo"])

        async with self.connect() as db:
            await db.execute("BEGIN IMMEDIATE")
            try:
                await db.execute(
                    "UPDATE users SET group_id = NULL, role = 'player' WHERE group_id = ?",
                    (group_id,),
                )
                await db.execute("DELETE FROM groups WHERE id = ?", (group_id,))
                await db.commit()
            except Exception:
                await db.rollback()
                raise
        return msg_id, has_photo

    # ==================== ЕДИНАЯ ОХРАНА КЛАНОВЫХ БАЗ ====================

    async def get_group_alarm(self, group_id: int) -> aiosqlite.Row | None:
        return await self.fetchone("SELECT * FROM group_alarms WHERE group_id = ?", (group_id,))

    async def get_all_group_alarms_admin(self) -> list[aiosqlite.Row]:
        """Возвращает все установленные охранные точки кланов для админ-панели."""
        return await self.fetchall(
            """SELECT a.*, g.name AS group_name, g.tag AS group_tag
               FROM group_alarms a
               JOIN groups g ON g.id = a.group_id
               ORDER BY g.name ASC"""
        )

    async def get_all_active_group_alarms(self) -> list[aiosqlite.Row]:
        """Возвращает только включённые, прошедшие прогрев и не просроченные охранные базы."""
        return await self.fetchall(
            """SELECT a.*, g.name AS group_name, g.tag AS group_tag
               FROM group_alarms a
               JOIN groups g ON g.id = a.group_id
               WHERE a.is_enabled = 1
                 AND (a.activates_at IS NULL OR a.activates_at <= datetime('now'))
                 AND (a.expires_at IS NULL OR a.expires_at > datetime('now'))"""
        )

    async def check_base_placement_distance(
        self,
        group_id: int,
        x: float,
        z: float,
        min_clan_dist: float,
        min_zone_dist: float,
    ) -> tuple[bool, str]:
        """Проверяет, не перекрывает ли флагшток базы другие кланы или серверные зоны."""
        if min_clan_dist > 0:
            others = await self.fetchall(
                """SELECT a.x, a.z, g.name, g.tag
                   FROM group_alarms a
                   JOIN groups g ON g.id = a.group_id
                   WHERE a.group_id != ?""",
                (group_id,),
            )
            for row in others:
                dist = math.hypot(x - float(row["x"]), z - float(row["z"]))
                if dist < min_clan_dist:
                    return (
                        False,
                        f"Слишком близко к базе клана «{row['name']} [{row['tag']}]» "
                        f"({int(dist)} м из минимальных {int(min_clan_dist)} м).",
                    )

        if min_zone_dist > 0:
            ab_zones = await self.fetchall("SELECT name, x, z, radius FROM autoban_zones")
            for zrow in ab_zones:
                dist = math.hypot(x - float(zrow["x"]), z - float(zrow["z"]))
                req = float(zrow["radius"] or 0) + min_zone_dist
                if dist < req:
                    return (
                        False,
                        f"Слишком близко к запретной зоне «{zrow['name']}» "
                        f"({int(dist)} м, нужно минимум {int(req)} м).",
                    )

            hz_zones = await self.fetchall("SELECT name, x, z, radius FROM hotzone_presets WHERE is_enabled = 1")
            for hrow in hz_zones:
                dist = math.hypot(x - float(hrow["x"]), z - float(hrow["z"]))
                req = float(hrow["radius"] or 0) + min_zone_dist
                if dist < req:
                    return (
                        False,
                        f"Слишком близко к Опасной зоне «{hrow['name']}» "
                        f"({int(dist)} м, нужно минимум {int(req)} м).",
                    )

        return True, "OK"

    async def set_group_alarm_with_payment(
        self,
        group_id: int,
        user_id: int,
        x: float,
        z: float,
        cost: int,
        radius: float,
        duration_hours: int,
        warmup_minutes: int = 15,
    ) -> tuple[bool, str]:
        """Глава устанавливает единственную точку координат базы (по флагштоку) и оплачивает первый срок."""
        cost = max(0, int(cost))
        hours = max(1, int(duration_hours))
        warmup = max(0, int(warmup_minutes))
        now_utc = datetime.now(timezone.utc)
        activates_utc = (now_utc + timedelta(minutes=warmup)).strftime("%Y-%m-%d %H:%M:%S")
        expires_utc = (now_utc + timedelta(minutes=warmup, hours=hours)).strftime("%Y-%m-%d %H:%M:%S")

        async with self.connect() as db:
            await db.execute("BEGIN IMMEDIATE")
            try:
                cur_u = await db.execute("SELECT balance, group_id, role FROM users WHERE id = ?", (user_id,))
                user = await cur_u.fetchone()
                if not user or int(user["group_id"] or 0) != group_id or user["role"] != "leader":
                    await db.rollback()
                    return False, "Подключать охрану и задавать координаты может только Глава группировки."

                cur_a = await db.execute("SELECT group_id FROM group_alarms WHERE group_id = ?", (group_id,))
                if await cur_a.fetchone():
                    await db.rollback()
                    return False, "Координаты базы уже установлены. Для смены сначала сбросьте текущую охрану."

                balance = int(user["balance"] or 0)
                if cost > 0 and balance < cost:
                    await db.rollback()
                    return False, f"Недостаточно средств (нужно {cost} 🪙, у вас {balance} 🪙)."

                if cost > 0:
                    await db.execute("UPDATE users SET balance = balance - ? WHERE id = ?", (cost, user_id))
                    await db.execute(
                        "INSERT INTO transactions (sender_id, receiver_id, amount, kind) VALUES (?, NULL, ?, 'group_security_setup')",
                        (user_id, cost),
                    )
                await db.execute(
                    """INSERT INTO group_alarms (
                           group_id, x, z, radius, is_enabled, activates_at, expires_at,
                           reminded_24h, reminded_2h, last_triggered_at
                       ) VALUES (?, ?, ?, ?, 1, ?, ?, 0, 0, NULL)""",
                    (group_id, float(x), float(z), float(radius), activates_utc, expires_utc),
                )
                await db.commit()
                return True, "OK"
            except Exception:
                await db.rollback()
                raise
    async def extend_group_alarm_with_payment(
        self,
        group_id: int,
        user_id: int,
        cost: int,
        add_hours: int,
    ) -> tuple[bool, str, str | None]:
        """Любой участник клана продлевает единую охрану базы и сбрасывает флаги напоминаний."""
        cost = max(0, int(cost))
        hours = max(1, int(add_hours))
        now_utc = datetime.now(timezone.utc)
        async with self.connect() as db:
            await db.execute("BEGIN IMMEDIATE")
            try:
                cur_u = await db.execute("SELECT balance, group_id FROM users WHERE id = ?", (user_id,))
                user = await cur_u.fetchone()
                if not user or int(user["group_id"] or 0) != group_id:
                    await db.rollback()
                    return False, "Вы не состоите в этой группировке.", None

                cur_a = await db.execute("SELECT expires_at FROM group_alarms WHERE group_id = ?", (group_id,))
                alarm = await cur_a.fetchone()
                if not alarm:
                    await db.rollback()
                    return False, "Охранная система ещё не подключена Главой клана.", None

                balance = int(user["balance"] or 0)
                if cost > 0 and balance < cost:
                    await db.rollback()
                    return False, f"Недостаточно монет для продления (нужно {cost} 🪙, у вас {balance} 🪙).", None

                base_dt = now_utc
                if alarm["expires_at"]:
                    try:
                        parsed = datetime.strptime(str(alarm["expires_at"])[:19], "%Y-%m-%d %H:%M:%S").replace(
                            tzinfo=timezone.utc
                        )
                        if parsed > now_utc:
                            base_dt = parsed
                    except ValueError:
                        pass

                new_expires_str = (base_dt + timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M:%S")
                if cost > 0:
                    await db.execute("UPDATE users SET balance = balance - ? WHERE id = ?", (cost, user_id))
                    await db.execute(
                        "INSERT INTO transactions (sender_id, receiver_id, amount, kind) VALUES (?, NULL, ?, 'group_security_extend')",
                        (user_id, cost),
                    )
                await db.execute(
                    """UPDATE group_alarms
                       SET expires_at = ?, is_enabled = 1, reminded_24h = 0, reminded_2h = 0
                       WHERE group_id = ?""",
                    (new_expires_str, group_id),
                )
                await db.commit()
                return True, "OK", new_expires_str
            except Exception:
                await db.rollback()
                raise

    async def toggle_group_alarm(self, group_id: int) -> bool | None:
        alarm = await self.get_group_alarm(group_id)
        if not alarm:
            return None
        new_state = 0 if int(alarm["is_enabled"]) == 1 else 1
        await self.execute(
            "UPDATE group_alarms SET is_enabled = ? WHERE group_id = ?",
            (new_state, group_id),
        )
        return bool(new_state)

    async def delete_group_alarm(self, group_id: int) -> None:
        await self.execute("DELETE FROM group_alarms WHERE group_id = ?", (group_id,))

    # ==================== ОЧЕРЕДЬ ОЖИДАНИЯ ПОДНЯТИЯ ФЛАГА ====================

    async def create_pending_base_security(
        self,
        group_id: int,
        leader_user_id: int,
        leader_telegram_id: int,
        leader_nick: str,
    ) -> None:
        await self.execute(
            """INSERT INTO pending_base_security (
                   group_id, leader_user_id, leader_telegram_id, leader_nick, created_at
               ) VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
               ON CONFLICT(group_id) DO UPDATE SET
                   leader_user_id = excluded.leader_user_id,
                   leader_telegram_id = excluded.leader_telegram_id,
                   leader_nick = excluded.leader_nick,
                   created_at = CURRENT_TIMESTAMP""",
            (group_id, leader_user_id, leader_telegram_id, leader_nick.strip()),
        )

    async def get_pending_base_security(self, group_id: int) -> aiosqlite.Row | None:
        return await self.fetchone(
            "SELECT * FROM pending_base_security WHERE group_id = ?",
            (group_id,),
        )

    async def get_all_pending_base_security(self) -> list[aiosqlite.Row]:
        return await self.fetchall(
            """SELECT p.*, g.name AS group_name, g.tag AS group_tag
               FROM pending_base_security p
               JOIN groups g ON g.id = p.group_id"""
        )

    async def remove_pending_base_security(self, group_id: int) -> None:
        await self.execute("DELETE FROM pending_base_security WHERE group_id = ?", (group_id,))

    # ==================== БЕЛЫЙ СПИСОК СОЮЗНИКОВ И ЖУРНАЛ ОХРАНЫ ====================

    async def get_group_alarm_allies(self, group_id: int) -> list[aiosqlite.Row]:
        return await self.fetchall(
            "SELECT * FROM group_alarm_allies WHERE group_id = ? ORDER BY id ASC",
            (group_id,),
        )

    async def is_player_allied_to_group(
        self,
        group_id: int,
        user_id: int | None,
        player_group_id: int | None,
    ) -> bool:
        if player_group_id and player_group_id == group_id:
            return True
        if player_group_id:
            row_c = await self.fetchone(
                """SELECT 1 FROM group_alarm_allies
                   WHERE group_id = ? AND ally_type = 'clan' AND ally_target_id = ? LIMIT 1""",
                (group_id, player_group_id),
            )
            if row_c:
                return True
        if user_id:
            row_p = await self.fetchone(
                """SELECT 1 FROM group_alarm_allies
                   WHERE group_id = ? AND ally_type = 'player' AND ally_target_id = ? LIMIT 1""",
                (group_id, user_id),
            )
            if row_p:
                return True
        return False

    async def add_group_alarm_ally(
        self,
        group_id: int,
        ally_type: str,
        ally_target_id: int,
        ally_label: str,
        max_allies: int = 5,
    ) -> tuple[bool, str]:
        cur = await self.fetchone(
            "SELECT COUNT(*) AS cnt FROM group_alarm_allies WHERE group_id = ?",
            (group_id,),
        )
        if int(cur["cnt"] or 0) >= max_allies:
            return False, f"Достигнут лимит союзников ({max_allies})."
        await self.execute(
            """INSERT OR IGNORE INTO group_alarm_allies (group_id, ally_type, ally_target_id, ally_label)
               VALUES (?, ?, ?, ?)""",
            (group_id, ally_type, ally_target_id, ally_label.strip()),
        )
        return True, "OK"

    async def remove_group_alarm_ally(self, group_id: int, ally_row_id: int) -> None:
        await self.execute(
            "DELETE FROM group_alarm_allies WHERE group_id = ? AND id = ?",
            (group_id, ally_row_id),
        )

    async def add_group_alarm_log(
        self,
        group_id: int,
        intruder_nick: str,
        event_type: str,
        details: str = "",
    ) -> None:
        await self.execute(
            """INSERT INTO group_alarm_logs (group_id, intruder_nick, event_type, details)
               VALUES (?, ?, ?, ?)""",
            (group_id, intruder_nick.strip(), event_type, details.strip()),
        )
        await self.execute(
            """DELETE FROM group_alarm_logs
               WHERE group_id = ? AND id NOT IN (
                   SELECT id FROM group_alarm_logs WHERE group_id = ? ORDER BY id DESC LIMIT 25
               )""",
            (group_id, group_id),
        )
    async def get_group_alarm_logs(self, group_id: int, limit: int = 15) -> list[aiosqlite.Row]:
        return await self.fetchall(
            """SELECT * FROM group_alarm_logs
               WHERE group_id = ?
               ORDER BY id DESC LIMIT ?""",
            (group_id, int(limit)),
        )

    # ==================== ЗОНЫ ГЕО-АВТОБАНА И ВРЕМЕННЫЕ БАНЫ ====================

    async def get_autoban_zones(self, kind: str | None = None) -> list[aiosqlite.Row]:
        if kind:
            return await self.fetchall(
                "SELECT * FROM autoban_zones WHERE kind = ? COLLATE NOCASE ORDER BY id ASC",
                (kind.strip(),),
            )
        return await self.fetchall("SELECT * FROM autoban_zones ORDER BY id ASC")

    async def add_autoban_zone(
        self,
        kind: str,
        name: str,
        x: float,
        z: float,
        radius: float,
        reason: str = "",
        ban_hours: int = 0,
    ) -> int:
        return await self.execute(
            """INSERT INTO autoban_zones (kind, name, x, z, radius, reason, ban_hours)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                kind.strip(),
                name.strip(),
                float(x),
                float(z),
                float(radius),
                reason.strip(),
                max(0, int(ban_hours)),
            ),
        )

    async def delete_autoban_zone(self, zone_id: int) -> None:
        await self.execute("DELETE FROM autoban_zones WHERE id = ?", (zone_id,))

    async def upsert_logout_warning(
        self,
        game_nick: str,
        zone_name: str,
        x: float,
        z: float,
        reason: str,
        expires_at: str,
    ) -> None:
        await self.execute(
            """INSERT INTO autoban_logout_warnings (game_nick, zone_name, x, z, reason, expires_at, created_at)
               VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
               ON CONFLICT(game_nick) DO UPDATE SET
                   zone_name = excluded.zone_name,
                   x = excluded.x,
                   z = excluded.z,
                   reason = excluded.reason,
                   expires_at = excluded.expires_at,
                   created_at = CURRENT_TIMESTAMP""",
            (game_nick.strip(), zone_name.strip(), float(x), float(z), reason.strip(), expires_at),
        )

    async def get_all_logout_warnings(self) -> list[aiosqlite.Row]:
        return await self.fetchall("SELECT * FROM autoban_logout_warnings ORDER BY expires_at ASC")

    async def remove_logout_warning(self, game_nick: str) -> bool:
        async with self.connect() as db:
            cur = await db.execute(
                "DELETE FROM autoban_logout_warnings WHERE game_nick = ? COLLATE NOCASE",
                (game_nick.strip(),),
            )
            await db.commit()
            return (cur.rowcount or 0) > 0

    async def add_temp_ban(self, game_nick: str, reason: str, ban_hours: int) -> str:
        """Сохраняет временный бан на ban_hours часов и возвращает ISO-дату разбана."""
        expires_at = (datetime.now(timezone.utc) + timedelta(hours=max(1, int(ban_hours)))).isoformat()
        await self.execute(
            """INSERT INTO temp_bans (game_nick, reason, expires_at, created_at)
               VALUES (?, ?, ?, CURRENT_TIMESTAMP)
               ON CONFLICT(game_nick) DO UPDATE SET
                   reason = excluded.reason,
                   expires_at = excluded.expires_at,
                   created_at = CURRENT_TIMESTAMP""",
            (game_nick.strip(), reason.strip(), expires_at),
        )
        return expires_at

    async def get_all_temp_bans(self) -> list[aiosqlite.Row]:
        return await self.fetchall("SELECT * FROM temp_bans ORDER BY expires_at ASC")

    async def remove_temp_ban(self, game_nick: str) -> None:
        await self.execute("DELETE FROM temp_bans WHERE game_nick = ? COLLATE NOCASE", (game_nick.strip(),))

    # ==================== ОПАСНЫЕ ЗОНЫ (КРОВАВЫЙ ЧАС) ====================

    async def get_hotzone_presets(self, only_enabled: bool = False) -> list[aiosqlite.Row]:
        if only_enabled:
            return await self.fetchall("SELECT * FROM hotzone_presets WHERE is_enabled = 1 ORDER BY id ASC")
        return await self.fetchall("SELECT * FROM hotzone_presets ORDER BY id ASC")

    async def get_hotzone_preset(self, preset_id: int) -> aiosqlite.Row | None:
        return await self.fetchone("SELECT * FROM hotzone_presets WHERE id = ?", (preset_id,))

    async def add_hotzone_preset(self, name: str, x: float, z: float, radius: float) -> int:
        return await self.execute(
            "INSERT INTO hotzone_presets (name, x, z, radius, is_enabled) VALUES (?, ?, ?, ?, 1)",
            (name.strip(), float(x), float(z), float(radius)),
        )

    async def toggle_hotzone_preset(self, preset_id: int) -> None:
        await self.execute(
            "UPDATE hotzone_presets SET is_enabled = CASE WHEN is_enabled = 1 THEN 0 ELSE 1 END WHERE id = ?",
            (preset_id,),
        )

    async def delete_hotzone_preset(self, preset_id: int) -> bool:
        """Удаляет локацию, если по ней сейчас не идёт активный или анонсированный ивент."""
        active = await self.fetchone(
            "SELECT id FROM hotzone_events WHERE preset_id = ? AND status IN ('announced', 'active') LIMIT 1",
            (preset_id,),
        )
        if active:
            return False
        await self.execute("DELETE FROM hotzone_presets WHERE id = ?", (preset_id,))
        return True

    async def create_hotzone_event(
        self,
        preset_id: int,
        status: str,
        salary_mult: float,
        kill_mult: float,
        starts_at: str,
        ends_at: str,
    ) -> aiosqlite.Row | None:
        async with self.connect() as db:
            await db.execute("BEGIN IMMEDIATE")
            try:
                await db.execute(
                    "UPDATE hotzone_events SET status = 'finished' WHERE status IN ('announced', 'active')"
                )
                cur = await db.execute(
                    """INSERT INTO hotzone_events (preset_id, status, salary_mult, kill_mult, starts_at, ends_at)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (preset_id, status, float(salary_mult), float(kill_mult), starts_at, ends_at),
                )
                event_id = cur.lastrowid
                await db.commit()
            except Exception:
                await db.rollback()
                raise

        if not event_id:
            return None
        return await self.fetchone(
            """SELECT e.*, p.name, p.x, p.z, p.radius
               FROM hotzone_events e
               JOIN hotzone_presets p ON p.id = e.preset_id
               WHERE e.id = ?""",
            (event_id,),
        )

    async def get_current_hotzone_event(self) -> aiosqlite.Row | None:
        return await self.fetchone(
            """SELECT e.*, p.name, p.x, p.z, p.radius
               FROM hotzone_events e
               JOIN hotzone_presets p ON p.id = e.preset_id
               WHERE e.status IN ('announced', 'active')
               ORDER BY e.id DESC
               LIMIT 1"""
        )

    async def update_hotzone_event_status(self, event_id: int, status: str) -> None:
        await self.execute(
            "UPDATE hotzone_events SET status = ? WHERE id = ?",
            (status, event_id),
        )

    async def finish_all_hotzone_events(self) -> None:
        await self.execute(
            "UPDATE hotzone_events SET status = 'finished' WHERE status IN ('announced', 'active')"
        )
