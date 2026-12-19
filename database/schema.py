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

DEFAULT_GROUP_FLAGS: list[str] = [
    "Красный",
    "Синий",
    "Зелёный",
    "Жёлтый",
    "Чёрный",
    "Белый",
]

COLUMN_MIGRATIONS: dict[str, list[tuple[str, str]]] = {
    "users": [
        ("headshots", "INTEGER NOT NULL DEFAULT 0"),
        ("max_kill_distance", "REAL NOT NULL DEFAULT 0"),
        ("killstreak", "INTEGER NOT NULL DEFAULT 0"),
        ("last_daily_bonus", "TEXT"),
    ],
    "groups": [
        ("flag_name", "TEXT DEFAULT 'Без флага'"),
        ("max_members", "INTEGER"),
        ("topic_message_id", "INTEGER"),
        ("topic_has_photo", "INTEGER NOT NULL DEFAULT 0"),
        ("updated_at", "TEXT"),
    ],
    "group_alarms": [
        ("activates_at", "TEXT"),
        ("expires_at", "TEXT"),
        ("reminded_24h", "INTEGER NOT NULL DEFAULT 0"),
        ("reminded_2h", "INTEGER NOT NULL DEFAULT 0"),
    ],
    "shop_items": [
        ("subcategory_id", "INTEGER REFERENCES shop_subcategories(id) ON DELETE SET NULL"),
        ("photo_file_id", "TEXT"),
    ],
    "autoban_zones": [
        ("reason", "TEXT NOT NULL DEFAULT ''"),
        ("ban_hours", "INTEGER NOT NULL DEFAULT 0"),
    ],
    "tickets": [
        ("category", "TEXT NOT NULL DEFAULT 'other'"),
        ("admin_card_message_id", "INTEGER"),
        ("updated_at", "TEXT"),
        ("closed_at", "TEXT"),
    ],
    "ticket_messages": [
        ("sender_role", "TEXT NOT NULL DEFAULT 'user'"),
        ("media_type", "TEXT"),
        ("media_file_id", "TEXT"),
    ],
}
SCHEMA = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;
PRAGMA synchronous = NORMAL;
PRAGMA temp_store = MEMORY;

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

