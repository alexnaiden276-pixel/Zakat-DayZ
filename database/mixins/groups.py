import math
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

import aiosqlite

if TYPE_CHECKING:
    from database.db import Database


class GroupsMixin:
    # ==================== ГРУППИРОВКИ И КЛАНОВЫЕ ФЛАГИ ====================

    async def get_group_members(self: "Database", group_id: int) -> list[aiosqlite.Row]:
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

    async def get_group_flags_list(self: "Database") -> list[aiosqlite.Row]:
        return await self.fetchall("SELECT * FROM group_flags ORDER BY id ASC")

    async def get_group_flag_by_id(self: "Database", flag_id: int) -> aiosqlite.Row | None:
        return await self.fetchone("SELECT * FROM group_flags WHERE id = ?", (flag_id,))

    async def get_group_flag_photo(self: "Database", flag_name: str) -> str | None:
        if not flag_name or flag_name.strip().lower() == "без флага":
            return None
        row = await self.fetchone(
            "SELECT photo_file_id FROM group_flags WHERE name = ? COLLATE NOCASE",
            (flag_name.strip(),),
        )
        return str(row["photo_file_id"]) if row and row["photo_file_id"] else None

    async def add_group_flag(self: "Database", name: str, photo_file_id: str | None = None) -> int:
        return await self.execute(
            "INSERT INTO group_flags (name, photo_file_id) VALUES (?, ?)",
            (name.strip(), photo_file_id),
        )

    async def update_group_flag_photo(self: "Database", flag_id: int, photo_file_id: str | None) -> None:
        await self.execute(
            "UPDATE group_flags SET photo_file_id = ? WHERE id = ?",
            (photo_file_id, flag_id),
        )

    async def rename_group_flag(self: "Database", flag_id: int, new_name: str) -> str | None:
        clean_new = new_name.strip()
        async with self.transaction() as db:
            cur = await db.execute("SELECT name FROM group_flags WHERE id = ?", (flag_id,))
            row = await cur.fetchone()
            if not row:
                return None
            old_name = str(row["name"])
            await db.execute("UPDATE group_flags SET name = ? WHERE id = ?", (clean_new, flag_id))
            await db.execute(
                "UPDATE groups SET flag_name = ? WHERE flag_name = ? COLLATE NOCASE",
                (clean_new, old_name),
            )
            return old_name

    async def delete_group_flag(self: "Database", flag_id: int) -> str | None:
        async with self.transaction() as db:
            cur = await db.execute("SELECT name FROM group_flags WHERE id = ?", (flag_id,))
            row = await cur.fetchone()
            if not row:
                return None
            old_name = str(row["name"])
            await db.execute("DELETE FROM group_flags WHERE id = ?", (flag_id,))
            await db.execute(
                "UPDATE groups SET flag_name = 'Без флага' WHERE flag_name = ? COLLATE NOCASE",
                (old_name,),
            )
            return old_name
    async def create_group_with_payment(
        self: "Database",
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

        async with self.transaction() as db:
            cur_u = await db.execute(
                "SELECT id, balance, group_id FROM users WHERE id = ?", (user_id,)
            )
            user = await cur_u.fetchone()
            if not user:
                return False, "Пользователь не найден.", None

            if user["group_id"]:
                return False, "Вы уже состоите в группировке.", None

            cur_dup = await db.execute(
                "SELECT id FROM groups WHERE name = ? COLLATE NOCASE OR tag = ? COLLATE NOCASE LIMIT 1",
                (clean_name, clean_tag),
            )
            if await cur_dup.fetchone():
                return False, "Группировка с таким названием или тегом уже существует.", None

            balance = int(user["balance"] or 0)
            if cost > 0 and balance < cost:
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
            return True, "OK", group_id

    async def transfer_group_leadership(self: "Database", group_id: int, new_leader_user_id: int) -> bool:
        """Передаёт права Главы другому участнику группировки."""
        async with self.transaction() as db:
            cur_g = await db.execute("SELECT leader_id FROM groups WHERE id = ?", (group_id,))
            group = await cur_g.fetchone()
            if not group:
                return False

            cur_u = await db.execute(
                "SELECT id, group_id FROM users WHERE id = ?", (new_leader_user_id,)
            )
            target = await cur_u.fetchone()
            if not target or int(target["group_id"] or 0) != group_id:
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
            return True

    async def admin_add_user_to_group(self: "Database", group_id: int, user_id: int, role: str = "player") -> None:
        """Принудительно добавляет игрока в клан (для админ-панели)."""
        async with self.transaction() as db:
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

    async def dissolve_group_by_id(self: "Database", group_id: int) -> tuple[int | None, bool]:
        """Удаляет группу из БД и возвращает (topic_message_id, topic_has_photo)."""
        async with self.transaction() as db:
            cur_g = await db.execute(
                "SELECT topic_message_id, topic_has_photo FROM groups WHERE id = ?", (group_id,)
            )
            group = await cur_g.fetchone()
            if not group:
                return None, False
            msg_id = int(group["topic_message_id"]) if group["topic_message_id"] else None
            has_photo = bool(group["topic_has_photo"])

            await db.execute(
                "UPDATE users SET group_id = NULL, role = 'player' WHERE group_id = ?",
                (group_id,),
            )
            await db.execute("DELETE FROM groups WHERE id = ?", (group_id,))
            return msg_id, has_photo
    # ==================== ЕДИНАЯ ОХРАНА КЛАНОВЫХ БАЗ ====================

    async def get_group_alarm(self: "Database", group_id: int) -> aiosqlite.Row | None:
        return await self.fetchone("SELECT * FROM group_alarms WHERE group_id = ?", (group_id,))

    async def get_all_group_alarms_admin(self: "Database") -> list[aiosqlite.Row]:
        """Возвращает все установленные охранные точки кланов для админ-панели."""
        return await self.fetchall(
            """SELECT a.*, g.name AS group_name, g.tag AS group_tag
               FROM group_alarms a
               JOIN groups g ON g.id = a.group_id
               ORDER BY g.name ASC"""
        )

    async def get_all_active_group_alarms(self: "Database") -> list[aiosqlite.Row]:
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
        self: "Database",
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
        self: "Database",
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

        async with self.transaction() as db:
            cur_u = await db.execute("SELECT balance, group_id, role FROM users WHERE id = ?", (user_id,))
            user = await cur_u.fetchone()
            if not user or int(user["group_id"] or 0) != group_id or user["role"] != "leader":
                return False, "Подключать охрану и задавать координаты может только Глава группировки."

            cur_a = await db.execute("SELECT group_id FROM group_alarms WHERE group_id = ?", (group_id,))
            if await cur_a.fetchone():
                return False, "Координаты базы уже установлены. Для смены сначала сбросьте текущую охрану."

            balance = int(user["balance"] or 0)
            if cost > 0 and balance < cost:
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
            return True, "OK"

    async def extend_group_alarm_with_payment(
        self: "Database",
        group_id: int,
        user_id: int,
        cost: int,
        add_hours: int,
    ) -> tuple[bool, str, str | None]:
        """Любой участник клана продлевает единую охрану базы и сбрасывает флаги напоминаний."""
        cost = max(0, int(cost))
        hours = max(1, int(add_hours))
        now_utc = datetime.now(timezone.utc)
        async with self.transaction() as db:
            cur_u = await db.execute("SELECT balance, group_id FROM users WHERE id = ?", (user_id,))
            user = await cur_u.fetchone()
            if not user or int(user["group_id"] or 0) != group_id:
                return False, "Вы не состоите в этой группировке.", None

            cur_a = await db.execute("SELECT expires_at FROM group_alarms WHERE group_id = ?", (group_id,))
            alarm = await cur_a.fetchone()
            if not alarm:
                return False, "Охранная система ещё не подключена Главой клана.", None

            balance = int(user["balance"] or 0)
            if cost > 0 and balance < cost:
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
            return True, "OK", new_expires_str
    async def toggle_group_alarm(self: "Database", group_id: int) -> bool | None:
        alarm = await self.get_group_alarm(group_id)
        if not alarm:
            return None
        new_state = 0 if int(alarm["is_enabled"]) == 1 else 1
        await self.execute(
            "UPDATE group_alarms SET is_enabled = ? WHERE group_id = ?",
            (new_state, group_id),
        )
        return bool(new_state)

    async def delete_group_alarm(self: "Database", group_id: int) -> None:
        await self.execute("DELETE FROM group_alarms WHERE group_id = ?", (group_id,))

    # ==================== ОЧЕРЕДЬ ОЖИДАНИЯ ПОДНЯТИЯ ФЛАГА ====================

    async def create_pending_base_security(
        self: "Database",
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

    async def get_pending_base_security(self: "Database", group_id: int) -> aiosqlite.Row | None:
        return await self.fetchone(
            "SELECT * FROM pending_base_security WHERE group_id = ?",
            (group_id,),
        )

    async def get_all_pending_base_security(self: "Database") -> list[aiosqlite.Row]:
        return await self.fetchall(
            """SELECT p.*, g.name AS group_name, g.tag AS group_tag
               FROM pending_base_security p
               JOIN groups g ON g.id = p.group_id"""
        )

    async def remove_pending_base_security(self: "Database", group_id: int) -> None:
        await self.execute("DELETE FROM pending_base_security WHERE group_id = ?", (group_id,))

    # ==================== БЕЛЫЙ СПИСОК СОЮЗНИКОВ И ЖУРНАЛ ОХРАНЫ ====================

    async def get_group_alarm_allies(self: "Database", group_id: int) -> list[aiosqlite.Row]:
        return await self.fetchall(
            "SELECT * FROM group_alarm_allies WHERE group_id = ? ORDER BY id ASC",
            (group_id,),
        )

    async def is_player_allied_to_group(
        self: "Database",
        group_id: int,
        user_id: int | None,
        player_group_id: int | None,
    ) -> bool:
        if player_group_id and player_group_id == group_id:
            return True
        if not player_group_id and not user_id:
            return False

        row = await self.fetchone(
            """SELECT 1 FROM group_alarm_allies
               WHERE group_id = ?
                 AND (
                     (ally_type = 'clan' AND ally_target_id = ?)
                     OR (ally_type = 'player' AND ally_target_id = ?)
                 )
               LIMIT 1""",
            (group_id, player_group_id or -1, user_id or -1),
        )
        return row is not None

    async def add_group_alarm_ally(
        self: "Database",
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

    async def remove_group_alarm_ally(self: "Database", group_id: int, ally_row_id: int) -> None:
        await self.execute(
            "DELETE FROM group_alarm_allies WHERE group_id = ? AND id = ?",
            (group_id, ally_row_id),
        )

    async def add_group_alarm_log(
        self: "Database",
        group_id: int,
        intruder_nick: str,
        event_type: str,
        details: str = "",
    ) -> None:
        async with self.transaction() as db:
            await db.execute(
                """INSERT INTO group_alarm_logs (group_id, intruder_nick, event_type, details)
                   VALUES (?, ?, ?, ?)""",
                (group_id, intruder_nick.strip(), event_type, details.strip()),
            )
            await db.execute(
                """DELETE FROM group_alarm_logs
                   WHERE group_id = ? AND id NOT IN (
                       SELECT id FROM group_alarm_logs WHERE group_id = ? ORDER BY id DESC LIMIT 25
                   )""",
                (group_id, group_id),
            )

    async def get_group_alarm_logs(self: "Database", group_id: int, limit: int = 15) -> list[aiosqlite.Row]:
        return await self.fetchall(
            """SELECT * FROM group_alarm_logs
               WHERE group_id = ?
               ORDER BY id DESC LIMIT ?""",
            (group_id, int(limit)),
        )

