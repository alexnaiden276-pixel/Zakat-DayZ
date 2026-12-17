import contextlib
import html
import logging
import time

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

router = Router()
logger = logging.getLogger(__name__)

MAX_ATTACHMENTS = 3
REPLY_COOLDOWN_SEC = 3

CATEGORY_META: dict[str, dict[str, str]] = {
    "report": {
        "label": "🚨 Жалоба на игрока",
        "prompt": (
            "🚨 <b>Подача жалобы на игрока</b>\n\n"
            "⚠️ <i>Напоминание (п. 5 правил): жалобы рассматриваются только при наличии "
            "<b>видеоотката (кнопка Share на PS4/PS5)</b>.</i>\n\n"
            "Отправьте <b>ник нарушителя</b>, примерное время/место и прикрепите <b>видео или скриншоты</b> "
            "(до 3 файлов). После прикрепления нажмите «📨 Отправить тикет администрации»."
        ),
    },
    "bot_bug": {
        "label": "🛠 Проблема с ботом / магазином",
        "prompt": (
            "🛠 <b>Техническая проблема с ботом или магазином</b>\n\n"
            "Опишите, что именно произошло (например: не пришёл заказ из Терминала, "
            "ошибка баланса или сбой привязки). При необходимости приложите скриншот."
        ),
    },
    "appeal": {
        "label": "⚖️ Обжалование бана / варна",
        "prompt": (
            "⚖️ <b>Обжалование блокировки или предупреждения</b>\n\n"
            "Опишите обстоятельства ситуации и приложите доказательства (если есть). "
            "Ваше текущее досье и статус предупреждений прикрепятся к заявке автоматически."
        ),
    },
    "question": {
        "label": "❓ Вопрос администрации",
        "prompt": (
            "❓ <b>Вопрос администрации</b>\n\n"
            "Напишите ваш вопрос одним сообщением (или с прикреплением скриншота)."
        ),
    },
}


class SupportTicket(StatesGroup):
    choosing_category = State()
    composing = State()
    replying_to_ticket = State()
def _category_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🚨 Жалоба на игрока", callback_data="sup_cat:report")],
            [InlineKeyboardButton(text="🛠 Проблема с ботом / магазином", callback_data="sup_cat:bot_bug")],
            [InlineKeyboardButton(text="⚖️ Обжалование бана / варна", callback_data="sup_cat:appeal")],
            [InlineKeyboardButton(text="❓ Вопрос администрации", callback_data="sup_cat:question")],
            [InlineKeyboardButton(text="❌ Отмена", callback_data="sup_cancel")],
        ]
    )


def _compose_keyboard(has_content: bool) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if has_content:
        rows.append(
            [InlineKeyboardButton(text="📨 Отправить тикет администрации", callback_data="sup_submit")]
        )
    rows.append([InlineKeyboardButton(text="⬅️ Сменить тему", callback_data="support")])
    rows.append([InlineKeyboardButton(text="❌ Отмена", callback_data="sup_cancel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _active_ticket_keyboard(ticket_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"💬 Дополнить обращение #{ticket_id}",
                    callback_data=f"sup_append:{ticket_id}",
                )
            ],
            [
                InlineKeyboardButton(
                    text="🔒 Вопрос решён (закрыть тикет)",
                    callback_data=f"sup_user_close:{ticket_id}",
                )
            ],
            [InlineKeyboardButton(text="🔙 Закрыть окно", callback_data="sup_cancel")],
        ]
    )


def _admin_ticket_keyboard(ticket_id: int, is_closed: bool = False) -> InlineKeyboardMarkup:
    if is_closed:
        return InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="📋 История",
                        callback_data=f"sup_adm_hist:{ticket_id}",
                    ),
                    InlineKeyboardButton(
                        text="🔓 Открыть заново",
                        callback_data=f"sup_adm_reopen:{ticket_id}",
                    ),
                ]
            ]
        )
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="📋 История",
                    callback_data=f"sup_adm_hist:{ticket_id}",
                ),
                InlineKeyboardButton(
                    text="🔒 Закрыть тикет",
                    callback_data=f"sup_adm_close:{ticket_id}",
                ),
            ]
        ]
    )


