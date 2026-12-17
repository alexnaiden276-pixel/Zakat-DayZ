import asyncio
import contextlib
import html
import logging

from handlers.support import _admin_ticket_keyboard

logger = logging.getLogger(__name__)

CHECK_INTERVAL_SEC = 1800  # Проверка каждые 30 минут
INACTIVE_HOURS = 48        # Закрывать тикеты без активности дольше 48 часов


async def start_support_cleanup_service(
    bot,
    db,
    admin_chat_id: int | None,
    inactive_hours: int = INACTIVE_HOURS,
) -> None:
    """Фоновый сервис автозакрытия неактивных обращений в поддержку."""
    logger.info(
        "[SUPPORT_CLEANUP] Сервис запущен (таймаут неактивности: %d ч.).",
        inactive_hours,
    )
    while True:
        try:
            stale_tickets = await db.get_stale_open_tickets(inactive_hours=inactive_hours)
            for t in stale_tickets:
                tid = int(t["id"])
                await db.close_ticket(tid)

                # Уведомляем игрока
                with contextlib.suppress(Exception):
                    await bot.send_message(
                        int(t["telegram_id"]),
                        f"🕒 Обращение <b>#{tid}</b> было автоматически закрыто из-за отсутствия "
                        f"активности в течение {inactive_hours} ч.\n"
                        "Если вопрос ещё актуален, вы можете создать новое обращение в меню «Поддержка».",
                        parse_mode="HTML",
                    )

                # Обновляем карточку в админ-чате
                if admin_chat_id and t["admin_card_message_id"]:
                    card_msg_id = int(t["admin_card_message_id"])
                    safe_nick = html.escape(str(t["game_nick"]))
                    with contextlib.suppress(Exception):
                        await bot.edit_message_reply_markup(
                            chat_id=admin_chat_id,
                            message_id=card_msg_id,
                            reply_markup=_admin_ticket_keyboard(tid, is_closed=True),
                        )
                        await bot.send_message(
                            admin_chat_id,
                            f"🕒 Тикет <b>#{tid}</b> от <code>{safe_nick}</code> автозакрыт "
                            f"(нет активности более {inactive_hours} ч.).",
                            reply_to_message_id=card_msg_id,
                            parse_mode="HTML",
                        )

                logger.info("[SUPPORT_CLEANUP] Тикет #%d автозакрыт по таймауту.", tid)
                await asyncio.sleep(0.3)

        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("[SUPPORT_CLEANUP] Ошибка при проверке неактивных тикетов")

        await asyncio.sleep(CHECK_INTERVAL_SEC)

