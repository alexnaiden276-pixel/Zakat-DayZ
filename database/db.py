import asyncio
import contextlib
import logging
import os
from datetime import timedelta, timezone

import aiosqlite

from database.mixins.achievements import AchievementsMixin
from database.mixins.admin import AdminMixin
from database.mixins.bounty import BountyMixin
from database.mixins.groups import GroupsMixin
from database.mixins.shop import ShopMixin
from database.mixins.users import UsersMixin
from database.schema import (
    COLUMN_MIGRATIONS,
    DEFAULT_ACHIEVEMENTS,
    DEFAULT_ECONOMY_CONFIG,
    DEFAULT_GROUP_FLAGS,
    DEFAULT_HOTZONE_PRESETS,
    DEFAULT_SHOP_CATEGORIES,
    SCHEMA,
)

logger = logging.getLogger(__name__)
MSK_TZ = timezone(timedelta(hours=3))


class Database(UsersMixin, ShopMixin, GroupsMixin, AdminMixin, BountyMixin, AchievementsMixin):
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
        """Безопасно завершает активную запись, сбрасывает WAL-журнал и закрывает соединение."""
        async with self._write_lock:
            if self._conn is not None:
                try:
                    await self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
                except Exception as err:
                    logger.warning("Не удалось выполнить wal_checkpoint при закрытии БД: %s", err)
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

            cur_a = await db.execute("SELECT COUNT(*) AS cnt FROM achievements")
            row_a = await cur_a.fetchone()
            if row_a and int(row_a["cnt"]) == 0:
                await db.executemany(
                    """
                    INSERT OR IGNORE INTO achievements
                    (code, category, icon, title, description, metric, target_value, reward_coins, is_enabled, sort_order)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
                    """,
                    DEFAULT_ACHIEVEMENTS,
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

    async def update_economy_setting(self, key: str, value: int | float | str) -> None:
        """Обновляет параметр экономики в таблице settings."""
        await self.set_setting(str(key), str(value))

    async def get_hotzone_hours(self) -> list[int]:
        raw = await self.get_setting("hotzone_prime_hours")
        if not raw:
            return [19]
        hours = [int(p.strip()) for p in raw.split(",") if p.strip().isdigit() and 0 <= int(p.strip()) <= 23]
        return sorted(set(hours)) or [19]

    async def set_hotzone_hours(self, hours: list[int]) -> None:
        clean = sorted({int(h) for h in hours if 0 <= int(h) <= 23}) or [19]
        await self.set_setting("hotzone_prime_hours", ",".join(str(h) for h in clean))
