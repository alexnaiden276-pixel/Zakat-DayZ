import contextlib
import html
import logging
import time

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import CommandStart, StateFilter, or_f
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from filters.admin import is_user_admin
from handlers.bounty import bounty_menu_msg
from handlers.bounty_admin import admin_bounty_msg
from handlers.common import profile, rules
from handlers.economy import terminal, wallet
from handlers.economy_admin import admin_finance_menu, admin_shop_menu
from handlers.groups import group_menu
from handlers.groups_admin import admin_clans_menu
from handlers.summary import restart, summary_menu
from handlers.support import support_start
from keyboards.menus import MenuBtn, admin_menu, main_menu

router = Router()
log = logging.getLogger(__name__)

CHECK_COOLDOWN = 30  # секунд между ручными проверками логов по кнопке


class Registration(StatesGroup):
    waiting_for_data = State()


def get_fake_callback(message: Message, callback_data: str) -> CallbackQuery:
    return CallbackQuery(
        id="0",
        from_user=message.from_user,
        chat_instance="0",
        message=message,
        data=callback_data,
    )


def _pending_reg_keyboard(short_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🔄 Проверить логи сейчас",
                    callback_data=f"reg_recheck:{short_id}",
                )
            ],
            [
                InlineKeyboardButton(
                    text="✏️ Ввести другой ID",
                    callback_data="reg_reset",
                )
            ],
        ]
    )


@router.message(
    StateFilter("*"),
    or_f(CommandStart(), F.text == "Главное меню", F.text == MenuBtn.BACK_TO_MAIN),
)
async def start(message: Message, state: FSMContext, db, settings):
    user = await db.get_user(message.from_user.id)
    if user:
        await state.set_state(None)
        is_admin = is_user_admin(user, settings, message.from_user.id)
        safe_nick = html.escape(str(user["game_nick"]))
        await message.answer(
            f"🤖 Главное меню открыто. Добро пожаловать, <b>{safe_nick}</b>!",
            reply_markup=main_menu(is_admin),
            parse_mode="HTML",
        )
        return

    await state.set_state(Registration.waiting_for_data)
    await message.answer(
        "👋 <b>Добро пожаловать!</b>\n\n"
        "Чтобы привязать игровой аккаунт к боту:\n"
        "1. Отправьте сюда <b>последние 8 символов вашего ID</b> или <b>полный ID</b> из меню DayZ "
        "(игровой ник определится автоматически).\n"
        "2. Если вы заходили на сервер за последние 14 дней — регистрация пройдёт <b>мгновенно</b>.\n"
        "3. Если вы зашли впервые только что — выгрузка логов сервера занимает <b>5–20 минут</b>: "
        "просто отправьте ID сейчас, а бот сам завершит привязку и уведомит вас, как только лог обновится.\n\n"
        "Пример отправки:\n<code>e5f6g7h=</code>",
        parse_mode="HTML",
    )


# --- ОБРАБОТЧИКИ КНОПОК ГЛАВНОГО МЕНЮ ---

@router.message(F.text == MenuBtn.TERMINAL)
async def process_terminal(message: Message, db, state: FSMContext):
    await state.set_state(None)
    await terminal(get_fake_callback(message, "terminal"), db, state)


@router.message(F.text == MenuBtn.WALLET)
async def process_wallet(message: Message, db, state: FSMContext):
    await state.set_state(None)
    await wallet(get_fake_callback(message, "wallet"), db, state)


@router.message(F.text == MenuBtn.SUPPORT)
async def process_support(message: Message, db, state: FSMContext):
    await state.set_state(None)
    await support_start(get_fake_callback(message, "support"), state, db=db)


@router.message(F.text == MenuBtn.SUMMARY)
async def process_summary(message: Message, db, state: FSMContext):
    await state.set_state(None)
    await summary_menu(get_fake_callback(message, "summary"), db=db)


