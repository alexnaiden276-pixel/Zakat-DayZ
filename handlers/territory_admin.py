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
    waiting_edit_preset = State()
    waiting_schedule_date = State()
    waiting_schedule_time = State()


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


def _parse_preset_input(raw_text: str) -> tuple[str, float, float, float] | None:
    """Разбирает строку вида 'Название X Z [Радиус]' (поддерживает запятые и точки)."""
    cleaned = raw_text.replace(",", " ").strip()
    parts = cleaned.split()
    if len(parts) < 3:
        return None

    def _is_float(val: str) -> bool:
        try:
            float(val)
            return True
        except ValueError:
            return False

    try:
        if len(parts) >= 4 and _is_float(parts[-1]) and _is_float(parts[-2]) and _is_float(parts[-3]):
            radius = float(parts[-1])
            z = float(parts[-2])
            x = float(parts[-3])
            name = " ".join(parts[:-3]).strip()
        elif _is_float(parts[-1]) and _is_float(parts[-2]):
            radius = 150.0
            z = float(parts[-1])
            x = float(parts[-2])
            name = " ".join(parts[:-2]).strip()
        else:
            return None
    except ValueError:
        return None

    if not name:
        return None
    return name, x, z, max(10.0, radius)


async def _sync_json_after_admin_change(
    db: Database,
    territory_service: TerritoryWarService,
) -> None:
    """Обновляет custom/territory_event.json после изменения координат или режимов в админке."""
    cur = territory_service.current_event
    open_id = (
        int(cur["preset_id"])
        if cur and cur.get("status") in ("prepared", "active")
        else None
    )
    await territory_service.apply_enclosures_state(open_preset_id=open_id)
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

    enclosures_on = (await db.get_setting("tw_enclosures_enabled") or "1") == "1"
    cal_pid_raw = await db.get_setting("tw_calibration_preset_id")
    cal_pid = int(cal_pid_raw) if cal_pid_raw and cal_pid_raw.isdigit() else 0

    presets = await db.get_territory_presets(only_enabled=False)
    owners = await db.get_all_territory_owners()
    owners_by_pid = {
        int(o["preset_id"]): o
        for o in owners
        if o["group_id"] and o["group_name"]
    }

    cal_name = ""
    terr_lines: list[str] = []
    for idx, p in enumerate(presets[:3], start=1):
        pid = int(p["id"])
        st = "🟢" if int(p["enabled"]) == 1 else "🔴"
        own = owners_by_pid.get(pid)
        own_label = f"👑 «{html.escape(str(own['group_name']))}»" if own else "<i>нейтральна</i>"
        cal_tag = " 📐" if cal_pid == pid else ""
        if cal_pid == pid:
            cal_name = str(p["name"])
        terr_lines.append(
            f"  {idx}. {st} <b>{html.escape(str(p['name']))}</b>{cal_tag} "
            f"(<code>{int(p['x'])}, {int(p['z'])}</code>) — {own_label}"
        )
    if not terr_lines:
        terr_lines.append("  <i>Локации не добавлены</i>")

    cur = territory_service.current_event
    sched = await territory_service.get_scheduled_launch()
    if cur and cur.get("status") in ("prepared", "announced", "active", "closing"):
        st_map = {
            "prepared": "📣 Каменный блок снят (ждём рестарт)",
            "announced": "📣 Каменный блок снят (ждём рестарт)",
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
    elif sched:
        dt_lbl = sched["launch_at"].strftime("%d.%m.%Y в %H:%M МСК")
        active_block = (
            f"\n🗓 <b>Запланирован запуск:</b> <b>{html.escape(str(sched['preset_name']))}</b> — "
            f"<code>{dt_lbl}</code> (блок снимется за {prep_min} мин. до старта)\n"
        )
    else:
        active_block = ""

    cal_status_line = (
        f"📐 <b>Тест-разметка + стройка:</b> 🟡 ВКЛ ({html.escape(cal_name)})\n"
        if cal_pid and cal_name
        else "📐 <b>Тест-разметка + стройка:</b> ⚪ ВЫКЛ\n"
    )

    text = (
        f"🚩 <b>УПРАВЛЕНИЕ: БИТВА ЗА ТЕРРИТОРИЮ (3 ЗОНЫ)</b>\n"
        f"{active_block}\n"
        f"• <b>Автозапуск по дням:</b> {'🟢 Включён' if enabled else '🔴 Выключен'}\n"
        f"• <b>Каменный блок на флагштоках:</b> {'🪨 ВКЛ (закрывает основание)' if enclosures_on else '🔓 ВЫКЛ (можно строить/переносить)'}\n"
        f"• {cal_status_line.strip()}\n"
        f"• <b>Дни недели (3 дня):</b> {days_str}\n"
        f"• <b>Снятие блока до рестарта:</b> за <b>{prep_min} мин.</b> (возврат за 10 мин.)\n"
        f"• <b>Буфер дочитки логов после рестарта:</b> <b>{grace_min} мин.</b>\n"
        f"• <b>Множитель ЗП при удержании флага:</b> <b>x{hold_mult}</b>\n"
        f"• <b>Премия победителю (после рестарта):</b> <b>{reward_coins} 🪙</b>\n"
        f"• <b>Постоянный бонус за владение зоной:</b> +{bonus_pct}% ЗП\n"
        f"• <b>Мин. онлайн для автозапуска:</b> {min_online} чел.\n\n"
        f"🗺 <b>Территории и текущие владельцы:</b>\n" + "\n".join(terr_lines)
    )

    rows: list[list[InlineKeyboardButton]] = []
    if cur and cur.get("status") in ("prepared", "announced", "active", "closing"):
        rows.append([InlineKeyboardButton(text="🛑 Остановить битву и вернуть блок", callback_data="tw:stop_now")])
    else:
        rows.append([InlineKeyboardButton(text="🚀 Запланировать / Открыть точку", callback_data="tw:launch_menu")])
        if sched:
            rows.append([InlineKeyboardButton(text="🗑 Отменить запланированный запуск", callback_data="tw:sched_cancel")])

    rows.extend([
        [
            InlineKeyboardButton(
                text="🪨 Каменный блок: ВКЛ" if enclosures_on else "🔓 Каменный блок: ВЫКЛ",
                callback_data="tw:toggle_enclosures",
            ),
            InlineKeyboardButton(
                text="📐 Разметка: ВКЛ" if cal_pid else "📐 Тест-разметка",
                callback_data="tw:cal_menu",
            ),
        ],
        [
            InlineKeyboardButton(
                text="🔴 Выключить авто" if enabled else "🟢 Включить авто",
                callback_data="tw:toggle_enabled",
            ),
            InlineKeyboardButton(text="📍 Локации (до 3)", callback_data="tw:presets"),
        ],
        [
            InlineKeyboardButton(text="📅 Дни недели", callback_data="tw:days"),
            InlineKeyboardButton(text="⏱ Снятие до рестарта", callback_data="tw:set:tw_prep_min"),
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
    await _sync_json_after_admin_change(db, territory_service)
    text, kb = await _render_main_menu(db, territory_service)
    await call.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    await call.answer("Статус автозапуска обновлён")


# ==================== КАМЕННЫЙ БЛОК И ТЕСТ-РАЗМЕТКА ДЛЯ КАЛИБРОВКИ ====================

@router.callback_query(F.data == "tw:toggle_enclosures")
async def cb_tw_toggle_enclosures(
    call: CallbackQuery,
    db: Database,
    settings: Settings,
    territory_service: TerritoryWarService,
) -> None:
    if not await _check_admin(db, settings, call.from_user.id):
        return
    cur_on = (await db.get_setting("tw_enclosures_enabled") or "1") == "1"
    new_val = "0" if cur_on else "1"
    await db.set_setting("tw_enclosures_enabled", new_val)
    await _sync_json_after_admin_change(db, territory_service)

    text, kb = await _render_main_menu(db, territory_service)
    await call.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    msg = (
        "🪨 Каменный блок на флагштоках ВКЛЮЧЁН в JSON (вступит в силу после рестарта)."
        if new_val == "1"
        else "🔓 Каменный блок ОТКЛЮЧЁН (после рестарта можно строить/переносить флагштоки)."
    )
    await call.answer(msg, show_alert=True)


@router.callback_query(F.data == "tw:cal_menu")
async def cb_tw_cal_menu(call: CallbackQuery, db: Database, settings: Settings) -> None:
    if not await _check_admin(db, settings, call.from_user.id):
        return
    presets = await db.get_territory_presets(only_enabled=False)
    cal_pid_raw = await db.get_setting("tw_calibration_preset_id")
    cal_pid = int(cal_pid_raw) if cal_pid_raw and cal_pid_raw.isdigit() else 0

    buttons: list[list[InlineKeyboardButton]] = []
    if cal_pid:
        buttons.append([
            InlineKeyboardButton(text="⚪ Выключить тест-разметку и вернуть каменный блок", callback_data="tw:cal_set:0")
        ])

    for p in presets[:3]:
        pid = int(p["id"])
        mark = "✅ " if cal_pid == pid else "📐 "
        buttons.append([
            InlineKeyboardButton(
                text=f"{mark}{p['name']} ({int(p['x'])}, {int(p['z'])})",
                callback_data=f"tw:cal_set:{pid}",
            )
        ])
    buttons.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="tw:menu")])

    await call.message.edit_text(
        "📐 <b>Калибровка точки: тест-разметка + полный набор стройки</b>\n\n"
        "• Выберите территорию — бот запишет в <code>custom/territory_event.json</code> "
        "разметку <code>TerritoryFlag</code> ровно по координатам из базы и разложит вокруг неё "
        "полный комплект для постройки (кувалда, молоток, лопата, верёвка, проволока, гвозди, 10 брёвен, 32 камня).\n"
        "• После рестарта постройте настоящий флагшток точно на месте разметки, а затем выключите разметку здесь — "
        "после следующего рестарта она исчезнет, а основание флагштока будет закрыто каменным блоком.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
        parse_mode="HTML",
    )
    await call.answer()


@router.callback_query(F.data.startswith("tw:cal_set:"))
async def cb_tw_cal_set(
    call: CallbackQuery,
    db: Database,
    settings: Settings,
    territory_service: TerritoryWarService,
) -> None:
    if not await _check_admin(db, settings, call.from_user.id):
        return
    pid = int(call.data.split(":")[-1])
    await db.set_setting("tw_calibration_preset_id", str(pid))
    await _sync_json_after_admin_change(db, territory_service)

    text, kb = await _render_main_menu(db, territory_service)
    await call.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    if pid > 0:
        await call.answer(
            "📐 Тест-разметка и комплект стройматериалов записаны в JSON! Появятся после ближайшего рестарта.",
            show_alert=True,
        )
    else:
        await call.answer(
            "⚪ Тест-разметка отключена, каменный блок возвращён в JSON.",
            show_alert=True,
        )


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
        "<i>Схема недели: 3 дня — Территории (Пн, Ср, Пт), 2 дня — Опасные зоны (Вт, Чт), 2 дня — Рейд-тайм (Сб, Вс).</i>",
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

# ==================== ПЛАНИРОВАНИЕ ЗАПУСКА ПО ДАТЕ И ВРЕМЕНИ ====================

@router.callback_query(F.data == "tw:sched_cancel")
async def cb_tw_sched_cancel(
    call: CallbackQuery,
    db: Database,
    settings: Settings,
    territory_service: TerritoryWarService,
) -> None:
    if not await _check_admin(db, settings, call.from_user.id):
        return
    await territory_service.clear_scheduled_launch()
    text, kb = await _render_main_menu(db, territory_service)
    await call.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    await call.answer("Запланированный запуск отменён")


@router.callback_query(F.data == "tw:launch_menu")
async def cb_tw_launch_menu(call: CallbackQuery, db: Database, settings: Settings, state: FSMContext) -> None:
    if not await _check_admin(db, settings, call.from_user.id):
        return
    await state.clear()
    presets = await db.get_territory_presets(only_enabled=False)
    if not presets:
        await call.answer("Сначала добавьте хотя бы одну локацию!", show_alert=True)
        return

    buttons: list[list[InlineKeyboardButton]] = [
        [InlineKeyboardButton(text="🔄 Следующая по ротации", callback_data="tw:sched_pick_preset:0")]
    ]
    for p in presets[:3]:
        st = "🟢" if int(p["enabled"]) == 1 else "🔴"
        buttons.append([
            InlineKeyboardButton(
                text=f"{st} {p['name']} ({int(p['x'])}, {int(p['z'])})",
                callback_data=f"tw:sched_pick_preset:{p['id']}",
            )
        ])
    buttons.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="tw:menu")])

    await call.message.edit_text(
        "🚀 <b>Запуск Битвы за территорию — Шаг 1/3: Локация</b>\n\n"
        "Выберите территорию, с которой нужно снять каменный блок к началу события:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
        parse_mode="HTML",
    )
    await call.answer()


