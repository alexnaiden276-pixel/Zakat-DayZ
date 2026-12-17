import contextlib
import logging
from datetime import timedelta, timezone

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from filters.admin import IsAdmin  # <-- При необходимости поправьте имя модуля с IsAdmin
from keyboards.menus import MenuBtn
from services.season_scheduler import (
    SEASON_CONFIG_LOCK,
    SEASON_META,
    SEASON_ORDER,
    apply_season_and_notify,
    compute_next_monday_ts,
    get_next_season_key,
    load_season_config,
    save_season_config,
    temp_to_server_date,
)
from services.wipe_scheduler import format_ts_msk

router = Router(name="season_admin")
router.message.filter(IsAdmin())
router.callback_query.filter(IsAdmin())

logger = logging.getLogger(__name__)
MSK = timezone(timedelta(hours=3))


class SeasonStates(StatesGroup):
    waiting_value = State()


async def _build_season_main_panel(db) -> tuple[str, InlineKeyboardMarkup]:
    cfg = await load_season_config(db)
    cur_key = str(cfg.get("current_season", "summer"))
    cur_meta = SEASON_META.get(cur_key, SEASON_META["summer"])
    next_key = get_next_season_key(cur_key)
    next_meta = SEASON_META[next_key]

    auto_on = bool(cfg.get("auto_switch", True))
    switch_hour = int(cfg.get("switch_hour", 6))
    next_ts = int(cfg.get("next_switch_ts") or 0)
    restart_on = bool(cfg.get("restart_on_switch", True))
    announce_on = bool(cfg.get("announce_public", True))

    cur_preset = cfg["presets"][cur_key]
    precip_short = "Снег" if cur_key == "winter" else "Осадки"
    xmas_status = "🎄 ВКЛ" if cur_preset.get("christmas_events") else "ВЫКЛ"

    text = (
        "🌦 <b>Управление сезонами сервера (DayZ)</b>\n\n"
        f"🌍 <b>Текущий сезон:</b> {cur_meta['emoji']} <b>{cur_meta['name']}</b>\n"
        f"  • Температура: <code>{int(cur_preset['temp_c']):+d}°C</code> | {precip_short}: <code>{cur_preset['rain_chance']}%</code>\n"
        f"  • Ночь: <code>{'Тёмная' if cur_preset['night_darkness'] else 'Светлая'}</code> (x{cur_preset['night_accel']}) | Новогодний ивент: <code>{xmas_status}</code>\n\n"
        f"⏭ <b>Следующий сезон:</b> {next_meta['emoji']} <b>{next_meta['name']}</b>\n"
        f"📅 <b>Смена (по понедельникам):</b> <code>{format_ts_msk(next_ts) if auto_on else 'автосмена выключена'}</code>\n"
        f"⏰ <b>Автосмена:</b> {'🟢 ВКЛ' if auto_on else '🔴 ВЫКЛ'} (каждый ПН в <code>{switch_hour:02d}:00 МСК</code>)\n"
        f"🔄 <b>Рестарт при смене:</b> {'🟢 ВКЛ' if restart_on else '🔴 ВЫКЛ'}\n"
        f"📢 <b>Анонс в общий чат:</b> {'🟢 ВКЛ' if announce_on else '🔴 ВЫКЛ'}\n\n"
        "<i>Выберите сезон ниже, чтобы настроить его температуру, осадки, темноту ночи и ивенты:</i>"
    )

    rows = [
        [
            InlineKeyboardButton(text="🌸 Весна", callback_data="season:edit:spring"),
            InlineKeyboardButton(text="☀️ Лето", callback_data="season:edit:summer"),
        ],
        [
            InlineKeyboardButton(text="🍂 Осень", callback_data="season:edit:autumn"),
            InlineKeyboardButton(text="❄️ Зима (🎄)", callback_data="season:edit:winter"),
        ],
        [
            InlineKeyboardButton(
                text=f"⏰ Автосмена ПН: {'ВКЛ' if auto_on else 'ВЫКЛ'}",
                callback_data="season:toggle:auto_switch",
            ),
            InlineKeyboardButton(
                text=f"🕒 Час ПН ({switch_hour:02d}:00)",
                callback_data="season:ask:switch_hour",
            ),
        ],
        [
            InlineKeyboardButton(
                text=f"🔄 Рестарт: {'ВКЛ' if restart_on else 'ВЫКЛ'}",
                callback_data="season:toggle:restart_on_switch",
            ),
            InlineKeyboardButton(
                text=f"📢 Анонс: {'ВКЛ' if announce_on else 'ВЫКЛ'}",
                callback_data="season:toggle:announce_public",
            ),
        ],
        [
            InlineKeyboardButton(
                text=f"⏩ Сменить на {next_meta['emoji']} {next_meta['name']} СЕЙЧАС",
                callback_data=f"season:apply_now:{next_key}",
            ),
        ],
    ]
    return text, InlineKeyboardMarkup(inline_keyboard=rows)
