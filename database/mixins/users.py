from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

import aiosqlite

from database.schema import DEFAULT_ECONOMY_CONFIG

if TYPE_CHECKING:
    from database.db import Database

MSK_TZ = timezone(timedelta(hours=3))


class UsersMixin:
    # ==================== ПОЛЬЗОВАТЕЛИ И КЭШ РЕГИСТРАЦИИ ====================

    async def get_user(self: "Database", telegram_id: int) -> aiosqlite.Row | None:
        return await self.fetchone("SELECT * FROM users WHERE telegram_id = ?", (telegram_id,))

    async def get_user_by_nick(self: "Database", game_nick: str) -> aiosqlite.Row | None:
        return await self.fetchone(
            "SELECT * FROM users WHERE game_nick = ? COLLATE NOCASE",
            (game_nick.strip(),),
        )

    async def create_user(self: "Database", telegram_id: int, game_nick: str, role: str = "player") -> int:
        eco = await self.get_economy_config()
        start_bonus = int(eco.get("eco_start_bonus", DEFAULT_ECONOMY_CONFIG["eco_start_bonus"]))
        async with self.transaction() as db:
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
            return uid

    async def cache_known_player(self: "Database", full_id: str, game_nick: str) -> None:
        if not full_id or len(full_id.strip()) < 8 or not game_nick or not game_nick.strip():
            return
        clean_full_id = full_id.strip()
        short_id = clean_full_id[-8:].lower()
        await self.execute(
            """
            INSERT INTO known_players (short_id, full_id, game_nick, updated_at)
            VALUES (?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(short_id) DO UPDATE SET
                full_id = excluded.full_id,
                game_nick = excluded.game_nick,
                updated_at = CURRENT_TIMESTAMP
            """,
            (short_id, clean_full_id, game_nick.strip()),
        )

    async def cache_known_players_batch(self: "Database", players: list[tuple[str, str]]) -> None:
        """Пакетно сохраняет/обновляет игроков из логов в локальный кэш."""
        rows_to_insert = [
            (full_id.strip()[-8:].lower(), full_id.strip(), game_nick.strip())
            for full_id, game_nick in players
            if full_id and len(full_id.strip()) >= 8 and game_nick and game_nick.strip()
        ]
        if not rows_to_insert:
            return

        async with self.transaction() as db:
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

    async def get_cached_player_by_short_id(self: "Database", short_id: str) -> tuple[str, str] | None:
        """Возвращает (game_nick, full_id) из локального кэша БД по последним 8 символам или полному ID."""
        clean = short_id.strip()
        if len(clean) < 8:
            return None
        target_short = clean[-8:].lower()
        row = await self.fetchone(
            "SELECT game_nick, full_id FROM known_players WHERE short_id = ?",
            (target_short,),
        )
        return (str(row["game_nick"]), str(row["full_id"])) if row else None

    async def get_known_player_full_id_by_nick(self: "Database", game_nick: str) -> str | None:
        """Возвращает сохранённый 44-символьный Bohemia/PSN ID игрока из кэша known_players."""
        row = await self.fetchone(
            """SELECT full_id FROM known_players
               WHERE game_nick = ? COLLATE NOCASE AND full_id IS NOT NULL AND full_id != ''
               ORDER BY updated_at DESC LIMIT 1""",
            (game_nick.strip(),),
        )
        return str(row["full_id"]).strip() if row else None

    async def get_known_player_nick_by_full_id(self: "Database", full_id: str) -> str | None:
        """Возвращает игровой ник по 44-символьному Bohemia/PSN ID из кэша known_players."""
        row = await self.fetchone(
            """SELECT game_nick FROM known_players
               WHERE full_id = ? COLLATE NOCASE LIMIT 1""",
            (full_id.strip(),),
        )
        return str(row["game_nick"]).strip() if row else None

    async def cleanup_expired_known_players(self: "Database", days: int = 14) -> int:
        """Удаляет из кэша known_players незарегистрированных игроков старше N дней (по умолчанию 14)."""
        async with self.transaction() as db:
            cur = await db.execute(
                """
                DELETE FROM known_players
                WHERE updated_at <= datetime('now', ?)
                  AND LOWER(game_nick) NOT IN (SELECT LOWER(game_nick) FROM users)
                """,
                (f"-{int(days)} days",),
            )
            return cur.rowcount or 0
    async def add_pending_registration(self: "Database", telegram_id: int, short_id: str) -> None:
        """Ставит заявку игрока в очередь ожидания обновления логов."""
        clean = short_id.strip()
        target_short = clean[-8:].lower() if len(clean) >= 8 else clean.lower()
        await self.execute(
            """
            INSERT INTO pending_registrations (telegram_id, short_id, created_at)
            VALUES (?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(telegram_id) DO UPDATE SET
                short_id = excluded.short_id,
                created_at = CURRENT_TIMESTAMP
            """,
            (telegram_id, target_short),
        )

    async def get_all_pending_registrations(self: "Database") -> list[aiosqlite.Row]:
        """Возвращает все активные заявки в очереди ожидания."""
        return await self.fetchall("SELECT telegram_id, short_id FROM pending_registrations")

    async def remove_pending_registration(self: "Database", telegram_id: int) -> None:
        """Удаляет заявку из очереди после завершения или отмены."""
        await self.execute(
            "DELETE FROM pending_registrations WHERE telegram_id = ?",
            (telegram_id,),
        )

    async def cleanup_expired_pending_registrations(self: "Database", hours: int = 24) -> None:
        """Удаляет просроченные заявки на регистрацию старше N часов."""
        await self.execute(
            "DELETE FROM pending_registrations WHERE created_at <= datetime('now', ?)",
            (f"-{int(hours)} hours",),
        )

    async def wipe_all_players_data(self: "Database") -> tuple[int, int]:
        """Обнуляет статистику, серию киллов, историю убийств и сбрасывает баланс игроков до стартового."""
        eco = await self.get_economy_config()
        start_bonus = int(eco.get("eco_start_bonus", DEFAULT_ECONOMY_CONFIG["eco_start_bonus"]))

        async with self.transaction() as db:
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
            return affected, start_bonus

    # ==================== ЭКОНОМИКА И ТРАНЗАКЦИИ ====================

    async def claim_daily_bonus(self: "Database", telegram_id: int) -> tuple[bool, str]:
        eco = await self.get_economy_config()
        bonus = int(eco.get("eco_daily_bonus", DEFAULT_ECONOMY_CONFIG["eco_daily_bonus"]))
        today_str = datetime.now(MSK_TZ).strftime("%Y-%m-%d")

        async with self.transaction() as db:
            cur = await db.execute(
                "SELECT id, last_daily_bonus FROM users WHERE telegram_id = ?",
                (telegram_id,),
            )
            user = await cur.fetchone()
            if not user:
                return False, "Пользователь не найден."

            if str(user["last_daily_bonus"] or "") == today_str:
                return False, "Вы уже забирали ежедневный бонус сегодня! Возвращайтесь завтра."

            await db.execute(
                "UPDATE users SET balance = balance + ?, last_daily_bonus = ? WHERE id = ?",
                (bonus, today_str, user["id"]),
            )
            await db.execute(
                "INSERT INTO transactions (sender_id, receiver_id, amount, kind) VALUES (NULL, ?, ?, 'daily_bonus')",
                (user["id"], bonus),
            )
            return True, f"✅ Вы получили ежедневный бонус: +{bonus} 🪙!"

    async def transfer(
        self: "Database", sender_db_id: int, target_nick: str, amount: int
    ) -> tuple[bool, str]:
        amount = int(amount)
        if amount <= 0:
            return False, "Сумма перевода должна быть больше 0."

        async with self.transaction() as db:
            cur_s = await db.execute("SELECT id, balance FROM users WHERE id = ?", (sender_db_id,))
            sender = await cur_s.fetchone()
            if not sender:
                return False, "Отправитель не найден."

            if int(sender["balance"] or 0) < amount:
                return False, f"Недостаточно средств (ваш баланс: {sender['balance']} 🪙)."

            cur_r = await db.execute(
                "SELECT id, game_nick FROM users WHERE game_nick = ? COLLATE NOCASE",
                (target_nick.strip(),),
            )
            receiver = await cur_r.fetchone()
            if not receiver:
                return False, f"Игрок «{target_nick}» не найден."

            if int(receiver["id"]) == sender_db_id:
                return False, "Нельзя переводить монеты самому себе."

            await db.execute("UPDATE users SET balance = balance - ? WHERE id = ?", (amount, sender_db_id))
            await db.execute("UPDATE users SET balance = balance + ? WHERE id = ?", (amount, receiver["id"]))
            await db.execute(
                "INSERT INTO transactions (sender_id, receiver_id, amount, kind) VALUES (?, ?, ?, 'transfer')",
                (sender_db_id, receiver["id"], amount),
            )
            return True, f"✅ Переведено {amount} 🪙 игроку {receiver['game_nick']}."
    async def adjust_user_balance(self: "Database", user_id: int, delta: int, kind: str = "admin_adjust") -> int:
        """Изменяет баланс пользователя на delta (может быть отрицательным) и возвращает новый баланс."""
        delta = int(delta)
        async with self.transaction() as db:
            cur = await db.execute("SELECT balance FROM users WHERE id = ?", (user_id,))
            row = await cur.fetchone()
            if not row:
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
            return new_bal

    async def reward_online_players_map(self: "Database", rewards_map: dict[str, int]) -> int:
        """Пакетно начисляет зарплату за онлайн (с учётом буста x3 в Опасной зоне)."""
        clean_rewards: dict[str, int] = {}
        for game_nick, raw_amount in rewards_map.items():
            amount = int(raw_amount)
            nick_key = game_nick.strip().lower()
            if nick_key and amount > 0:
                clean_rewards[nick_key] = clean_rewards.get(nick_key, 0) + amount

        if not clean_rewards:
            return 0

        placeholders = ",".join("?" for _ in clean_rewards)
        async with self.transaction() as db:
            cur = await db.execute(
                f"SELECT id, LOWER(game_nick) AS nick_key FROM users WHERE LOWER(game_nick) IN ({placeholders})",
                tuple(clean_rewards.keys()),
            )
            matched = await cur.fetchall()
            if not matched:
                return 0

            balance_updates: list[tuple[int, int]] = []
            tx_inserts: list[tuple[int, int]] = []
            for row in matched:
                uid = int(row["id"])
                amt = clean_rewards[str(row["nick_key"])]
                balance_updates.append((amt, uid))
                tx_inserts.append((uid, amt))

            await db.executemany("UPDATE users SET balance = balance + ? WHERE id = ?", balance_updates)
            await db.executemany(
                "INSERT INTO transactions (sender_id, receiver_id, amount, kind) VALUES (NULL, ?, ?, 'online_salary')",
                tx_inserts,
            )
            return len(balance_updates)

    # ==================== PVP-ЭКОНОМИКА И СТАТИСТИКА ====================

    async def get_player_rank_and_streak(self: "Database", game_nick: str) -> tuple[int | None, int]:
        """Возвращает (место_в_общем_топе_или_None, текущая_серия_убийств)."""
        clean_nick = game_nick.strip()
        user_row = await self.fetchone(
            "SELECT killstreak FROM users WHERE game_nick = ? COLLATE NOCASE",
            (clean_nick,),
        )
        streak = int(user_row["killstreak"] or 0) if user_row else 0

        top_rows = await self.fetchall(
            """SELECT LOWER(game_nick) AS nick_key
               FROM users
               WHERE kills > 0
               ORDER BY kills DESC, deaths ASC, LOWER(game_nick) ASC
               LIMIT 20"""
        )
        target_key = clean_nick.lower()
        rank: int | None = None
        for idx, r in enumerate(top_rows, start=1):
            if str(r["nick_key"]) == target_key:
                rank = idx
                break

        return rank, streak

    async def apply_death_penalty(self: "Database", victim_nick: str, penalty: int, floor: int) -> None:
        """Списывает штраф за смерть (не ниже floor) и обнуляет серию киллов жертвы."""
        async with self.transaction() as db:
            cur = await db.execute(
                "SELECT id, balance FROM users WHERE game_nick = ? COLLATE NOCASE",
                (victim_nick.strip(),),
            )
            row = await cur.fetchone()
            if not row:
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

    async def has_recent_kill_pair(self: "Database", killer_nick: str, victim_nick: str, hours: int) -> bool:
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

    async def reward_pvp_kill(self: "Database", killer_nick: str, reward_amount: int) -> int:
        """Начисляет награду убийце, увеличивает серию киллов и возвращает новую серию."""
        async with self.transaction() as db:
            cur = await db.execute(
                "SELECT id, killstreak FROM users WHERE game_nick = ? COLLATE NOCASE",
                (killer_nick.strip(),),
            )
            row = await cur.fetchone()
            if not row:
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
            return new_streak

    async def record_pvp_kill(
        self: "Database",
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

        async with self.transaction() as db:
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

    async def record_pve_death(self: "Database", victim_nick: str) -> None:
        """Увеличивает счётчик смертей и сбрасывает серию киллов при PvE-смерти."""
        await self.execute(
            "UPDATE users SET deaths = deaths + 1, killstreak = 0 WHERE game_nick = ? COLLATE NOCASE",
            (victim_nick.strip(),),
        )