@router.callback_query(F.data.startswith("tw:sched_pick_preset:"))
async def cb_tw_sched_pick_preset(
    call: CallbackQuery,
    db: Database,
    settings: Settings,
    state: FSMContext,
) -> None:
    if not await _check_admin(db, settings, call.from_user.id):
        return
    pid = int(call.data.split(":")[-1])
    await state.update_data(sched_preset_id=pid)
    await state.set_state(TerritoryAdminStates.waiting_schedule_date)

    now_msk = datetime.now(MSK_TZ)
    d0 = now_msk.date()
    d1 = d0 + timedelta(days=1)
    d2 = d0 + timedelta(days=2)

    buttons: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(
                text="⚡ Прямо сейчас (к ближайшему рестарту)",
                callback_data=f"tw:start_preset:{pid if pid > 0 else 'auto'}",
            )
        ],
        [
            InlineKeyboardButton(text=f"📅 Сегодня ({d0.strftime('%d.%m')})", callback_data=f"tw:sched_date:{d0.isoformat()}"),
            InlineKeyboardButton(text=f"📅 Завтра ({d1.strftime('%d.%m')})", callback_data=f"tw:sched_date:{d1.isoformat()}"),
        ],
        [
            InlineKeyboardButton(text=f"📅 Послезавтра ({d2.strftime('%d.%m')})", callback_data=f"tw:sched_date:{d2.isoformat()}"),
        ],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="tw:menu")],
    ]

    await call.message.edit_text(
        "📅 <b>Запуск Битвы за территорию — Шаг 2/3: Выбор даты</b>\n\n"
        "Нажмите на кнопку с датой или отправьте дату в чат в формате <code>ДД.ММ.ГГГГ</code> "
        f"(например: <code>{d1.strftime('%d.%m.%Y')}</code>):",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
        parse_mode="HTML",
    )
    await call.answer()


