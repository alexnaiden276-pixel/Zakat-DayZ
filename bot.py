import asyncio
import html
import importlib
import inspect
import logging
import socket
import sys
import traceback
from typing import Any, Awaitable, Callable

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand, BotCommandScopeDefault, ErrorEvent

from config.settings import Settings, load_settings
from database.db import Database
from middlewares.registration import RegistrationMiddleware
from services.hotzone_service import HotzoneService, start_hotzone_scheduler
from services.kill_logging import start_kill_logging
from services.monitoring import start_server_monitoring
from services.nitrado_api import NitradoAPI
from services.terrain_map import TerrainHeightMap
from services.territory_war import TerritoryWarService, start_territory_war_scheduler

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    stream=sys.stdout,
    force=True,
)
logger = logging.getLogger(__name__)

# Все активные модули роутеров из handlers/ (common.py всегда последним как fallback)
HANDLER_MODULES: tuple[str, ...] = (
    "start",
    "economy",
    "economy_admin",
    "bounty",
    "bounty_admin",
    "groups",
    "groups_admin",
    "hotzone_admin",
    "territory_admin",
    "raid_admin",
    "season_admin",
    "wipe_admin",
    "ban_admin",
    "achievements",
    "achievements_admin",
    "summary",
    "support",
    "common",
)

# Фоновые службы из services/ (monitoring, hotzone_service, territory_war и kill_logging запускаются явно)
BACKGROUND_SERVICE_MODULES: tuple[str, ...] = (
    "online_salary",
    "autoban_service",
    "raid_scheduler",
    "season_scheduler",
    "wipe_scheduler",
    "leaderboard",
    "support_cleanup",
)

def _register_routers(dp: Dispatcher) -> int:
    """Импортирует и регистрирует все роутеры из handlers/."""
    loaded = 0
    for mod_name in HANDLER_MODULES:
        full_name = f"handlers.{mod_name}"
        try:
            module = importlib.import_module(full_name)
            router = getattr(module, "router", None)
            if router is None:
                logger.warning("[BOOT] В %s не найден объект router — пропущен.", full_name)
                continue
            dp.include_router(router)
            loaded += 1
        except Exception as err:
            logger.error("[BOOT] Ошибка загрузки роутера %s: %s", full_name, err, exc_info=True)
    logger.info("[BOOT] Подключено роутеров: %d/%d", loaded, len(HANDLER_MODULES))
    return loaded

def _find_service_entrypoint(module: Any) -> Callable[..., Awaitable[Any]] | None:
    """Находит главную корутину запуска цикла внутри модуля сервиса."""
    preferred_prefixes = ("start_", "run_", "monitor_", "watch_", "loop_", "process_")
    candidates = [
        fn
        for name, fn in inspect.getmembers(module, inspect.iscoroutinefunction)
        if not name.startswith("_") and fn.__module__ == module.__name__
    ]
    for prefix in preferred_prefixes:
        for fn in candidates:
            if fn.__name__.startswith(prefix):
                return fn
    return candidates[0] if candidates else None

def _build_kwargs_for_callable(fn: Any, context_pool: dict[str, Any]) -> dict[str, Any]:
    """Сопоставляет сигнатуру функции с доступными зависимостями из context_pool."""
    sig = inspect.signature(fn)
    kwargs: dict[str, Any] = {}
    for param_name, param in sig.parameters.items():
        if param.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD):
            continue
        if param_name in context_pool:
            kwargs[param_name] = context_pool[param_name]
        elif param.default is inspect.Parameter.empty:
            raise TypeError(f"Неизвестный обязательный параметр '{param_name}' у {fn.__name__}")
    return kwargs

async def _notify_admin(bot: Bot, admin_chat_id: int | None, text: str) -> None:
    """Безопасно отправляет служебное уведомление в админ-чат с повтором при сетевом сбое."""
    if not admin_chat_id:
        return
    for attempt in range(1, 4):
        try:
            await bot.send_message(chat_id=admin_chat_id, text=text, parse_mode="HTML")
            return
        except TelegramNetworkError as err:
            if attempt == 3:
                logger.warning(
                    "[BOOT] Сетевой сбой при отправке в admin_chat_id=%s (3 попытки): %s",
                    admin_chat_id,
                    err,
                )
                return
            await asyncio.sleep(2 * attempt)
        except Exception as err:
            logger.warning("[BOOT] Не удалось отправить уведомление в admin_chat_id=%s: %s", admin_chat_id, err)
            return