async def _build_season_detail_panel(db, season_key: str) -> tuple[str, InlineKeyboardMarkup]:
    cfg = await load_season_config(db)
    meta = SEASON_META[season_key]
    p = cfg["presets"][season_key]
    is_current = cfg.get("current_season") == season_key
    is_winter = season_key == "winter"

    night_label = "🌑 Тёмная (реализм)" if int(p.get("night_darkness", 1)) else "🌕 Светлая"
    xmas_label = "🎄 ВКЛ (Ёлки + Санта)" if p.get("christmas_events") else "❌ ВЫКЛ"

    precip_line = (
        f"❄️ <b>Частота снега:</b> <code>{p['rain_chance']}%</code>\n"
        if is_winter
        else f"🌧 <b>Частота осадков:</b> <code>{p['rain_chance']}%</code>\n"
    )
    precip_btn_text = (
        f"❄️ Снег ({p['rain_chance']}%)"
        if is_winter
        else f"🌧 Осадки ({p['rain_chance']}%)"
    )

    text = (
        f"{meta['emoji']} <b>Настройка сезона: {meta['name']}</b> "
        f"{'<i>(активен сейчас)</i>' if is_current else ''}\n\n"
        f"🌡 <b>Температура сезона:</b> <code>{int(p['temp_c']):+d}°C</code>\n"
        f"📅 <b>Игровая дата DayZ:</b> <code>{p['server_date']}</code>\n"
        f"{precip_line}"
        f"🌫 <b>Плотность тумана:</b> <code>{p['fog_density']}%</code>\n"
        f"💨 <b>Макс. сила ветра:</b> <code>{p['wind_max']} м/с</code>\n"
        f"🌃 <b>Темнота ночи:</b> <code>{night_label}</code>\n"
        f"⏩ <b>Ускорение ночи:</b> <code>x{p['night_accel']}</code>\n"
        f"🎅 <b>Новогодние ивенты:</b> <code>{xmas_label}</code>\n"
    )

    rows = [
        [
            InlineKeyboardButton(
                text=f"🌡 Температура ({int(p['temp_c']):+d}°C)",
                callback_data=f"season:param:{season_key}:temp_c",
            ),
            InlineKeyboardButton(
                text=precip_btn_text,
                callback_data=f"season:param:{season_key}:rain_chance",
            ),
        ],
        [
            InlineKeyboardButton(
                text=f"🌫 Туман ({p['fog_density']}%)",
                callback_data=f"season:param:{season_key}:fog_density",
            ),
            InlineKeyboardButton(
                text=f"💨 Ветер ({p['wind_max']} м/с)",
                callback_data=f"season:param:{season_key}:wind_max",
            ),
        ],
        [
            InlineKeyboardButton(
                text=f"🌃 Ночь: {'Тёмная' if p['night_darkness'] else 'Светлая'}",
                callback_data=f"season:flip:{season_key}:night_darkness",
            ),
            InlineKeyboardButton(
                text=f"⏩ Скорость ночи (x{p['night_accel']})",
                callback_data=f"season:param:{season_key}:night_accel",
            ),
        ],
        [
            InlineKeyboardButton(
                text=f"🎄 Новогодние ивенты: {'ВКЛ' if p.get('christmas_events') else 'ВЫКЛ'}",
                callback_data=f"season:flip:{season_key}:christmas_events",
            ),
        ],
        [
            InlineKeyboardButton(
                text=f"✅ Активировать «{meta['name']}» СЕЙЧАС",
                callback_data=f"season:apply_now:{season_key}",
            ),
        ],
        [
            InlineKeyboardButton(text="⬅️ Назад к сезонам", callback_data="season:panel"),
        ],
    ]
    return text, InlineKeyboardMarkup(inline_keyboard=rows)