async def _ask_schedule_time_step(
    target: CallbackQuery | Message,
    db: Database,
    state: FSMContext,
    chosen_date_iso: str,
) -> None:
    await state.update_data(sched_date_iso=chosen_date_iso)
    await state.set_state(TerritoryAdminStates.waiting_schedule_time)

    chosen_date = datetime.fromisoformat(chosen_date_iso).date()
    now_msk = datetime.now(MSK_TZ)

    raw_started = await db.get_setting("monitor_server_started_ts")
    raw_deadline = await db.get_setting("monitor_deadline_minutes")
    started_ts = float(raw_started) if raw_started else None
    deadline_min = int(raw_deadline) if raw_deadline and str(raw_deadline).isdigit() else 120
    next_restart = calculate_next_restart_msk(started_ts, deadline_min, now_msk)

    buttons: list[list[InlineKeyboardButton]] = []
    if next_restart and next_restart.date() == chosen_date:
        r_str = next_restart.strftime("%H:%M")
        buttons.append([
            InlineKeyboardButton(text=f"🔄 Ближайший рестарт ({r_str} МСК)", callback_data=f"tw:sched_time:{r_str}")
        ])

    prime_slots = ["16:00", "18:00", "19:00", "20:00", "21:00", "22:00"]
    buttons.append([InlineKeyboardButton(text=f"🕒 {t}", callback_data=f"tw:sched_time:{t}") for t in prime_slots[:3]])
    buttons.append([InlineKeyboardButton(text=f"🕒 {t}", callback_data=f"tw:sched_time:{t}") for t in prime_slots[3:]])
    buttons.append([InlineKeyboardButton(text="❌ Отмена", callback_data="tw:menu")])

    text = (
        f"⏰ <b>Запуск Битвы за территорию — Шаг 3/3: Выбор времени (МСК)</b>\n\n"
        f"Выбранная дата: <b>{chosen_date.strftime('%d.%m.%Y')}</b>\n"
        f"Выберите время старта из кнопок ниже или введите вручную в формате <code>ЧЧ:ММ</code> "
        f"(например: <code>20:30</code>).\n\n"
        f"<i>Важно: чтобы каменный блок исчез в игре, время запуска должно совпадать с рестартом сервера "
        f"(бот автоматически уберёт блок из JSON за 20 мин. до указанного времени).</i>"
    )
    kb = InlineKeyboardMarkup(inline_keyboard=buttons)
    if isinstance(target, CallbackQuery):
        await target.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
        await target.answer()
    else:
        await target.answer(text, reply_markup=kb, parse_mode="HTML")


