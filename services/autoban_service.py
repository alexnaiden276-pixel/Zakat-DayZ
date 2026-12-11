import asyncio
import html
import logging
import math
from datetime import datetime, timedelta, timezone

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramRetryAfter
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from config.settings import Settings
from database.db import Database
from services.alarm_service import check_group_alarms
from services.nitrado_api import NitradoAPI

logger = logging.getLogger(__name__)
LOGOUT_RETURN_MINUTES = 15


def _in_zone(x: float, z: float, zone) -> bool:
    return math.hypot(x - float(zone["x"]), z - float(zone["z"])) <= float(zone["radius"])


async def _is_exempt_admin(db: Database, settings: Settings, nick: str) -> bool:
    """Проверяет, является ли игрок администратором (таких игроков автобан не трогает)."""
    user = await db.get_user_by_nick(nick)
    if not user:
        return False
    if user["role"] == "admin":
        return True
    return int(user["telegram_id"]) in settings.admin_ids


def _build_unban_markup(nick: str) -> InlineKeyboardMarkup | None:
    """Создаёт кнопку разбана, если callback_data укладывается в лимит Telegram (64 байта)."""
    cb_data = f"ban:unban_direct:{nick}"
    if len(cb_data.encode("utf-8")) > 64:
        return None
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(
            text=f"✅ Разбанить {nick[:24]}",
            callback_data=cb_data,
        )
    ]])


async def _send_safe(
    bot: Bot,
    chat_id: int,
    text: str,
    thread_id: int | None = None,
    markup: InlineKeyboardMarkup | None = None,
) -> None:
    """Безопасная отправка сообщения с обработкой флуд-контроля Telegram."""
    if not chat_id:
        return
    for _ in range(2):
        try:
            await bot.send_message(
                chat_id=chat_id,
                message_thread_id=thread_id or None,
                text=text,
                reply_markup=markup,
                parse_mode="HTML",
            )
            return
        except TelegramRetryAfter as retry_err:
            logger.warning("[AUTOBAN] Флуд-контроль ТГ, ждём %s сек...", retry_err.retry_after)
            await asyncio.sleep(retry_err.retry_after + 0.5)
        except TelegramAPIError as tg_err:
            logger.error("[AUTOBAN] Ошибка Telegram API при отправке (chat_id=%s): %s", chat_id, tg_err)
            return
        except Exception as err:
            logger.error("[AUTOBAN] Непредвиденная ошибка при отправке: %s", err)
            return


def _extract_zone_reason(zone, fallback: str) -> str:
    """Извлекает пользовательскую причину бана из записи зоны или возвращает стандартную."""
    try:
        raw = str(zone["reason"] or "").strip()
        return raw if raw else fallback
    except Exception:
        return fallback
async def _notify_public_and_player(
    bot: Bot,
    db: Database,
    settings: Settings,
    nick: str,
    zone_name: str,
    reason_text: str,
) -> None:
    """Публикует пост об автобане в отдельную тему группы и отправляет ЛС забаненному игроку."""
    ban_chat_id = getattr(settings, "ban_chat_id", None)
    ban_thread_id = getattr(settings, "ban_thread_id", None)
    if ban_chat_id:
        public_text = (
            f"🚨 <b>АВТОБАН НА СЕРВЕРЕ</b>\n\n"
            f"👤 <b>Игрок:</b> <code>{html.escape(nick)}</code>\n"
            f"📍 <b>Локация:</b> {html.escape(zone_name)}\n"
            f"📋 <b>Причина:</b> {html.escape(reason_text)}"
        )
        await _send_safe(
            bot=bot,
            chat_id=ban_chat_id,
            thread_id=ban_thread_id,
            text=public_text,
        )

    user = await db.get_user_by_nick(nick)
    if user and user["telegram_id"]:
        pm_text = (
            f"⛔ <b>Вы получили автоматический бан на сервере!</b>\n\n"
            f"👤 <b>Игровой ник:</b> <code>{html.escape(nick)}</code>\n"
            f"📍 <b>Локация:</b> {html.escape(zone_name)}\n"
            f"📋 <b>Причина:</b> {html.escape(reason_text)}\n\n"
            f"<i>Если вы считаете блокировку ошибочной — напишите в поддержку через меню бота.</i>"
        )
        await _send_safe(
            bot=bot,
            chat_id=int(user["telegram_id"]),
            text=pm_text,
        )