def _extract_media(message: Message) -> tuple[str | None, str | None]:
    if message.photo:
        return "photo", message.photo[-1].file_id
    if message.video:
        return "video", message.video.file_id
    if message.document:
        return "document", message.document.file_id
    return None, None


async def _send_attachments_to_admin(
    bot,
    admin_chat_id: int,
    reply_to_msg_id: int,
    ticket_id: int,
    safe_nick: str,
    attachments: list[tuple[str, str]],
) -> None:
    """Пересылает прикреплённые фото/видео/файлы реплаем к карточке тикета в админ-чате."""
    for idx, (m_type, file_id) in enumerate(attachments[:MAX_ATTACHMENTS], start=1):
        caption = f"📎 Вложение #{idx} к тикету #{ticket_id} от <code>{safe_nick}</code>"
        with contextlib.suppress(Exception):
            if m_type == "photo":
                await bot.send_photo(
                    admin_chat_id,
                    photo=file_id,
                    caption=caption,
                    reply_to_message_id=reply_to_msg_id,
                    parse_mode="HTML",
                )
            elif m_type == "video":
                await bot.send_video(
                    admin_chat_id,
                    video=file_id,
                    caption=caption,
                    reply_to_message_id=reply_to_msg_id,
                    parse_mode="HTML",
                )
            elif m_type == "document":
                await bot.send_document(
                    admin_chat_id,
                    document=file_id,
                    caption=caption,
                    reply_to_message_id=reply_to_msg_id,
                    parse_mode="HTML",
                )


def _format_admin_ticket_card(
    ticket_id: int,
    category: str,
    user: dict,
    player_ctx: dict,
    body_text: str,
    attachments_count: int,
) -> str:
    safe_nick = html.escape(str(user["game_nick"]))
    cat_label = CATEGORY_META.get(category, CATEGORY_META["question"])["label"]
    u_info = player_ctx.get("user") or user

    clan_str = (
        f"[{html.escape(str(u_info['group_tag']))}] {html.escape(str(u_info['group_name']))}"
        if u_info.get("group_name")
        else "нет"
    )

    lines = [
        f"🎫 <b>Обращение #{ticket_id}</b> | {cat_label}",
        f"👤 <b>Игрок:</b> <code>{safe_nick}</code> (TG ID: <code>{user['telegram_id']}</code>)",
        f"📊 <b>Досье:</b> Баланс {u_info.get('balance', 0)} 🪙 | "
        f"K/D {u_info.get('kills', 0)}/{u_info.get('deaths', 0)} | Клан: {clan_str}",
    ]

    if player_ctx.get("logout_warning"):
        w = player_ctx["logout_warning"]
        lines.append(
            f"⚠️ <b>Активный варн:</b> {html.escape(str(w['zone_name']))} "
            f"({html.escape(str(w['reason']))})"
        )

    orders = player_ctx.get("recent_orders") or []
    if category == "bot_bug" and orders:
        last_ord = orders[0]
        lines.append(
            f"🛒 <b>Посл. заказ:</b> #{last_ord['id']} [{last_ord['status']}] "
            f"{html.escape(str(last_ord['items_summary']))}"
        )

    pvp = player_ctx.get("recent_pvp") or []
    if category in ("report", "appeal") and pvp:
        last_pvp = pvp[0]
        lines.append(
            f"⚔️ <b>Посл. PvP:</b> {html.escape(str(last_pvp['killer_nick']))} → "
            f"{html.escape(str(last_pvp['victim_nick']))} ({last_pvp['weapon']}, {last_pvp['distance']}м)"
        )

    if attachments_count > 0:
        lines.append(f"📎 <b>Вложений прикреплено:</b> {attachments_count} (см. реплаи ниже)")

    safe_body = html.escape(body_text[:2500]) if body_text else "<i>(Без текстового описания)</i>"
    lines.append(f"\n💬 <b>Текст обращения:</b>\n{safe_body}")
    lines.append("\n<i>Ответьте реплаем на это сообщение, чтобы отправить ответ игроку.</i>")

    return "\n".join(lines)