@router.message(F.text == MenuBtn.GROUP)
async def process_group(message: Message, db, state: FSMContext):
    await state.set_state(None)
    await group_menu(get_fake_callback(message, "group"), db, state)


@router.message(F.text == MenuBtn.BOUNTY)
async def process_bounty(message: Message, db, state: FSMContext):
    await state.set_state(None)
    await bounty_menu_msg(message, db=db, state=state)


@router.message(F.text == MenuBtn.DOSSIER)
async def process_profile(message: Message, db, state: FSMContext):
    await state.set_state(None)
    await profile(get_fake_callback(message, "profile"), db)


@router.message(F.text == MenuBtn.RULES)
async def process_rules(message: Message, settings, state: FSMContext):
    await state.set_state(None)
    await rules(get_fake_callback(message, "rules"), settings)
# --- АДМИН-ПАНЕЛЬ И АДМИН-КНОПКИ ---

@router.message(F.text == MenuBtn.ADMIN_PANEL)
async def process_admin_panel(message: Message, db, settings, state: FSMContext):
    user = await db.get_user(message.from_user.id)
    if not is_user_admin(user, settings, message.from_user.id):
        return
    await state.set_state(None)
    await message.answer(
        "⚙️ <b>Админ-панель</b>\nВыберите нужный раздел:",
        reply_markup=admin_menu(),
        parse_mode="HTML",
    )


@router.message(F.text == MenuBtn.ADMIN_RESTART)
async def process_restart(message: Message, db, settings, state: FSMContext):
    user = await db.get_user(message.from_user.id)
    if not is_user_admin(user, settings, message.from_user.id):
        return
    await state.set_state(None)
    await restart(get_fake_callback(message, "restart"), settings)


@router.message(F.text == MenuBtn.ADMIN_FINANCE)
async def process_admin_finance(message: Message, db, settings, state: FSMContext):
    user = await db.get_user(message.from_user.id)
    if not is_user_admin(user, settings, message.from_user.id):
        return
    await state.set_state(None)
    await admin_finance_menu(
        get_fake_callback(message, "admin_finance"),
        state=state,
    )


@router.message(F.text == MenuBtn.ADMIN_SHOP)
async def process_admin_shop(message: Message, db, settings, state: FSMContext):
    user = await db.get_user(message.from_user.id)
    if not is_user_admin(user, settings, message.from_user.id):
        return
    await state.set_state(None)
    await admin_shop_menu(message, db=db, state=state)


@router.message(F.text == MenuBtn.ADMIN_BOUNTY)
async def process_admin_bounty(message: Message, db, settings, state: FSMContext):
    user = await db.get_user(message.from_user.id)
    if not is_user_admin(user, settings, message.from_user.id):
        return
    await state.set_state(None)
    await admin_bounty_msg(message, db=db, state=state)


@router.message(F.text == MenuBtn.ADMIN_CLANS)
async def process_admin_clans(message: Message, db, settings, state: FSMContext):
    user = await db.get_user(message.from_user.id)
    if not is_user_admin(user, settings, message.from_user.id):
        return
    await state.set_state(None)
    try:
        await admin_clans_menu(message, db=db, state=state)
    except Exception:
        log.exception("Ошибка при открытии меню 'Управление группировками и флагами'")
        await message.answer("⚠️ Ошибка при открытии меню кланов. Подробности записаны в консоль бота.")


# --- ЛОГИКА ВЕРИФИКАЦИИ И РЕГИСТРАЦИИ ---

