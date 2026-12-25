import asyncio
import contextlib
import logging
import os
from datetime import timedelta, timezone
from typing import Any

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

            try:
                from seed_shop import seed_shop_if_empty

                added_items = await seed_shop_if_empty(db, "types.xml")
                if added_items > 0:
                    logger.info("[BOOT] Магазин автоматически наполнен из types.xml: %d товаров.", added_items)
            except FileNotFoundError:
                logger.warning("[BOOT] Файл types.xml не найден — автозаполнение магазина пропущено.")
            except Exception as shop_err:
                logger.error("[BOOT] Ошибка автозаполнения магазина: %s", shop_err, exc_info=True)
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

            await db.executescript(
                """
                CREATE TABLE IF NOT EXISTS territory_presets (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    x REAL NOT NULL,
                    z REAL NOT NULL,
                    radius REAL NOT NULL DEFAULT 150.0,
                    enabled INTEGER NOT NULL DEFAULT 1
                );

                CREATE TABLE IF NOT EXISTS territory_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    preset_id INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    x REAL NOT NULL,
                    z REAL NOT NULL,
                    radius REAL NOT NULL DEFAULT 150.0,
                    status TEXT NOT NULL DEFAULT 'announced',
                    holder_group_id INTEGER,
                    holder_group_name TEXT,
                    holder_nick TEXT,
                    hold_started_at TEXT,
                    hold_required_min INTEGER NOT NULL DEFAULT 15,
                    reward_coins INTEGER NOT NULL DEFAULT 10000,
                    spawn_crate INTEGER NOT NULL DEFAULT 1,
                    starts_at TEXT NOT NULL,
                    ends_at TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );

                CREATE TABLE IF NOT EXISTS territory_owner (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    group_id INTEGER,
                    group_name TEXT,
                    location_name TEXT,
                    captured_at TEXT,
                    bonus_salary_pct INTEGER NOT NULL DEFAULT 20
                );
                """
            )
            cur_tw = await db.execute("SELECT COUNT(*) AS cnt FROM territory_presets")
            row_tw = await cur_tw.fetchone()
            if row_tw and int(row_tw["cnt"]) == 0:
                await db.executemany(
                    "INSERT INTO territory_presets (name, x, z, radius, enabled) VALUES (?, ?, ?, ?, 1)",
                    [
                        ("Замок Зуб", 6532.0, 5598.0, 150.0),
                        ("Радиовышка Алтарь", 8154.0, 9145.0, 150.0),
                        ("Замок Дьявола", 6892.0, 11432.0, 150.0),
                        ("Холм над Зеленогорском", 2435.0, 5210.0, 150.0),
                    ],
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

    async def get_hotzone_days(self) -> list[int]:
        """Возвращает дни недели (0=Пн .. 6=Вс) для запуска Опасных зон (по умолчанию Пн, Ср, Пт, Вс)."""
        raw = await self.get_setting("hotzone_prime_days")
        if raw is None:
            return [0, 2, 4, 6]
        return sorted({int(p.strip()) for p in raw.split(",") if p.strip().isdigit() and 0 <= int(p.strip()) <= 6})

    async def set_hotzone_days(self, days: list[int]) -> None:
        clean = sorted({int(d) for d in days if 0 <= int(d) <= 6})
        await self.set_setting("hotzone_prime_days", ",".join(str(d) for d in clean))
    # ==================== МЕТОДЫ БИТВЫ ЗА ТЕРРИТОРИЮ ====================

    async def get_territory_config(self) -> dict[str, Any]:
        """Возвращает все настройки Битвы за территорию с безопасными значениями по умолчанию."""
        defaults = {
            "tw_enabled": "1",
            "tw_days": "1,3,5",          # Вт, Чт, Сб (чередование с Опасными зонами Пн, Ср, Пт, Вс)
            "tw_hours": "20",            # Часы запуска по МСК через запятую
            "tw_announce_min": "15",     # За сколько минут анонсировать и подготовить JSON-арену
            "tw_duration_min": "60",     # Общая длительность битвы (мин.)
            "tw_hold_min": "15",         # Непрерывное удержание флага для досрочной победы (мин.)
            "tw_reward_coins": "10000",  # Призовой фонд монет
            "tw_spawn_crate": "1",       # Сбрасывать ли ящик с лутом у флагштока победителю (1/0)
            "tw_crate_items": "SeaChest:1,NailBox:2,Plastic_Explosive:2,M4A1:1",
            "tw_min_online": "0",        # Мин. онлайн для автозапуска
            "tw_bonus_salary_pct": "20", # Бонус к зарплате за онлайн для клана-владельца (%)
        }
        result: dict[str, Any] = {}
        for k, default_val in defaults.items():
            val = await self.get_setting(k)
            result[k] = val if val is not None else default_val
        return result

    async def get_territory_presets(self, only_enabled: bool = False) -> list[Any]:
        if only_enabled:
            return await self.fetchall("SELECT * FROM territory_presets WHERE enabled = 1 ORDER BY id")
        return await self.fetchall("SELECT * FROM territory_presets ORDER BY id")

    async def get_territory_preset(self, preset_id: int) -> Any:
        return await self.fetchone("SELECT * FROM territory_presets WHERE id = ?", (preset_id,))

    async def add_territory_preset(self, name: str, x: float, z: float, radius: float = 150.0) -> None:
        await self.execute(
            "INSERT INTO territory_presets (name, x, z, radius, enabled) VALUES (?, ?, ?, ?, 1)",
            (name.strip(), float(x), float(z), float(radius)),
        )

    async def toggle_territory_preset(self, preset_id: int) -> None:
        await self.execute(
            "UPDATE territory_presets SET enabled = CASE WHEN enabled = 1 THEN 0 ELSE 1 END WHERE id = ?",
            (preset_id,),
        )

    async def delete_territory_preset(self, preset_id: int) -> None:
        await self.execute("DELETE FROM territory_presets WHERE id = ?", (preset_id,))

    async def get_current_territory_event(self) -> Any:
        return await self.fetchone(
            "SELECT * FROM territory_events WHERE status IN ('announced', 'active') ORDER BY id DESC LIMIT 1"
        )

    async def create_territory_event(
        self,
        preset_id: int,
        name: str,
        x: float,
        z: float,
        radius: float,
        status: str,
        hold_required_min: int,
        reward_coins: int,
        spawn_crate: int,
        starts_at: str,
        ends_at: str,
    ) -> Any:
        await self.finish_all_territory_events()
        await self.execute(
            """
            INSERT INTO territory_events (
                preset_id, name, x, z, radius, status,
                hold_required_min, reward_coins, spawn_crate, starts_at, ends_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                preset_id, name, x, z, radius, status,
                hold_required_min, reward_coins, spawn_crate, starts_at, ends_at,
            ),
        )
        return await self.get_current_territory_event()

    async def update_territory_event_status(self, event_id: int, status: str) -> None:
        await self.execute("UPDATE territory_events SET status = ? WHERE id = ?", (status, event_id))

    async def set_territory_flag_holder(
        self,
        event_id: int,
        group_id: int,
        group_name: str,
        holder_nick: str,
        hold_started_at: str,
    ) -> None:
        await self.execute(
            """
            UPDATE territory_events
            SET holder_group_id = ?, holder_group_name = ?, holder_nick = ?, hold_started_at = ?
            WHERE id = ?
            """,
            (group_id, group_name, holder_nick, hold_started_at, event_id),
        )

    async def finish_all_territory_events(self) -> None:
        await self.execute(
            "UPDATE territory_events SET status = 'finished' WHERE status IN ('announced', 'active')"
        )

    async def set_territory_owner(
        self,
        group_id: int,
        group_name: str,
        location_name: str,
        captured_at: str,
        bonus_salary_pct: int = 20,
    ) -> None:
        await self.execute(
            """
            INSERT INTO territory_owner (id, group_id, group_name, location_name, captured_at, bonus_salary_pct)
            VALUES (1, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                group_id = excluded.group_id,
                group_name = excluded.group_name,
                location_name = excluded.location_name,
                captured_at = excluded.captured_at,
                bonus_salary_pct = excluded.bonus_salary_pct
            """,
            (group_id, group_name, location_name, captured_at, bonus_salary_pct),
        )

    async def get_territory_owner(self) -> Any:
        return await self.fetchone("SELECT * FROM territory_owner WHERE id = 1")