# ==================== ЛИЧНЫЙ ЧАТ С ИГРОКОМ ====================

@router.callback_query(F.data == "support")
async def support_start(callback: CallbackQuery, state: FSMContext, db=None):
    if db is not None:
        user = await db.get_user(callback.from_user.id)
        if not user:
            await state.clear()
            await callback.message.answer("❌ Сначала зарегистрируйтесь через /start.")
            if callback.id != "0":
                await callback.answer()
            return

        open_ticket = await db.get_open_ticket_by_user(int(user["id"]))
        if open_ticket:
            await state.clear()
            tid = int(open_ticket["id"])
            cat_label = CATEGORY_META.get(
                str(open_ticket["category"]), CATEGORY_META["question"]
            )["label"]
            await callback.message.answer(
                f"🎫 <b>У вас уже есть открытое обращение #{tid}</b>\n"
                f"📂 Тема: {cat_label}\n\n"
                "Вы можете дописать в него дополнительную информацию или закрыть тикет, если вопрос решён:",
                reply_markup=_active_ticket_keyboard(tid),
                parse_mode="HTML",
            )
            if callback.id != "0":
                await callback.answer()
            return

    await state.set_state(SupportTicket.choosing_category)
    await state.update_data(category="question", text_parts=[], attachments=[])
    await callback.message.answer(
        "🆘 <b>Служба поддержки Zakat DayZ</b>\n\n"
        "Выберите тему вашего обращения:",
        reply_markup=_category_keyboard(),
        parse_mode="HTML",
    )
    if callback.id != "0":
        await callback.answer()


@router.callback_query(F.data.startswith("sup_cat:"))
async def support_choose_category(callback: CallbackQuery, state: FSMContext):
    cat = callback.data.split(":", 1)[1]
    if cat not in CATEGORY_META:
        cat = "question"

    await state.set_state(SupportTicket.composing)
    await state.update_data(category=cat, text_parts=[], attachments=[])

    with contextlib.suppress(TelegramBadRequest):
        await callback.message.edit_text(
            CATEGORY_META[cat]["prompt"],
            reply_markup=_compose_keyboard(has_content=False),
            parse_mode="HTML",
        )
    await callback.answer()


