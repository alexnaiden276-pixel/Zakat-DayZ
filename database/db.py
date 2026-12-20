import asyncio
import contextlib
import logging
import os
from datetime import timedelta, timezone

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
MSK_TZ = timezone(timedelta(hours=3))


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

            await self._init_hunting_rewards(db)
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

    # ==================== ОХОТА НА ЗВЕРЕЙ ====================

    async def _init_hunting_rewards(self, db: aiosqlite.Connection) -> None:
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS hunting_rewards (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                class_prefix TEXT UNIQUE NOT NULL,
                display_name TEXT NOT NULL,
                reward INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        cur = await db.execute("SELECT COUNT(*) AS cnt FROM hunting_rewards")
        row = await cur.fetchone()
        if row and int(row["cnt"]) == 0:
            default_animals = [
                ("Animal_UrsusArctos", "🐻 Медведь", 500),
                ("Animal_CanisLupus", "🐺 Волк", 200),
                ("Animal_SusScrofa", "🐗 Кабан", 150),
                ("Animal_CervusElaphus", "🦌 Олень", 150),
                ("Animal_CapreolusCapreolus", "🦌 Косуля", 100),
                ("Animal_BosTaurus", "🐄 Корова", 80),
                ("Animal_SusDomesticus", "🐖 Свинья", 60),
                ("Animal_OvisAries", "🐑 Овца", 60),
                ("Animal_CapraHircus", "🐐 Коза", 60),
                ("Animal_LepusEuropaeus", "🐇 Заяц", 30),
                ("Animal_GallusGallus", "🐓 Курица", 20),
            ]
            await db.executemany(
                "INSERT INTO hunting_rewards (class_prefix, display_name, reward) VALUES (?, ?, ?)",
                default_animals,
            )

    async def get_hunting_animals(self) -> list[aiosqlite.Row]:
        return await self.fetchall(
            "SELECT id, class_prefix, display_name, reward FROM hunting_rewards ORDER BY reward DESC, id ASC"
        )

    async def get_hunting_animal(self, animal_id: int) -> aiosqlite.Row | None:
        return await self.fetchone(
            "SELECT id, class_prefix, display_name, reward FROM hunting_rewards WHERE id = ?",
            (animal_id,),
        )

    async def upsert_hunting_animal(self, class_prefix: str, display_name: str, reward: int) -> None:
        await self.execute(
            """
            INSERT INTO hunting_rewards (class_prefix, display_name, reward)
            VALUES (?, ?, ?)
            ON CONFLICT(class_prefix) DO UPDATE SET
                display_name = excluded.display_name,
                reward = excluded.reward
            """,
            (class_prefix.strip(), display_name.strip(), int(reward)),
        )

    async def update_hunting_animal_reward(self, animal_id: int, reward: int) -> None:
        await self.execute(
            "UPDATE hunting_rewards SET reward = ? WHERE id = ?",
            (int(reward), animal_id),
        )

    async def delete_hunting_animal(self, animal_id: int) -> None:
        await self.execute("DELETE FROM hunting_rewards WHERE id = ?", (animal_id,))

    async def reward_animal_hunt(self, killer_nick: str, amount: int, animal_name: str) -> tuple[int, int] | None:
        """Начисляет награду за добычу зверя и записывает транзакцию. Возвращает (telegram_id, new_balance)."""
        if amount <= 0:
            return None

        async with self.transaction() as conn:
            cur = await conn.execute(
                "SELECT id, telegram_id, balance FROM users WHERE game_nick = ? COLLATE NOCASE",
                (killer_nick,),
            )
            user = await cur.fetchone()
            if not user:
                return None

            user_id = int(user["id"])
            tg_id = user["telegram_id"]
            new_bal = int(user["balance"] or 0) + int(amount)

            await conn.execute("UPDATE users SET balance = ? WHERE id = ?", (new_bal, user_id))
            await conn.execute(
                "INSERT INTO transactions (sender_id, receiver_id, amount, kind) VALUES (NULL, ?, ?, ?)",
                (user_id, int(amount), f"Охота: {animal_name}"),
            )
            return (int(tg_id), new_bal) if tg_id else None