@router.message(F.text == MenuBtn.ADMIN_SEASONS)
@router.callback_query(F.data == "season:panel")
async def season_admin_panel(event: Message | CallbackQuery, db, state: FSMContext):
    await state.clear()
    text, markup = await _build_season_main_panel(db)
    if isinstance(event, Message):
        await event.answer(text, reply_markup=markup, parse_mode="HTML")
    else:
        if event.message:
            with contextlib.suppress(TelegramBadRequest):
                await event.message.edit_text(text, reply_markup=markup, parse_mode="HTML")
        await event.answer()


@router.callback_query(F.data.startswith("season:edit:"))
async def season_edit_menu(callback: CallbackQuery, db, state: FSMContext):
    await state.clear()
    season_key = callback.data.split(":", 2)[2]
    if season_key not in SEASON_ORDER:
        await callback.answer("Неизвестный сезон", show_alert=True)
        return
    text, markup = await _build_season_detail_panel(db, season_key)
    if callback.message:
        with contextlib.suppress(TelegramBadRequest):
            await callback.message.edit_text(text, reply_markup=markup, parse_mode="HTML")
    await callback.answer()


@router.callback_query(F.data.startswith("season:toggle:"))
async def season_toggle_flag(callback: CallbackQuery, db):
    field = callback.data.split(":", 2)[2]
    async with SEASON_CONFIG_LOCK:
        cfg = await load_season_config(db)
        if field in ("auto_switch", "restart_on_switch", "announce_public"):
            cfg[field] = not bool(cfg.get(field, True))
            if field == "auto_switch" and cfg[field]:
                cfg["next_switch_ts"] = compute_next_monday_ts(
                    switch_hour=int(cfg.get("switch_hour", 6))
                )
            await save_season_config(db, cfg)
        text, markup = await _build_season_main_panel(db)

    if callback.message:
        with contextlib.suppress(TelegramBadRequest):
            await callback.message.edit_text(text, reply_markup=markup, parse_mode="HTML")
    await callback.answer()


@router.callback_query(F.data.startswith("season:flip:"))
async def season_flip_preset_bool(callback: CallbackQuery, db):
    _, _, season_key, field = callback.data.split(":", 3)
    if season_key not in SEASON_ORDER:
        await callback.answer()
        return

    async with SEASON_CONFIG_LOCK:
        cfg = await load_season_config(db)
        preset = cfg["presets"][season_key]
        if field == "night_darkness":
            preset["night_darkness"] = 0 if int(preset.get("night_darkness", 1)) else 1
        elif field == "christmas_events":
            preset["christmas_events"] = not bool(preset.get("christmas_events", False))
        await save_season_config(db, cfg)
        text, markup = await _build_season_detail_panel(db, season_key)

    if callback.message:
        with contextlib.suppress(TelegramBadRequest):
            await callback.message.edit_text(text, reply_markup=markup, parse_mode="HTML")
    await callback.answer()


@router.callback_query(F.data == "season:ask:switch_hour")
async def season_ask_switch_hour(callback: CallbackQuery, state: FSMContext):
    await state.set_state(SeasonStates.waiting_value)
    await state.update_data(mode="switch_hour")
    markup = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="season:panel")]]
    )
    if callback.message:
        with contextlib.suppress(TelegramBadRequest):
            await callback.message.edit_text(
                "🕒 Введите <b>час по МСК (от 0 до 23)</b>, в который по понедельникам будет происходить смена сезона (например, <code>6</code>):",
                reply_markup=markup,
                parse_mode="HTML",
            )
    await callback.answer()


@router.callback_query(F.data.startswith("season:param:"))
async def season_ask_param(callback: CallbackQuery, state: FSMContext):
    _, _, season_key, param = callback.data.split(":", 3)
    prompts = {
        "temp_c": "🌡 Введите желаемую <b>температуру сезона в °C</b> (от <code>-30</code> до <code>+40</code>):",
        "rain_chance": (
            "❄️ Введите <b>частоту снега в %</b> (от <code>0</code> до <code>100</code>):"
            if season_key == "winter"
            else "🌧 Введите <b>частоту осадков в %</b> (от <code>0</code> до <code>100</code>):"
        ),
        "fog_density": "🌫 Введите <b>плотность тумана в %</b> (от <code>0</code> до <code>100</code>):",
        "wind_max": "💨 Введите <b>максимальную скорость ветра в м/с</b> (от <code>1</code> до <code>20</code>):",
        "night_accel": "⏩ Введите <b>множитель ускорения ночи</b> (от <code>1</code> до <code>12</code>, например <code>4</code>):",
    }
    if season_key not in SEASON_ORDER or param not in prompts:
        await callback.answer()
        return

    await state.set_state(SeasonStates.waiting_value)
    await state.update_data(mode="preset_param", season_key=season_key, param=param)
    markup = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data=f"season:edit:{season_key}")]]
    )
    if callback.message:
        with contextlib.suppress(TelegramBadRequest):
            await callback.message.edit_text(prompts[param], reply_markup=markup, parse_mode="HTML")
    await callback.answer()
