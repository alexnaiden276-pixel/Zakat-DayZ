import asyncio
from datetime import datetime, timedelta
import html
import logging
import math
import re
from typing import Any
from zoneinfo import ZoneInfo

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramRetryAfter

from database.db import Database, MSK_TZ
from services.nitrado_api import NitradoAPI

logger = logging.getLogger(__name__)

WEEKDAY_NAMES_SHORT = ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")
SERVER_TZ = ZoneInfo("Europe/Berlin")
ADM_DATE_RE = re.compile(r"(\d{4}-\d{2}-\d{2})")


def _parse_adm_event_dt_msk(time_str: str | None, file_name: str | None) -> datetime:
    """Переводит время события из ADM-лога (Франкфурт) в МСК с защитой от перехода через полночь."""
    now_msk = datetime.now(MSK_TZ)
    if not time_str:
        return now_msk
    try:
        parts = [int(p) for p in str(time_str).strip().split(":")[:3]]
        h, m, s = parts[0], parts[1], (parts[2] if len(parts) > 2 else 0)
        base_date = now_msk.astimezone(SERVER_TZ).date()

        if file_name:
            m_date = ADM_DATE_RE.search(str(file_name))
            if m_date:
                base_date = datetime.strptime(m_date.group(1), "%Y-%m-%d").date()

        server_dt = datetime(
            base_date.year, base_date.month, base_date.day, h, m, s, tzinfo=SERVER_TZ
        )
        if file_name and server_dt.hour < 4:
            m_time = re.search(r"\d{4}-\d{2}-\d{2}_(\d{2})-", str(file_name))
            if m_time and int(m_time.group(1)) >= 20:
                server_dt += timedelta(days=1)

        return server_dt.astimezone(MSK_TZ)
    except Exception:
        return now_msk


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
    """Управляет Битвой за территорию, каменными блоками на 3 флагштоках, расписанием и калибровкой разметкой."""

    def __init__(self, db: Database, nitrado: NitradoAPI, terrain_map: Any = None):
        self.db = db
        self.nitrado = nitrado
        self.terrain_map = terrain_map
        self.current_event: dict[str, Any] | None = None
        self._sealed_event_id: int | None = None
        self._enclosures_synced: bool = False
        self._lock = asyncio.Lock()

    def is_inside_arena(self, x: float, z: float, extra_margin: float = 50.0) -> bool:
        """Возвращает True, если координаты попадают в активную или закрывающуюся арену битвы."""
        if not self.current_event or self.current_event.get("status") not in (
            "prepared",
            "announced",
            "active",
            "closing",
        ):
            return False
        ex = float(self.current_event["x"])
        ez = float(self.current_event["z"])
        rad = float(self.current_event.get("radius", 150.0)) + extra_margin
        return math.hypot(x - ex, z - ez) <= rad

    def is_near_flagpole(self, x: float, z: float, pole_radius: float = 35.0) -> bool:
        """Проверяет, что поднятие флага произошло у флагштока активной (или закрывающейся) битвы."""
        if not self.current_event or self.current_event.get("status") not in ("active", "closing"):
            return False
        ex = float(self.current_event["x"])
        ez = float(self.current_event["z"])
        return math.hypot(x - ex, z - ez) <= pole_radius

    async def is_protected_flagpole_structure(self, x: float, z: float, pole_radius: float = 12.0) -> bool:
        """
        Возвращает True, если координаты попадают в радиус любого из 3 установленных флагштоков
        (и при этом не отключена защита в админке и не идёт калибровка этой точки).
        Используется для мгновенного автобана при попытке разобрать мачту.
        """
        enclosures_on = (await self.db.get_setting("tw_enclosures_enabled") or "1") == "1"
        if not enclosures_on:
            return False

        cal_pid_raw = await self.db.get_setting("tw_calibration_preset_id")
        cal_pid = int(cal_pid_raw) if cal_pid_raw and cal_pid_raw.isdigit() else 0

        presets = await self.db.get_territory_presets(only_enabled=False)
        for p in presets:
            if cal_pid and int(p["id"]) == cal_pid:
                continue
            if math.hypot(x - float(p["x"]), z - float(p["z"])) <= pole_radius:
                return True
        return False

    def get_active_holder_bonus(self) -> tuple[int | None, float]:
        """Возвращает (group_id, множитель_ЗП) для клана, чей флаг сейчас висит над активной территорией."""
        ev = self.current_event
        if not ev or ev.get("status") != "active":
            return None, 1.0
        gid = ev.get("holder_group_id")
        if not gid:
            return None, 1.0
        return int(gid), 3.0

    async def apply_enclosures_state(self, open_preset_id: int | None = None) -> bool:
        """Синхронизирует JSON-файл каменных блоков/калибровки с текущими настройками в БД."""
        presets_rows = await self.db.get_territory_presets(only_enabled=False)
        presets = [dict(p) for p in presets_rows]

        enclosures_on = (await self.db.get_setting("tw_enclosures_enabled") or "1") == "1"
        cal_pid_raw = await self.db.get_setting("tw_calibration_preset_id")
        cal_pid = int(cal_pid_raw) if cal_pid_raw and cal_pid_raw.isdigit() else 0
        cal_preset = next((p for p in presets if int(p["id"]) == cal_pid), None) if cal_pid else None

        open_ids: set[int] = set()
        if open_preset_id is not None:
            open_ids.add(int(open_preset_id))

        ok = await self.nitrado.sync_territory_enclosures(
            presets=presets,
            open_preset_ids=open_ids,
            calibration_preset=cal_preset,
            enclosures_enabled=enclosures_on,
            terrain_map=self.terrain_map,
        )
        self._enclosures_synced = bool(ok)
        return ok
    async def sync_from_db(self) -> None:
        row = await self.db.get_current_territory_event()
        self.current_event = dict(row) if row else None
        open_id = (
            int(self.current_event["preset_id"])
            if self.current_event and self.current_event.get("status") in ("prepared", "active")
            else None
        )
        await self.apply_enclosures_state(open_preset_id=open_id)

    async def _pick_next_preset(self) -> dict[str, Any] | None:
        presets = await self.db.get_territory_presets(only_enabled=True)
        if not presets:
            return None
        cfg = await self.db.get_territory_config()
        last_pid = int(cfg.get("tw_last_preset_id") or 0)
        ordered = [dict(p) for p in presets]
        if len(ordered) == 1:
            return ordered[0]
        for idx, p in enumerate(ordered):
            if int(p["id"]) == last_pid:
                return ordered[(idx + 1) % len(ordered)]
        return ordered[0]

    async def prepare_before_restart(
        self,
        bot: Bot,
        next_restart_msk: datetime,
        chat_id: int | None,
        thread_id: int | None = None,
        preset_id: int | None = None,
    ) -> dict[str, Any] | None:
        """
        Вызывается за ~20 минут до планового рестарта сервера:
        убирает каменный блок с основания выбранного флагштока в JSON и анонсирует старт после рестарта.
        """
        async with self._lock:
            existing = await self.db.get_current_territory_event()
            if existing:
                self.current_event = dict(existing)
                return None

            cfg = await self.db.get_territory_config()
            if preset_id is None:
                if int(cfg.get("tw_enabled", 1)) != 1:
                    return None
                allowed_days = {
                    int(d.strip())
                    for d in str(cfg.get("tw_days", "0,2,4")).split(",")
                    if d.strip().isdigit()
                }
                if next_restart_msk.weekday() not in allowed_days:
                    return None

                min_online = int(cfg.get("tw_min_online", 0))
                if min_online > 0:
                    gs = await self.nitrado.get_server_status()
                    cur_online = int((gs or {}).get("query", {}).get("player_current") or 0)
                    if cur_online < min_online:
                        logger.info("[TERRITORY] Подготовка пропущена: онлайн %d < %d", cur_online, min_online)
                        return None

                chosen = await self._pick_next_preset()
            else:
                row_p = await self.db.get_territory_preset(preset_id)
                chosen = dict(row_p) if row_p else None

            if not chosen:
                return None

            chosen_id = int(chosen["id"])
            px, pz = float(chosen["x"]), float(chosen["z"])

            # Снимаем каменный блок только с выбранной территории (остальные 2 остаются закрытыми)
            ok_sync = await self.apply_enclosures_state(open_preset_id=chosen_id)
            if not ok_sync:
                logger.error("[TERRITORY] Не удалось снять каменный блок с территории в JSON перед рестартом!")
                return None

            reward_coins = max(0, int(cfg.get("tw_reward_coins", 10000)))
            hold_mult = max(1, int(cfg.get("tw_hold_salary_mult", 3)))
            est_end = next_restart_msk + timedelta(hours=2)

            row = await self.db.create_territory_event(
                preset_id=chosen_id,
                name=str(chosen["name"]),
                x=px,
                z=pz,
                radius=float(chosen.get("radius", 150.0)),
                status="prepared",
                hold_required_min=0,
                reward_coins=reward_coins,
                spawn_crate=0,
                starts_at=next_restart_msk.isoformat(),
                ends_at=est_end.isoformat(),
            )
            self._sealed_event_id = None
            self.current_event = dict(row) if row else None

            if self.current_event:
                await _send_tw_msg(
                    bot=bot,
                    chat_id=chat_id,
                    thread_id=thread_id,
                    text=(
                        f"📣 <b>РАЗВЕДСВОДКА: ПОДГОТОВКА К БИТВЕ ЗА ТЕРРИТОРИЮ!</b>\n\n"
                        f"📍 <b>Локация:</b> {html.escape(str(chosen['name']))}\n"
                        f"🧭 <b>Координаты флагштока:</b> <code>X={int(px)}, Z={int(pz)}</code>\n"
                        f"🔄 <b>Старт сражения:</b> сразу после рестарта (в <b>{next_restart_msk.strftime('%H:%M')} МСК</b> — каменный блок с флагштока будет снят)\n"
                        f"💰 <b>Бонус за удержание:</b> <b>x{hold_mult} зарплата</b> клану, пока висит его флаг!\n"
                        f"🏆 <b>Итог:</b> территория и <b>{reward_coins} 🪙</b> достанутся клану, чей флаг останется последним до следующего рестарта."
                    ),
                )
            return self.current_event

    async def activate_after_restart(
        self,
        bot: Bot,
        next_restart_msk: datetime | None,
        chat_id: int | None,
        thread_id: int | None = None,
    ) -> bool:
        """
        Вызывается мониторингом сразу после рестарта сервера:
        если территория была подготовлена ('prepared'), запускает активную фазу и постит в разведсводку.
        """
        async with self._lock:
            row = await self.db.get_current_territory_event()
            if not row or row["status"] != "prepared":
                return False

            ev = dict(row)
            now = datetime.now(MSK_TZ)
            ends_at = next_restart_msk or (now + timedelta(hours=2))
            await self.db.update_territory_event_status(
                int(ev["id"]),
                "active",
                starts_at=now.isoformat(),
                ends_at=ends_at.isoformat(),
            )
            ev["status"] = "active"
            ev["starts_at"] = now.isoformat()
            ev["ends_at"] = ends_at.isoformat()
            self.current_event = ev

            cfg = await self.db.get_territory_config()
            hold_mult = max(1, int(cfg.get("tw_hold_salary_mult", 3)))

            await _send_tw_msg(
                bot=bot,
                chat_id=chat_id,
                thread_id=thread_id,
                text=(
                    f"🔥 <b>РАЗВЕДСВОДКА: ЗАХВАТ ТЕРРИТОРИИ ЗАПУЩЕН!</b>\n\n"
                    f"📍 <b>Территория:</b> {html.escape(str(ev['name']))}\n"
                    f"🚩 <b>Флагшток открыт:</b> <code>X={int(ev['x'])}, Z={int(ev['z'])}</code> (каменный блок снят)\n"
                    f"💵 <b>Бонус удержания:</b> пока над точкой висит флаг вашего клана — всем бойцам идёт <b>x{hold_mult} зарплата</b>!\n"
                    f"⏳ <b>Длительность битвы:</b> до следующего рестарта сервера (<b>~{ends_at.strftime('%H:%M')} МСК</b>).\n\n"
                    f"<i>Побеждает клан, чей флаг останется на флагштоке последним перед рестартом!</i>"
                ),
            )
            return True

    async def seal_before_restart(self) -> bool:
        """
        Вызывается мониторингом за ~10 минут до рестарта сервера, если идёт активная битва:
        заранее возвращает каменный блок на флагшток в JSON, чтобы сразу после перезагрузки точка
        оказалась закрытой (до рестарта блок на карте не появляется, битва идёт до последней секунды).
        """
        async with self._lock:
            row = await self.db.get_current_territory_event()
            if not row or row["status"] != "active":
                return False

            ev_id = int(row["id"])
            if self._sealed_event_id == ev_id:
                return False

            ok = await self.apply_enclosures_state(open_preset_id=None)
            if ok:
                self._sealed_event_id = ev_id
                logger.info(
                    "[TERRITORY] За 10 мин до рестарта каменный блок возвращён в JSON (вступит в силу после рестарта)."
                )
            return ok

    async def on_next_restart(self) -> bool:
        """
        Вызывается мониторингом при следующем рестарте сервера, если шла активная битва:
        гарантирует возврат каменного блока в JSON и переводит битву в режим
        ожидания дочитки финальных ADM-логов ('closing').
        """
        async with self._lock:
            row = await self.db.get_current_territory_event()
            if not row or row["status"] != "active":
                return False

            ev = dict(row)
            ev_id = int(ev["id"])
            if self._sealed_event_id != ev_id:
                await self.apply_enclosures_state(open_preset_id=None)
                self._sealed_event_id = ev_id

            cfg = await self.db.get_territory_config()
            grace_min = max(1, int(cfg.get("tw_log_grace_min", 20)))
            now = datetime.now(MSK_TZ)
            grace_until = now + timedelta(minutes=grace_min)

            await self.db.update_territory_event_status(
                ev_id,
                "closing",
                ends_at=grace_until.isoformat(),
            )
            ev["status"] = "closing"
            ev["ends_at"] = grace_until.isoformat()
            self.current_event = ev
            logger.info(
                "[TERRITORY] Рестарт зафиксирован: каменный блок возвращён, ждём дочитку ADM-логов %d мин. (до %s МСК).",
                grace_min,
                grace_until.strftime("%H:%M:%S"),
            )
            return True
    async def handle_flag_raise(
        self,
        bot: Bot,
        nick: str,
        x: float,
        z: float,
        chat_id: int | None,
        thread_id: int | None = None,
        event_time_str: str | None = None,
        log_filename: str | None = None,
    ) -> bool:
        """
        Обрабатывает поднятие флага игроком на арене ивента (с учётом задержки логов Nitrado).
        """
        if not self.is_near_flagpole(x, z):
            return False

        async with self._lock:
            row = await self.db.get_current_territory_event()
            if not row or row["status"] not in ("active", "closing"):
                return False
            ev = dict(row)
            self.current_event = ev

            event_dt = _parse_adm_event_dt_msk(event_time_str, log_filename)

            # Если ивент в стадии 'closing' (после рестарта дочитываем хвост логов),
            # игнорируем события, которые произошли ПОСЛЕ фактического рестарта
            if ev["status"] == "closing":
                cfg = await self.db.get_territory_config()
                grace_min = max(1, int(cfg.get("tw_log_grace_min", 20)))
                restart_approx_dt = datetime.fromisoformat(str(ev["ends_at"])) - timedelta(minutes=grace_min)
                if event_dt > restart_approx_dt + timedelta(seconds=30):
                    return True

            # Защита от устаревших строк при задержке логов: принимаем только события новее текущего hold_started_at
            if ev.get("hold_started_at"):
                try:
                    prev_hold_dt = datetime.fromisoformat(str(ev["hold_started_at"]))
                    if event_dt < prev_hold_dt:
                        return True
                except ValueError:
                    pass

            user = await self.db.get_user_by_nick(nick)
            if not user or not user["group_id"]:
                if user and user["telegram_id"]:
                    await _send_tw_msg(
                        bot=bot,
                        chat_id=int(user["telegram_id"]),
                        thread_id=None,
                        text=(
                            "⚠️ <b>Захватить территорию может только участник зарегистрированного клана!</b>\n"
                            "Вступите в клан или создайте свой в меню бота."
                        ),
                    )
                return True

            gid = int(user["group_id"])
            group = await self.db.get_group_by_id(gid)
            gname = str(group["name"]) if group else f"Клан #{gid}"

            if ev.get("holder_group_id") and int(ev["holder_group_id"]) == gid:
                return True

            prev_gid = int(ev["holder_group_id"]) if ev.get("holder_group_id") else None
            prev_gname = str(ev.get("holder_group_name") or "")

            await self.db.set_territory_flag_holder(
                event_id=int(ev["id"]),
                group_id=gid,
                group_name=gname,
                holder_nick=nick,
                hold_started_at=event_dt.isoformat(),
            )
            ev["holder_group_id"] = gid
            ev["holder_group_name"] = gname
            ev["holder_nick"] = nick
            ev["hold_started_at"] = event_dt.isoformat()
            self.current_event = ev

            loc_name = html.escape(str(ev["name"]))
            safe_gname = html.escape(gname)
            safe_nick = html.escape(nick)
            time_label = event_dt.strftime("%H:%M:%S")

            if prev_gid and prev_gid != gid:
                await _send_tw_msg(
                    bot=bot,
                    chat_id=chat_id,
                    thread_id=thread_id,
                    text=(
                        f"⚔️ <b>ПЕРЕХВАТ ТЕРРИТОРИИ «{loc_name}»!</b>\n\n"
                        f"🚩 Боец <code>{safe_nick}</code> из клана <b>«{safe_gname}»</b> сбил флаг "
                        f"клана <b>«{html.escape(prev_gname)}»</b> (в <code>{time_label} МСК</code>)!\n"
                        f"💵 Бонус <b>x3 к зарплате</b> теперь переходит клану <b>«{safe_gname}»</b>!"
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
                                f"🚨 <b>ВНИМАНИЕ! Ваш флаг на территории «{loc_name}» сбит!</b>\n"
                                f"Клан <b>«{safe_gname}»</b> перехватил контроль и бонус <b>x3 ЗП</b>. "
                                f"Успейте отбить точку до рестарта сервера!"
                            ),
                        )
            else:
                await _send_tw_msg(
                    bot=bot,
                    chat_id=chat_id,
                    thread_id=thread_id,
                    text=(
                        f"🚩 <b>ФЛАГ ПОДНЯТ НА ТЕРРИТОРИИ «{loc_name}»!</b>\n\n"
                        f"🛡 Клан <b>«{safe_gname}»</b> (боец <code>{safe_nick}</code>) захватил точку в <code>{time_label} МСК</code>!\n"
                        f"💵 Пока висит флаг — всем бойцам клана начисляется <b>x3 зарплата</b>!"
                    ),
                )
            return True

    async def finalize_after_log_grace(
        self,
        bot: Bot,
        event: dict[str, Any],
        chat_id: int | None,
        thread_id: int | None = None,
    ) -> None:
        """Завершает битву после дочитки финальных логов и объявляет победителя в разведсводке."""
        async with self._lock:
            fresh_row = await self.db.get_current_territory_event()
            final_ev = dict(fresh_row) if fresh_row else event

            await self.db.finish_all_territory_events()
            self.current_event = None
            self._sealed_event_id = None
            await self.apply_enclosures_state(open_preset_id=None)

            loc_name = html.escape(str(final_ev["name"]))
            preset_id = int(final_ev["preset_id"])
            winner_gid = final_ev.get("holder_group_id")

            if not winner_gid:
                await _send_tw_msg(
                    bot=bot,
                    chat_id=chat_id,
                    thread_id=thread_id,
                    text=(
                        f"🏁 <b>РАЗВЕДСВОДКА: ИТОГИ БИТВЫ ЗА ТЕРРИТОРИЮ «{loc_name}»</b>\n\n"
                        f"Ни один клан не удержал флаг до рестарта — территория остаётся нейтральной."
                    ),
                )
                return

            gid = int(winner_gid)
            gname = str(final_ev.get("holder_group_name") or f"Клан #{gid}")
            safe_gname = html.escape(gname)
            reward_coins = int(final_ev.get("reward_coins") or 0)
            cfg = await self.db.get_territory_config()
            bonus_pct = int(cfg.get("tw_bonus_salary_pct", 10))

            now = datetime.now(MSK_TZ)
            await self.db.set_territory_owner(
                preset_id=preset_id,
                group_id=gid,
                group_name=gname,
                location_name=str(final_ev["name"]),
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
                        f"💰 <b>Итоговая премия бойцам:</b> по <b>{share} 🪙</b> каждому (фонд {reward_coins} 🪙)"
                    )

            reward_lines.append(
                f"👑 <b>Контроль территории «{loc_name}»:</b> +{bonus_pct}% к зарплате клана до следующего захвата этой точки"
            )

            await _send_tw_msg(
                bot=bot,
                chat_id=chat_id,
                thread_id=thread_id,
                text=(
                    f"🏆 <b>РАЗВЕДСВОДКА: ПОБЕДИТЕЛЬ БИТВЫ ЗА ТЕРРИТОРИЮ!</b>\n\n"
                    f"🚩 Территорию <b>«{loc_name}»</b> удержал до рестарта клан <b>«{safe_gname}»</b>!\n\n"
                    + "\n".join(reward_lines)
                ),
            )
    async def stop_event(self) -> None:
        async with self._lock:
            await self.db.finish_all_territory_events()
            self.current_event = None
            self._sealed_event_id = None
            await self.apply_enclosures_state(open_preset_id=None)

    async def get_scheduled_launch(self) -> dict[str, Any] | None:
        """Возвращает данные запланированного разового запуска (preset_id, launch_at, preset_name) или None."""
        raw_dt = await self.db.get_setting("tw_scheduled_at")
        raw_pid = await self.db.get_setting("tw_scheduled_preset_id")
        if not raw_dt or not raw_pid:
            return None
        try:
            launch_dt = datetime.fromisoformat(str(raw_dt))
            if launch_dt.tzinfo is None:
                launch_dt = launch_dt.replace(tzinfo=MSK_TZ)
            pid = int(raw_pid)
        except Exception:
            return None

        preset_name = "Случайная (по ротации)"
        if pid > 0:
            row = await self.db.get_territory_preset(pid)
            if row:
                preset_name = str(row["name"])
            else:
                await self.clear_scheduled_launch()
                return None

        return {
            "preset_id": pid,
            "launch_at": launch_dt,
            "preset_name": preset_name,
        }

    async def set_scheduled_launch(self, preset_id: int, launch_at_msk: datetime) -> None:
        """Сохраняет дату и время запуска события (МСК)."""
        if launch_at_msk.tzinfo is None:
            launch_at_msk = launch_at_msk.replace(tzinfo=MSK_TZ)
        await self.db.set_setting("tw_scheduled_preset_id", str(int(preset_id)))
        await self.db.set_setting("tw_scheduled_at", launch_at_msk.isoformat())

    async def clear_scheduled_launch(self) -> None:
        """Очищает отложенный запуск."""
        await self.db.set_setting("tw_scheduled_preset_id", "")
        await self.db.set_setting("tw_scheduled_at", "")