async def _notify_logout_warning(
    bot: Bot,
    db: Database,
    settings: Settings,
    nick: str,
    zone_name: str,
    px: float,
    pz: float,
) -> None:
    """Отправляет игроку в ЛС предупреждение о необходимости вернуться в игру в течение 15 минут."""
    user = await db.get_user_by_nick(nick)
    if user and user["telegram_id"]:
        pm_text = (
            f"⚠️ <b>ВНИМАНИЕ! Выход из игры в запретной зоне!</b>\n\n"
            f"👤 <b>Игровой ник:</b> <code>{html.escape(nick)}</code>\n"
            f"📍 <b>Локация:</b> {html.escape(zone_name)}\n\n"
            f"⏳ Вы вышли из игры в запретной зоне. Необходимо <b>вернуться в игру в течение {LOGOUT_RETURN_MINUTES} минут</b>, "
            f"в противном случае ваш аккаунт будет автоматически заблокирован!"
        )
        await _send_safe(
            bot=bot,
            chat_id=int(user["telegram_id"]),
            text=pm_text,
        )

    if settings.admin_chat_id:
        await _send_safe(
            bot=bot,
            chat_id=settings.admin_chat_id,
            text=(
                f"⏳ <b>Предупреждение за выход в запретной зоне</b>\n\n"
                f"👤 <b>Игрок:</b> <code>{html.escape(nick)}</code>\n"
                f"📍 <b>Зона:</b> {html.escape(zone_name)} "
                f"(<code>X: {px:.1f} | Z: {pz:.1f}</code>)\n"
                f"⏱ <b>Таймер:</b> {LOGOUT_RETURN_MINUTES} мин. на возвращение в игру."
            ),
        )


async def _notify_logout_cancelled(
    bot: Bot,
    db: Database,
    nick: str,
    zone_name: str,
) -> None:
    """Уведомляет игрока, что его возврат в игру зафиксирован и автобан отменён."""
    user = await db.get_user_by_nick(nick)
    if user and user["telegram_id"]:
        pm_text = (
            f"✅ <b>Возврат в игру зафиксирован!</b>\n\n"
            f"👤 <b>Игровой ник:</b> <code>{html.escape(nick)}</code>\n"
            f"📍 <b>Локация:</b> {html.escape(zone_name)}\n\n"
            f"Вы вернулись на сервер вовремя — автоматическая блокировка отменена."
        )
        await _send_safe(
            bot=bot,
            chat_id=int(user["telegram_id"]),
            text=pm_text,
        )
