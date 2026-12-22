import html
import logging
import random
from datetime import datetime

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from config.settings import Settings
from database.db import Database
from filters.admin import is_user_admin
from keyboards.menus import MenuBtn, admin_menu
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
    days_str = _format_days_label(cfg.get("tw_days", "1,3,5"))
    hours_str = str(cfg.get("tw_hours", "20"))
    ann_min = int(cfg.get("tw_announce_min", 15))
    dur_min = int(cfg.get("tw_duration_min", 60))
    hold_min = int(cfg.get("tw_hold_min", 15))
    reward_coins = int(cfg.get("tw_reward_coins", 10000))
    spawn_crate = int(cfg.get("tw_spawn_crate", 1)) == 1
    bonus_pct = int(cfg.get("tw_bonus_salary_pct", 20))

    owner_row = await db.get_territory_owner()
    owner_text = (
        f"👑 <b>Текущие хозяева:</b> «{html.escape(str(owner_row['group_name']))}» "
        f"({html.escape(str(owner_row['location_name']))})"
        if owner_row and owner_row["group_name"]
        else "👑 <b>Текущие хозяева:</b> <i>нет</i>"
    )

    cur = territory_service.current_event
    if cur and cur.get("status") in ("announced", "active"):
        st_label = "🔥 Идёт сражение" if cur["status"] == "active" else "📣 Анонсирована"
        holder = (
            f" | Флаг: <b>{html.escape(str(cur['holder_group_name']))}</b>"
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
        f"🚩 <b>УПРАВЛЕНИЕ: БИТВА ЗА ТЕРРИТОРИЮ</b>\n"
        f"{active_block}\n"
        f"• <b>Автозапуск:</b> {'🟢 Включён' if enabled else '🔴 Выключен'}\n"
        f"• <b>Дни недели:</b> {days_str}\n"
        f"• <b>Часы старта (МСК):</b> {hours_str}\n"
        f"• <b>Анонс / Битва / Удержание:</b> {ann_min} / {dur_min} / <b>{hold_min} мин.</b>\n"
        f"• <b>Награда монетами:</b> <b>{reward_coins} 🪙</b>\n"
        f"• <b>Ящик с лутом:</b> {'📦 Да' if spawn_crate else '❌ Нет'}\n"
        f"• <b>Бонус зарплаты хозяевам:</b> +{bonus_pct}%\n\n"
        f"{owner_text}"
    )

    rows: list[list[InlineKeyboardButton]] = []
    if cur and cur.get("status") in ("announced", "active"):
        rows.append([InlineKeyboardButton(text="🛑 Остановить текущую битву", callback_data="tw:stop_now")])
    else:
        rows.append([InlineKeyboardButton(text="🚀 Запустить битву (выбор зоны)", callback_data="tw:launch_menu")])

    rows.extend([
        [
            InlineKeyboardButton(
                text="🔴 Выключить авто" if enabled else "🟢 Включить авто",
                callback_data="tw:toggle_enabled",
            ),
            InlineKeyboardButton(text="📍 Локации (+/-)", callback_data="tw:presets"),
        ],
        [
            InlineKeyboardButton(text="📅 Дни недели", callback_data="tw:days"),
            InlineKeyboardButton(text="🕒 Часы (МСК)", callback_data="tw:set:tw_hours"),
        ],
        [
            InlineKeyboardButton(text="⏳ Удержание (мин)", callback_data="tw:set:tw_hold_min"),
            InlineKeyboardButton(text="⏱ Длительность (мин)", callback_data="tw:set:tw_duration_min"),
        ],
        [
            InlineKeyboardButton(text="📣 Анонс (мин)", callback_data="tw:set:tw_announce_min"),
            InlineKeyboardButton(text="💰 Награда (монеты)", callback_data="tw:set:tw_reward_coins"),
        ],
        [
            InlineKeyboardButton(
                text="📦 Ящик лута: ВКЛ" if spawn_crate else "📦 Ящик лута: ВЫКЛ",
                callback_data="tw:toggle_crate",
            ),
            InlineKeyboardButton(text="🎁 Состав ящика", callback_data="tw:set:tw_crate_items"),
        ],
        [
            InlineKeyboardButton(text="📈 Бонус ЗП (%)", callback_data="tw:set:tw_bonus_salary_pct"),
            InlineKeyboardButton(text="👥 Мин. онлайн", callback_data="tw:set:tw_min_online"),
        ],
        [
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


@router.callback_query(F.data == "tw:toggle_crate")
async def cb_tw_toggle_crate(
    call: CallbackQuery,
    db: Database,
    settings: Settings,
    territory_service: TerritoryWarService,
) -> None:
    if not await _check_admin(db, settings, call.from_user.id):
        return
    cfg = await db.get_territory_config()
    new_val = "0" if int(cfg.get("tw_spawn_crate", 1)) == 1 else "1"
    await db.set_setting("tw_spawn_crate", new_val)
    text, kb = await _render_main_menu(db, territory_service)
    await call.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    await call.answer("Настройка ящика с лутом обновлена")

# ==================== ВЫБОР ДНЕЙ НЕДЕЛИ (ПН-ВС) ====================

@router.callback_query(F.data == "tw:days")
async def cb_tw_days(call: CallbackQuery, db: Database, settings: Settings) -> None:
    if not await _check_admin(db, settings, call.from_user.id):
        return
    cfg = await db.get_territory_config()
    active_days = {
        int(d.strip())
        for d in str(cfg.get("tw_days", "")).split(",")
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
        "<i>Рекомендуется чередовать с днями Опасных зон (например, Вт, Чт, Сб).</i>",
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
        for d in str(cfg.get("tw_days", "")).split(",")
        if d.strip().isdigit() and 0 <= int(d.strip()) <= 6
    }
    if day_idx in active_days:
        active_days.remove(day_idx)
    else:
        active_days.add(day_idx)
    await db.set_setting("tw_days", ",".join(str(d) for d in sorted(active_days)))
    await cb_tw_days(call, db, settings)


# ==================== РУЧНОЙ ЗАПУСК С ВЫБОРОМ ЛОКАЦИИ ====================

@router.callback_query(F.data == "tw:launch_menu")
async def cb_tw_launch_menu(call: CallbackQuery, db: Database, settings: Settings) -> None:
    if not await _check_admin(db, settings, call.from_user.id):
        return
    presets = await db.get_territory_presets(only_enabled=False)
    if not presets:
        await call.answer("Сначала добавьте хотя бы одну локацию!", show_alert=True)
        return

    buttons: list[list[InlineKeyboardButton]] = [
        [InlineKeyboardButton(text="🎲 Случайная локация (по настройкам)", callback_data="tw:start_preset:random")]
    ]
    for p in presets:
        st = "🟢" if int(p["enabled"]) == 1 else "🔴"
        buttons.append([
            InlineKeyboardButton(
                text=f"{st} {p['name']} ({int(p['x'])}, {int(p['z'])})",
                callback_data=f"tw:start_preset:{p['id']}",
            )
        ])
    buttons.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="tw:menu")])

    await call.message.edit_text(
        "🚀 <b>Выберите локацию для запуска Битвы за территорию:</b>\n"
        "<i>После выбора бот запишет флагшток в JSON арены и опубликует анонс в топик.</i>",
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
    if target == "random":
        presets = await db.get_territory_presets(only_enabled=True) or await db.get_territory_presets()
        if not presets:
            await call.answer("Нет доступных локаций", show_alert=True)
            return
        preset_id = int(random.choice(presets)["id"])
    else:
        preset_id = int(target)

    ev = await territory_service.launch_event(preset_id=preset_id)
    if not ev:
        await call.answer("Не удалось запустить битву", show_alert=True)
        return

    target_chat = getattr(settings, "hotzone_chat_id", None) or getattr(settings, "raid_chat_id", None)
    target_thread = (
        getattr(settings, "hotzone_thread_id", None)
        if getattr(settings, "hotzone_chat_id", None)
        else getattr(settings, "raid_thread_id", None)
    )

    if target_chat:
        if ev["status"] == "active":
            msg_text = (
                f"🔥 <b>БИТВА ЗА ТЕРРИТОРИЮ НАЧАЛАСЬ!</b>\n\n"
                f"📍 <b>Точка:</b> {html.escape(str(ev['name']))} (<code>X={int(ev['x'])}, Z={int(ev['z'])}</code>)\n"
                f"🚩 <b>Задача:</b> поднять флаг на флагштоке и удержать его <b>{int(ev['hold_required_min'])} мин.</b>\n"
                f"💰 <b>Награда:</b> <b>{int(ev['reward_coins'])} 🪙</b> + статус Хозяев территории"
            )
        else:
            start_hhmm = datetime.fromisoformat(ev["starts_at"]).strftime("%H:%M")
            msg_text = (
                f"📣 <b>АНОНС: БИТВА ЗА ТЕРРИТОРИЮ!</b>\n\n"
                f"📍 <b>Локация:</b> {html.escape(str(ev['name']))}\n"
                f"🧭 <b>Координаты флагштока:</b> <code>X={int(ev['x'])}, Z={int(ev['z'])}</code>\n"
                f"🕒 <b>Старт сражения:</b> в <b>{start_hhmm} МСК</b>\n"
                f"🚩 <b>Условие победы:</b> удержать флаг <b>{int(ev['hold_required_min'])} мин.</b>\n"
                f"💰 <b>Призовой фонд:</b> <b>{int(ev['reward_coins'])} 🪙</b>"
            )
        try:
            await call.bot.send_message(
                chat_id=target_chat,
                message_thread_id=target_thread or None,
                text=msg_text,
                parse_mode="HTML",
            )
        except Exception as err:
            logger.warning("[TERRITORY] Не удалось отправить анонс при ручном запуске: %s", err)

    text, kb = await _render_main_menu(db, territory_service)
    await call.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    await call.answer(f"Битва запущена: {ev['name']}!", show_alert=True)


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
    await call.answer("Битва остановлена, JSON арены очищен", show_alert=True)


# ==================== УПРАВЛЕНИЕ ЛОКАЦИЯМИ (+/-) ====================

@router.callback_query(F.data == "tw:presets")
async def cb_tw_presets(call: CallbackQuery, db: Database, settings: Settings, state: FSMContext) -> None:
    if not await _check_admin(db, settings, call.from_user.id):
        return
    await state.clear()
    presets = await db.get_territory_presets(only_enabled=False)

    buttons: list[list[InlineKeyboardButton]] = [
        [InlineKeyboardButton(text="➕ Добавить новую локацию", callback_data="tw:preset_add")]
    ]
    for p in presets:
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
        "📍 <b>Локации для Битвы за территорию:</b>\n"
        "• Нажмите на название, чтобы включить/выключить зону для автозапуска (🟢/🔴).\n"
        "• Нажмите 🗑, чтобы удалить локацию.",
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
    await state.set_state(TerritoryAdminStates.waiting_new_preset)
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="tw:presets")]])
    await call.message.edit_text(
        "➕ <b>Добавление новой локации захвата</b>\n\n"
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

    await db.add_territory_preset(name=name, x=x, z=z, radius=radius)
    await state.clear()
    await message.answer(
        f"✅ Локация <b>«{html.escape(name)}»</b> (<code>X={int(x)}, Z={int(z)}, R={int(radius)}</code>) добавлена!",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="📍 К списку локаций", callback_data="tw:presets")]]
        ),
        parse_mode="HTML",
    )


