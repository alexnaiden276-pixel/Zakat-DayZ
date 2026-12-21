
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

import aiosqlite

from database.schema import DEFAULT_ECONOMY_CONFIG

if TYPE_CHECKING:
    from database.db import Database


class BountyMixin:
    # ==================== ПОИСК ЦЕЛЕЙ И ПРОВЕРКИ ====================

    async def resolve_bounty_target_nick(self: "Database", raw_nick: str) -> str | None:
        """Проверяет, существует ли игрок в users или known_players, и возвращает точный ник."""
        clean = raw_nick.strip()
        if not clean:
            return None

        row_u = await self.fetchone(
            "SELECT game_nick FROM users WHERE game_nick = ? COLLATE NOCASE LIMIT 1",
            (clean,),
        )
        if row_u:
            return str(row_u["game_nick"])

        row_k = await self.fetchone(
            """SELECT game_nick FROM known_players
               WHERE game_nick = ? COLLATE NOCASE
               ORDER BY updated_at DESC LIMIT 1""",
            (clean,),
        )
        if row_k:
            return str(row_k["game_nick"])

        return None

    # ==================== СОЗДАНИЕ КОНТРАКТОВ ====================

    async def create_player_bounty(
        self: "Database",
        issuer_tg_id: int,
        target_nick: str,
        reward: int,
        is_anonymous: bool = False,
    ) -> tuple[bool, str, dict | None]:
        """Создаёт пользовательский контракт с заморозкой награды + комиссии на балансе."""
        eco = await self.get_economy_config()
        if int(eco.get("eco_bounty_enabled", 1)) != 1:
            return False, "❌ Система заказов на головы временно отключена администрацией.", None

        min_rew = int(eco.get("eco_bounty_min_reward", DEFAULT_ECONOMY_CONFIG["eco_bounty_min_reward"]))
        max_rew = int(eco.get("eco_bounty_max_reward", DEFAULT_ECONOMY_CONFIG["eco_bounty_max_reward"]))
        fee_pct = max(0, int(eco.get("eco_bounty_fee_percent", DEFAULT_ECONOMY_CONFIG["eco_bounty_fee_percent"])))
        expire_hrs = max(0, int(eco.get("eco_bounty_expire_hours", DEFAULT_ECONOMY_CONFIG["eco_bounty_expire_hours"])))

        reward = int(reward)
        if reward < min_rew or reward > max_rew:
            return False, f"❌ Награда должна быть от <b>{min_rew}</b> до <b>{max_rew}</b> 🪙.", None

        canonical_target = await self.resolve_bounty_target_nick(target_nick)
        if not canonical_target:
            return (
                False,
                "❌ Игрок с таким ником не найден на сервере.\n"
                "Убедитесь, что ник введён без опечаток и игрок хотя бы раз заходил на сервер.",
                None,
            )

        fee = (reward * fee_pct + 99) // 100 if fee_pct > 0 else 0
        total_cost = reward + fee

        expires_at: str | None = None
        if expire_hrs > 0:
            expires_at = (datetime.now(timezone.utc) + timedelta(hours=expire_hrs)).strftime("%Y-%m-%d %H:%M:%S")

        async with self.transaction() as db:
            cur_u = await db.execute(
                "SELECT id, game_nick, balance FROM users WHERE telegram_id = ?",
                (issuer_tg_id,),
            )
            issuer = await cur_u.fetchone()
            if not issuer:
                return False, "❌ Ваш профиль не найден в базе.", None

            issuer_nick = str(issuer["game_nick"])
            if issuer_nick.lower() == canonical_target.lower():
                return False, "❌ Нельзя назначить награду за собственную голову.", None

            cur_bal = int(issuer["balance"] or 0)
            if cur_bal < total_cost:
                return (
                    False,
                    f"❌ Недостаточно средств!\n"
                    f"Награда: <b>{reward}</b> 🪙 + комиссия ({fee_pct}%): <b>{fee}</b> 🪙 = <b>{total_cost}</b> 🪙.\n"
                    f"Ваш баланс: <b>{cur_bal}</b> 🪙.",
                    None,
                )

            issuer_uid = int(issuer["id"])
            new_bal = cur_bal - total_cost

            await db.execute("UPDATE users SET balance = ? WHERE id = ?", (new_bal, issuer_uid))
            await db.execute(
                "INSERT INTO transactions (sender_id, receiver_id, amount, kind) VALUES (?, NULL, ?, 'bounty_create')",
                (issuer_uid, total_cost),
            )
            cur_b = await db.execute(
                """INSERT INTO bounties (
                       target_nick, issuer_user_id, issuer_tg_id, issuer_nick,
                       is_anonymous, is_system, reward, fee_paid, status, expires_at
                   ) VALUES (?, ?, ?, ?, ?, 0, ?, ?, 'active', ?)""",
                (
                    canonical_target,
                    issuer_uid,
                    issuer_tg_id,
                    issuer_nick,
                    1 if is_anonymous else 0,
                    reward,
                    fee,
                    expires_at,
                ),
            )
            bounty_id = int(cur_b.lastrowid or 0)

            cur_sum = await db.execute(
                "SELECT COALESCE(SUM(reward), 0) AS total_pool FROM bounties WHERE status = 'active' AND target_nick = ? COLLATE NOCASE",
                (canonical_target,),
            )
            sum_row = await cur_sum.fetchone()
            total_pool = int(sum_row["total_pool"] or reward) if sum_row else reward

            info = {
                "bounty_id": bounty_id,
                "target_nick": canonical_target,
                "issuer_nick": issuer_nick,
                "is_anonymous": is_anonymous,
                "reward": reward,
                "fee": fee,
                "total_cost": total_cost,
                "new_balance": new_bal,
                "total_pool": total_pool,
            }
            return True, f"✅ Контракт #{bounty_id} на <b>{canonical_target}</b> успешно размещён!", info
    async def create_system_bounty(
        self: "Database",
        target_nick: str,
        reward: int,
        expire_hours: int | None = None,
    ) -> tuple[bool, str, dict | None]:
        """Создаёт системный контракт (от Синдиката / Администрации) без списания монет."""
        canonical_target = await self.resolve_bounty_target_nick(target_nick)
        if not canonical_target:
            return False, "❌ Игрок с таким ником не найден в базе или логах сервера.", None

        reward = int(reward)
        if reward <= 0:
            return False, "❌ Награда должна быть больше 0.", None

        if expire_hours is None:
            eco = await self.get_economy_config()
            expire_hours = max(0, int(eco.get("eco_bounty_expire_hours", 72)))

        expires_at: str | None = None
        if expire_hours > 0:
            expires_at = (datetime.now(timezone.utc) + timedelta(hours=expire_hours)).strftime("%Y-%m-%d %H:%M:%S")

        async with self.transaction() as db:
            cur_b = await db.execute(
                """INSERT INTO bounties (
                       target_nick, issuer_user_id, issuer_tg_id, issuer_nick,
                       is_anonymous, is_system, reward, fee_paid, status, expires_at
                   ) VALUES (?, NULL, NULL, 'Синдикат', 0, 1, ?, 0, 'active', ?)""",
                (canonical_target, reward, expires_at),
            )
            bounty_id = int(cur_b.lastrowid or 0)

            cur_sum = await db.execute(
                "SELECT COALESCE(SUM(reward), 0) AS total_pool FROM bounties WHERE status = 'active' AND target_nick = ? COLLATE NOCASE",
                (canonical_target,),
            )
            sum_row = await cur_sum.fetchone()
            total_pool = int(sum_row["total_pool"] or reward) if sum_row else reward

            return (
                True,
                f"✅ Системный контракт #{bounty_id} на <b>{canonical_target}</b> ({reward} 🪙) создан!",
                {
                    "bounty_id": bounty_id,
                    "target_nick": canonical_target,
                    "reward": reward,
                    "total_pool": total_pool,
                },
            )

    async def has_active_system_bounty(self: "Database", target_nick: str) -> bool:
        """Проверяет, есть ли уже активный системный контракт на игрока (чтобы не дублировать авто-розыск)."""
        row = await self.fetchone(
            """SELECT id FROM bounties
               WHERE status = 'active' AND is_system = 1 AND target_nick = ? COLLATE NOCASE
               LIMIT 1""",
            (target_nick.strip(),),
        )
        return row is not None

    # ==================== ПРОСМОТР КОНТРАКТОВ И СВОДКИ ====================

    async def get_active_bounty_targets(self: "Database") -> list[aiosqlite.Row]:
        """Возвращает агрегированный список активных целей (общая награда + кол-во контрактов)."""
        return await self.fetchall(
            """SELECT
                   MIN(target_nick) AS target_nick,
                   SUM(reward) AS total_reward,
                   COUNT(*) AS contracts_count,
                   MAX(is_system) AS has_system,
                   MAX(created_at) AS last_created_at
               FROM bounties
               WHERE status = 'active'
               GROUP BY LOWER(target_nick)
               ORDER BY total_reward DESC, last_created_at ASC"""
        )

    async def get_active_bounties_list(self: "Database") -> list[aiosqlite.Row]:
        """Возвращает все активные контракты построчно (для админки и детализации)."""
        return await self.fetchall(
            """SELECT * FROM bounties
               WHERE status = 'active'
               ORDER BY id DESC"""
        )

    async def get_user_active_bounties(self: "Database", issuer_tg_id: int) -> list[aiosqlite.Row]:
        """Возвращает активные заказы конкретного игрока."""
        return await self.fetchall(
            """SELECT * FROM bounties
               WHERE status = 'active' AND issuer_tg_id = ?
               ORDER BY id DESC""",
            (issuer_tg_id,),
        )

    async def get_bounty_by_id(self: "Database", bounty_id: int) -> aiosqlite.Row | None:
        return await self.fetchone("SELECT * FROM bounties WHERE id = ?", (int(bounty_id),))

    async def get_player_bounty_summary(self: "Database", game_nick: str) -> dict[str, int]:
        """Возвращает сводку по Bounty для конкретного игрока (для Досье)."""
        clean_nick = game_nick.strip()
        if not clean_nick:
            return {
                "active_bounty": 0,
                "active_contracts": 0,
                "completed_hunts": 0,
                "earned_from_bounties": 0,
            }

        row_target = await self.fetchone(
            """SELECT COALESCE(SUM(reward), 0) AS total_rew,
                      COUNT(*) AS cnt
               FROM bounties
               WHERE status = 'active' AND target_nick = ? COLLATE NOCASE""",
            (clean_nick,),
        )
        row_hunter = await self.fetchone(
            """SELECT COUNT(*) AS hunts_cnt,
                      COALESCE(SUM(reward), 0) AS earned
               FROM bounties
               WHERE status = 'completed' AND hunter_nick = ? COLLATE NOCASE""",
            (clean_nick,),
        )

        return {
            "active_bounty": int(row_target["total_rew"] or 0) if row_target else 0,
            "active_contracts": int(row_target["cnt"] or 0) if row_target else 0,
            "completed_hunts": int(row_hunter["hunts_cnt"] or 0) if row_hunter else 0,
            "earned_from_bounties": int(row_hunter["earned"] or 0) if row_hunter else 0,
        }

    async def get_global_bounty_overview(self: "Database", top_limit: int = 3) -> dict:
        """Возвращает общую статистику Bounty по серверу и топ-N самых дорогих целей (для Сводки)."""
        row_totals = await self.fetchone(
            """SELECT COUNT(*) AS total_contracts,
                      COUNT(DISTINCT LOWER(target_nick)) AS total_targets,
                      COALESCE(SUM(reward), 0) AS total_bank
               FROM bounties
               WHERE status = 'active'"""
        )
        top_targets = await self.fetchall(
            """SELECT MIN(target_nick) AS target_nick,
                      SUM(reward) AS total_reward,
                      COUNT(*) AS contracts_count,
                      MAX(is_system) AS has_system
               FROM bounties
               WHERE status = 'active'
               GROUP BY LOWER(target_nick)
               ORDER BY total_reward DESC, MIN(id) ASC
               LIMIT ?""",
            (int(top_limit),),
        )
        return {
            "total_contracts": int(row_totals["total_contracts"] or 0) if row_totals else 0,
            "total_targets": int(row_totals["total_targets"] or 0) if row_totals else 0,
            "total_bank": int(row_totals["total_bank"] or 0) if row_totals else 0,
            "top_targets": top_targets,
        }
    # ==================== ОТМЕНА, ИСТЕЧЕНИЕ И ВЫПОЛНЕНИЕ ====================

    async def cancel_bounty(
        self: "Database",
        bounty_id: int,
        refund_issuer: bool = True,
        reason_status: str = "cancelled",
    ) -> tuple[bool, str, dict | None]:
        """Отменяет контракт и при необходимости возвращает награду заказчику."""
        async with self.transaction() as db:
            cur = await db.execute("SELECT * FROM bounties WHERE id = ?", (int(bounty_id),))
            b = await cur.fetchone()
            if not b:
                return False, "❌ Контракт не найден.", None
            if str(b["status"]) != "active":
                return False, "❌ Этот контракт уже закрыт.", None

            await db.execute(
                "UPDATE bounties SET status = ?, completed_at = CURRENT_TIMESTAMP WHERE id = ?",
                (reason_status, int(bounty_id)),
            )

            refunded_amount = 0
            issuer_tg_id = b["issuer_tg_id"]
            issuer_uid = b["issuer_user_id"]
            new_bal = None

            if refund_issuer and int(b["is_system"] or 0) == 0 and issuer_uid:
                refunded_amount = int(b["reward"] or 0)
                if refunded_amount > 0:
                    await db.execute(
                        "UPDATE users SET balance = balance + ? WHERE id = ?",
                        (refunded_amount, int(issuer_uid)),
                    )
                    await db.execute(
                        "INSERT INTO transactions (sender_id, receiver_id, amount, kind) VALUES (NULL, ?, ?, 'bounty_refund')",
                        (int(issuer_uid), refunded_amount),
                    )
                    cur_u = await db.execute("SELECT balance FROM users WHERE id = ?", (int(issuer_uid),))
                    u_row = await cur_u.fetchone()
                    if u_row:
                        new_bal = int(u_row["balance"] or 0)

            return (
                True,
                f"✅ Контракт #{bounty_id} на <b>{b['target_nick']}</b> отменён.",
                {
                    "bounty_id": int(bounty_id),
                    "target_nick": str(b["target_nick"]),
                    "issuer_tg_id": int(issuer_tg_id) if issuer_tg_id else None,
                    "refunded_amount": refunded_amount,
                    "new_balance": new_bal,
                },
            )

    async def expire_outdated_bounties(self: "Database") -> list[dict]:
        """Закрывает истекшие контракты и возвращает награду заказчикам."""
        now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        expired_rows = await self.fetchall(
            """SELECT id FROM bounties
               WHERE status = 'active' AND expires_at IS NOT NULL AND expires_at <= ?""",
            (now_str,),
        )
        results: list[dict] = []
        for r in expired_rows:
            ok, _, info = await self.cancel_bounty(
                int(r["id"]),
                refund_issuer=True,
                reason_status="expired",
            )
            if ok and info:
                results.append(info)
        return results

    async def process_bounty_kill(
        self: "Database",
        killer_nick: str,
        victim_nick: str,
        block_same_clan: bool = True,
    ) -> dict | None:
        """
        Проверяет активные контракты на victim_nick при PvP-убийстве.
        Возвращает словарь с итогами выплаты охотнику, если хотя бы 1 контракт выполнен.
        """
        clean_killer = killer_nick.strip()
        clean_victim = victim_nick.strip()
        if not clean_killer or not clean_victim or clean_killer.lower() == clean_victim.lower():
            return None

        async with self.transaction() as db:
            cur_b = await db.execute(
                """SELECT * FROM bounties
                   WHERE status = 'active' AND target_nick = ? COLLATE NOCASE
                   ORDER BY id ASC""",
                (clean_victim,),
            )
            bounties = await cur_b.fetchall()
            if not bounties:
                return None

            cur_k = await db.execute(
                "SELECT id, telegram_id, game_nick, group_id, balance FROM users WHERE game_nick = ? COLLATE NOCASE",
                (clean_killer,),
            )
            killer_user = await cur_k.fetchone()
            # Награду может забрать только зарегистрированный в боте охотник
            if not killer_user:
                return None

            killer_uid = int(killer_user["id"])
            killer_tg_id = int(killer_user["telegram_id"]) if killer_user["telegram_id"] else None
            killer_group = killer_user["group_id"]

            if block_same_clan and killer_group is not None:
                cur_v = await db.execute(
                    "SELECT group_id FROM users WHERE game_nick = ? COLLATE NOCASE",
                    (clean_victim,),
                )
                victim_user = await cur_v.fetchone()
                if victim_user and victim_user["group_id"] == killer_group:
                    return None

            eligible_ids: list[int] = []
            total_payout = 0
            issuers_to_notify: list[tuple[int, str, int]] = []

            for b in bounties:
                # Защита от самовыкупа: заказчик не получает награду за свой же контракт
                if b["issuer_user_id"] is not None and int(b["issuer_user_id"]) == killer_uid:
                    continue
                eligible_ids.append(int(b["id"]))
                rew = int(b["reward"] or 0)
                total_payout += rew
                if b["issuer_tg_id"]:
                    issuers_to_notify.append((int(b["issuer_tg_id"]), str(b["target_nick"]), rew))

            if not eligible_ids or total_payout <= 0:
                return None

            placeholders = ",".join("?" for _ in eligible_ids)
            await db.execute(
                f"""UPDATE bounties
                    SET status = 'completed',
                        hunter_nick = ?,
                        completed_at = CURRENT_TIMESTAMP
                    WHERE id IN ({placeholders})""",
                (str(killer_user["game_nick"]), *eligible_ids),
            )

            new_killer_bal = int(killer_user["balance"] or 0) + total_payout
            await db.execute(
                "UPDATE users SET balance = ? WHERE id = ?",
                (new_killer_bal, killer_uid),
            )
            await db.execute(
                "INSERT INTO transactions (sender_id, receiver_id, amount, kind) VALUES (NULL, ?, ?, 'bounty_payout')",
                (killer_uid, total_payout),
            )

            return {
                "killer_nick": str(killer_user["game_nick"]),
                "killer_tg_id": killer_tg_id,
                "killer_new_balance": new_killer_bal,
                "victim_nick": str(bounties[0]["target_nick"]),
                "total_payout": total_payout,
                "contracts_closed": len(eligible_ids),
                "issuers_to_notify": issuers_to_notify,
            }
