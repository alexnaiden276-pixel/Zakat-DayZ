from typing import Any

import aiosqlite


class AchievementsMixin:
    async def get_all_achievements(
        self,
        category: str | None = None,
        only_enabled: bool = False,
    ) -> list[aiosqlite.Row]:
        clauses: list[str] = []
        params: list[Any] = []
        if category and category != "all":
            clauses.append("category = ?")
            params.append(category)
        if only_enabled:
            clauses.append("is_enabled = 1")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        return await self.fetchall(
            f"SELECT * FROM achievements {where} ORDER BY sort_order ASC, id ASC",
            tuple(params),
        )

    async def get_achievement_by_id(self, ach_id: int) -> aiosqlite.Row | None:
        return await self.fetchone("SELECT * FROM achievements WHERE id = ?", (int(ach_id),))

    async def create_achievement(
        self,
        code: str,
        category: str,
        icon: str,
        title: str,
        description: str,
        metric: str,
        target_value: int,
        reward_coins: int,
        sort_order: int = 100,
    ) -> int:
        return await self.execute(
            """
            INSERT INTO achievements (
                code, category, icon, title, description,
                metric, target_value, reward_coins, is_enabled, sort_order
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
            """,
            (
                code.strip(),
                category.strip(),
                icon.strip() or "🏆",
                title.strip(),
                description.strip(),
                metric.strip(),
                max(1, int(target_value)),
                max(0, int(reward_coins)),
                int(sort_order),
            ),
        )

    async def update_achievement_field(self, ach_id: int, field: str, value: Any) -> None:
        allowed = {
            "title",
            "description",
            "icon",
            "target_value",
            "reward_coins",
            "is_enabled",
            "category",
            "sort_order",
        }
        if field not in allowed:
            raise ValueError(f"Недопустимое поле достижения: {field}")
        await self.execute(
            f"UPDATE achievements SET {field} = ? WHERE id = ?",
            (value, int(ach_id)),
        )

    async def delete_achievement(self, ach_id: int) -> None:
        await self.execute("DELETE FROM achievements WHERE id = ?", (int(ach_id),))

    async def get_user_unlocked_ids(self, user_id: int) -> set[int]:
        rows = await self.fetchall(
            "SELECT achievement_id FROM user_achievements WHERE user_id = ?",
            (int(user_id),),
        )
        return {int(r["achievement_id"]) for r in rows}

    async def get_user_achievements_detail(self, user_id: int) -> list[aiosqlite.Row]:
        return await self.fetchall(
            """
            SELECT a.*, ua.unlocked_at
            FROM achievements a
            LEFT JOIN user_achievements ua
              ON ua.achievement_id = a.id AND ua.user_id = ?
            WHERE a.is_enabled = 1 OR ua.unlocked_at IS NOT NULL
            ORDER BY (ua.unlocked_at IS NOT NULL) DESC, a.sort_order ASC, a.id ASC
            """,
            (int(user_id),),
        )

    async def get_achievements_stats(self) -> dict[str, int]:
        r_total = await self.fetchone(
            "SELECT COUNT(*) AS total, COALESCE(SUM(is_enabled), 0) AS active FROM achievements"
        )
        r_un = await self.fetchone("SELECT COUNT(*) AS cnt FROM user_achievements")
        return {
            "total": int((r_total["total"] if r_total else 0) or 0),
            "active": int((r_total["active"] if r_total else 0) or 0),
            "unlocked_total": int((r_un["cnt"] if r_un else 0) or 0),
        }

    async def grant_achievement_manual(
        self,
        user_id: int,
        ach_id: int,
        reward_coins: int = 0,
    ) -> bool:
        """
        Атомарно выдаёт достижение игроку и начисляет награду в монетах.
        Возвращает True, если ачивка выдана впервые, и False, если уже была открыта.
        """
        async with self.transaction() as db:
            cur = await db.execute(
                "INSERT OR IGNORE INTO user_achievements (user_id, achievement_id) VALUES (?, ?)",
                (int(user_id), int(ach_id)),
            )
            if cur.rowcount == 0:
                return False

            coins = max(0, int(reward_coins))
            if coins > 0:
                await db.execute(
                    "UPDATE users SET balance = COALESCE(balance, 0) + ? WHERE id = ?",
                    (coins, int(user_id)),
                )
                await db.execute(
                    "INSERT INTO transactions (sender_id, receiver_id, amount, kind) VALUES (NULL, ?, ?, 'achievement')",
                    (int(user_id), coins),
                )
            return True

    async def revoke_user_achievements(self, user_id: int) -> int:
        """Сбрасывает все открытые достижения игрока."""
        async with self.transaction() as db:
            cur = await db.execute(
                "DELETE FROM user_achievements WHERE user_id = ?",
                (int(user_id),),
            )
            return cur.rowcount or 0