# ==================== РЕДАКТИРОВАНИЕ ПАРАМЕТРОВ ====================

SETTING_PROMPTS: dict[str, str] = {
    "tw_hours": "Введите часы запуска по МСК через запятую (0–23), например: <code>19,21</code>",
    "tw_hold_min": "Введите время непрерывного удержания флага для победы (в минутах), например: <code>15</code>",
    "tw_duration_min": "Введите общую длительность битвы (в минутах), например: <code>60</code>",
    "tw_announce_min": "За сколько минут до старта публиковать анонс и спавнить арену (0 — сразу), например: <code>15</code>",
    "tw_reward_coins": "Введите призовой фонд в монетах (делится поровну между участниками клана), например: <code>10000</code>",
    "tw_crate_items": (
        "Введите состав ящика через запятую (<code>Класснейм:Кол-во</code>), например:\n"
        "<code>SeaChest:1,NailBox:2,Plastic_Explosive:2,M4A1:1</code>"
    ),
    "tw_bonus_salary_pct": "Введите бонус к зарплате за онлайн для клана-владельца (в %), например: <code>20</code>",
    "tw_min_online": "Введите минимальный онлайн сервера для автозапуска (0 — без ограничений), например: <code>5</code>",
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

    if key == "tw_hours":
        hours = sorted({
            int(p.strip())
            for p in raw.split(",")
            if p.strip().isdigit() and 0 <= int(p.strip()) <= 23
        })
        if not hours:
            await message.answer("⚠️ Укажите корректные часы от 0 до 23 через запятую.")
            return
        await db.set_setting(key, ",".join(str(h) for h in hours))
    elif key == "tw_crate_items":
        await db.set_setting(key, raw)
    else:
        if not raw.isdigit():
            await message.answer("⚠️ Введите целое положительное число.")
            return
        await db.set_setting(key, str(int(raw)))

    await state.clear()
    text, kb = await _render_main_menu(db, territory_service)
    await message.answer(f"✅ Настройка сохранена!\n\n{text}", reply_markup=kb, parse_mode="HTML")