async def start_territory_war_scheduler(
    bot: Bot,
    db: Database,
    nitrado: NitradoAPI,
    territory_service: TerritoryWarService,
    chat_id: int | None = None,
    thread_id: int | None = None,
) -> None:
    """Фоновый контроль отложенного запуска по дате/времени, буфера логов и синхронизации каменных блоков."""
    logger.info("[TERRITORY] Контроллер Битвы за территорию запущен.")
    await territory_service.sync_from_db()

    while True:
        try:
            now = datetime.now(MSK_TZ)
            row = await db.get_current_territory_event()
            current = dict(row) if row else None
            territory_service.current_event = current

            # 1. Завершение буфера дочитки логов после рестарта и возврат каменного блока
            if current and current["status"] == "closing":
                grace_until = datetime.fromisoformat(str(current["ends_at"]))
                if now >= grace_until:
                    await territory_service.finalize_after_log_grace(
                        bot=bot,
                        event=current,
                        chat_id=chat_id,
                        thread_id=thread_id,
                    )

            # 2. Гарантированная синхронизация каменного блока в JSON, если на старте был сбой FTP
            if not current and not territory_service._enclosures_synced:
                await territory_service.apply_enclosures_state(open_preset_id=None)

            # 3. Проверка отложенного запуска по выбранным в админке дате и времени
            if not current:
                sched = await territory_service.get_scheduled_launch()
                if sched:
                    launch_at: datetime = sched["launch_at"]
                    cfg = await db.get_territory_config()
                    prep_min = max(5, int(cfg.get("tw_prep_min", 20)))
                    prep_time = launch_at - timedelta(minutes=prep_min)

                    # Если запланированное время уже сильно в прошлом (> 2 часов) — сбрасываем
                    if now > launch_at + timedelta(hours=2):
                        await territory_service.clear_scheduled_launch()
                    elif now >= prep_time:
                        raw_pid = int(sched["preset_id"])
                        chosen_pid: int | None = None
                        if raw_pid > 0:
                            chosen_pid = raw_pid
                        else:
                            picked = await territory_service._pick_next_preset()
                            chosen_pid = int(picked["id"]) if picked else None

                        if chosen_pid:
                            ev = await territory_service.prepare_before_restart(
                                bot=bot,
                                next_restart_msk=launch_at,
                                chat_id=chat_id,
                                thread_id=thread_id,
                                preset_id=chosen_pid,
                            )
                            if ev:
                                await territory_service.clear_scheduled_launch()
                                logger.info(
                                    "[TERRITORY] Запланированное событие подготовлено (каменный блок снят в JSON) к %s МСК.",
                                    launch_at.strftime("%d.%m.%Y %H:%M"),
                                )

        except asyncio.CancelledError:
            logger.info("[TERRITORY] Контроллер остановлен.")
            raise
        except Exception:
            logger.exception("[TERRITORY] Ошибка в цикле контроллера территорий")

        await asyncio.sleep(10)
