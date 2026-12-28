import asyncio
import contextlib
from datetime import datetime, timedelta, timezone
import html
import logging
import math

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramRetryAfter
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from config.settings import Settings
from database.db import Database
from filters.admin import is_user_admin
from services.alarm_service import check_group_alarms
from services.nitrado_api import NitradoAPI
from services.raid_scheduler import MSK, is_raid_active_at, load_raid_config
from services.territory_war import TerritoryWarService

logger = logging.getLogger(__name__)

LOGOUT_RETURN_MINUTES = 15


def _format_ban_hours(hours: int) -> str:
    """Форматирует срок бана в часах в читаемый вид."""
    h = int(hours or 0)
    if h <= 0:
        return "Перманентно"
    if h % 24 == 0:
        days = h // 24
        if days == 1:
            return "1 день (24 ч.)"
        if 2 <= days <= 4:
            return f"{days} дня ({h} ч.)"
        return f"{days} дней ({h} ч.)"
    return f"{h} ч."


def _in_zone(px: float, pz: float, zone) -> bool:
    zx = float(zone["x"])
    zz = float(zone["z"])
    radius = float(zone["radius"])
    return math.hypot(px - zx, pz - zz) <= radius


def _extract_zone_reason(zone, fallback: str) -> str:
    raw = str(zone["reason"] or "").strip() if "reason" in zone.keys() else ""
    return raw or fallback


async def _is_exempt_admin(db: Database, settings: Settings, nick: str) -> bool:
    """Проверяет, является ли игрок администратором (таких игроков гео-автобан не банит)."""
    user = await db.get_user_by_nick(nick)
    if not user:
        return False
    return is_user_admin(user, settings, int(user["telegram_id"]))


def _build_unban_markup(nick: str) -> InlineKeyboardMarkup | None:
    cb_data = f"ban:unban_direct:{nick}"
    if len(cb_data.encode("utf-8")) > 64:
        return None
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"🔓 Разбанить {nick}", callback_data=cb_data)]
    ])
async def _send_safe(
    bot: Bot,
    chat_id: int,
    text: str,
    markup: InlineKeyboardMarkup | None = None,
    thread_id: int | None = None,
) -> None:
    try:
        await bot.send_message(
            chat_id=chat_id,
            message_thread_id=thread_id or None,
            text=text,
            reply_markup=markup,
            parse_mode="HTML",
        )
    except TelegramRetryAfter as e:
        await asyncio.sleep(e.retry_after + 0.5)
        with contextlib.suppress(TelegramAPIError):
            await bot.send_message(
                chat_id=chat_id,
                message_thread_id=thread_id or None,
                text=text,
                reply_markup=markup,
                parse_mode="HTML",
            )
    except TelegramAPIError as e:
        logger.warning("[AUTOBAN] Не удалось отправить сообщение в %s: %s", chat_id, e)


async def _notify_public_and_player(
    bot: Bot,
    db: Database,
    settings: Settings,
    nick: str,
    zone_name: str,
    reason_text: str,
) -> None:
    """Публикует бан в отдельный чат/тему банов и уведомляет игрока в ЛС бота."""
    ban_chat_id = getattr(settings, "ban_chat_id", None)
    ban_thread_id = getattr(settings, "ban_thread_id", None)
    if ban_chat_id:
        await _send_safe(
            bot=bot,
            chat_id=ban_chat_id,
            thread_id=ban_thread_id,
            text=(
                f"🚨 <b>АВТОБАН НА СЕРВЕРЕ</b>\n\n"
                f"👤 <b>Игрок:</b> <code>{html.escape(nick)}</code>\n"
                f"📍 <b>Зона:</b> {html.escape(zone_name)}\n"
                f"📋 <b>Причина:</b> {html.escape(reason_text)}"
            ),
        )

    user = await db.get_user_by_nick(nick)
    if user and user["telegram_id"]:
        await _send_safe(
            bot=bot,
            chat_id=int(user["telegram_id"]),
            text=(
                f"⛔ <b>Ваш игровой аккаунт заблокирован!</b>\n\n"
                f"👤 <b>Игровой ник:</b> <code>{html.escape(nick)}</code>\n"
                f"📍 <b>Зона:</b> {html.escape(zone_name)}\n"
                f"📋 <b>Причина:</b> {html.escape(reason_text)}\n\n"
                f"<i>Если вы считаете блокировку ошибочной — обратитесь в поддержку через меню бота.</i>"
            ),
        )


async def _notify_clan_members(
    bot: Bot,
    db: Database,
    group_id: int,
    text: str,
) -> None:
    """Рассылает уведомление в ЛС всем участникам клана."""
    members = await db.get_group_members(group_id)
    for m in members:
        tg_id = m["telegram_id"]
        if not tg_id:
            continue
        await _send_safe(bot=bot, chat_id=int(tg_id), text=text)
        await asyncio.sleep(0.05)