@router.callback_query(F.data == "sup_cancel")
async def support_cancel_btn(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    with contextlib.suppress(TelegramBadRequest):
        await callback.message.edit_reply_markup(reply_markup=None)
    await callback.message.answer("❌ Обращение в поддержку отменено.")
    await callback.answer()


@router.message(SupportTicket.composing)
async def support_collect_content(message: Message, state: FSMContext):
    raw_text = (message.text or message.caption or "").strip()
    if raw_text.lower() == "/cancel":
        await state.clear()
        await message.answer("❌ Обращение в поддержку отменено.")
        return

    media_type, file_id = _extract_media(message)
    if not raw_text and not media_type:
        await message.answer("❌ Отправьте текстовое описание, фото, видео или файл:")
        return

    data = await state.get_data()
    text_parts: list[str] = list(data.get("text_parts") or [])
    attachments: list[tuple[str, str]] = list(data.get("attachments") or [])
    category = str(data.get("category") or "question")

    if raw_text:
        text_parts.append(raw_text)

    media_warning = ""
    if media_type and file_id:
        if len(attachments) < MAX_ATTACHMENTS:
            attachments.append((media_type, file_id))
        else:
            media_warning = f"\n⚠️ Достигнут лимит вложений ({MAX_ATTACHMENTS} файла)."

    await state.update_data(text_parts=text_parts, attachments=attachments)

    report_hint = ""
    if category == "report" and not attachments:
        report_hint = (
            "\n\n⚠️ <b>Внимание:</b> вы не прикрепили видеооткат (Share). "
            "Без видео жалоба может быть отклонена. Прикрепите видео сейчас или отправьте так."
        )

    await message.answer(
        f"✅ <b>Добавлено к обращению</b> (текстовых блоков: {len(text_parts)}, вложений: {len(attachments)}/{MAX_ATTACHMENTS})."
        f"{media_warning}{report_hint}\n\n"
        "Можете дописать ещё детали / прикрепить файлы или нажать <b>«📨 Отправить тикет администрации»</b>:",
        reply_markup=_compose_keyboard(has_content=True),
        parse_mode="HTML",
    )

@router.callback_query(F.data == "sup_submit")
async def support_submit_ticket(callback: CallbackQuery, state: FSMContext, db, bot, settings):
    data = await state.get_data()
    text_parts: list[str] = list(data.get("text_parts") or [])
    attachments: list[tuple[str, str]] = list(data.get("attachments") or [])
    category = str(data.get("category") or "question")

    if not text_parts and not attachments:
        await callback.answer("Сначала опишите проблему или прикрепите доказательства.", show_alert=True)
        return

    if not settings.admin_chat_id:
        await state.clear()
        await callback.message.answer("⚠️ Чат администрации не настроен. Попробуйте позже.")
        await callback.answer()
        return

    user = await db.get_user(callback.from_user.id)
    if not user:
        await state.clear()
        await callback.message.answer("❌ Сначала зарегистрируйтесь через /start.")
        await callback.answer()
        return

    body_text = "\n".join(text_parts).strip() or f"[Прикреплено вложений: {len(attachments)}]"
    first_media_type, first_media_id = attachments[0] if attachments else (None, None)

    ticket_id, msg_row_id = await db.create_ticket(
        user_id=int(user["id"]),
        body=body_text,
        category=category,
        media_type=first_media_type,
        media_file_id=first_media_id,
    )

    player_ctx = await db.get_player_support_context(int(user["id"]))
    card_text = _format_admin_ticket_card(
        ticket_id=ticket_id,
        category=category,
        user=dict(user),
        player_ctx=player_ctx,
        body_text=body_text,
        attachments_count=len(attachments),
    )

    try:
        sent = await bot.send_message(
            settings.admin_chat_id,
            card_text,
            reply_markup=_admin_ticket_keyboard(ticket_id, is_closed=False),
            parse_mode="HTML",
        )
        await db.set_ticket_card_message_id(ticket_id, sent.message_id, msg_row_id)

        if attachments:
            await _send_attachments_to_admin(
                bot=bot,
                admin_chat_id=settings.admin_chat_id,
                reply_to_msg_id=sent.message_id,
                ticket_id=ticket_id,
                safe_nick=html.escape(str(user["game_nick"])),
                attachments=attachments,
            )
    except Exception as e:
        logger.error("[SUPPORT] Не удалось переслать тикет #%s в админ-чат: %s", ticket_id, e)
        await state.clear()
        await callback.message.answer("❌ Не удалось доставить обращение администрации. Попробуйте позже.")
        await callback.answer()
        return

    await state.clear()
    with contextlib.suppress(TelegramBadRequest):
        await callback.message.edit_reply_markup(reply_markup=None)
    await callback.message.answer(
        f"✅ Обращение <b>#{ticket_id}</b> отправлено администрации.\n"
        "Ответ придёт прямо в этот чат.",
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(F.data.startswith("sup_append:"))
async def support_append_start(callback: CallbackQuery, state: FSMContext, db):
    ticket_id = int(callback.data.split(":", 1)[1])
    ticket = await db.get_ticket(ticket_id)
    if not ticket or ticket["status"] != "open":
        await callback.answer("Этот тикет уже закрыт. Создайте новое обращение.", show_alert=True)
        return

    await state.set_state(SupportTicket.replying_to_ticket)
    await state.update_data(reply_ticket_id=ticket_id, last_reply_ts=0.0)
    await callback.message.answer(
        f"💬 <b>Дополнение к обращению #{ticket_id}</b>\n\n"
        "Отправьте сообщение или фото/видео — оно сразу уйдёт администрации.\n"
        "<i>Для выхода введите /cancel или нажмите кнопку ниже.</i>",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="sup_cancel")]]
        ),
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(SupportTicket.replying_to_ticket)
async def support_append_send(message: Message, state: FSMContext, db, bot, settings):
    raw_text = (message.text or message.caption or "").strip()
    if raw_text.lower() == "/cancel":
        await state.clear()
        await message.answer("❌ Отправка дополнения отменена.")
        return

    media_type, file_id = _extract_media(message)
    if not raw_text and not media_type:
        await message.answer("❌ Отправьте текст или фото/видео:")
        return

    data = await state.get_data()
    now = time.monotonic()
    if now - float(data.get("last_reply_ts", 0.0)) < REPLY_COOLDOWN_SEC:
        await message.answer("⏳ Подождите пару секунд перед следующим сообщением.")
        return

    ticket_id = int(data.get("reply_ticket_id") or 0)
    ticket = await db.get_ticket(ticket_id)
    if not ticket or ticket["status"] != "open":
        await state.clear()
        await message.answer("⚠️ Это обращение уже закрыто. Вы можете открыть новое через меню «Поддержка».")
        return

    user = await db.get_user(message.from_user.id)
    if not user:
        await state.clear()
        return

    body_text = raw_text or f"[Вложение: {media_type}]"
    msg_row_id = await db.add_ticket_message(
        ticket_id=ticket_id,
        sender_id=int(user["id"]),
        body=body_text,
        sender_role="user",
        media_type=media_type,
        media_file_id=file_id,
    )

    safe_nick = html.escape(str(user["game_nick"]))
    reply_target = int(ticket["admin_card_message_id"]) if ticket["admin_card_message_id"] else None

    try:
        sent = await bot.send_message(
            settings.admin_chat_id,
            f"💬 <b>Дополнение к тикету #{ticket_id}</b> от <code>{safe_nick}</code>:\n\n"
            f"{html.escape(body_text)}",
            reply_to_message_id=reply_target,
            parse_mode="HTML",
        )
        await db.set_ticket_message_admin_id(msg_row_id, sent.message_id)

        if media_type and file_id:
            await _send_attachments_to_admin(
                bot=bot,
                admin_chat_id=settings.admin_chat_id,
                reply_to_msg_id=sent.message_id,
                ticket_id=ticket_id,
                safe_nick=safe_nick,
                attachments=[(media_type, file_id)],
            )
    except Exception as e:
        logger.error("[SUPPORT] Ошибка пересылки дополнения по тикету #%s: %s", ticket_id, e)
        await message.answer("❌ Не удалось отправить сообщение администрации. Попробуйте позже.")
        return

    await state.clear()
    await message.answer(
        f"✅ Сообщение добавлено к обращению <b>#{ticket_id}</b>.",
        parse_mode="HTML",
    )