async def _supervised_worker(
    service_name: str,
    coro_factory: Callable[[], Awaitable[Any]],
    bot: Bot | None = None,
    admin_chat_id: int | None = None,
    restart_delay: float = 10.0,
) -> None:
    """
    Обёртка-супервизор для фоновых служб:
    при неожиданном исключении логирует сбой, уведомляет админа и перезапускает задачу.
    """
    fatal_notified = False
    while True:
        try:
            await coro_factory()
            logger.warning(
                "[SUPERVISOR] Служба %s завершилась самостоятельно, перезапуск через %s сек...",
                service_name,
                restart_delay,
            )
        except asyncio.CancelledError:
            raise
        except (TypeError, AttributeError, ImportError, NameError) as code_err:
            logger.critical(
                "[SUPERVISOR] Критическая ошибка кода/конфигурации в %s: %s. Перезапуск остановлен.",
                service_name,
                code_err,
                exc_info=True,
            )
            if not fatal_notified:
                fatal_notified = True
                await _notify_admin(
                    bot,
                    admin_chat_id,
                    (
                        f"🛑 <b>Остановлена служба {html.escape(service_name)}</b>\n"
                        f"Ошибка конфигурации/кода: <code>{html.escape(str(code_err))}</code>"
                    ),
                )
            return
        except Exception as err:
            logger.error(
                "[SUPERVISOR] Служба %s упала с ошибкой: %s. Перезапуск через %s сек...",
                service_name,
                err,
                restart_delay,
                exc_info=True,
            )
            await asyncio.sleep(restart_delay)

def _spawn_supervised_task(
    tasks: set[asyncio.Task],
    name: str,
    coro_factory: Callable[[], Awaitable[Any]],
    bot: Bot | None = None,
    admin_chat_id: int | None = None,
) -> None:
    """Создаёт фоновую задачу под контролем супервизора и регистрирует её в общем пуле."""
    task = asyncio.create_task(
        _supervised_worker(name, coro_factory, bot=bot, admin_chat_id=admin_chat_id),
        name=name,
    )
    tasks.add(task)
    task.add_done_callback(tasks.discard)
def _spawn_background_services(
    tasks: set[asyncio.Task],
    context_pool: dict[str, Any],
) -> int:
    """Запускает все фоновые службы из BACKGROUND_SERVICE_MODULES под контролем супервизора."""
    started = 0
    bot = context_pool.get("bot")
    admin_chat_id = context_pool.get("admin_chat_id")

    for mod_name in BACKGROUND_SERVICE_MODULES:
        full_name = f"services.{mod_name}"
        try:
            module = importlib.import_module(full_name)
            entry_fn = _find_service_entrypoint(module)
            if entry_fn is None:
                logger.info("[BOOT] В %s нет фонового цикла — пропущен.", full_name)
                continue
            kwargs = _build_kwargs_for_callable(entry_fn, context_pool)
            _spawn_supervised_task(
                tasks=tasks,
                name=f"svc_{mod_name}",
                coro_factory=lambda fn=entry_fn, kw=kwargs: fn(**kw),
                bot=bot,
                admin_chat_id=admin_chat_id,
            )
            started += 1
            logger.info("[BOOT] Запущена служба %s.%s", full_name, entry_fn.__name__)
        except Exception as err:
            logger.error("[BOOT] Не удалось запустить службу %s: %s", full_name, err, exc_info=True)
    return started


async def _setup_bot_commands(bot: Bot) -> None:
    """Устанавливает стандартное меню команд Telegram в личных сообщениях."""
    commands = [
        BotCommand(command="start", description="Главное меню / Регистрация"),
        BotCommand(command="menu", description="Открыть панель игрока"),
        BotCommand(command="cancel", description="Отменить текущее действие"),
    ]
    try:
        await bot.set_my_commands(commands=commands, scope=BotCommandScopeDefault())
    except Exception as err:
        logger.warning("[BOOT] Не удалось обновить список команд бота: %s", err)


