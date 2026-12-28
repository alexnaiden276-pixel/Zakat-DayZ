import html
import logging
import random
from datetime import datetime, timedelta

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from config.settings import Settings
from database.db import Database, MSK_TZ
from filters.admin import is_user_admin
from keyboards.menus import MenuBtn, admin_menu
from services.monitoring import calculate_next_restart_msk
from services.territory_war import TerritoryWarService, WEEKDAY_NAMES_SHORT

logger = logging.getLogger(__name__)
router = Router(name="territory_admin")


class TerritoryAdminStates(StatesGroup):
    waiting_setting_value = State()
    waiting_new_preset = State()


async def _check_admin(db: Database, settings: Settings, tg_id: int) -> bool:
    if tg_id in getattr(settings, "admin_ids", ()):
        return True
    for method_name in ("get_user_by_telegram_id", "get_user_by_tg_id", "get_user"):
        getter = getattr(db, method_name, None)
        if callable(getter):
            user = await getter(tg_id)
            if user:
                return is_user_admin(user, settings, tg_id)
            break
    user = await db.fetchone("SELECT * FROM users WHERE telegram_id = ?", (tg_id,))
    return is_user_admin(user, settings, tg_id) if user else False


def _format_days_label(days_raw: str) -> str:
    indices = sorted({
        int(d.strip())
        for d in str(days_raw).split(",")
        if d.strip().isdigit() and 0 <= int(d.strip()) <= 6
    })
    if not indices:
        return "не выбраны"
    return ", ".join(WEEKDAY_NAMES_SHORT[i] for i in indices)
async def _render_main_menu(
    db: Database,
    territory_service: TerritoryWarService,
) -> tuple[str, InlineKeyboardMarkup]:
    cfg = await db.get_territory_config()
    enabled = int(cfg.get("tw_enabled", 1)) == 1
    days_str = _format_days_label(cfg.get("tw_days", "0,2,4"))
    prep_min = int(cfg.get("tw_prep_min", 20))
    grace_min = int(cfg.get("tw_log_grace_min", 20))
    hold_mult = int(cfg.get("tw_hold_salary_mult", 3))
    reward_coins = int(cfg.get("tw_reward_coins", 10000))
    bonus_pct = int(cfg.get("tw_bonus_salary_pct", 10))
    min_online = int(cfg.get("tw_min_online", 0))

    presets = await db.get_territory_presets(only_enabled=False)
    owners = await db.get_all_territory_owners()
    owners_by_pid = {
        int(o["preset_id"]): o
        for o in owners
        if o["group_id"] and o["group_name"]
    }

    terr_lines: list[str] = []
    for idx, p in enumerate(presets[:3], start=1):
        pid = int(p["id"])
        st = "🟢" if int(p["enabled"]) == 1 else "🔴"
        own = owners_by_pid.get(pid)
        own_label = f"👑 «{html.escape(str(own['group_name']))}»" if own else "<i>нейтральна</i>"
        terr_lines.append(
            f"  {idx}. {st} <b>{html.escape(str(p['name']))}</b> "
            f"(<code>{int(p['x'])}, {int(p['z'])}</code>) — {own_label}"
        )
    if not terr_lines:
        terr_lines.append("  <i>Локации не добавлены</i>")

    cur = territory_service.current_event
    if cur and cur.get("status") in ("prepared", "announced", "active", "closing"):
        st_map = {
            "prepared": "📣 Подготовлен флагшток (ждём рестарт)",
            "announced": "📣 Подготовлен флагшток (ждём рестарт)",
            "active": "🔥 Идёт захват территории",
            "closing": "⏳ Дочитка финальных логов после рестарта",
        }
        st_label = st_map.get(str(cur["status"]), str(cur["status"]))
        holder = (
            f" | Флаг: <b>«{html.escape(str(cur['holder_group_name']))}»</b>"
            if cur.get("holder_group_name")
            else ""
        )
        active_block = (
            f"\n🚨 <b>Статус сейчас:</b> {st_label} — "
            f"<b>{html.escape(str(cur['name']))}</b>{holder}\n"
        )
    else:
        active_block = ""

    text = (
        f"🚩 <b>УПРАВЛЕНИЕ: БИТВА ЗА ТЕРРИТОРИЮ (3 ЗОНЫ)</b>\n"
        f"{active_block}\n"
        f"• <b>Автозапуск:</b> {'🟢 Включён' if enabled else '🔴 Выключен'}\n"
        f"• <b>Дни недели (3 дня):</b> {days_str}\n"
        f"• <b>Спавн флагштока до рестарта:</b> за <b>{prep_min} мин.</b>\n"
        f"• <b>Буфер дочитки логов после рестарта:</b> <b>{grace_min} мин.</b>\n"
        f"• <b>Множитель ЗП при удержании флага:</b> <b>x{hold_mult}</b>\n"
        f"• <b>Премия победителю (после рестарта):</b> <b>{reward_coins} 🪙</b>\n"
        f"• <b>Постоянный бонус за владение зоной:</b> +{bonus_pct}% ЗП\n"
        f"• <b>Мин. онлайн для автозапуска:</b> {min_online} чел.\n\n"
        f"🗺 <b>Территории и текущие владельцы:</b>\n" + "\n".join(terr_lines)
    )

    rows: list[list[InlineKeyboardButton]] = []
    if cur and cur.get("status") in ("prepared", "announced", "active", "closing"):
        rows.append([InlineKeyboardButton(text="🛑 Остановить / сбросить текущую битву", callback_data="tw:stop_now")])
    else:
        rows.append([InlineKeyboardButton(text="🚀 Подготовить флагшток к рестарту", callback_data="tw:launch_menu")])

    rows.extend([
        [
            InlineKeyboardButton(
                text="🔴 Выключить авто" if enabled else "🟢 Включить авто",
                callback_data="tw:toggle_enabled",
            ),
            InlineKeyboardButton(text="📍 Локации (до 3)", callback_data="tw:presets"),
        ],
        [
            InlineKeyboardButton(text="📅 Дни недели", callback_data="tw:days"),
            InlineKeyboardButton(text="⏱ Спавн до рестарта", callback_data="tw:set:tw_prep_min"),
        ],
        [
            InlineKeyboardButton(text="📡 Буфер логов (мин)", callback_data="tw:set:tw_log_grace_min"),
            InlineKeyboardButton(text="💵 Множитель ЗП (x)", callback_data="tw:set:tw_hold_salary_mult"),
        ],
        [
            InlineKeyboardButton(text="💰 Премия (монеты)", callback_data="tw:set:tw_reward_coins"),
            InlineKeyboardButton(text="📈 Бонус владения (%)", callback_data="tw:set:tw_bonus_salary_pct"),
        ],
        [
            InlineKeyboardButton(text="👥 Мин. онлайн", callback_data="tw:set:tw_min_online"),
            InlineKeyboardButton(text="⬅️ Назад в админку", callback_data="tw:back_admin"),
        ],
    ])
    return text, InlineKeyboardMarkup(inline_keyboard=rows)
