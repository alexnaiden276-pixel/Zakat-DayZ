import asyncio
import html
import logging
import math
import random
from datetime import datetime, timedelta
from typing import Any

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramRetryAfter

from database.db import Database, MSK_TZ
from services.nitrado_api import NitradoAPI

logger = logging.getLogger(__name__)

WEEKDAY_NAMES_SHORT = ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")


async def _send_tw_msg(
    bot: Bot,
    chat_id: int | None,
    thread_id: int | None,
    text: str,
) -> None:
    if not chat_id:
        return
    for _ in range(2):
        try:
            await bot.send_message(
                chat_id=chat_id,
                message_thread_id=thread_id or None,
                text=text,
                parse_mode="HTML",
            )
            return
        except TelegramRetryAfter as e:
            await asyncio.sleep(e.retry_after + 0.5)
        except TelegramAPIError as err:
            logger.error("[TERRITORY] Ошибка Telegram API: %s", err)
            return
        except Exception as err:
            logger.error("[TERRITORY] Ошибка отправки сообщения: %s", err)
            return


class TerritoryWarService:
    """Управляет состоянием Битвы за территорию, захватом флага и проверкой арены."""

    def __init__(self, db: Database, nitrado: NitradoAPI, terrain_map: Any = None):
        self.db = db
        self.nitrado = nitrado
        self.terrain_map = terrain_map
        self.current_event: dict[str, Any] | None = None
        self._last_preset_id: int | None = None
        self._lock = asyncio.Lock()

    def is_inside_arena(self, x: float, z: float, extra_margin: float = 50.0) -> bool:
        """Возвращает True, если координаты попадают в активную или анонсированную арену битвы."""
        if not self.current_event or self.current_event.get("status") not in ("announced", "active"):
            return False
        ex = float(self.current_event["x"])
        ez = float(self.current_event["z"])
        rad = float(self.current_event.get("radius", 150.0)) + extra_margin
        return math.hypot(x - ex, z - ez) <= rad

    def is_near_flagpole(self, x: float, z: float, pole_radius: float = 45.0) -> bool:
        """Проверяет, что поднятие флага произошло рядом с флагштоком активного ивента."""
        if not self.current_event or self.current_event.get("status") != "active":
            return False
        ex = float(self.current_event["x"])
        ez = float(self.current_event["z"])
        return math.hypot(x - ex, z - ez) <= pole_radius

    async def sync_from_db(self) -> None:
        row = await self.db.get_current_territory_event()
        self.current_event = dict(row) if row else None

    async def launch_event(
        self,
        preset_id: int,
        announce_minutes: int | None = None,
        duration_minutes: int | None = None,
    ) -> dict[str, Any] | None:
        preset_row = await self.db.get_territory_preset(preset_id)
        if not preset_row:
            return None
        preset = dict(preset_row)
        cfg = await self.db.get_territory_config()

        ann_min = max(0, int(announce_minutes if announce_minutes is not None else cfg["tw_announce_min"]))
        dur_min = max(5, int(duration_minutes if duration_minutes is not None else cfg["tw_duration_min"]))
        hold_min = max(1, int(cfg["tw_hold_min"]))
        reward_coins = max(0, int(cfg["tw_reward_coins"]))
        spawn_crate = 1 if int(cfg["tw_spawn_crate"]) == 1 else 0

        now = datetime.now(MSK_TZ)
        starts_at = now + timedelta(minutes=ann_min)
        ends_at = starts_at + timedelta(minutes=dur_min)
        status = "active" if ann_min == 0 else "announced"

        px, pz = float(preset["x"]), float(preset["z"])
        await self.nitrado.spawn_territory_arena(x=px, z=pz, terrain_map=self.terrain_map)

        row = await self.db.create_territory_event(
            preset_id=int(preset["id"]),
            name=str(preset["name"]),
            x=px,
            z=pz,
            radius=float(preset["radius"]),
            status=status,
            hold_required_min=hold_min,
            reward_coins=reward_coins,
            spawn_crate=spawn_crate,
            starts_at=starts_at.isoformat(),
            ends_at=ends_at.isoformat(),
        )
        self._last_preset_id = int(preset["id"])
        self.current_event = dict(row) if row else None
        return self.current_event
    async def handle_flag_raise(
        self,
        bot: Bot,
        nick: str,
        x: float,
        z: float,
        chat_id: int | None,
        thread_id: int | None = None,
    ) -> bool:
        """
        Обрабатывает поднятие флага игроком на арене ивента.
        Возвращает True, если событие относится к Битве за территорию (чтобы не сработала привязка базы).
        """
        if not self.is_near_flagpole(x, z):
            return False

        async with self._lock:
            row = await self.db.get_current_territory_event()
            if not row or row["status"] != "active":
                return False
            ev = dict(row)
            self.current_event = ev

            user = await self.db.get_user_by_nick(nick)
            if not user or not user["group_id"]:
                if user and user["telegram_id"]:
                    await _send_tw_msg(
                        bot=bot,
                        chat_id=int(user["telegram_id"]),
                        thread_id=None,
                        text=(
                            "⚠️ <b>Захватить точку может только участник зарегистрированного клана!</b>\n"
                            "Вступите в клан или создайте свой в меню бота."
                        ),
                    )
                return True

            gid = int(user["group_id"])
            group = await self.db.get_group_by_id(gid)
            gname = str(group["name"]) if group else f"Клан #{gid}"

            # Если этот клан уже удерживает флаг — не сбрасываем его таймер
            if ev.get("holder_group_id") and int(ev["holder_group_id"]) == gid:
                return True

            prev_gid = int(ev["holder_group_id"]) if ev.get("holder_group_id") else None
            prev_gname = str(ev.get("holder_group_name") or "")

            now = datetime.now(MSK_TZ)
            hold_min = int(ev["hold_required_min"])
            win_time_str = (now + timedelta(minutes=hold_min)).strftime("%H:%M:%S")

            await self.db.set_territory_flag_holder(
                event_id=int(ev["id"]),
                group_id=gid,
                group_name=gname,
                holder_nick=nick,
                hold_started_at=now.isoformat(),
            )
            ev["holder_group_id"] = gid
            ev["holder_group_name"] = gname
            ev["holder_nick"] = nick
            ev["hold_started_at"] = now.isoformat()
            self.current_event = ev

            loc_name = html.escape(str(ev["name"]))
            safe_gname = html.escape(gname)
            safe_nick = html.escape(nick)

            if prev_gid and prev_gid != gid:
                await _send_tw_msg(
                    bot=bot,
                    chat_id=chat_id,
                    thread_id=thread_id,
                    text=(
                        f"⚔️ <b>ПЕРЕХВАТ ФЛАГА НА ТОЧКЕ «{loc_name}»!</b>\n\n"
                        f"🚩 Боец <code>{safe_nick}</code> из клана <b>«{safe_gname}»</b> сбил флаг "
                        f"клана <b>«{html.escape(prev_gname)}»</b> и поднял свой!\n"
                        f"⏳ Новый таймер удержания: <b>{hold_min} мин.</b> (победа в <b>{win_time_str} МСК</b>)"
                    ),
                )
                prev_members = await self.db.get_group_members(prev_gid)
                for m in prev_members:
                    if m["telegram_id"]:
                        await _send_tw_msg(
                            bot=bot,
                            chat_id=int(m["telegram_id"]),
                            thread_id=None,
                            text=(
                                f"🚨 <b>ВНИМАНИЕ! Ваш флаг на точке «{loc_name}» сбит!</b>\n"
                                f"Клан <b>«{safe_gname}»</b> перехватил инициативу. "
                                f"У вас есть <b>{hold_min} мин.</b>, чтобы отбить высоту!"
                            ),
                        )
            else:
                await _send_tw_msg(
                    bot=bot,
                    chat_id=chat_id,
                    thread_id=thread_id,
                    text=(
                        f"🚩 <b>ФЛАГ ПОДНЯТ НА ТОЧКЕ «{loc_name}»!</b>\n\n"
                        f"🛡 Клан <b>«{safe_gname}»</b> (боец <code>{safe_nick}</code>) захватил высоту!\n"
                        f"⏳ Для победы нужно удержать флаг <b>{hold_min} мин.</b> (до <b>{win_time_str} МСК</b>)"
                    ),
                )
            return True
    async def finish_with_winner(
        self,
        bot: Bot,
        event: dict[str, Any],
        chat_id: int | None,
        thread_id: int | None = None,
        reason_label: str = "удержал флаг положенное время",
    ) -> None:
        """Завершает битву, награждает клан-победитель и очищает временный JSON арены."""
        async with self._lock:
            await self.db.finish_all_territory_events()
            self.current_event = None
            await self.nitrado.clear_territory_arena()

            loc_name = html.escape(str(event["name"]))
            winner_gid = event.get("holder_group_id")

            if not winner_gid:
                await _send_tw_msg(
                    bot=bot,
                    chat_id=chat_id,
                    thread_id=thread_id,
                    text=(
                        f"🏁 <b>Битва за территорию «{loc_name}» завершена!</b>\n"
                        f"Ни один клан не смог удержать флаг на точке — территория остаётся нейтральной."
                    ),
                )
                return

            gid = int(winner_gid)
            gname = str(event.get("holder_group_name") or f"Клан #{gid}")
            safe_gname = html.escape(gname)
            reward_coins = int(event.get("reward_coins") or 0)
            spawn_crate = int(event.get("spawn_crate") or 0) == 1
            cfg = await self.db.get_territory_config()
            bonus_pct = int(cfg.get("tw_bonus_salary_pct", 20))

            now = datetime.now(MSK_TZ)
            await self.db.set_territory_owner(
                group_id=gid,
                group_name=gname,
                location_name=str(event["name"]),
                captured_at=now.isoformat(),
                bonus_salary_pct=bonus_pct,
            )

            reward_lines: list[str] = []
            if reward_coins > 0:
                members = await self.db.get_group_members(gid)
                if members:
                    share = max(1, reward_coins // len(members))
                    for m in members:
                        await self.db.execute(
                            "UPDATE users SET balance = balance + ? WHERE id = ?",
                            (share, int(m["id"])),
                        )
                    reward_lines.append(
                        f"💰 <b>Премия бойцам:</b> по <b>{share} 🪙</b> каждому (всего {reward_coins} 🪙)"
                    )

            if spawn_crate:
                raw_items = str(cfg.get("tw_crate_items") or "SeaChest:1").split(",")
                spawn_list: list[dict[str, Any]] = []
                for entry in raw_items:
                    part = entry.strip()
                    if not part:
                        continue
                    if ":" in part:
                        cls_name, qty_str = part.split(":", 1)
                        qty = int(qty_str) if qty_str.strip().isdigit() else 1
                    else:
                        cls_name, qty = part, 1
                    spawn_list.append({"game_classname": cls_name.strip(), "qty": max(1, qty)})

                if spawn_list:
                    ok_spawn = await self.nitrado.append_json_spawn_orders(
                        items=spawn_list,
                        x=float(event["x"]),
                        y_height=100.0,
                        z=float(event["z"]),
                        radius=3.0,
                        terrain_map=self.terrain_map,
                    )
                    if ok_spawn:
                        reward_lines.append(
                            "📦 <b>Трофейный ящик:</b> заспавнен у флагштока (появится после рестарта)"
                        )

            reward_lines.append(
                f"👑 <b>Статус «Хозяева территории»:</b> +{bonus_pct}% к зарплате за онлайн до следующей битвы"
            )

            await _send_tw_msg(
                bot=bot,
                chat_id=chat_id,
                thread_id=thread_id,
                text=(
                    f"🏆 <b>ПОБЕДА В БИТВЕ ЗА ТЕРРИТОРИЮ!</b>\n\n"
                    f"🚩 Клан <b>«{safe_gname}»</b> {reason_label} на точке <b>«{loc_name}»</b>!\n\n"
                    + "\n".join(reward_lines)
                ),
            )

    async def stop_event(self) -> None:
        async with self._lock:
            await self.db.finish_all_territory_events()
            self.current_event = None
            await self.nitrado.clear_territory_arena()
async def start_territory_war_scheduler(
    bot: Bot,
    db: Database,
    nitrado: NitradoAPI,
    territory_service: TerritoryWarService,
    chat_id: int | None = None,
    thread_id: int | None = None,
) -> None:
    """Фоновый планировщик Битвы за территорию по дням недели и часам МСК."""
    logger.info("[TERRITORY] Планировщик Битвы за территорию запущен.")
    await territory_service.sync_from_db()
    triggered_slots: set[str] = set()

    while True:
        try:
            now = datetime.now(MSK_TZ)
            row = await db.get_current_territory_event()
            current = dict(row) if row else None

            if current:
                starts_at = datetime.fromisoformat(current["starts_at"])
                ends_at = datetime.fromisoformat(current["ends_at"])
                loc_name = html.escape(str(current["name"]))

                # 1. Проверяем досрочную победу по таймеру удержания флага
                if (
                    current["status"] == "active"
                    and current.get("holder_group_id")
                    and current.get("hold_started_at")
                ):
                    hold_start = datetime.fromisoformat(current["hold_started_at"])
                    hold_req = timedelta(minutes=int(current["hold_required_min"]))
                    if now >= hold_start + hold_req:
                        await territory_service.finish_with_winner(
                            bot=bot,
                            event=current,
                            chat_id=chat_id,
                            thread_id=thread_id,
                            reason_label=f"удержал флаг {int(current['hold_required_min'])} мин.",
                        )
                        await asyncio.sleep(10)
                        continue

                # 2. Общее время битвы вышло
                if now >= ends_at:
                    await territory_service.finish_with_winner(
                        bot=bot,
                        event=current,
                        chat_id=chat_id,
                        thread_id=thread_id,
                        reason_label="удержал контроль до конца сражения",
                    )

                # 3. Переход из анонса в активную фазу
                elif current["status"] == "announced" and now >= starts_at:
                    await db.update_territory_event_status(int(current["id"]), "active")
                    current["status"] = "active"
                    territory_service.current_event = current
                    await _send_tw_msg(
                        bot=bot,
                        chat_id=chat_id,
                        thread_id=thread_id,
                        text=(
                            f"🔥 <b>БИТВА ЗА ТЕРРИТОРИЮ НАЧАЛАСЬ!</b>\n\n"
                            f"📍 <b>Точка:</b> {loc_name} (<code>X={int(current['x'])}, Z={int(current['z'])}</code>)\n"
                            f"🚩 <b>Задача:</b> поднять флаг на флагштоке и удержать его <b>{int(current['hold_required_min'])} мин.</b>\n"
                            f"💰 <b>Награда:</b> <b>{int(current['reward_coins'])} 🪙</b> + статус Хозяев территории\n"
                            f"⏳ <b>Окончание битвы:</b> в <b>{ends_at.strftime('%H:%M')} МСК</b>"
                        ),
                    )
                else:
                    territory_service.current_event = current

            else:
                territory_service.current_event = None
                cfg = await db.get_territory_config()
                if int(cfg.get("tw_enabled", 1)) == 1:
                    allowed_days = {
                        int(d.strip())
                        for d in str(cfg.get("tw_days", "")).split(",")
                        if d.strip().isdigit()
                    }
                    allowed_hours = sorted({
                        int(h.strip())
                        for h in str(cfg.get("tw_hours", "")).split(",")
                        if h.strip().isdigit() and 0 <= int(h.strip()) <= 23
                    })
                    ann_min = max(0, int(cfg.get("tw_announce_min", 15)))
                    min_online = int(cfg.get("tw_min_online", 0))

                    today_prefix = now.strftime("%Y-%m-%d")
                    tomorrow_prefix = (now + timedelta(days=1)).strftime("%Y-%m-%d")
                    triggered_slots = {
                        s for s in triggered_slots
                        if s.startswith(today_prefix) or s.startswith(tomorrow_prefix)
                    }

                    for day_offset in (0, 1):
                        target_day = now + timedelta(days=day_offset)
                        if target_day.weekday() not in allowed_days:
                            continue
                        for hour in allowed_hours:
                            target_start = target_day.replace(hour=hour, minute=0, second=0, microsecond=0)
                            window_start = target_start - timedelta(minutes=ann_min) if ann_min > 0 else target_start
                            window_end = target_start if ann_min > 0 else target_start + timedelta(minutes=2)
                            slot_key = target_start.strftime("%Y-%m-%d-%H")

                            if window_start <= now < window_end and slot_key not in triggered_slots:
                                triggered_slots.add(slot_key)

                                if min_online > 0:
                                    status_data = await nitrado.get_server_status()
                                    cur_online = int((status_data or {}).get("query", {}).get("player_current") or 0)
                                    if cur_online < min_online:
                                        logger.info(
                                            "[TERRITORY] Автозапуск пропущен: онлайн %d < %d",
                                            cur_online,
                                            min_online,
                                        )
                                        break

                                presets = await db.get_territory_presets(only_enabled=True)
                                if not presets:
                                    break

                                candidates = [
                                    dict(p) for p in presets
                                    if len(presets) == 1 or int(p["id"]) != territory_service._last_preset_id
                                ]
                                chosen = random.choice(candidates)
                                ev = await territory_service.launch_event(preset_id=int(chosen["id"]))
                                if ev:
                                    await _send_tw_msg(
                                        bot=bot,
                                        chat_id=chat_id,
                                        thread_id=thread_id,
                                        text=(
                                            f"📣 <b>АНОНС: БИТВА ЗА ТЕРРИТОРИЮ!</b>\n\n"
                                            f"📍 <b>Локация:</b> {html.escape(str(ev['name']))}\n"
                                            f"🧭 <b>Координаты флагштока:</b> <code>X={int(ev['x'])}, Z={int(ev['z'])}</code>\n"
                                            f"🕒 <b>Старт сражения:</b> в <b>{datetime.fromisoformat(ev['starts_at']).strftime('%H:%M')} МСК</b>\n"
                                            f"🚩 <b>Условие победы:</b> удержать флаг <b>{int(ev['hold_required_min'])} мин.</b>\n"
                                            f"💰 <b>Призовой фонд:</b> <b>{int(ev['reward_coins'])} 🪙</b>\n\n"
                                            f"<i>Готовьте снаряжение и клановые флаги!</i>"
                                        ),
                                    )
                                break

        except asyncio.CancelledError:
            logger.info("[TERRITORY] Планировщик остановлен.")
            raise
        except Exception:
            logger.exception("[TERRITORY] Ошибка в цикле планировщика")

        await asyncio.sleep(10)