@router.callback_query(TerritoryAdminStates.waiting_schedule_date, F.data.startswith("tw:sched_date:"))
async def cb_tw_sched_date(call: CallbackQuery, db: Database, settings: Settings, state: FSMContext) -> None:
    if not await _check_admin(db, settings, call.from_user.id):
        return
    date_iso = call.data.split(":", 2)[-1]
    await _ask_schedule_time_step(call, db, state, date_iso)


@router.message(TerritoryAdminStates.waiting_schedule_date)
async def msg_tw_sched_date(message: Message, db: Database, settings: Settings, state: FSMContext) -> None:
    if not message.from_user or not await _check_admin(db, settings, message.from_user.id):
        return
    raw = (message.text or "").strip()
    parsed_date = None
    for fmt in ("%d.%m.%Y", "%d.%m.%y", "%Y-%m-%d"):
        try:
            parsed_date = datetime.strptime(raw, fmt).date()
            break
        except ValueError:
            continue

    if not parsed_date:
        await message.answer(
            "⚠️ Неверный формат даты. Введите дату в формате <code>ДД.ММ.ГГГГ</code>, например <code>30.12.2026</code>:",
            parse_mode="HTML",
        )
        return

    if parsed_date < datetime.now(MSK_TZ).date():
        await message.answer("⚠️ Нельзя выбрать прошедшую дату. Укажите сегодняшнюю или будущую дату:")
        return

    await _ask_schedule_time_step(message, db, state, parsed_date.isoformat())