@router.message(F.text == MenuBtn.ADMIN_TERRITORY)
@router.message(Command("territory_admin"))
async def cmd_territory_admin(
    message: Message,
    db: Database,
    settings: Settings,
    territory_service: TerritoryWarService,
    state: FSMContext,
) -> None:
    if not message.from_user or not await _check_admin(db, settings, message.from_user.id):
        return
    await state.clear()
    text, kb = await _render_main_menu(db, territory_service)
    await message.answer(text, reply_markup=kb, parse_mode="HTML")


@router.callback_query(F.data == "tw:back_admin")
async def cb_tw_back_admin(call: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await call.message.delete()
    await call.message.answer("⚙️ <b>Админ-панель</b>", reply_markup=admin_menu(), parse_mode="HTML")
    await call.answer()


@router.callback_query(F.data == "tw:menu")
async def cb_tw_menu(
    call: CallbackQuery,
    db: Database,
    settings: Settings,
    territory_service: TerritoryWarService,
    state: FSMContext,
) -> None:
    if not await _check_admin(db, settings, call.from_user.id):
        await call.answer("Нет доступа", show_alert=True)
        return
    await state.clear()
    text, kb = await _render_main_menu(db, territory_service)
    await call.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    await call.answer()


@router.callback_query(F.data == "tw:toggle_enabled")
async def cb_tw_toggle_enabled(
    call: CallbackQuery,
    db: Database,
    settings: Settings,
    territory_service: TerritoryWarService,
) -> None:
    if not await _check_admin(db, settings, call.from_user.id):
        return
    cfg = await db.get_territory_config()
    new_val = "0" if int(cfg.get("tw_enabled", 1)) == 1 else "1"
    await db.set_setting("tw_enabled", new_val)
    text, kb = await _render_main_menu(db, territory_service)
    await call.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    await call.answer("Статус автозапуска обновлён")


# ==================== ВЫБОР ДНЕЙ НЕДЕЛИ (ПН-ВС) ====================

@router.callback_query(F.data == "tw:days")
async def cb_tw_days(call: CallbackQuery, db: Database, settings: Settings) -> None:
    if not await _check_admin(db, settings, call.from_user.id):
        return
    cfg = await db.get_territory_config()
    active_days = {
        int(d.strip())
        for d in str(cfg.get("tw_days", "0,2,4")).split(",")
        if d.strip().isdigit() and 0 <= int(d.strip()) <= 6
    }

    buttons: list[list[InlineKeyboardButton]] = []
    row: list[InlineKeyboardButton] = []
    for idx, name in enumerate(WEEKDAY_NAMES_SHORT):
        mark = "✅" if idx in active_days else "⬜"
        row.append(InlineKeyboardButton(text=f"{mark} {name}", callback_data=f"tw:day_toggle:{idx}"))
        if len(row) == 4:
            buttons.append(row)
            row = []
    if row:
        buttons.append(row)
    buttons.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="tw:menu")])

    await call.message.edit_text(
        "📅 <b>Выберите дни недели для Битвы за территорию:</b>\n"
        "<i>Схема недели: 3 дня — Территории (например, Пн, Ср, Пт), 2 дня — Опасные зоны (Вт, Чт), 2 дня — Рейд-тайм (Сб, Вс).</i>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
        parse_mode="HTML",
    )
    await call.answer()