def _register_error_handler(dp: Dispatcher, bot: Bot, settings: Settings) -> None:
    """Регистрирует глобальный обработчик необработанных исключений в хендлерах."""

    @dp.error()
    async def on_dispatcher_error(event: ErrorEvent) -> bool:
        exc = event.exception

        # Игнорируем протухшие нажатия кнопок и повторное редактирование тем же текстом
        if isinstance(exc, TelegramBadRequest):
            err_msg = str(exc).lower()
            if "query is too old" in err_msg or "message is not modified" in err_msg:
                logger.warning("Пропущена штатная ошибка Telegram API: %s", exc)
                return True

        # Игнорируем кратковременные обрывы связи с серверами Telegram
        if isinstance(exc, TelegramNetworkError):
            logger.warning("Временный сетевой сбой Telegram API: %s", exc)
            return True

        logger.error("Необработанное исключение при обработке апдейта: %s", exc, exc_info=exc)

        if settings.admin_chat_id:
            trigger = "неизвестный апдейт"
            upd = event.update
            if upd.callback_query:
                trigger = f"callback: {upd.callback_query.data!r}"
            elif upd.message:
                trigger = f"message: {(upd.message.text or '<медиа>')[:60]!r}"

            # Убираем системные кадры site-packages, оставляя файлы вашего проекта и текст ошибки
            tb_lines = traceback.format_exception(type(exc), exc, exc.__traceback__)
            project_tb = [line for line in tb_lines if "site-packages" not in line]
            short_tb = "".join(project_tb)[-3200:]

            alert_text = (
                "⚠️ <b>Ошибка в работе бота</b>\n"
                f"Триггер: <code>{html.escape(trigger)}</code>\n\n"
                f"<code>{html.escape(short_tb)}</code>"
            )
            await _notify_admin(bot, settings.admin_chat_id, alert_text)
        return True


