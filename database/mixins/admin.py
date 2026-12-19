from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

import aiosqlite

if TYPE_CHECKING:
    from database.db import Database


class AdminMixin:
    # ==================== ПОДДЕРЖКА (ТИКЕТЫ) ====================

    async def get_open_ticket_by_user(self: "Database", user_id: int) -> aiosqlite.Row | None:
        """Возвращает активный (открытый) тикет игрока, если он есть."""
        return await self.fetchone(
            "SELECT * FROM tickets WHERE user_id = ? AND status = 'open' ORDER BY id DESC LIMIT 1",
            (user_id,),
        )

    async def create_ticket(
        self: "Database",
        user_id: int,
        body: str,
        category: str = "other",
        media_type: str | None = None,
        media_file_id: str | None = None,
    ) -> tuple[int, int]:
        """Создаёт тикет и первое сообщение игрока. Возвращает (ticket_id, msg_row_id)."""
        async with self.transaction() as db:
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
            return ticket_id, msg_row_id

    async def add_ticket_message(
        self: "Database",
        ticket_id: int,
        sender_id: int,
        body: str,
        admin_message_id: int | None = None,
        sender_role: str = "user",
        media_type: str | None = None,
        media_file_id: str | None = None,
    ) -> int:
        """Добавляет сообщение в переписку по тикету и обновляет метку updated_at."""
        async with self.transaction() as db:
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
            return msg_id

    async def set_ticket_card_message_id(
        self: "Database",
        ticket_id: int,
        admin_card_message_id: int,
        first_msg_row_id: int | None = None,
    ) -> None:
        """Привязывает ID сообщения карточки в админ-чате к тикету и первому сообщению."""
        async with self.transaction() as db:
            await db.execute(
                "UPDATE tickets SET admin_card_message_id = ? WHERE id = ?",
                (admin_card_message_id, ticket_id),
            )
            if first_msg_row_id:
                await db.execute(
                    "UPDATE ticket_messages SET admin_message_id = ? WHERE id = ?",
                    (admin_card_message_id, first_msg_row_id),
                )

    async def set_ticket_message_admin_id(self: "Database", msg_row_id: int, admin_message_id: int) -> None:
        await self.execute(
            "UPDATE ticket_messages SET admin_message_id = ? WHERE id = ?",
            (admin_message_id, msg_row_id),
        )
    async def get_ticket(self: "Database", ticket_id: int) -> aiosqlite.Row | None:
        return await self.fetchone("SELECT * FROM tickets WHERE id = ?", (ticket_id,))

    async def get_ticket_by_admin_message(self: "Database", admin_message_id: int) -> aiosqlite.Row | None:
        """Находит тикет по ID карточки или любого реплая в админ-чате одним запросом."""
        return await self.fetchone(
            """SELECT t.*
               FROM tickets t
               LEFT JOIN ticket_messages tm ON tm.ticket_id = t.id AND tm.admin_message_id = ?
               WHERE t.admin_card_message_id = ? OR tm.id IS NOT NULL
               ORDER BY CASE WHEN t.admin_card_message_id = ? THEN 0 ELSE 1 END, tm.id DESC
               LIMIT 1""",
            (admin_message_id, admin_message_id, admin_message_id),
        )

    async def get_ticket_messages(self: "Database", ticket_id: int) -> list[aiosqlite.Row]:
        """Возвращает всю историю сообщений по тикету."""
        return await self.fetchall(
            """SELECT tm.*, u.game_nick AS sender_nick
               FROM ticket_messages tm
               LEFT JOIN users u ON u.id = tm.sender_id
               WHERE tm.ticket_id = ?
               ORDER BY tm.id ASC""",
            (ticket_id,),
        )

    async def close_ticket(self: "Database", ticket_id: int) -> None:
        await self.execute(
            """UPDATE tickets
               SET status = 'closed',
                   closed_at = CURRENT_TIMESTAMP,
                   updated_at = CURRENT_TIMESTAMP
               WHERE id = ?""",
            (ticket_id,),
        )

    async def reopen_ticket(self: "Database", ticket_id: int) -> None:
        await self.execute(
            """UPDATE tickets
               SET status = 'open',
                   closed_at = NULL,
                   updated_at = CURRENT_TIMESTAMP
               WHERE id = ?""",
            (ticket_id,),
        )

    async def get_player_support_context(self: "Database", user_id: int) -> dict:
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

    async def get_stale_open_tickets(self: "Database", inactive_hours: int = 48) -> list[aiosqlite.Row]:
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
    # ==================== ЗОНЫ ГЕО-АВТОБАНА И ВРЕМЕННЫЕ БАНЫ ====================

    async def get_autoban_zones(self: "Database", kind: str | None = None) -> list[aiosqlite.Row]:
        if kind:
            return await self.fetchall(
                "SELECT * FROM autoban_zones WHERE kind = ? COLLATE NOCASE ORDER BY id ASC",
                (kind.strip(),),
            )
        return await self.fetchall("SELECT * FROM autoban_zones ORDER BY id ASC")

    async def add_autoban_zone(
        self: "Database",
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

    async def delete_autoban_zone(self: "Database", zone_id: int) -> None:
        await self.execute("DELETE FROM autoban_zones WHERE id = ?", (zone_id,))

    async def upsert_logout_warning(
        self: "Database",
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

    async def get_all_logout_warnings(self: "Database") -> list[aiosqlite.Row]:
        return await self.fetchall("SELECT * FROM autoban_logout_warnings ORDER BY expires_at ASC")

    async def remove_logout_warning(self: "Database", game_nick: str) -> bool:
        async with self.transaction() as db:
            cur = await db.execute(
                "DELETE FROM autoban_logout_warnings WHERE game_nick = ? COLLATE NOCASE",
                (game_nick.strip(),),
            )
            return (cur.rowcount or 0) > 0

    async def add_temp_ban(self: "Database", game_nick: str, reason: str, ban_hours: int) -> str:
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

    async def get_all_temp_bans(self: "Database") -> list[aiosqlite.Row]:
        return await self.fetchall("SELECT * FROM temp_bans ORDER BY expires_at ASC")

    async def remove_temp_ban(self: "Database", game_nick: str) -> None:
        await self.execute("DELETE FROM temp_bans WHERE game_nick = ? COLLATE NOCASE", (game_nick.strip(),))

    # ==================== ОПАСНЫЕ ЗОНЫ (КРОВАВЫЙ ЧАС) ====================

    async def get_hotzone_presets(self: "Database", only_enabled: bool = False) -> list[aiosqlite.Row]:
        if only_enabled:
            return await self.fetchall("SELECT * FROM hotzone_presets WHERE is_enabled = 1 ORDER BY id ASC")
        return await self.fetchall("SELECT * FROM hotzone_presets ORDER BY id ASC")

    async def get_hotzone_preset(self: "Database", preset_id: int) -> aiosqlite.Row | None:
        return await self.fetchone("SELECT * FROM hotzone_presets WHERE id = ?", (preset_id,))

    async def add_hotzone_preset(self: "Database", name: str, x: float, z: float, radius: float) -> int:
        return await self.execute(
            "INSERT INTO hotzone_presets (name, x, z, radius, is_enabled) VALUES (?, ?, ?, ?, 1)",
            (name.strip(), float(x), float(z), float(radius)),
        )

    async def toggle_hotzone_preset(self: "Database", preset_id: int) -> None:
        await self.execute(
            "UPDATE hotzone_presets SET is_enabled = CASE WHEN is_enabled = 1 THEN 0 ELSE 1 END WHERE id = ?",
            (preset_id,),
        )

    async def delete_hotzone_preset(self: "Database", preset_id: int) -> bool:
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
        self: "Database",
        preset_id: int,
        status: str,
        salary_mult: float,
        kill_mult: float,
        starts_at: str,
        ends_at: str,
    ) -> aiosqlite.Row | None:
        async with self.transaction() as db:
            await db.execute(
                "UPDATE hotzone_events SET status = 'finished' WHERE status IN ('announced', 'active')"
            )
            cur = await db.execute(
                """INSERT INTO hotzone_events (preset_id, status, salary_mult, kill_mult, starts_at, ends_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (preset_id, status, float(salary_mult), float(kill_mult), starts_at, ends_at),
            )
            event_id = cur.lastrowid

        if not event_id:
            return None
        return await self.fetchone(
            """SELECT e.*, p.name, p.x, p.z, p.radius
               FROM hotzone_events e
               JOIN hotzone_presets p ON p.id = e.preset_id
               WHERE e.id = ?""",
            (event_id,),
        )

    async def get_current_hotzone_event(self: "Database") -> aiosqlite.Row | None:
        return await self.fetchone(
            """SELECT e.*, p.name, p.x, p.z, p.radius
               FROM hotzone_events e
               JOIN hotzone_presets p ON p.id = e.preset_id
               WHERE e.status IN ('announced', 'active')
               ORDER BY e.id DESC
               LIMIT 1"""
        )

    async def update_hotzone_event_status(self: "Database", event_id: int, status: str) -> None:
        await self.execute(
            "UPDATE hotzone_events SET status = ? WHERE id = ?",
            (status, event_id),
        )

    async def finish_all_hotzone_events(self: "Database") -> None:
        await self.execute(
            "UPDATE hotzone_events SET status = 'finished' WHERE status IN ('announced', 'active')"
        )