async def _notify_logout_warning(
    bot: Bot,
    db: Database,
    settings: Settings,
    nick: str,
    zone_name: str,
    px: float,
    pz: float,
    return_minutes: int = LOGOUT_RETURN_MINUTES,
) -> None:
    """Предупреждает игрока и админ-чат о выходе из игры в запретной/охраняемой зоне."""
    user = await db.get_user_by_nick(nick)
    if user and user["telegram_id"]:
        await _send_safe(
            bot=bot,
            chat_id=int(user["telegram_id"]),
            text=(
                f"⚠️ <b>ВНИМАНИЕ! Выход из игры в запретной зоне!</b>\n\n"
                f"👤 <b>Игрок:</b> <code>{html.escape(nick)}</code>\n"
                f"📍 <b>Зона:</b> {html.escape(zone_name)} "
                f"(<code>X: {px:.1f} | Z: {pz:.1f}</code>)\n\n"
                f"⏳ У вас есть <b>{return_minutes} минут</b>, чтобы вернуться в игру "
                f"(и по возможности покинуть эту зону).\n"
                f"⛔ Если вы не вернётесь в течение {return_minutes} мин., система автоматически выдаст бан!"
            ),
        )

    if settings.admin_chat_id:
        await _send_safe(
            bot=bot,
            chat_id=settings.admin_chat_id,
            text=(
                f"⚠️ <b>ПРЕДУПРЕЖДЕНИЕ: Выход из игры в запретной зоне</b>\n\n"
                f"👤 <b>Игрок:</b> <code>{html.escape(nick)}</code>\n"
                f"📍 <b>Зона:</b> {html.escape(zone_name)} "
                f"(<code>X: {px:.1f} | Z: {pz:.1f}</code>)\n"
                f"⏳ <b>Таймер возврата:</b> {return_minutes} мин."
            ),
        )


async def _notify_logout_cancelled(
    bot: Bot,
    db: Database,
    nick: str,
    zone_name: str,
) -> None:
    """Уведомляет игрока, что автобан отменён после возврата на сервер."""
    user = await db.get_user_by_nick(nick)
    if user and user["telegram_id"]:
        await _send_safe(
            bot=bot,
            chat_id=int(user["telegram_id"]),
            text=(
                f"✅ <b>Возврат в игру зафиксирован — автобан отменён!</b>\n\n"
                f"👤 <b>Игрок:</b> <code>{html.escape(nick)}</code>\n"
                f"📍 <b>Зона:</b> {html.escape(zone_name)}"
            ),
        )
async def _check_clan_security_reminders(bot: Bot, db: Database) -> None:
    """Отправляет уведомление всем участникам клана за 24 ч. и 2 ч. до окончания охраны."""
    rows = await db.fetchall(
        """SELECT a.group_id, a.expires_at, a.reminded_24h, a.reminded_2h, g.name AS group_name
           FROM group_alarms a
           JOIN groups g ON g.id = a.group_id
           WHERE a.is_enabled = 1 AND a.expires_at IS NOT NULL"""
    )
    if not rows:
        return

    now_utc = datetime.now(timezone.utc)
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⏳ Продлить охрану базы", callback_data="group:alarm")]
    ])

    for r in rows:
        try:
            exp_dt = datetime.strptime(str(r["expires_at"])[:19], "%Y-%m-%d %H:%M:%S").replace(
                tzinfo=timezone.utc
            )
        except ValueError:
            continue

        rem_sec = (exp_dt - now_utc).total_seconds()
        if rem_sec <= 0:
            continue

        gid = int(r["group_id"])
        gname = html.escape(str(r["group_name"]))

        if rem_sec <= 7200 and int(r["reminded_2h"] or 0) == 0:
            await db.execute(
                "UPDATE group_alarms SET reminded_2h = 1, reminded_24h = 1 WHERE group_id = ?",
                (gid,),
            )
            members = await db.get_group_members(gid)
            for m in members:
                if m["telegram_id"]:
                    await _send_safe(
                        bot=bot,
                        chat_id=int(m["telegram_id"]),
                        text=(
                            f"⚠️ <b>Внимание! Охрана базы «{gname}» истекает менее чем через 2 часа!</b>\n\n"
                            "Продлите подписку сейчас, чтобы сигнализация и защита от разбора не отключились."
                        ),
                        markup=markup,
                    )
        elif rem_sec <= 86400 and int(r["reminded_24h"] or 0) == 0:
            await db.execute("UPDATE group_alarms SET reminded_24h = 1 WHERE group_id = ?", (gid,))
            members = await db.get_group_members(gid)
            for m in members:
                if m["telegram_id"]:
                    await _send_safe(
                        bot=bot,
                        chat_id=int(m["telegram_id"]),
                        text=(
                            f"🔔 <b>Напоминание: охрана базы «{gname}» истекает менее чем через 24 часа!</b>\n\n"
                            "Любой участник группировки может продлить её в меню клана."
                        ),
                        markup=markup,
                    )