@router.callback_query(F.data.startswith("tw:day_toggle:"))
async def cb_tw_day_toggle(call: CallbackQuery, db: Database, settings: Settings) -> None:
    if not await _check_admin(db, settings, call.from_user.id):
        return
    day_idx = int(call.data.split(":")[-1])
    cfg = await db.get_territory_config()
    active_days = {
        int(d.strip())
        for d in str(cfg.get("tw_days", "0,2,4")).split(",")
        if d.strip().isdigit() and 0 <= int(d.strip()) <= 6
    }
    if day_idx in active_days:
        active_days.remove(day_idx)
    else:
        active_days.add(day_idx)
    await db.set_setting("tw_days", ",".join(str(d) for d in sorted(active_days)))
    await cb_tw_days(call, db, settings)
# ==================== РУЧНАЯ ПОДГОТОВКА К БЛИЖАЙШЕМУ РЕСТАРТУ ====================

@router.callback_query(F.data == "tw:launch_menu")
async def cb_tw_launch_menu(call: CallbackQuery, db: Database, settings: Settings) -> None:
    if not await _check_admin(db, settings, call.from_user.id):
        return
    presets = await db.get_territory_presets(only_enabled=False)
    if not presets:
        await call.answer("Сначала добавьте хотя бы одну локацию!", show_alert=True)
        return

    buttons: list[list[InlineKeyboardButton]] = [
        [InlineKeyboardButton(text="🔄 Следующая по ротации", callback_data="tw:start_preset:auto")]
    ]
    for p in presets[:3]:
        st = "🟢" if int(p["enabled"]) == 1 else "🔴"
        buttons.append([
            InlineKeyboardButton(
                text=f"{st} {p['name']} ({int(p['x'])}, {int(p['z'])})",
                callback_data=f"tw:start_preset:{p['id']}",
            )
        ])
    buttons.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="tw:menu")])

    await call.message.edit_text(
        "🚀 <b>Выберите территорию для подготовки к ближайшему рестарту:</b>\n"
        "<i>Бот сразу запишет флагшток в JSON и отправит предупреждение в Разведсводку. "
        "Сам захват откроется автоматически сразу после рестарта сервера.</i>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
        parse_mode="HTML",
    )
    await call.answer()


@router.callback_query(F.data.startswith("tw:start_preset:"))
async def cb_tw_start_preset(
    call: CallbackQuery,
    db: Database,
    settings: Settings,
    territory_service: TerritoryWarService,
) -> None:
    if not await _check_admin(db, settings, call.from_user.id):
        return
    target = call.data.split(":")[-1]
    if target == "auto":
        presets = await db.get_territory_presets(only_enabled=True) or await db.get_territory_presets()
        if not presets:
            await call.answer("Нет доступных локаций", show_alert=True)
            return
        preset_id: int | None = int(random.choice(presets)["id"])
    else:
        preset_id = int(target)

    # Определяем время ближайшего рестарта из данных мониторинга
    now_msk = datetime.now(MSK_TZ)
    raw_started = await db.get_setting("monitor_server_started_ts")
    raw_deadline = await db.get_setting("monitor_deadline_minutes")
    started_ts = float(raw_started) if raw_started else None
    deadline_min = int(raw_deadline) if raw_deadline and str(raw_deadline).isdigit() else 120
    next_restart = calculate_next_restart_msk(started_ts, deadline_min, now_msk) or (now_msk + timedelta(minutes=20))

    target_chat = getattr(settings, "hotzone_chat_id", None) or getattr(settings, "raid_chat_id", None)
    target_thread = (
        getattr(settings, "hotzone_thread_id", None)
        if getattr(settings, "hotzone_chat_id", None)
        else getattr(settings, "raid_thread_id", None)
    )

    ev = await territory_service.prepare_before_restart(
        bot=call.bot,
        next_restart_msk=next_restart,
        chat_id=target_chat,
        thread_id=target_thread,
        preset_id=preset_id,
    )
    if not ev:
        await call.answer("Не удалось подготовить флагшток (проверьте статус или FTP)", show_alert=True)
        return

    text, kb = await _render_main_menu(db, territory_service)
    await call.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    await call.answer(f"Флагшток подготовлен: {ev['name']}! Старт после рестарта.", show_alert=True)