async def _process_verification(
    tg_id: int,
    user_short_id: str,
    db,
    nitrado_api,
    settings,
) -> tuple[str, str | None]:
    """
    Проверяет игрока в локальном 14-дневном кэше БД и через Nitrado API.
    Возвращает кортеж (status, nick):
      - ("ok", nick) — успешно зарегистрирован
      - ("not_found", None) — пока нет в выгруженных логах
      - ("taken", nick) — игровой ник уже занят другим TG
      - ("api_error", None) — временный сбой связи с Nitrado
      - ("db_error", None) — ошибка записи в БД
    """
    clean_short_id = user_short_id.strip()[-8:].lower()

    # 1. Мгновенный поиск в локальном кэше БД (игроки за последние 14 дней)
    result = await db.get_cached_player_by_short_id(clean_short_id)

    # 2. Если в кэше нет — запрашиваем свежие логи через Nitrado API и кэшируем результат
    if not result:
        try:
            lookup_fn = getattr(nitrado_api, "find_player_by_short_id", None) or getattr(
                nitrado_api, "find_player_by_short_id_in_logs"
            )
            result = await lookup_fn(clean_short_id)
        except Exception:
            log.exception("Ошибка при запросе к API Nitrado")
            return "api_error", None

        if result:
            nick, full_id = result
            await db.cache_known_player(full_id, nick)

    if not result:
        return "not_found", None

    nick, _ = result

    if await db.get_user_by_nick(nick):
        return "taken", str(nick)

    role = "admin" if is_user_admin(None, settings, tg_id) else "player"
    try:
        await db.create_user(tg_id, nick, role)
        await db.remove_pending_registration(tg_id)
    except Exception:
        log.exception("Не удалось зарегистрировать Telegram ID %s", tg_id)
        return "db_error", None

    return "ok", str(nick)


@router.message(Registration.waiting_for_data)
async def register_player(message: Message, state: FSMContext, db, nitrado_api, settings):
    raw_id = (message.text or "").strip()

    if not raw_id or " " in raw_id or len(raw_id) < 8 or len(raw_id) > 64:
        await message.answer(
            "❌ Неверный формат.\n"
            "Отправьте <b>последние 8 символов</b> (или полный ID) из игры без ника и пробелов.",
            parse_mode="HTML",
        )
        return

    user_short_id = raw_id[-8:].lower()
    safe_short_id = html.escape(user_short_id)
    status_msg = await message.answer("⏳ Проверяем базу игроков и свежие логи сервера...")

    status, nick = await _process_verification(
        tg_id=message.from_user.id,
        user_short_id=user_short_id,
        db=db,
        nitrado_api=nitrado_api,
        settings=settings,
    )

    if status == "ok" and nick:
        await state.clear()
        with contextlib.suppress(TelegramBadRequest):
            await status_msg.delete()

        is_admin = is_user_admin(None, settings, message.from_user.id)
        await message.answer(
            f"🎉 Аккаунт <b>{html.escape(nick)}</b> успешно верифицирован и зарегистрирован!",
            reply_markup=main_menu(is_admin),
            parse_mode="HTML",
        )
        return

    if status == "taken" and nick:
        await status_msg.edit_text(
            f"❌ Игровой аккаунт <b>{html.escape(nick)}</b> уже привязан к другому профилю Telegram.",
            parse_mode="HTML",
        )
        return

    if status == "db_error":
        await status_msg.edit_text("❌ Не удалось сохранить данные в базу данных.")
        return

    # Если игрок пока не появился в логах (или временный сбой Nitrado) — ставим в очередь
    await db.add_pending_registration(message.from_user.id, user_short_id)
    await state.update_data(last_check_ts=time.monotonic())

    reason_line = (
        "⚠️ Сервер логов Nitrado временно не ответил, но "
        if status == "api_error"
        else f"⏳ Игрок с ID <code>{safe_short_id}</code> пока не попал в выгруженные логи сервера.\n\n"
             "🕒 Если вы зашли на сервер впервые только что — Nitrado обновляет файл логов "
             "с задержкой <b>5–20 минут</b>.\n\n"
    )

    await status_msg.edit_text(
        f"{reason_line}"
        "Ваша заявка <b>поставлена в очередь</b>: вводить ID заново не нужно — бот "
        "<b>автоматически</b> завершит регистрацию и пришлёт меню, как только лог обновится.",
        reply_markup=_pending_reg_keyboard(user_short_id),
        parse_mode="HTML",
    )