async def _finalize_schedule_launch(
    target: CallbackQuery | Message,
    db: Database,
    territory_service: TerritoryWarService,
    state: FSMContext,
    time_str: str,
) -> None:
    data = await state.get_data()
    pid = int(data.get("sched_preset_id") or 0)
    date_iso = str(data.get("sched_date_iso") or "")
    if not date_iso:
        await state.clear()
        return

    try:
        hh, mm = [int(x) for x in time_str.strip().split(":")[:2]]
        if not (0 <= hh <= 23 and 0 <= mm <= 59):
            raise ValueError
    except Exception:
        msg = "⚠️ Неверный формат времени. Введите в формате <code>ЧЧ:ММ</code>, например <code>20:00</code>:"
        if isinstance(target, CallbackQuery):
            await target.answer("Неверный формат времени", show_alert=True)
        else:
            await target.answer(msg, parse_mode="HTML")
        return

    d = datetime.fromisoformat(date_iso).date()
    launch_dt = datetime(d.year, d.month, d.day, hh, mm, tzinfo=MSK_TZ)
    now_msk = datetime.now(MSK_TZ)

    if launch_dt <= now_msk:
        msg = "⚠️ Указанное время уже прошло! Выберите время в будущем."
        if isinstance(target, CallbackQuery):
            await target.answer(msg, show_alert=True)
        else:
            await target.answer(msg)
        return

    # Убеждаемся, что пока событие не активно, каменный блок стоит в JSON
    await territory_service.set_scheduled_launch(preset_id=pid, launch_at_msk=launch_dt)
    await territory_service.apply_enclosures_state(open_preset_id=None)
    await state.clear()

    text, kb = await _render_main_menu(db, territory_service)
    confirm_note = (
        f"✅ <b>Запуск запланирован на {launch_dt.strftime('%d.%m.%Y в %H:%M МСК')}!</b>\n"
        f"🪨 Пока событие не активно, основание флагштока закрыто каменным блоком.\n\n"
    )
    if isinstance(target, CallbackQuery):
        await target.message.edit_text(confirm_note + text, reply_markup=kb, parse_mode="HTML")
        await target.answer("Дата и время запуска сохранены!")
    else:
        await target.answer(confirm_note + text, reply_markup=kb, parse_mode="HTML")