@router.callback_query(F.data == "tw:stop_now")
async def cb_tw_stop_now(
    call: CallbackQuery,
    db: Database,
    settings: Settings,
    territory_service: TerritoryWarService,
) -> None:
    if not await _check_admin(db, settings, call.from_user.id):
        return
    await territory_service.stop_event()
    text, kb = await _render_main_menu(db, territory_service)
    await call.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    await call.answer("Битва остановлена, флагшток удалён из JSON", show_alert=True)


# ==================== УПРАВЛЕНИЕ ЛОКАЦИЯМИ (МАКСИМУМ 3) ====================

@router.callback_query(F.data == "tw:presets")
async def cb_tw_presets(call: CallbackQuery, db: Database, settings: Settings, state: FSMContext) -> None:
    if not await _check_admin(db, settings, call.from_user.id):
        return
    await state.clear()
    presets = await db.get_territory_presets(only_enabled=False)

    buttons: list[list[InlineKeyboardButton]] = []
    if len(presets) < 3:
        buttons.append([InlineKeyboardButton(text="➕ Добавить территорию (макс. 3)", callback_data="tw:preset_add")])

    for p in presets[:3]:
        pid = int(p["id"])
        st = "🟢" if int(p["enabled"]) == 1 else "🔴"
        buttons.append([
            InlineKeyboardButton(
                text=f"{st} {p['name']} ({int(p['x'])}, {int(p['z'])}, R={int(p['radius'])})",
                callback_data=f"tw:preset_toggle:{pid}",
            ),
            InlineKeyboardButton(text="🗑", callback_data=f"tw:preset_del:{pid}"),
        ])
    buttons.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="tw:menu")])

    await call.message.edit_text(
        f"📍 <b>Территории для захвата ({len(presets)}/3):</b>\n"
        "• Нажмите на название, чтобы включить/выключить точку в ротации (🟢/🔴).\n"
        "• Нажмите 🗑, чтобы удалить территорию (после этого можно добавить новую).",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
        parse_mode="HTML",
    )
    await call.answer()

@router.callback_query(F.data.startswith("tw:preset_toggle:"))
async def cb_tw_preset_toggle(call: CallbackQuery, db: Database, settings: Settings, state: FSMContext) -> None:
    if not await _check_admin(db, settings, call.from_user.id):
        return
    pid = int(call.data.split(":")[-1])
    await db.toggle_territory_preset(pid)
    await cb_tw_presets(call, db, settings, state)


@router.callback_query(F.data.startswith("tw:preset_del:"))
async def cb_tw_preset_del(call: CallbackQuery, db: Database, settings: Settings, state: FSMContext) -> None:
    if not await _check_admin(db, settings, call.from_user.id):
        return
    pid = int(call.data.split(":")[-1])
    await db.delete_territory_preset(pid)
    await cb_tw_presets(call, db, settings, state)


@router.callback_query(F.data == "tw:preset_add")
async def cb_tw_preset_add(call: CallbackQuery, db: Database, settings: Settings, state: FSMContext) -> None:
    if not await _check_admin(db, settings, call.from_user.id):
        return
    presets = await db.get_territory_presets(only_enabled=False)
    if len(presets) >= 3:
        await call.answer("Уже добавлено максимум 3 территории!", show_alert=True)
        return

    await state.set_state(TerritoryAdminStates.waiting_new_preset)
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="tw:presets")]])
    await call.message.edit_text(
        "➕ <b>Добавление территории захвата (макс. 3 на сервере)</b>\n\n"
        "Отправьте одним сообщением в формате:\n"
        "<code>Название X Z Радиус</code>\n\n"
        "Пример:\n"
        "<code>Военная база Тисы 1685 14210 150</code>",
        reply_markup=kb,
        parse_mode="HTML",
    )
    await call.answer()