@router.callback_query(F.data.startswith("reg_recheck:"))
async def recheck_registration(callback: CallbackQuery, state: FSMContext, db, nitrado_api, settings):
    # 1. Проверяем, не успел ли фоновый парсер уже завершить регистрацию
    existing_user = await db.get_user(callback.from_user.id)
    if existing_user:
        await state.clear()
        is_admin = is_user_admin(existing_user, settings, callback.from_user.id)
        safe_nick = html.escape(str(existing_user["game_nick"]))
        with contextlib.suppress(TelegramBadRequest):
            await callback.message.delete()
        await callback.message.answer(
            f"🎉 Аккаунт <b>{safe_nick}</b> уже верифицирован!",
            reply_markup=main_menu(is_admin),
            parse_mode="HTML",
        )
        await callback.answer()
        return

    # 2. Кулдаун на ручной запрос к Nitrado API
    data = await state.get_data()
    now = time.monotonic()
    last_ts = data.get("last_check_ts", 0.0)
    if now - last_ts < CHECK_COOLDOWN:
        left = int(CHECK_COOLDOWN - (now - last_ts))
        await callback.answer(
            f"⏳ Подождите еще {left} сек. перед следующей проверкой.",
            show_alert=True,
        )
        return

    await state.update_data(last_check_ts=now)
    short_id = callback.data.split(":", 1)[1].strip()[-8:].lower()

    status, nick = await _process_verification(
        tg_id=callback.from_user.id,
        user_short_id=short_id,
        db=db,
        nitrado_api=nitrado_api,
        settings=settings,
    )

    if status == "ok" and nick:
        await state.clear()
        with contextlib.suppress(TelegramBadRequest):
            await callback.message.delete()
        is_admin = is_user_admin(None, settings, callback.from_user.id)
        await callback.message.answer(
            f"🎉 Логи обновились! Аккаунт <b>{html.escape(nick)}</b> успешно зарегистрирован!",
            reply_markup=main_menu(is_admin),
            parse_mode="HTML",
        )
        await callback.answer()
        return

    if status == "taken" and nick:
        await db.remove_pending_registration(callback.from_user.id)
        await callback.message.edit_text(
            f"❌ Игровой аккаунт <b>{html.escape(nick)}</b> уже привязан к другому профилю Telegram.",
            parse_mode="HTML",
        )
        await callback.answer()
        return

    await callback.answer(
        "Пока пусто — Nitrado обновляет лог с задержкой 5–20 минут. Как только данные появятся, бот зарегистрирует вас сам!",
        show_alert=True,
    )


@router.callback_query(F.data == "reg_reset")
async def reset_registration(callback: CallbackQuery, state: FSMContext, db):
    await db.remove_pending_registration(callback.from_user.id)
    await state.set_state(Registration.waiting_for_data)
    with contextlib.suppress(TelegramBadRequest):
        await callback.message.edit_text(
            "✏️ Отправьте <b>последние 8 символов вашего ID</b> (или полный ID) заново:",
            parse_mode="HTML",
        )
    await callback.answer()


@router.callback_query(F.data == "menu")
async def show_menu(callback: CallbackQuery, db, settings, state: FSMContext):
    user = await db.get_user(callback.from_user.id)
    if not user:
        await callback.answer("Сначала зарегистрируйтесь через команду /start", show_alert=True)
        return

    await state.set_state(None)
    with contextlib.suppress(TelegramBadRequest):
        await callback.message.edit_reply_markup(reply_markup=None)
    is_admin = is_user_admin(user, settings, callback.from_user.id)
    await callback.message.answer(
        "Вы вернулись в главное меню.",
        reply_markup=main_menu(is_admin),
    )
    await callback.answer()