async def start_autoban_service(
    bot: Bot,
    db: Database,
    nitrado: NitradoAPI,
    settings: Settings,
    poll_interval: int = 45,
) -> None:
    """Фоновый мониторинг .ADM логов на нарушения правил и срабатывания клановых сигнализаций."""
    logger.info("[AUTOBAN] Служба гео-автобанов запущена.")

    last_file = (await db.get_setting("autoban_last_adm_file")) or None
    last_hash = (await db.get_setting("autoban_last_adm_hash")) or None

    while True:
        try:
            zones = await db.get_autoban_zones()
            build_zones = [
                z for z in zones
                if str(z["kind"]).lower() in ("build", "all", "both")
            ]
            kill_zones = [
                z for z in zones
                if str(z["kind"]).lower() in ("kill", "pvp", "all", "both")
            ]
            logout_zones = [
                z for z in zones
                if str(z["kind"]).lower() in ("logout", "disconnect", "all")
            ]

            events, updated_file, updated_hash = await nitrado.get_new_autoban_events(
                last_file_name=last_file,
                last_line_hash=last_hash,
            )

            banned_in_batch: set[str] = set()
            event_coords: dict[str, tuple[float, float]] = {}

            for ev in events:
                if ev["type"] == "build":
                    nick = str(ev["nick"]).strip()
                    if nick:
                        await db.remove_logout_warning(nick)

                    if ev.get("x") is None or ev.get("z") is None:
                        continue
                    px, pz = float(ev["x"]), float(ev["z"])
                    if nick:
                        event_coords[nick] = (px, pz)

                    if not build_zones:
                        continue
                    matched = next((z for z in build_zones if _in_zone(px, pz, z)), None)
                    if matched:
                        if await _is_exempt_admin(db, settings, nick):
                            logger.info(
                                "[AUTOBAN] Админ %s строил в зоне '%s' — пропущено.",
                                nick,
                                matched["name"],
                            )
                        elif nick.lower() not in banned_in_batch:
                            banned_in_batch.add(nick.lower())
                            ok = await nitrado.ban_player(nick)
                            reason_text = _extract_zone_reason(
                                matched,
                                "Запрещённая постройка в недопустимой зоне",
                            )
                            logger.warning(
                                "[AUTOBAN] Автобан за стройку: игрок=%s, зона=%s, X=%.1f Z=%.1f, причина=%s, успех=%s",
                                nick,
                                matched["name"],
                                px,
                                pz,
                                reason_text,
                                ok,
                            )
                            if ok:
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
                                status_str = (
                                    "⛔ Забанен в Nitrado"
                                    if ok
                                    else "⚠️ Ошибка выдачи бана через API"
                                )
                                hint = (
                                    ""
                                    if markup
                                    else "\nℹ️ <i>Ник слишком длинный для кнопки — разбаньте через меню банов.</i>"
                                )
                                await _send_safe(
                                    bot=bot,
                                    chat_id=settings.admin_chat_id,
                                    text=(
                                        f"🚨 <b>АВТОБАН: Запрещённая стройка</b>\n\n"
                                        f"👤 <b>Игрок:</b> <code>{html.escape(nick)}</code>\n"
                                        f"🏗 <b>Объект:</b> <code>{html.escape(str(ev.get('item', 'Неизвестно')))}</code>\n"
                                        f"📍 <b>Зона:</b> {html.escape(matched['name'])} "
                                        f"(<code>X: {px:.1f} | Z: {pz:.1f}</code>)\n"
                                        f"📋 <b>Причина:</b> {html.escape(reason_text)}\n"
                                        f"📊 <b>Статус:</b> {status_str}{hint}"
                                    ),
                                    markup=markup,
                                )
                elif ev["type"] == "kill":
                    killer = str(ev["killer"]).strip()
                    victim = str(ev["victim"]).strip()
                    if killer:
                        await db.remove_logout_warning(killer)
                    if victim:
                        await db.remove_logout_warning(victim)

                    if killer.lower() == victim.lower():
                        continue

                    has_killer_pos = ev.get("kx") is not None and ev.get("kz") is not None
                    has_victim_pos = ev.get("vx") is not None and ev.get("vz") is not None
                    if not has_killer_pos and not has_victim_pos:
                        continue

                    kx = float(ev["kx"]) if has_killer_pos else None
                    kz = float(ev["kz"]) if has_killer_pos else None
                    vx = float(ev["vx"]) if has_victim_pos else None
                    vz = float(ev["vz"]) if has_victim_pos else None

                    if killer and kx is not None and kz is not None:
                        event_coords[killer] = (kx, kz)
                    if victim and vx is not None and vz is not None:
                        event_coords[victim] = (vx, vz)

                    if not kill_zones:
                        continue
                    matched = next(
                        (
                            z for z in kill_zones
                            if (kx is not None and kz is not None and _in_zone(kx, kz, z))
                            or (vx is not None and vz is not None and _in_zone(vx, vz, z))
                        ),
                        None,
                    )
                    if matched:
                        if await _is_exempt_admin(db, settings, killer):
                            logger.info(
                                "[AUTOBAN] Админ %s убил в зоне '%s' — пропущено.",
                                killer,
                                matched["name"],
                            )
                        elif killer.lower() not in banned_in_batch:
                            banned_in_batch.add(killer.lower())
                            ok = await nitrado.ban_player(killer)
                            disp_x = vx if vx is not None else kx
                            disp_z = vz if vz is not None else kz
                            reason_text = _extract_zone_reason(
                                matched,
                                "PvP-убийство в запретной зоне",
                            )
                            logger.warning(
                                "[AUTOBAN] Автобан за убийство: убийца=%s, жертва=%s, зона=%s, причина=%s, успех=%s",
                                killer,
                                victim,
                                matched["name"],
                                reason_text,
                                ok,
                            )
                            if ok:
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
                                status_str = (
                                    "⛔ Забанен в Nitrado"
                                    if ok
                                    else "⚠️ Ошибка выдачи бана через API"
                                )
                                hint = (
                                    ""
                                    if markup
                                    else "\nℹ️ <i>Ник слишком длинный для кнопки — разбаньте через меню банов.</i>"
                                )
                                await _send_safe(
                                    bot=bot,
                                    chat_id=settings.admin_chat_id,
                                    text=(
                                        f"🚨 <b>АВТОБАН: Убийство в запретной зоне</b>\n\n"
                                        f"👤 <b>Убийца:</b> <code>{html.escape(killer)}</code>\n"
                                        f"⚰️ <b>Жертва:</b> <code>{html.escape(victim)}</code>\n"
                                        f"📍 <b>Зона:</b> {html.escape(matched['name'])} "
                                        f"(<code>X: {disp_x:.1f} | Z: {disp_z:.1f}</code>)\n"
                                        f"📋 <b>Причина:</b> {html.escape(reason_text)}\n"
                                        f"📊 <b>Статус:</b> {status_str}{hint}"
                                    ),
                                    markup=markup,
                                )

                elif ev["type"] == "login":
                    nick = str(ev["nick"]).strip()
                    if nick:
                        warnings = await db.get_all_logout_warnings()
                        matched_w = next(
                            (w for w in warnings if str(w["game_nick"]).strip().lower() == nick.lower()),
                            None,
                        )
                        if matched_w:
                            await db.remove_logout_warning(nick)
                            logger.info(
                                "[AUTOBAN] Игрок %s вернулся в игру (зона '%s') — автобан отменён.",
                                nick,
                                matched_w["zone_name"],
                            )
                            await _notify_logout_cancelled(
                                bot=bot,
                                db=db,
                                nick=nick,
                                zone_name=str(matched_w["zone_name"]),
                            )
                elif ev["type"] == "logout":
                    nick = str(ev["nick"]).strip()
                    if ev.get("x") is None or ev.get("z") is None:
                        continue
                    px, pz = float(ev["x"]), float(ev["z"])

                    if not logout_zones:
                        continue
                    matched = next((z for z in logout_zones if _in_zone(px, pz, z)), None)
                    if matched:
                        if await _is_exempt_admin(db, settings, nick):
                            logger.info(
                                "[AUTOBAN] Админ %s вышел в зоне '%s' — пропущено.",
                                nick,
                                matched["name"],
                            )
                        else:
                            reason_text = _extract_zone_reason(
                                matched,
                                f"Выход из игры в запретной зоне (не вернулся за {LOGOUT_RETURN_MINUTES} мин.)",
                            )
                            expires_at = (
                                datetime.now(timezone.utc) + timedelta(minutes=LOGOUT_RETURN_MINUTES)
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
                                "[AUTOBAN] Предупреждение за выход в зоне '%s': игрок=%s, X=%.1f Z=%.1f, дедлайн=%s",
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
                            )

            # Проверяем активные 15-минутные предупреждения на возврат в игру
            active_warnings = await db.get_all_logout_warnings()
            if active_warnings:
                _, online_nicks = await nitrado.get_online_players()
                online_lower = {n.strip().lower() for n in online_nicks}
                now_utc = datetime.now(timezone.utc)

                for w in active_warnings:
                    w_nick = str(w["game_nick"]).strip()
                    w_zone = str(w["zone_name"])
                    if w_nick.lower() in online_lower:
                        await db.remove_logout_warning(w_nick)
                        logger.info(
                            "[AUTOBAN] Игрок %s обнаружен онлайн (зона '%s') — автобан отменён.",
                            w_nick,
                            w_zone,
                        )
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
                        if w_nick.lower() in banned_in_batch:
                            continue
                        banned_in_batch.add(w_nick.lower())

                        ok = await nitrado.ban_player(w_nick)
                        px, pz = float(w["x"]), float(w["z"])
                        reason_text = str(w["reason"] or "").strip() or (
                            f"Выход из игры в запретной зоне (не вернулся за {LOGOUT_RETURN_MINUTES} мин.)"
                        )
                        logger.warning(
                            "[AUTOBAN] Автобан за невозврат в игру (%d мин.): игрок=%s, зона=%s, X=%.1f Z=%.1f, успех=%s",
                            LOGOUT_RETURN_MINUTES,
                            w_nick,
                            w_zone,
                            px,
                            pz,
                            ok,
                        )
                        if ok:
                            await _notify_public_and_player(
                                bot=bot,
                                db=db,
                                settings=settings,
                                nick=w_nick,
                                zone_name=w_zone,
                                reason_text=reason_text,
                            )

                        if settings.admin_chat_id:
                            markup = _build_unban_markup(w_nick)
                            status_str = (
                                "⛔ Забанен в Nitrado"
                                if ok
                                else "⚠️ Ошибка выдачи бана через API"
                            )
                            hint = (
                                ""
                                if markup
                                else "\nℹ️ <i>Ник слишком длинный для кнопки — разбаньте через меню банов.</i>"
                            )
                            await _send_safe(
                                bot=bot,
                                chat_id=settings.admin_chat_id,
                                text=(
                                    f"🚨 <b>АВТОБАН: Выход из игры в запретной зоне</b>\n\n"
                                    f"👤 <b>Игрок:</b> <code>{html.escape(w_nick)}</code>\n"
                                    f"📍 <b>Зона:</b> {html.escape(w_zone)} "
                                    f"(<code>X: {px:.1f} | Z: {pz:.1f}</code>)\n"
                                    f"⏱ <b>Статус возврата:</b> Не вернулся в игру за {LOGOUT_RETURN_MINUTES} мин.\n"
                                    f"📋 <b>Причина:</b> {html.escape(reason_text)}\n"
                                    f"📊 <b>Статус:</b> {status_str}{hint}"
                                ),
                                markup=markup,
                            )

            if event_coords:
                try:
                    await check_group_alarms(
                        bot=bot,
                        db=db,
                        settings=settings,
                        player_coords=event_coords,
                    )
                except Exception:
                    logger.exception("[AUTOBAN] Ошибка при проверке клановых сигнализаций:")

            if updated_file and updated_file != last_file:
                last_file = updated_file
                await db.set_setting("autoban_last_adm_file", last_file)
            if updated_hash and updated_hash != last_hash:
                last_hash = updated_hash
                await db.set_setting("autoban_last_adm_hash", last_hash)

        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("[AUTOBAN] Ошибка в цикле мониторинга автобанов:")

        await asyncio.sleep(poll_interval)