@router.message(TerritoryAdminStates.waiting_new_preset)
async def msg_tw_preset_add(message: Message, db: Database, settings: Settings, state: FSMContext) -> None:
    if not message.from_user or not await _check_admin(db, settings, message.from_user.id):
        return
    parts = (message.text or "").strip().split()
    if len(parts) < 3:
        await message.answer("⚠️ Неверный формат. Укажите минимум: <code>Название X Z</code>", parse_mode="HTML")
        return

    try:
        if len(parts) >= 4 and parts[-1].replace(".", "", 1).isdigit():
            radius = float(parts[-1])
            z = float(parts[-2])
            x = float(parts[-3])
            name = " ".join(parts[:-3])
        else:
            radius = 150.0
            z = float(parts[-1])
            x = float(parts[-2])
            name = " ".join(parts[:-2])
    except ValueError:
        await message.answer("⚠️ Координаты X, Z и радиус должны быть числами.", parse_mode="HTML")
        return

    if not name.strip():
        await message.answer("⚠️ Укажите название локации перед координатами.", parse_mode="HTML")
        return

    ok, err_msg = await db.add_territory_preset(name=name, x=x, z=z, radius=radius)
    await state.clear()
    if not ok:
        await message.answer(
            f"⚠️ {html.escape(err_msg)}",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[InlineKeyboardButton(text="📍 К списку территорий", callback_data="tw:presets")]]
            ),
            parse_mode="HTML",
        )
        return

    await message.answer(
        f"✅ Территория <b>«{html.escape(name)}»</b> (<code>X={int(x)}, Z={int(z)}, R={int(radius)}</code>) добавлена!",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="📍 К списку территорий", callback_data="tw:presets")]]
        ),
        parse_mode="HTML",
    )


# ==================== РЕДАКТИРОВАНИЕ ПАРАМЕТРОВ ====================

SETTING_PROMPTS: dict[str, str] = {
    "tw_prep_min": "За сколько минут до рестарта записывать флагшток в JSON и анонсировать битву (по умолчанию <code>20</code>):",
    "tw_log_grace_min": "Сколько минут после рестарта ждать дочитки финальных ADM-логов перед объявлением победителя (по умолчанию <code>20</code>):",
    "tw_hold_salary_mult": "Множитель зарплаты для клана, пока его флаг висит на активной территории (по умолчанию <code>3</code>, то есть x3):",
    "tw_reward_coins": "Итоговая премия в монетах клану, который удержит флаг до рестарта (делится поровну между бойцами), например: <code>10000</code>",
    "tw_bonus_salary_pct": "Постоянный бонус к зарплате за владение каждой из 3 территорий (в %), например: <code>10</code>",
    "tw_min_online": "Минимальный онлайн сервера для автоматической подготовки битвы (0 — без ограничений), например: <code>5</code>",
}


@router.callback_query(F.data.startswith("tw:set:"))
async def cb_tw_set_param(call: CallbackQuery, db: Database, settings: Settings, state: FSMContext) -> None:
    if not await _check_admin(db, settings, call.from_user.id):
        return
    key = call.data.split(":", 2)[-1]
    if key not in SETTING_PROMPTS:
        return
    await state.set_state(TerritoryAdminStates.waiting_setting_value)
    await state.update_data(setting_key=key)
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="tw:menu")]])
    await call.message.edit_text(
        f"✏️ <b>Изменение параметра</b>\n\n{SETTING_PROMPTS[key]}",
        reply_markup=kb,
        parse_mode="HTML",
    )
    await call.answer()


@router.message(TerritoryAdminStates.waiting_setting_value)
async def msg_tw_set_param(
    message: Message,
    db: Database,
    settings: Settings,
    territory_service: TerritoryWarService,
    state: FSMContext,
) -> None:
    if not message.from_user or not await _check_admin(db, settings, message.from_user.id):
        return
    data = await state.get_data()
    key = str(data.get("setting_key") or "")
    raw = (message.text or "").strip()
    if not key or not raw:
        await state.clear()
        return

    if not raw.isdigit():
        await message.answer("⚠️ Введите целое положительное число.")
        return

    val = int(raw)
    if key == "tw_hold_salary_mult" and val < 1:
        val = 1

    await db.set_setting(key, str(val))
    await state.clear()
    text, kb = await _render_main_menu(db, territory_service)
    await message.answer(f"✅ Настройка сохранена!\n\n{text}", reply_markup=kb, parse_mode="HTML")