async def main() -> None:
    logger.info("Запуск Zakat DayZ Bot...")
    settings: Settings = load_settings()

    if not settings.bot_token or not settings.nitrado_token:
        raise ValueError("Не заданы обязательные токены BOT_TOKEN или NITRADO_TOKEN в конфигурации.")

    db = Database(settings.db_path)
    await db.init()
    logger.info("База данных инициализирована: %s", settings.db_path)

    nitrado = NitradoAPI(
        token=settings.nitrado_token,
        server_id=settings.nitrado_server_id,
    )

    # Принудительный IPv4 и явный таймаут снижают риск Connection reset by peer до api.telegram.org
    session = AiohttpSession(timeout=30.0)
    session._connector_init["family"] = socket.AF_INET

    bot = Bot(
        token=settings.bot_token,
        session=session,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = Dispatcher(storage=MemoryStorage())
    bg_tasks: set[asyncio.Task] = set()

    try:
        # Загружаем карту высот Черноруси в отдельном потоке, чтобы не блокировать event loop
        terrain_map = TerrainHeightMap()
        terrain_loaded = await asyncio.to_thread(terrain_map.load)
        if terrain_loaded:
            logger.info("Карта высот (TerrainHeightMap) успешно загружена.")
        else:
            logger.warning("Карта высот не загружена — спавн заказов будет использовать высоту по умолчанию.")

        hotzone_service = HotzoneService(db)
        territory_service = TerritoryWarService(db=db, nitrado=nitrado, terrain_map=terrain_map)

        # Прокидываем общие зависимости во все хендлеры (включая алиасы)
        dp.workflow_data.update(
            db=db,
            database=db,
            settings=settings,
            cfg=settings,
            config=settings,
            nitrado=nitrado,
            nitrado_api=nitrado,
            hotzone_service=hotzone_service,
            territory_service=territory_service,
            terrain_map=terrain_map,
            admin_ids=settings.admin_ids,
        )

        # Глобальный обработчик ошибок
        _register_error_handler(dp, bot, settings)

        # Регистрация outer_middleware проверки профиля до фильтров роутеров
        reg_mw = RegistrationMiddleware(db)
        dp.message.outer_middleware(reg_mw)
        dp.callback_query.outer_middleware(reg_mw)

        # Подключение роутеров
        routers_count = _register_routers(dp)

        # Запуск ключевых фоновых служб с явной привязкой к нужным чатам и топикам
        _spawn_supervised_task(
            tasks=bg_tasks,
            name="svc_monitoring",
            coro_factory=lambda: start_server_monitoring(
                bot=bot,
                db=db,
                nitrado=nitrado,
                chat_id=settings.target_chat_id,
                thread_id=settings.target_thread_id,
                territory_service=territory_service,
                settings=settings,
            ),
            bot=bot,
            admin_chat_id=settings.admin_chat_id,
        )
        _spawn_supervised_task(
            tasks=bg_tasks,
            name="svc_hotzone",
            coro_factory=lambda: start_hotzone_scheduler(
                bot=bot,
                db=db,
                nitrado=nitrado,
                hotzone_service=hotzone_service,
                chat_id=settings.hotzone_chat_id,
                thread_id=settings.hotzone_thread_id,
            ),
            bot=bot,
            admin_chat_id=settings.admin_chat_id,
        )
        _spawn_supervised_task(
            tasks=bg_tasks,
            name="svc_territory_war",
            coro_factory=lambda: start_territory_war_scheduler(
                bot=bot,
                db=db,
                nitrado=nitrado,
                territory_service=territory_service,
                chat_id=settings.hotzone_chat_id or settings.raid_chat_id,
                thread_id=settings.hotzone_thread_id if settings.hotzone_chat_id else settings.raid_thread_id,
            ),
            bot=bot,
            admin_chat_id=settings.admin_chat_id,
        )
        _spawn_supervised_task(
            tasks=bg_tasks,
            name="svc_kill_logging",
            coro_factory=lambda: start_kill_logging(
                bot=bot,
                db=db,
                nitrado=nitrado,
                chat_id=settings.kill_chat_id,
                thread_id=settings.kill_thread_id,
                hotzone_service=hotzone_service,
            ),
            bot=bot,
            admin_chat_id=settings.admin_chat_id,
        )

        context_pool: dict[str, Any] = {
            "bot": bot,
            "db": db,
            "database": db,
            "nitrado": nitrado,
            "nitrado_api": nitrado,
            "hotzone_service": hotzone_service,
            "territory_service": territory_service,
            "terrain_map": terrain_map,
            "settings": settings,
            "cfg": settings,
            "config": settings,
            "chat_id": settings.target_chat_id,
            "thread_id": settings.target_thread_id,
            "public_chat_id": settings.raid_chat_id,
            "public_thread_id": settings.raid_thread_id,
            "kill_chat_id": settings.kill_chat_id,
            "kill_thread_id": settings.kill_thread_id,
            "leaderboard_chat_id": settings.leaderboard_chat_id,
            "leaderboard_thread_id": settings.leaderboard_thread_id,
            "groups_chat_id": settings.groups_chat_id,
            "groups_thread_id": settings.groups_thread_id,
            "raid_chat_id": settings.raid_chat_id,
            "raid_thread_id": settings.raid_thread_id,
            "hotzone_chat_id": settings.hotzone_chat_id,
            "hotzone_thread_id": settings.hotzone_thread_id,
            "bounty_chat_id": settings.bounty_chat_id,
            "bounty_thread_id": settings.bounty_thread_id,
            "ban_chat_id": settings.ban_chat_id,
            "ban_thread_id": settings.ban_thread_id,
            "admin_chat_id": settings.admin_chat_id,
            "admin_ids": settings.admin_ids,
        }
        extra_services = _spawn_background_services(bg_tasks, context_pool)
        total_services = 4 + extra_services

        await _setup_bot_commands(bot)
        await _notify_admin(
            bot,
            settings.admin_chat_id,
            (
                f"🟢 <b>Бот запущен</b>\n"
                f"• Роутеров: <code>{routers_count}/{len(HANDLER_MODULES)}</code>\n"
                f"• Фоновых служб: <code>{total_services}</code>\n"
                f"• Карта высот: <code>{'загружена' if terrain_loaded else 'не найдена'}</code>"
            ),
        )

        await bot.delete_webhook(drop_pending_updates=True)
        logger.info("Polling запущен. Ожидаем события Telegram...")
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())

    except Exception as fatal_err:
        logger.critical("Критическая ошибка в работе бота: %s", fatal_err, exc_info=True)
        raise
    finally:
        logger.info("Завершение работы: останавливаем фоновые задачи и закрываем соединения...")
        for task in list(bg_tasks):
            task.cancel()
        if bg_tasks:
            try:
                await asyncio.wait_for(
                    asyncio.gather(*bg_tasks, return_exceptions=True),
                    timeout=10.0,
                )
            except asyncio.TimeoutError:
                logger.warning("Часть фоновых задач не успела завершиться за 10 сек.")

        for name, closer in (
            ("nitrado", nitrado.close),
            ("db", db.close),
            ("bot.session", bot.session.close),
        ):
            try:
                await closer()
            except Exception as close_err:
                logger.warning("Ошибка при закрытии %s: %s", name, close_err)

        logger.info("Бот корректно остановлен.")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
    except Exception as e:
        logger.critical("Фатальный сбой при старте: %s", e, exc_info=True)
        sys.exit(1)