CREATE INDEX IF NOT EXISTS idx_users_group_id ON users(group_id);
CREATE INDEX IF NOT EXISTS idx_users_top ON users(kills DESC, deaths ASC);
CREATE INDEX IF NOT EXISTS idx_known_players_nick ON known_players(game_nick COLLATE NOCASE, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_shop_items_cat_sub ON shop_items(category COLLATE NOCASE, subcategory_id);
CREATE INDEX IF NOT EXISTS idx_pvp_kills_created_at ON pvp_kills(created_at);
CREATE INDEX IF NOT EXISTS idx_pvp_kills_pair ON pvp_kills(killer_nick, victim_nick, created_at);
CREATE INDEX IF NOT EXISTS idx_pvp_kills_victim ON pvp_kills(victim_nick COLLATE NOCASE);
CREATE INDEX IF NOT EXISTS idx_shop_orders_status ON shop_orders(status);
CREATE INDEX IF NOT EXISTS idx_hotzone_events_status ON hotzone_events(status);
CREATE INDEX IF NOT EXISTS idx_pending_reg_short_id ON pending_registrations(short_id);
CREATE INDEX IF NOT EXISTS idx_tickets_user_status ON tickets(user_id, status);
CREATE INDEX IF NOT EXISTS idx_tickets_admin_card ON tickets(admin_card_message_id);
CREATE INDEX IF NOT EXISTS idx_ticket_messages_admin_msg ON ticket_messages(admin_message_id);
CREATE INDEX IF NOT EXISTS idx_group_alarm_logs_gid ON group_alarm_logs(group_id, id);
"""
import asyncio
import contextlib
import logging
import os

import aiosqlite

from database.mixins.admin import AdminMixin
from database.mixins.groups import GroupsMixin
from database.mixins.shop import ShopMixin
from database.mixins.users import UsersMixin
from database.schema import (
    COLUMN_MIGRATIONS,
    DEFAULT_ECONOMY_CONFIG,
    DEFAULT_GROUP_FLAGS,
    DEFAULT_HOTZONE_PRESETS,
    DEFAULT_SHOP_CATEGORIES,
    SCHEMA,
)

logger = logging.getLogger(__name__)


class Database(UsersMixin, ShopMixin, GroupsMixin, AdminMixin):
    def __init__(self, path: str):
        self.path = path
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        self._conn: aiosqlite.Connection | None = None
        self._write_lock = asyncio.Lock()

    async def _ensure_conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            conn = await aiosqlite.connect(self.path, timeout=30.0)
            conn.row_factory = aiosqlite.Row
            await conn.execute("PRAGMA journal_mode = WAL;")
            await conn.execute("PRAGMA foreign_keys = ON;")
            await conn.execute("PRAGMA busy_timeout = 15000;")
            await conn.execute("PRAGMA synchronous = NORMAL;")
            await conn.execute("PRAGMA temp_store = MEMORY;")
            self._conn = conn
        return self._conn

    @contextlib.asynccontextmanager
    async def connect(self):
        """Возвращает переиспользуемое соединение с БД."""
        conn = await self._ensure_conn()
        yield conn

    @contextlib.asynccontextmanager
    async def transaction(self):
        """Атомарная транзакция записи с блокировкой от конкурентных фоновых задач."""
        async with self._write_lock:
            db = await self._ensure_conn()
            await db.execute("BEGIN IMMEDIATE")
            try:
                yield db
                await db.commit()
            except Exception:
                await db.rollback()
                raise

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    async def init(self) -> None:
        async with self._write_lock:
            db = await self._ensure_conn()
            await db.executescript(SCHEMA)
            await self._migrate_legacy_tables(db)

            await db.executemany(
                "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                [(k, str(v)) for k, v in DEFAULT_ECONOMY_CONFIG.items()],
            )

            cur_c = await db.execute("SELECT COUNT(*) AS cnt FROM shop_categories")
            row_c = await cur_c.fetchone()
            if row_c and int(row_c["cnt"]) == 0:
                await db.executemany(
                    "INSERT OR IGNORE INTO shop_categories (slug, title, sort_order) VALUES (?, ?, ?)",
                    DEFAULT_SHOP_CATEGORIES,
                )

            cur_h = await db.execute("SELECT COUNT(*) AS cnt FROM hotzone_presets")
            row_h = await cur_h.fetchone()
            if row_h and int(row_h["cnt"]) == 0:
                await db.executemany(
                    "INSERT INTO hotzone_presets (name, x, z, radius, is_enabled) VALUES (?, ?, ?, ?, 1)",
                    DEFAULT_HOTZONE_PRESETS,
                )

            cur_f = await db.execute("SELECT COUNT(*) AS cnt FROM group_flags")
            row_f = await cur_f.fetchone()
            if row_f and int(row_f["cnt"]) == 0:
                await db.executemany(
                    "INSERT OR IGNORE INTO group_flags (name, photo_file_id) VALUES (?, NULL)",
                    [(name,) for name in DEFAULT_GROUP_FLAGS],
                )

            await db.commit()
    async def _migrate_legacy_tables(self, db: aiosqlite.Connection) -> None:
        """Декларативное добавление недостающих колонок в существующие таблицы."""
        for table, columns in COLUMN_MIGRATIONS.items():
            cur = await db.execute(f"PRAGMA table_info({table})")
            existing = {r["name"] for r in await cur.fetchall()}
            for col_name, col_def in columns:
                if col_name not in existing:
                    await db.execute(f"ALTER TABLE {table} ADD COLUMN {col_name} {col_def}")
                    if table == "groups" and col_name == "updated_at":
                        await db.execute("UPDATE groups SET updated_at = created_at WHERE updated_at IS NULL")
                    elif table == "tickets" and col_name == "updated_at":
                        await db.execute("UPDATE tickets SET updated_at = created_at WHERE updated_at IS NULL")
                    elif table == "autoban_zones" and col_name == "ban_hours" and "ban_days" in existing:
                        await db.execute("UPDATE autoban_zones SET ban_hours = ban_days * 24 WHERE ban_days > 0")

    async def execute(self, query: str, params: tuple = ()) -> int:
        async with self._write_lock:
            db = await self._ensure_conn()
            cursor = await db.execute(query, params)
            await db.commit()
            return cursor.lastrowid or 0

    async def fetchone(self, query: str, params: tuple = ()) -> aiosqlite.Row | None:
        db = await self._ensure_conn()
        cursor = await db.execute(query, params)
        return await cursor.fetchone()

    async def fetchall(self, query: str, params: tuple = ()) -> list[aiosqlite.Row]:
        db = await self._ensure_conn()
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
            try:
                cfg[str(r["key"])] = int(r["value"])
            except (TypeError, ValueError):
                pass
        return cfg

    async def get_hotzone_hours(self) -> list[int]:
        raw = await self.get_setting("hotzone_prime_hours")
        if not raw:
            return [19]
        hours = [int(p.strip()) for p in raw.split(",") if p.strip().isdigit() and 0 <= int(p.strip()) <= 23]
        return sorted(set(hours)) or [19]

    async def set_hotzone_hours(self, hours: list[int]) -> None:
        clean = sorted({int(h) for h in hours if 0 <= int(h) <= 23}) or [19]
        await self.set_setting("hotzone_prime_hours", ",".join(str(h) for h in clean))