@router.callback_query(F.data.startswith("sup_user_close:"))
async def support_user_close(callback: CallbackQuery, state: FSMContext, db, bot, settings):
    ticket_id = int(callback.data.split(":", 1)[1])
    ticket = await db.get_ticket(ticket_id)
    user = await db.get_user(callback.from_user.id)
    if not ticket or not user or int(ticket["user_id"]) != int(user["id"]):
        await callback.answer("Тикет не найден.", show_alert=True)
        return

    await state.clear()
    await db.close_ticket(ticket_id)

    with contextlib.suppress(TelegramBadRequest):
        await callback.message.edit_reply_markup(reply_markup=None)
    await callback.message.answer(f"🔒 Обращение <b>#{ticket_id}</b> закрыто. Спасибо!", parse_mode="HTML")

    if settings.admin_chat_id and ticket["admin_card_message_id"]:
        with contextlib.suppress(Exception):
            await bot.edit_message_reply_markup(
                chat_id=settings.admin_chat_id,
                message_id=int(ticket["admin_card_message_id"]),
                reply_markup=_admin_ticket_keyboard(ticket_id, is_closed=True),
            )
            await bot.send_message(
                settings.admin_chat_id,
                f"🔒 Игрок <code>{html.escape(str(user['game_nick']))}</code> закрыл обращение <b>#{ticket_id}</b>.",
                reply_to_message_id=int(ticket["admin_card_message_id"]),
                parse_mode="HTML",
            )
    await callback.answer()