@router.callback_query(TerritoryAdminStates.waiting_schedule_time, F.data.startswith("tw:sched_time:"))
async def cb_tw_sched_time(
    call: CallbackQuery,
    db: Database,
    settings: Settings,
    territory_service: TerritoryWarService,
    state: FSMContext,
) -> None:
    if not await _check_admin(db, settings, call.from_user.id):
        return
    time_str = call.data.split(":", 2)[-1]
    await _finalize_schedule_launch(call, db, territory_service, state, time_str)


@router.message(TerritoryAdminStates.waiting_schedule_time)
async def msg_tw_sched_time(
    message: Message,
    db: Database,
    settings: Settings,
    territory_service: TerritoryWarService,
    state: FSMContext,
) -> None:
    if not message.from_user or not await _check_admin(db, settings, message.from_user.id):
        return
    await _finalize_schedule_launch(message, db, territory_service, state, message.text or "")


@router.callback_query(F.data.startswith("tw:start_preset:"))
async def cb_tw_start_preset(
    call: CallbackQuery,
    db: Database,
    settings: Settings,
    territory_service: TerritoryWarService,
    state: FSMContext,
) -> None:
    if not await _check_admin(db, settings, call.from_user.id):
        return
    await state.clear()
    target = call.data.split(":")[-1]
    if target == "auto":
        presets = await db.get_territory_presets(only_enabled=True) or await db.get_territory_presets()
        if not presets:
            await call.answer("Нет доступных локаций", show_alert=True)
            return
        preset_id: int | None = int(random.choice(presets)["id"])
    else:
        preset_id = int(target)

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
        await call.answer("Не удалось подготовить точку (проверьте статус или FTP)", show_alert=True)
        return

    await territory_service.clear_scheduled_launch()
    text, kb = await _render_main_menu(db, territory_service)
    await call.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    await call.answer(f"Каменный блок снят для: {ev['name']}! Старт после рестарта.", show_alert=True)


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
    await call.answer("Битва остановлена, каменный блок возвращён в JSON", show_alert=True)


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

    for p in presets:
        pid = int(p["id"])
        st = "🟢" if int(p["enabled"]) == 1 else "🔴"
        buttons.append([
            InlineKeyboardButton(
                text=f"{st} {p['name']} ({int(p['x'])}, {int(p['z'])}, R={int(p['radius'])})",
                callback_data=f"tw:preset_toggle:{pid}",
            ),
            InlineKeyboardButton(text="✏️", callback_data=f"tw:preset_edit:{pid}"),
            InlineKeyboardButton(text="🗑", callback_data=f"tw:preset_del:{pid}"),
        ])
    buttons.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="tw:menu")])

    limit_note = (
        "\n⚠️ <i>Достигнут лимит 3 территории. Чтобы добавить новую, удалите (🗑) одну из текущих или отредактируйте (✏️) существующую.</i>"
        if len(presets) >= 3
        else ""
    )

    await call.message.edit_text(
        f"📍 <b>Территории для захвата ({len(presets)}/3):</b>\n"
        "• Нажмите на название — включить/выключить в ротации (🟢/🔴).\n"
        "• Нажмите ✏️ — изменить название, координаты X Z и радиус (каменный блок переедет сам).\n"
        "• Нажмите 🗑 — удалить территорию."
        f"{limit_note}",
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
async def cb_tw_preset_del(
    call: CallbackQuery,
    db: Database,
    settings: Settings,
    territory_service: TerritoryWarService,
    state: FSMContext,
) -> None:
    if not await _check_admin(db, settings, call.from_user.id):
        return
    pid = int(call.data.split(":")[-1])
    cal_pid_raw = await db.get_setting("tw_calibration_preset_id")
    if cal_pid_raw and cal_pid_raw.isdigit() and int(cal_pid_raw) == pid:
        await db.set_setting("tw_calibration_preset_id", "0")
    await db.delete_territory_preset(pid)
    await _sync_json_after_admin_change(db, territory_service)
    await cb_tw_presets(call, db, settings, state)


@router.callback_query(F.data.startswith("tw:preset_edit:"))
async def cb_tw_preset_edit(call: CallbackQuery, db: Database, settings: Settings, state: FSMContext) -> None:
    if not await _check_admin(db, settings, call.from_user.id):
        return
    pid = int(call.data.split(":")[-1])
    preset = await db.get_territory_preset(pid)
    if not preset:
        await call.answer("Локация не найдена", show_alert=True)
        return

    await state.set_state(TerritoryAdminStates.waiting_edit_preset)
    await state.update_data(edit_preset_id=pid)
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="tw:presets")]])
    await call.message.edit_text(
        f"✏️ <b>Редактирование территории</b>\n\n"
        f"Текущие данные:\n"
        f"<code>{html.escape(str(preset['name']))} {int(preset['x'])} {int(preset['z'])} {int(preset['radius'])}</code>\n\n"
        f"Отправьте новые данные одним сообщением в формате:\n"
        f"<code>Название X Z Радиус</code>\n\n"
        f"<i>Координаты каменного блока в JSON обновятся автоматически по карте высот.</i>",
        reply_markup=kb,
        parse_mode="HTML",
    )
    await call.answer()