@router.message(SeasonStates.waiting_value)
async def season_save_value(message: Message, db, state: FSMContext):
    data = await state.get_data()
    raw = (message.text or "").strip().replace(",", ".")

    try:
        val = float(raw)
    except ValueError:
        await message.answer("⚠️ Введите корректное число:")
        return

    mode = data.get("mode")
    if mode == "switch_hour":
        hour = int(val)
        if not (0 <= hour <= 23):
            await message.answer("⚠️ Час должен быть от 0 до 23:")
            return

        async with SEASON_CONFIG_LOCK:
            cfg = await load_season_config(db)
            cfg["switch_hour"] = hour
            cfg["next_switch_ts"] = compute_next_monday_ts(switch_hour=hour)
            await save_season_config(db, cfg)
            text, markup = await _build_season_main_panel(db)

        await state.clear()
        await message.answer(text, reply_markup=markup, parse_mode="HTML")
        return

    season_key = str(data.get("season_key"))
    param = str(data.get("param"))
    if season_key not in SEASON_ORDER:
        await state.clear()
        return

    async with SEASON_CONFIG_LOCK:
        cfg = await load_season_config(db)
        preset = cfg["presets"][season_key]

        if param == "temp_c":
            t_val = max(-30, min(40, int(round(val))))
            preset["temp_c"] = t_val
            preset["server_date"] = temp_to_server_date(season_key, t_val)
        elif param == "rain_chance":
            preset["rain_chance"] = max(0, min(100, int(round(val))))
        elif param == "fog_density":
            preset["fog_density"] = max(0, min(100, int(round(val))))
        elif param == "wind_max":
            preset["wind_max"] = round(max(1.0, min(20.0, val)), 1)
        elif param == "night_accel":
            preset["night_accel"] = round(max(1.0, min(12.0, val)), 1)

        await save_season_config(db, cfg)
        text, markup = await _build_season_detail_panel(db, season_key)

    await state.clear()
    await message.answer(text, reply_markup=markup, parse_mode="HTML")


@router.callback_query(F.data.startswith("season:apply_now:"))
async def season_apply_now(callback: CallbackQuery, db, settings, bot: Bot, nitrado_api):
    season_key = callback.data.split(":", 2)[2]
    if season_key not in SEASON_ORDER:
        await callback.answer()
        return

    if SEASON_CONFIG_LOCK.locked():
        await callback.answer(
            "⏳ Смена сезона уже выполняется, дождитесь завершения!",
            show_alert=True,
        )
        return

    meta = SEASON_META[season_key]
    await callback.answer(f"⏳ Применяю сезон «{meta['name']}»...")

    if callback.message:
        with contextlib.suppress(TelegramBadRequest):
            await callback.message.edit_text(
                f"⏳ <b>Применяю настройки сезона {meta['emoji']} {meta['name']}...</b>\n"
                "Обновляю конфигурацию Nitrado и файлы погоды/событий на FTP...",
                parse_mode="HTML",
            )

    async with SEASON_CONFIG_LOCK:
        cfg = await load_season_config(db)
        await apply_season_and_notify(
            bot=bot,
            db=db,
            nitrado=nitrado_api,
            target_season=season_key,
            cfg=cfg,
            admin_chat_id=callback.from_user.id,
            public_chat_id=settings.raid_chat_id,
            public_thread_id=settings.raid_thread_id,
            advance_schedule=False,
        )
        text, markup = await _build_season_main_panel(db)

    if callback.message:
        with contextlib.suppress(TelegramBadRequest):
            await callback.message.edit_text(text, reply_markup=markup, parse_mode="HTML")