# ==================== АДМИН-ЧАТ: УПРАВЛЕНИЕ И ОТВЕТЫ ====================

@router.callback_query(F.data.startswith("sup_adm_hist:"))
async def admin_ticket_history(callback: CallbackQuery, db, settings):
    if not settings.admin_chat_id or callback.message.chat.id != settings.admin_chat_id:
        return
    if callback.from_user.id not in settings.admin_ids:
        await callback.answer("Недостаточно прав.", show_alert=True)
        return

    ticket_id = int(callback.data.split(":", 1)[1])
    msgs = await db.get_ticket_messages(ticket_id)
    if not msgs:
        await callback.answer("История пуста.", show_alert=True)
        return

    lines = [f"📋 <b>История переписки по тикету #{ticket_id}:</b>\n"]
    for m in msgs:
        role_tag = "👤 Игрок" if m["sender_role"] == "user" else "🛡 Админ"
        nick = html.escape(str(m["sender_nick"] or "Администратор"))
        ts = str(m["created_at"])[:16]
        body = html.escape(str(m["body"])[:500])
        media_note = f" <i>[+{m['media_type']}]</i>" if m["media_type"] else ""
        lines.append(f"<b>[{ts}] {role_tag} ({nick}):</b>{media_note}\n{body}\n")

    full_text = "\n".join(lines)
    if len(full_text) > 3900:
        full_text = full_text[:3900] + "\n... <i>(обрезано)</i>"

    await callback.message.reply(full_text, parse_mode="HTML")
    await callback.answer()


@router.callback_query(F.data.startswith("sup_adm_close:"))
async def admin_close_ticket_btn(callback: CallbackQuery, db, bot, settings):
    if not settings.admin_chat_id or callback.message.chat.id != settings.admin_chat_id:
        return
    if callback.from_user.id not in settings.admin_ids:
        await callback.answer("Недостаточно прав.", show_alert=True)
        return

    ticket_id = int(callback.data.split(":", 1)[1])
    ticket = await db.get_ticket(ticket_id)
    if not ticket:
        await callback.answer("Тикет не найден.", show_alert=True)
        return

    await db.close_ticket(ticket_id)
    with contextlib.suppress(TelegramBadRequest):
        await callback.message.edit_reply_markup(
            reply_markup=_admin_ticket_keyboard(ticket_id, is_closed=True)
        )

    user = await db.fetchone("SELECT telegram_id FROM users WHERE id = ?", (ticket["user_id"],))
    if user:
        with contextlib.suppress(Exception):
            await bot.send_message(
                user["telegram_id"],
                f"🔒 Обращение <b>#{ticket_id}</b> закрыто администрацией.",
                parse_mode="HTML",
            )
    await callback.answer(f"Тикет #{ticket_id} закрыт.")