@router.message(TerritoryAdminStates.waiting_edit_preset)
async def msg_tw_preset_edit(
    message: Message,
    db: Database,
    settings: Settings,
    territory_service: TerritoryWarService,
    state: FSMContext,
) -> None:
    if not message.from_user or not await _check_admin(db, settings, message.from_user.id):
        return
    data = await state.get_data()
    pid = int(data.get("edit_preset_id") or 0)
    if not pid:
        await state.clear()
        return

    parsed = _parse_preset_input(message.text or "")
    if not parsed:
        await message.answer(
            "⚠️ Неверный формат. Укажите: <code>Название X Z</code> или <code>Название X Z Радиус</code>",
            parse_mode="HTML",
        )
        return

    name, x, z, radius = parsed
    await db.update_territory_preset(preset_id=pid, name=name, x=x, z=z, radius=radius)
    await _sync_json_after_admin_change(db, territory_service)
    await state.clear()
    await message.answer(
        f"✅ Территория обновлена: <b>«{html.escape(name)}»</b> (<code>X={int(x)}, Z={int(z)}, R={int(radius)}</code>)!\n"
        f"🪨 Координаты каменного блока обновлены в JSON.",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="📍 К списку территорий", callback_data="tw:presets")]]
        ),
        parse_mode="HTML",
    )


@router.callback_query(F.data == "tw:preset_add")
async def cb_tw_preset_add(call: CallbackQuery, db: Database, settings: Settings, state: FSMContext) -> None:
    if not await _check_admin(db, settings, call.from_user.id):
        return
    presets = await db.get_territory_presets(only_enabled=False)
    if len(presets) >= 3:
        await call.answer("Уже добавлено максимум 3 территории! Удалите лишнюю или отредактируйте текущую.", show_alert=True)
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
async def msg_tw_preset_add(
    message: Message,
    db: Database,
    settings: Settings,
    territory_service: TerritoryWarService,
    state: FSMContext,
) -> None:
    if not message.from_user or not await _check_admin(db, settings, message.from_user.id):
        return
    parsed = _parse_preset_input(message.text or "")
    if not parsed:
        await message.answer(
            "⚠️ Неверный формат. Укажите: <code>Название X Z</code> или <code>Название X Z Радиус</code>",
            parse_mode="HTML",
        )
        return

    name, x, z, radius = parsed
    ok, err_msg = await db.add_territory_preset(name=name, x=x, z=z, radius=radius)
    if ok:
        await _sync_json_after_admin_change(db, territory_service)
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
        f"✅ Территория <b>«{html.escape(name)}»</b> (<code>X={int(x)}, Z={int(z)}, R={int(radius)}</code>) добавлена!\n"
        f"🪨 Каменный блок добавлен в JSON для защиты основания флагштока.",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="📍 К списку территорий", callback_data="tw:presets")]]
        ),
        parse_mode="HTML",
    )


# ==================== РЕДАКТИРОВАНИЕ ПАРАМЕТРОВ ====================

SETTING_PROMPTS: dict[str, str] = {
    "tw_prep_min": "За сколько минут до рестарта снимать каменный блок в JSON и анонсировать битву (по умолчанию <code>20</code>):",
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