async def start_autoban_service(
    bot: Bot,
    db: Database,
    nitrado: NitradoAPI,
    settings: Settings,
    territory_service: TerritoryWarService | None = None,
) -> None:
    """
    Фоновая служба гео-автобана, охраны клановых баз, защиты 3 флагштоков территорий и авторазбана.
    """
    logger.info("[AUTOBAN] Служба гео-автобана и охраны клановых баз запущена.")

    while True:
        try:
            last_file = await db.get_setting("autoban_last_adm_file")
            last_hash = await db.get_setting("autoban_last_adm_hash")

            events, new_file, new_hash = await nitrado.get_new_autoban_events(
                last_file_name=last_file,
                last_line_hash=last_hash,
            )

            build_zones = await db.get_autoban_zones("build")
            kill_zones = await db.get_autoban_zones("kill")
            logout_zones = await db.get_autoban_zones("logout")

            banned_in_batch: set[str] = set()
            event_coords: dict[str, tuple[float, float]] = {}

            for ev in events:
                if ev["type"] == "login":
                    nick = str(ev["nick"]).strip()
                    if nick:
                        removed = await db.remove_logout_warning(nick)
                        if removed:
                            logger.info("[AUTOBAN] Игрок %s вернулся в игру — таймер автобана сброшен.", nick)

                elif ev["type"] == "build":
                    nick = str(ev["nick"]).strip()
                    if nick:
                        await db.remove_logout_warning(nick)

                    if ev.get("x") is None or ev.get("z") is None:
                        continue
                    px, pz = float(ev["x"]), float(ev["z"])
                    if nick:
                        event_coords[nick] = (px, pz)

                    matched = next((z for z in build_zones if _in_zone(px, pz, z)), None)
                    if not matched:
                        continue

                    if await _is_exempt_admin(db, settings, nick):
                        logger.info("[AUTOBAN] Админ %s строил в зоне '%s' — пропущено.", nick, matched["name"])
                        continue

                    if nick.lower() in banned_in_batch:
                        continue
                    banned_in_batch.add(nick.lower())

                    item = str(ev.get("item", "объект"))
                    ban_hours = int(matched["ban_hours"] or 0) if "ban_hours" in matched.keys() else 0
                    dur_label = _format_ban_hours(ban_hours)
                    base_reason = _extract_zone_reason(matched, "Запрещённая постройка в недопустимой зоне")
                    reason_text = f"{base_reason} | Срок бана: {dur_label}"

                    ok = await nitrado.ban_player(nick)
                    logger.warning(
                        "[AUTOBAN] Постройка в запретной зоне '%s': игрок=%s, объект=%s, X=%.1f Z=%.1f, бан=%s",
                        matched["name"],
                        nick,
                        item,
                        px,
                        pz,
                        ok,
                    )

                    if ok:
                        if ban_hours > 0:
                            await db.add_temp_ban(nick, reason_text, ban_hours)
                        await _notify_public_and_player(
                            bot=bot,
                            db=db,
                            settings=settings,
                            nick=nick,
                            zone_name=str(matched["name"]),
                            reason_text=reason_text,
                        )

                    if settings.admin_chat_id:
                        markup = _build_unban_markup(nick)
                        status_str = "⛔ Забанен в Nitrado" if ok else "⚠️ Ошибка выдачи бана через API"
                        await _send_safe(
                            bot=bot,
                            chat_id=settings.admin_chat_id,
                            text=(
                                f"🚨 <b>АВТОБАН: Стройка в запретной зоне</b>\n\n"
                                f"👤 <b>Игрок:</b> <code>{html.escape(nick)}</code>\n"
                                f"📍 <b>Зона:</b> {html.escape(str(matched['name']))}\n"
                                f"🏗 <b>Объект:</b> <code>{html.escape(item)}</code>\n"
                                f"🧭 <b>Координаты:</b> <code>X: {px:.1f} | Z: {pz:.1f}</code>\n"
                                f"⏳ <b>Срок бана:</b> <b>{dur_label}</b>\n"
                                f"📊 <b>Статус:</b> {status_str}"
                            ),
                            markup=markup,
                        )
                elif ev["type"] == "dismantle":
                    nick = str(ev["nick"]).strip()
                    if nick:
                        await db.remove_logout_warning(nick)

                    if ev.get("x") is None or ev.get("z") is None:
                        continue
                    px, pz = float(ev["x"]), float(ev["z"])
                    if nick:
                        event_coords[nick] = (px, pz)

                    # 1. Мгновенный автобан за попытку разобрать/сложить любой из 3 флагштоков территорий (даже в рейд-тайм)
                    if territory_service and await territory_service.is_protected_flagpole_structure(px, pz):
                        if await _is_exempt_admin(db, settings, nick):
                            logger.info("[AUTOBAN] Админ %s демонтировал объект у флагштока территории — пропущено.", nick)
                            continue
                        if nick.lower() not in banned_in_batch:
                            banned_in_batch.add(nick.lower())
                            obj_name = str(ev.get("item", "TerritoryFlag")).strip()
                            reason_text = f"Попытка разбора флагштока Битвы за территорию ({obj_name}) | Срок бана: Перманентно"
                            ok = await nitrado.ban_player(nick)
                            logger.warning(
                                "[AUTOBAN] Попытка разбора флагштока территории: игрок=%s, объект=%s, X=%.1f Z=%.1f, бан=%s",
                                nick,
                                obj_name,
                                px,
                                pz,
                                ok,
                            )
                            if ok:
                                await _notify_public_and_player(
                                    bot=bot,
                                    db=db,
                                    settings=settings,
                                    nick=nick,
                                    zone_name="Территория захвата (флагшток)",
                                    reason_text=reason_text,
                                )
                            if settings.admin_chat_id:
                                markup = _build_unban_markup(nick)
                                status_str = "⛔ Забанен в Nitrado" if ok else "⚠️ Ошибка выдачи бана через API"
                                await _send_safe(
                                    bot=bot,
                                    chat_id=settings.admin_chat_id,
                                    text=(
                                        f"🚨 <b>АВТОБАН: Попытка разбора флагштока территории</b>\n\n"
                                        f"👤 <b>Игрок:</b> <code>{html.escape(nick)}</code>\n"
                                        f"🚩 <b>Объект:</b> <code>{html.escape(obj_name)}</code>\n"
                                        f"🧭 <b>Координаты:</b> <code>X: {px:.1f} | Z: {pz:.1f}</code>\n"
                                        f"📊 <b>Статус:</b> {status_str}"
                                    ),
                                    markup=markup,
                                )
                        continue

                    # 2. На время активной Битвы за территорию не баним за разбор укреплений в остальной зоне арены
                    if territory_service and territory_service.is_inside_arena(px, pz):
                        continue

                    eco = await db.get_economy_config()
                    if (
                        int(eco.get("eco_group_sec_enabled", 1)) != 1
                        or int(eco.get("eco_group_sec_dismantle_on", 1)) != 1
                    ):
                        continue

                    # Отключаем бан за разбор во время рейд-тайма, если включена настройка
                    if int(eco.get("eco_group_sec_disable_dismantle_on_raid", 1)) == 1:
                        raid_cfg = await load_raid_config(db)
                        if is_raid_active_at(datetime.now(MSK), raid_cfg):
                            logger.info(
                                "[AUTOBAN] Разбор постройки игроком %s пропущен — сейчас активен рейд-тайм.",
                                nick,
                            )
                            continue

                    clan_radius = float(eco.get("eco_group_sec_radius", 100))
                    ban_hours = int(eco.get("eco_group_sec_ban_hours", 0))
                    clan_bases = await db.get_all_active_group_alarms()
                    if not clan_bases:
                        continue

                    u_row = await db.get_user_by_nick(nick)
                    u_id = int(u_row["id"]) if u_row else None
                    player_gid = int(u_row["group_id"]) if (u_row and u_row["group_id"]) else None

                    matched_clan = None
                    for cb in clan_bases:
                        cb_gid = int(cb["group_id"])
                        if math.hypot(px - float(cb["x"]), pz - float(cb["z"])) > clan_radius:
                            continue
                        if await db.is_player_allied_to_group(cb_gid, u_id, player_gid):
                            continue
                        matched_clan = cb
                        break

                    if not matched_clan:
                        continue

                    if await _is_exempt_admin(db, settings, nick):
                        logger.info("[AUTOBAN] Админ %s разбирал постройку на базе клана — пропущено.", nick)
                        continue

                    if nick.lower() in banned_in_batch:
                        continue
                    banned_in_batch.add(nick.lower())

                    clan_gid = int(matched_clan["group_id"])
                    clan_name = str(matched_clan["group_name"])
                    obj_name = str(ev.get("item", "элемент базы")).strip()
                    dur_label = _format_ban_hours(ban_hours)
                    reason_text = (
                        f"Разбор/демонтаж построек на охраняемой базе клана «{clan_name}» "
                        f"({obj_name}) | Срок бана: {dur_label}"
                    )

                    ok = await nitrado.ban_player(nick)
                    logger.warning(
                        "[AUTOBAN] Разбор базы клана '%s': игрок=%s, объект=%s, X=%.1f Z=%.1f, бан=%s",
                        clan_name,
                        nick,
                        obj_name,
                        px,
                        pz,
                        ok,
                    )

                    await db.add_group_alarm_log(
                        group_id=clan_gid,
                        intruder_nick=nick,
                        event_type="ban_dismantle",
                        details=f"Разбор: {obj_name} ({dur_label})",
                    )

                    if ok:
                        if ban_hours > 0:
                            await db.add_temp_ban(nick, reason_text, ban_hours)
                        await _notify_public_and_player(
                            bot=bot,
                            db=db,
                            settings=settings,
                            nick=nick,
                            zone_name=f"База клана «{clan_name}»",
                            reason_text=reason_text,
                        )
                        await _notify_clan_members(
                            bot=bot,
                            db=db,
                            group_id=clan_gid,
                            text=(
                                f"🛡 <b>Сработала защита базы «{html.escape(clan_name)}»!</b>\n\n"
                                f"🪓 Посторонний игрок <code>{html.escape(nick)}</code> попытался разобрать "
                                f"<code>{html.escape(obj_name)}</code> на территории вашей базы.\n"
                                f"⛔ <b>Нарушитель забанен!</b> (Срок: <b>{dur_label}</b>)"
                            ),
                        )

                    if settings.admin_chat_id:
                        markup = _build_unban_markup(nick)
                        status_str = "⛔ Забанен в Nitrado" if ok else "⚠️ Ошибка выдачи бана через API"
                        await _send_safe(
                            bot=bot,
                            chat_id=settings.admin_chat_id,
                            text=(
                                f"🛡 <b>АВТОБАН: Разбор базы клана «{html.escape(clan_name)}»</b>\n\n"
                                f"👤 <b>Игрок:</b> <code>{html.escape(nick)}</code>\n"
                                f"🪓 <b>Объект:</b> <code>{html.escape(obj_name)}</code>\n"
                                f"📍 <b>Координаты:</b> <code>X: {px:.1f} | Z: {pz:.1f}</code>\n"
                                f"⏳ <b>Срок бана:</b> <b>{dur_label}</b>\n"
                                f"📊 <b>Статус:</b> {status_str}"
                            ),
                            markup=markup,
                        )

                elif ev["type"] == "flag_raise":
                    nick = str(ev["nick"]).strip()
                    if ev.get("x") is None or ev.get("z") is None:
                        continue
                    px, pz = float(ev["x"]), float(ev["z"])
                    if nick:
                        event_coords[nick] = (px, pz)

                    # Приоритет: если поднятие флага произошло рядом с флагштоком Битвы за территорию
                    if territory_service:
                        tw_chat = (
                            getattr(settings, "hotzone_chat_id", None)
                            or getattr(settings, "raid_chat_id", None)
                        )
                        tw_thread = (
                            getattr(settings, "hotzone_thread_id", None)
                            if getattr(settings, "hotzone_chat_id", None)
                            else getattr(settings, "raid_thread_id", None)
                        )
                        raw_time = str(ev.get("time") or ev.get("timestamp") or "").strip() or None
                        ev_file = str(ev.get("file") or new_file or last_file or "").strip() or None
                        if await territory_service.handle_flag_raise(
                            bot=bot,
                            nick=nick,
                            x=px,
                            z=pz,
                            chat_id=tw_chat,
                            thread_id=tw_thread,
                            event_time_str=raw_time,
                            log_filename=ev_file,
                        ):
                            continue

                    pending_list = await db.get_all_pending_base_security()
                    if not pending_list:
                        continue

                    matched_req = next(
                        (p for p in pending_list if str(p["leader_nick"]).strip().lower() == nick.lower()),
                        None,
                    )
                    if not matched_req:
                        continue

                    gid = int(matched_req["group_id"])
                    leader_uid = int(matched_req["leader_user_id"])
                    leader_tg_id = int(matched_req["leader_telegram_id"])
                    gname = str(matched_req["group_name"])

                    eco = await db.get_economy_config()
                    if int(eco.get("eco_group_sec_enabled", 1)) == 0:
                        await db.remove_pending_base_security(gid)
                        await _send_safe(
                            bot=bot,
                            chat_id=leader_tg_id,
                            text="🔴 Подключение охраны клановых баз было отключено администратором. Заявка отменена.",
                        )
                        continue

                    setup_cost = int(eco.get("eco_group_sec_setup_cost", 3000))
                    duration_hours = int(eco.get("eco_group_sec_hours", 168))
                    radius = float(eco.get("eco_group_sec_radius", 100))
                    warmup_min = int(eco.get("eco_group_sec_warmup_min", 15))
                    min_clan_dist = float(eco.get("eco_group_sec_min_clan_dist", 250))
                    min_zone_dist = float(eco.get("eco_group_sec_min_zone_dist", 300))

                    dist_ok, dist_err = await db.check_base_placement_distance(
                        group_id=gid,
                        x=px,
                        z=pz,
                        min_clan_dist=min_clan_dist,
                        min_zone_dist=min_zone_dist,
                    )
                    if not dist_ok:
                        await _send_safe(
                            bot=bot,
                            chat_id=leader_tg_id,
                            text=(
                                f"❌ <b>Не удалось привязать охрану к флагштоку!</b>\n"
                                f"📍 Координаты флага: <code>X: {px:.1f} | Z: {pz:.1f}</code>\n"
                                f"⚠️ Причина: {html.escape(dist_err)}\n\n"
                                "<i>Заявка остаётся активной — перенесите флагшток в допустимое место и поднимите флаг снова (или отмените заявку в меню клана).</i>"
                            ),
                        )
                        continue

                    ok, msg_err = await db.set_group_alarm_with_payment(
                        group_id=gid,
                        user_id=leader_uid,
                        x=px,
                        z=pz,
                        cost=setup_cost,
                        radius=radius,
                        duration_hours=duration_hours,
                        warmup_minutes=warmup_min,
                    )
                    if not ok:
                        await _send_safe(
                            bot=bot,
                            chat_id=leader_tg_id,
                            text=(
                                f"❌ <b>Ошибка активации охраны после поднятия флага:</b>\n"
                                f"{html.escape(msg_err)}\n\n"
                                "<i>Пополните баланс и поднимите флаг ещё раз (или отмените заявку в меню клана).</i>"
                            ),
                        )
                        continue

                    await db.remove_pending_base_security(gid)
                    dur_label = f"{duration_hours // 24} дн." if duration_hours % 24 == 0 else f"{duration_hours} ч."

                    kb = InlineKeyboardMarkup(inline_keyboard=[
                        [InlineKeyboardButton(text="🛡 Открыть меню охраны базы", callback_data="group:alarm")]
                    ])
                    await _send_safe(
                        bot=bot,
                        chat_id=leader_tg_id,
                        text=(
                            f"🎉 <b>Охрана базы «{html.escape(gname)}» успешно подключена!</b>\n\n"
                            f"🚩 <b>Координаты флагштока:</b> <code>X: {px:.1f} | Z: {pz:.1f}</code>\n"
                            f"📏 <b>Радиус защиты:</b> <b>{int(radius)} м</b>\n"
                            f"💰 <b>Списано с баланса:</b> <b>{setup_cost} 🪙</b>\n"
                            f"⏳ <b>Срок действия:</b> <b>{dur_label}</b>\n"
                            f"🔥 <b>Прогрев системы:</b> <b>{warmup_min} мин.</b> (после этого защита заработает на полную мощность)"
                        ),
                        markup=kb,
                    )
                    await _notify_clan_members(
                        bot=bot,
                        db=db,
                        group_id=gid,
                        text=(
                            f"🛡 <b>Глава клана подключил охрану базы «{html.escape(gname)}»!</b>\n"
                            f"📍 Координаты флагштока: <code>X: {px:.0f} | Z: {pz:.0f}</code> (радиус {int(radius)} м)\n"
                            f"⏳ Оплачено на <b>{dur_label}</b>. Продлевать подписку теперь может любой участник клана!"
                        ),
                    )
                elif ev["type"] == "kill":
                    killer = str(ev["killer"]).strip()
                    victim = str(ev["victim"]).strip()
                    if killer:
                        await db.remove_logout_warning(killer)
                    if victim:
                        await db.remove_logout_warning(victim)

                    if not killer or killer.lower() == victim.lower():
                        continue

                    if ev.get("kx") is not None and ev.get("kz") is not None:
                        event_coords[killer] = (float(ev["kx"]), float(ev["kz"]))
                    if victim and ev.get("vx") is not None and ev.get("vz") is not None:
                        event_coords[victim] = (float(ev["vx"]), float(ev["vz"]))

                    matched = None
                    hit_label = ""
                    hit_x, hit_z = 0.0, 0.0

                    if ev.get("kx") is not None and ev.get("kz") is not None:
                        kx, kz = float(ev["kx"]), float(ev["kz"])
                        matched = next((z for z in kill_zones if _in_zone(kx, kz, z)), None)
                        if matched:
                            hit_label = "убийца в зоне"
                            hit_x, hit_z = kx, kz

                    if not matched and ev.get("vx") is not None and ev.get("vz") is not None:
                        vx, vz = float(ev["vx"]), float(ev["vz"])
                        matched = next((z for z in kill_zones if _in_zone(vx, vz, z)), None)
                        if matched:
                            hit_label = "жертва в зоне"
                            hit_x, hit_z = vx, vz

                    if not matched:
                        continue

                    if await _is_exempt_admin(db, settings, killer):
                        logger.info("[AUTOBAN] Админ %s совершил убийство в зоне '%s' — пропущено.", killer, matched["name"])
                        continue

                    if killer.lower() in banned_in_batch:
                        continue
                    banned_in_batch.add(killer.lower())

                    ban_hours = int(matched["ban_hours"] or 0) if "ban_hours" in matched.keys() else 0
                    dur_label = _format_ban_hours(ban_hours)
                    base_reason = _extract_zone_reason(matched, "PvP-убийство в запретной зоне")
                    reason_text = f"{base_reason} | Срок бана: {dur_label}"

                    ok = await nitrado.ban_player(killer)
                    logger.warning(
                        "[AUTOBAN] Убийство в запретной зоне '%s' (%s): убийца=%s, жертва=%s, бан=%s",
                        matched["name"],
                        hit_label,
                        killer,
                        victim,
                        ok,
                    )

                    if ok:
                        if ban_hours > 0:
                            await db.add_temp_ban(killer, reason_text, ban_hours)
                        await _notify_public_and_player(
                            bot=bot,
                            db=db,
                            settings=settings,
                            nick=killer,
                            zone_name=str(matched["name"]),
                            reason_text=reason_text,
                        )

                    if settings.admin_chat_id:
                        markup = _build_unban_markup(killer)
                        status_str = "⛔ Забанен в Nitrado" if ok else "⚠️ Ошибка выдачи бана через API"
                        await _send_safe(
                            bot=bot,
                            chat_id=settings.admin_chat_id,
                            text=(
                                f"🚨 <b>АВТОБАН: Убийство в запретной зоне</b>\n\n"
                                f"👤 <b>Нарушитель:</b> <code>{html.escape(killer)}</code>\n"
                                f"💀 <b>Жертва:</b> <code>{html.escape(victim)}</code>\n"
                                f"📍 <b>Зона:</b> {html.escape(str(matched['name']))} ({hit_label})\n"
                                f"🧭 <b>Координаты:</b> <code>X: {hit_x:.1f} | Z: {hit_z:.1f}</code>\n"
                                f"⏳ <b>Срок бана:</b> <b>{dur_label}</b>\n"
                                f"📊 <b>Статус:</b> {status_str}"
                            ),
                            markup=markup,
                        )

                elif ev["type"] == "logout":
                    nick = str(ev["nick"]).strip()
                    if ev.get("x") is None or ev.get("z") is None:
                        continue
                    px, pz = float(ev["x"]), float(ev["z"])

                    # На время Битвы за территорию не наказываем за выход/релог на арене
                    if territory_service and territory_service.is_inside_arena(px, pz):
                        continue

                    eco = await db.get_economy_config()
                    return_minutes = max(1, int(eco.get("eco_group_sec_return_min", LOGOUT_RETURN_MINUTES)))

                    matched = next((z for z in logout_zones if _in_zone(px, pz, z)), None)
                    matched_clan = None

                    if (
                        not matched
                        and int(eco.get("eco_group_sec_enabled", 1)) == 1
                        and int(eco.get("eco_group_sec_antilog_on", 1)) == 1
                    ):
                        clan_radius = float(eco.get("eco_group_sec_radius", 100))
                        clan_bases = await db.get_all_active_group_alarms()
                        if clan_bases:
                            u_row = await db.get_user_by_nick(nick)
                            u_id = int(u_row["id"]) if u_row else None
                            player_gid = int(u_row["group_id"]) if (u_row and u_row["group_id"]) else None
                            for cb in clan_bases:
                                cb_gid = int(cb["group_id"])
                                if math.hypot(px - float(cb["x"]), pz - float(cb["z"])) > clan_radius:
                                    continue
                                if await db.is_player_allied_to_group(cb_gid, u_id, player_gid):
                                    continue
                                matched_clan = cb
                                break

                    if matched or matched_clan:
                        if await _is_exempt_admin(db, settings, nick):
                            logger.info("[AUTOBAN] Админ %s вышел в охраняемой зоне — пропущено.", nick)
                        elif matched:
                            ban_hours = int(matched["ban_hours"] or 0) if "ban_hours" in matched.keys() else 0
                            dur_label = _format_ban_hours(ban_hours)
                            base_reason = _extract_zone_reason(
                                matched,
                                f"Выход из игры в запретной зоне (не вернулся за {return_minutes} мин.)",
                            )
                            reason_text = f"[BAN_HOURS:{ban_hours}]{base_reason} | Срок бана: {dur_label}"
                            expires_at = (
                                datetime.now(timezone.utc) + timedelta(minutes=return_minutes)
                            ).isoformat()
                            await db.upsert_logout_warning(
                                game_nick=nick,
                                zone_name=str(matched["name"]),
                                x=px,
                                z=pz,
                                reason=reason_text,
                                expires_at=expires_at,
                            )
                            logger.warning(
                                "[AUTOBAN] Выход в запретной зоне '%s': игрок=%s, X=%.1f Z=%.1f, дедлайн=%s",
                                matched["name"],
                                nick,
                                px,
                                pz,
                                expires_at,
                            )
                            await _notify_logout_warning(
                                bot=bot,
                                db=db,
                                settings=settings,
                                nick=nick,
                                zone_name=str(matched["name"]),
                                px=px,
                                pz=pz,
                                return_minutes=return_minutes,
                            )
                        elif matched_clan:
                            clan_gid = int(matched_clan["group_id"])
                            clan_name = str(matched_clan["group_name"])
                            ban_hours = int(eco.get("eco_group_sec_ban_hours", 0))
                            dur_label = _format_ban_hours(ban_hours)
                            zone_label = f"Охраняемая база клана «{clan_name}»"
                            reason_text = (
                                f"[CLAN_GID:{clan_gid}][BAN_HOURS:{ban_hours}]"
                                f"Выход из игры на территории охраняемой базы клана «{clan_name}» "
                                f"(не вернулся за {return_minutes} мин.) | Срок бана: {dur_label}"
                            )
                            expires_at = (
                                datetime.now(timezone.utc) + timedelta(minutes=return_minutes)
                            ).isoformat()
                            await db.upsert_logout_warning(
                                game_nick=nick,
                                zone_name=zone_label,
                                x=px,
                                z=pz,
                                reason=reason_text,
                                expires_at=expires_at,
                            )
                            await db.add_group_alarm_log(
                                group_id=clan_gid,
                                intruder_nick=nick,
                                event_type="logout_warn",
                                details=f"Выход из игры (таймер {return_minutes} мин.)",
                            )
                            logger.warning(
                                "[AUTOBAN] Выход чужака на базе клана '%s': игрок=%s, X=%.1f Z=%.1f, дедлайн=%s",
                                clan_name,
                                nick,
                                px,
                                pz,
                                expires_at,
                            )
                            await _notify_logout_warning(
                                bot=bot,
                                db=db,
                                settings=settings,
                                nick=nick,
                                zone_name=zone_label,
                                px=px,
                                pz=pz,
                                return_minutes=return_minutes,
                            )
                            await _notify_clan_members(
                                bot=bot,
                                db=db,
                                group_id=clan_gid,
                                text=(
                                    f"🛡 <b>Защита от выхода: база «{html.escape(clan_name)}»!</b>\n\n"
                                    f"👤 Посторонний игрок <code>{html.escape(nick)}</code> вышел из игры на вашей базе "
                                    f"(<code>X: {px:.0f} | Z: {pz:.0f}</code>).\n"
                                    f"⏳ Если не вернётся за <b>{return_minutes} мин.</b> — получит бан (<b>{dur_label}</b>)."
                                ),
                            )

            if new_file:
                await db.set_setting("autoban_last_adm_file", new_file)
            if new_hash:
                await db.set_setting("autoban_last_adm_hash", new_hash)

            # 1. Проверяем активные предупреждения за выход из игры в запретных/охраняемых зонах
            warnings = await db.get_all_logout_warnings()
            online_nicks_lower: set[str] = set()
            online_pos_map: dict[str, tuple[float, float] | None] = {}

            active_alarms = await db.get_all_active_group_alarms()
            need_positions = bool(active_alarms)

            if warnings or need_positions:
                _, online_pos_map = await nitrado.get_online_players_with_positions()
                online_nicks_lower = {n.strip().lower() for n in online_pos_map}

            if warnings:
                now_utc = datetime.now(timezone.utc)
                for w in warnings:
                    w_nick = str(w["game_nick"]).strip()
                    w_zone = str(w["zone_name"])
                    wx, wz = float(w["x"]), float(w["z"])

                    # Если игрок вернулся в игру до истечения таймера — снимаем предупреждение
                    if w_nick.lower() in online_nicks_lower:
                        await db.remove_logout_warning(w_nick)
                        logger.info("[AUTOBAN] Игрок %s обнаружен онлайн — предупреждение снято.", w_nick)
                        await _notify_logout_cancelled(
                            bot=bot,
                            db=db,
                            nick=w_nick,
                            zone_name=w_zone,
                        )
                        continue
                    try:
                        exp_dt = datetime.fromisoformat(str(w["expires_at"]))
                        if exp_dt.tzinfo is None:
                            exp_dt = exp_dt.replace(tzinfo=timezone.utc)
                    except ValueError:
                        exp_dt = now_utc

                    if now_utc >= exp_dt:
                        await db.remove_logout_warning(w_nick)

                        if await _is_exempt_admin(db, settings, w_nick):
                            continue

                        if w_nick.lower() in banned_in_batch:
                            continue
                        banned_in_batch.add(w_nick.lower())

                        # Извлекаем служебные теги [CLAN_GID:N] и [BAN_HOURS:N] из причины
                        raw_reason = str(w["reason"] or "").strip()
                        clan_gid_val: int | None = None
                        ban_hours_val = 0

                        while raw_reason.startswith("["):
                            end_idx = raw_reason.find("]")
                            if end_idx == -1:
                                break
                            tag_body = raw_reason[1:end_idx]
                            raw_reason = raw_reason[end_idx + 1 :].strip()
                            if tag_body.startswith("CLAN_GID:"):
                                with contextlib.suppress(ValueError):
                                    clan_gid_val = int(tag_body.split(":", 1)[1])
                            elif tag_body.startswith("BAN_HOURS:"):
                                with contextlib.suppress(ValueError):
                                    ban_hours_val = int(tag_body.split(":", 1)[1])

                        reason_text = raw_reason or (
                            f"Выход из игры в запретной зоне (не вернулся за {LOGOUT_RETURN_MINUTES} мин.)"
                        )

                        ok = await nitrado.ban_player(w_nick)
                        logger.warning(
                            "[AUTOBAN] Игрок %s не вернулся в игру в зоне '%s' — бан=%s",
                            w_nick,
                            w_zone,
                            ok,
                        )

                        if clan_gid_val is not None:
                            await db.add_group_alarm_log(
                                group_id=clan_gid_val,
                                intruder_nick=w_nick,
                                event_type="ban_logout",
                                details=f"Не вернулся в игру ({_format_ban_hours(ban_hours_val)})",
                            )
                        if ok:
                            if ban_hours_val > 0:
                                await db.add_temp_ban(w_nick, reason_text, ban_hours_val)
                            await _notify_public_and_player(
                                bot=bot,
                                db=db,
                                settings=settings,
                                nick=w_nick,
                                zone_name=w_zone,
                                reason_text=reason_text,
                            )
                            if clan_gid_val is not None:
                                await _notify_clan_members(
                                    bot=bot,
                                    db=db,
                                    group_id=clan_gid_val,
                                    text=(
                                        f"⛔ <b>Нарушитель забанен (защита от выхода)!</b>\n\n"
                                        f"👤 Игрок <code>{html.escape(w_nick)}</code> не вернулся в игру после выхода на вашей базе.\n"
                                        f"⏳ Срок блокировки: <b>{_format_ban_hours(ban_hours_val)}</b>"
                                    ),
                                )

                        if settings.admin_chat_id:
                            markup = _build_unban_markup(w_nick)
                            status_str = "⛔ Забанен в Nitrado" if ok else "⚠️ Ошибка выдачи бана через API"
                            await _send_safe(
                                bot=bot,
                                chat_id=settings.admin_chat_id,
                                text=(
                                    f"🚨 <b>АВТОБАН: Не вернулся после выхода в запретной зоне</b>\n\n"
                                    f"👤 <b>Игрок:</b> <code>{html.escape(w_nick)}</code>\n"
                                    f"📍 <b>Зона:</b> {html.escape(w_zone)}\n"
                                    f"🧭 <b>Координаты выхода:</b> <code>X: {wx:.1f} | Z: {wz:.1f}</code>\n"
                                    f"⏳ <b>Срок бана:</b> <b>{_format_ban_hours(ban_hours_val)}</b>\n"
                                    f"📊 <b>Статус:</b> {status_str}"
                                ),
                                markup=markup,
                            )

            # 2. Проверяем сигнализацию клановых баз по координатам игроков онлайн
            if need_positions:
                merged_coords: dict[str, tuple[float, float]] = {}
                for nick_key, pos_val in online_pos_map.items():
                    if pos_val is not None:
                        merged_coords[nick_key] = pos_val
                for nick_key, pos_val in event_coords.items():
                    merged_coords[nick_key] = pos_val

                if merged_coords:
                    await check_group_alarms(bot, db, settings, merged_coords)

            # 3. Проверяем напоминания об истечении подписки на охрану (за 24 ч. и 2 ч.)
            await _check_clan_security_reminders(bot, db)

            # 4. Проверяем истёкшие временные баны и снимаем блокировку в Nitrado
            temp_bans = await db.get_all_temp_bans()
            if temp_bans:
                now_utc = datetime.now(timezone.utc)
                for tb in temp_bans:
                    try:
                        tb_exp = datetime.fromisoformat(str(tb["expires_at"]))
                        if tb_exp.tzinfo is None:
                            tb_exp = tb_exp.replace(tzinfo=timezone.utc)
                    except ValueError:
                        tb_exp = now_utc

                    if now_utc >= tb_exp:
                        tb_nick = str(tb["game_nick"]).strip()
                        unbanned = await nitrado.unban_player(tb_nick, db=db)
                        if unbanned:
                            await db.remove_temp_ban(tb_nick)
                            logger.info("[AUTOBAN] Истёк срок временного бана — игрок %s разбанен.", tb_nick)
                            if settings.admin_chat_id:
                                await _send_safe(
                                    bot=bot,
                                    chat_id=settings.admin_chat_id,
                                    text=(
                                        f"✅ <b>Истёк срок временного бана:</b> "
                                        f"игрок <code>{html.escape(tb_nick)}</code> автоматически разбанен."
                                    ),
                                )

        except asyncio.CancelledError:
            logger.info("[AUTOBAN] Служба гео-автобана остановлена.")
            raise
        except Exception as e:
            logger.error("[AUTOBAN] Ошибка в цикле гео-автобана: %s", e, exc_info=True)

        await asyncio.sleep(15)