@router.callback_query(F.data.startswith("sup_adm_reopen:"))
async def admin_reopen_ticket_btn(callback: CallbackQuery, db, settings):
    if not settings.admin_chat_id or callback.message.chat.id != settings.admin_chat_id:
        return
    if callback.from_user.id not in settings.admin_ids:
        await callback.answer("Недостаточно прав.", show_alert=True)
        return

    ticket_id = int(callback.data.split(":", 1)[1])
    await db.reopen_ticket(ticket_id)
    with contextlib.suppress(TelegramBadRequest):
        await callback.message.edit_reply_markup(
            reply_markup=_admin_ticket_keyboard(ticket_id, is_closed=False)
        )
    await callback.answer(f"Тикет #{ticket_id} снова открыт.")
@router.message(F.reply_to_message)
async def admin_reply(message: Message, db, settings, bot):
    if not settings.admin_chat_id or message.chat.id != settings.admin_chat_id:
        return
    if not message.from_user or message.from_user.id not in settings.admin_ids:
        return

    reply_text = (message.text or message.caption or "").strip()
    media_type, file_id = _extract_media(message)
    if not reply_text and not media_type:
        return

    ticket = await db.get_ticket_by_admin_message(message.reply_to_message.message_id)
    if not ticket:
        return

    ticket_id = int(ticket["id"])
    user = await db.fetchone("SELECT telegram_id FROM users WHERE id = ?", (ticket["user_id"],))
    if not user:
        await message.answer("❌ Не удалось найти автора обращения.")
        return

    target_tg_id = int(user["telegram_id"])
    reply_markup = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"↩️ Ответить администрации (#{ticket_id})",
                    callback_data=f"sup_append:{ticket_id}",
                )
            ]
        ]
    )

    header = f"💬 <b>Ответ администрации по обращению #{ticket_id}:</b>"
    full_caption = f"{header}\n\n{html.escape(reply_text)}" if reply_text else header

    try:
        if media_type == "photo" and file_id:
            await bot.send_photo(
                target_tg_id,
                photo=file_id,
                caption=full_caption,
                reply_markup=reply_markup,
                parse_mode="HTML",
            )
        elif media_type == "video" and file_id:
            await bot.send_video(
                target_tg_id,
                video=file_id,
                caption=full_caption,
                reply_markup=reply_markup,
                parse_mode="HTML",
            )
        elif media_type == "document" and file_id:
            await bot.send_document(
                target_tg_id,
                document=file_id,
                caption=full_caption,
                reply_markup=reply_markup,
                parse_mode="HTML",
            )
        else:
            await bot.send_message(
                target_tg_id,
                full_caption,
                reply_markup=reply_markup,
                parse_mode="HTML",
            )
    except Exception:
        await message.answer("❌ Не удалось отправить ответ игроку (возможно, он заблокировал бота).")
        return

    # Если тикет был закрыт, а админ ответил реплаем — автоматически открываем его снова
    if ticket["status"] == "closed":
        await db.reopen_ticket(ticket_id)
        if ticket["admin_card_message_id"]:
            with contextlib.suppress(Exception):
                await bot.edit_message_reply_markup(
                    chat_id=settings.admin_chat_id,
                    message_id=int(ticket["admin_card_message_id"]),
                    reply_markup=_admin_ticket_keyboard(ticket_id, is_closed=False),
                )

    admin_user = await db.get_user(message.from_user.id)
    sender_db_id = int(admin_user["id"]) if admin_user else int(message.from_user.id)
    saved_body = reply_text or f"[Вложение от админа: {media_type}]"

    await db.add_ticket_message(
        ticket_id=ticket_id,
        sender_id=sender_db_id,
        body=saved_body,
        admin_message_id=message.message_id,
        sender_role="admin",
        media_type=media_type,
        media_file_id=file_id,
    )
    await message.answer(f"✅ Ответ по обращению <b>#{ticket_id}</b> отправлен игроку.", parse_mode="HTML")
