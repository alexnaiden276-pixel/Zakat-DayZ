import contextlib
import html
import re

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from keyboards.menus import MenuBtn
from services.achievements_service import METRIC_LABELS

router = Router()


class AchAdminStates(StatesGroup):
    wait_mult = State()
    wait_edit_val = State()
    create_metric = State()
    create_target = State()
    create_reward = State()
    create_title = State()
    create_desc = State()
    wait_player_nick = State()


def _is_admin(user_id: int, settings) -> bool:
    return user_id in settings.admin_ids


async def _render_ach_admin_main(target: Message | CallbackQuery, db) -> None:
    eco = await db.get_economy_config()
    enabled = int(eco.get("eco_ach_enabled", 1)) == 1
    announce = int(eco.get("eco_ach_announce_enabled", 1)) == 1
    mult_pct = int(eco.get("eco_ach_reward_mult", 100))
    stats = await db.get_achievements_stats()

    text = (
        "🏆 <b>Управление достижениями и статистикой</b>\n\n"
        f"• 🛡 <b>Статус системы:</b> {'🟢 Включена' if enabled else '🔴 Отключена'}\n"
        f"• 📢 <b>Рапорты в Разведсводку:</b> {'🟢 Вкл' if announce else '🔴 Выкл'}\n"
        f"• 💰 <b>Множитель наград:</b> <code>x{mult_pct / 100:g}</code> (<code>{mult_pct}%</code>)\n"
        f"• 📊 <b>Ачивок активно:</b> <code>{stats['active']}/{stats['total']}</code> | "
        f"<b>Получено игроками:</b> <code>{stats['unlocked_total']}</code>\n\n"
        "<i>Нажмите на параметр или раздел ниже для настройки:</i>"
    )

    markup = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(
                text=f"🏆 Система: {'ВКЛ 🟢' if enabled else 'ВЫКЛ 🔴'}",
                callback_data="achadm:toggle:eco_ach_enabled",
            ),
            InlineKeyboardButton(
                text=f"📢 Разведсводка: {'ВКЛ 🟢' if announce else 'ВЫКЛ 🔴'}",
                callback_data="achadm:toggle:eco_ach_announce_enabled",
            ),
        ],
        [
            InlineKeyboardButton(
                text=f"💰 Множитель наград (x{mult_pct / 100:g})",
                callback_data="achadm:mult",
            ),
        ],
        [
            InlineKeyboardButton(text="📋 Список и настройка ачивок", callback_data="achadm:list:all:0"),
        ],
        [
            InlineKeyboardButton(text="➕ Создать ачивку", callback_data="achadm:create"),
            InlineKeyboardButton(text="👤 Выдать / Сбросить игроку", callback_data="achadm:player"),
        ],
        [
            InlineKeyboardButton(text="⬅️ В админ-панель", callback_data="adm:menu"),
        ],
    ])

    if isinstance(target, Message):
        await target.answer(text, reply_markup=markup, parse_mode="HTML")
    else:
        with contextlib.suppress(TelegramBadRequest):
            await target.message.edit_text(text, reply_markup=markup, parse_mode="HTML")


@router.message(F.text == MenuBtn.ADMIN_ACHIEVEMENTS)
async def ach_admin_menu_msg(message: Message, db, settings, state: FSMContext):
    if not _is_admin(message.from_user.id, settings):
        return
    await state.set_state(None)
    await _render_ach_admin_main(message, db)


@router.callback_query(F.data == "achadm:menu")
async def ach_admin_menu(callback: CallbackQuery, db, settings, state: FSMContext):
    if not _is_admin(callback.from_user.id, settings):
        return
    await state.set_state(None)
    await _render_ach_admin_main(callback, db)
    await callback.answer()


@router.callback_query(F.data.startswith("achadm:toggle:"))
async def ach_admin_toggle(callback: CallbackQuery, db, settings):
    if not _is_admin(callback.from_user.id, settings):
        return
    key = callback.data.split(":", 2)[2]
    if key not in ("eco_ach_enabled", "eco_ach_announce_enabled"):
        return

    eco = await db.get_economy_config()
    new_val = 0 if int(eco.get(key, 1)) == 1 else 1
    await db.update_economy_setting(key, new_val)

    await _render_ach_admin_main(callback, db)
    await callback.answer("✅ Настройка обновлена")


@router.callback_query(F.data == "achadm:mult")
async def ach_admin_mult_start(callback: CallbackQuery, settings, state: FSMContext):
    if not _is_admin(callback.from_user.id, settings):
        return
    await state.set_state(AchAdminStates.wait_mult)
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="x1.0 (100%)", callback_data="achadm:mult_set:100"),
            InlineKeyboardButton(text="x1.5 (150%)", callback_data="achadm:mult_set:150"),
            InlineKeyboardButton(text="x2.0 (200%)", callback_data="achadm:mult_set:200"),
        ],
        [
            InlineKeyboardButton(text="⬅️ Назад", callback_data="achadm:menu"),
        ],
    ])
    await callback.message.edit_text(
        "💰 <b>Множитель наград за достижения</b>\n\n"
        "Выберите пресет или введите значение в процентах (например: <code>100</code> = x1.0, <code>200</code> = x2.0)\n"
        "или <code>/cancel</code> для отмены:",
        reply_markup=markup,
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(AchAdminStates.wait_mult, F.data.startswith("achadm:mult_set:"))
async def ach_admin_mult_preset(callback: CallbackQuery, db, settings, state: FSMContext):
    if not _is_admin(callback.from_user.id, settings):
        return
    val = int(callback.data.split(":", 2)[2])
    await db.update_economy_setting("eco_ach_reward_mult", val)
    await state.set_state(None)
    await _render_ach_admin_main(callback, db)
    await callback.answer("✅ Множитель обновлён")


@router.message(AchAdminStates.wait_mult)
async def ach_admin_mult_save(message: Message, db, settings, state: FSMContext):
    if not _is_admin(message.from_user.id, settings):
        await state.set_state(None)
        return
    raw = (message.text or "").strip()
    if raw.lower() == "/cancel":
        await state.set_state(None)
        await _render_ach_admin_main(message, db)
        return

    if not raw.isdigit() or not (0 <= int(raw) <= 1000):
        await message.answer("❌ Введите целое число от 0 до 1000 (например, <code>150</code> для x1.5):", parse_mode="HTML")
        return

    await db.update_economy_setting("eco_ach_reward_mult", int(raw))
    await state.set_state(None)
    await _render_ach_admin_main(message, db)
# ==================== СПИСОК И РЕДАКТИРОВАНИЕ АЧИВОК ====================

@router.callback_query(F.data.startswith("achadm:list:"))
async def ach_admin_list(callback: CallbackQuery, db, settings):
    if not _is_admin(callback.from_user.id, settings):
        return
    _, _, cat, page_str = callback.data.split(":", 3)
    page = int(page_str)
    per_page = 8

    rows = await db.get_all_achievements(category=cat, only_enabled=False)
    total_pages = max(1, (len(rows) + per_page - 1) // per_page)
    page = max(0, min(page, total_pages - 1))
    chunk = rows[page * per_page : (page + 1) * per_page]

    kb: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(text="Все", callback_data="achadm:list:all:0"),
            InlineKeyboardButton(text="⚔️ PvP", callback_data="achadm:list:pvp:0"),
            InlineKeyboardButton(text="☢️ Зоны", callback_data="achadm:list:hotzone:0"),
        ],
        [
            InlineKeyboardButton(text="⏱ Онлайн", callback_data="achadm:list:online:0"),
            InlineKeyboardButton(text="🛒 Магазин", callback_data="achadm:list:economy:0"),
            InlineKeyboardButton(text="🎯 Bounty", callback_data="achadm:list:bounty:0"),
        ],
    ]

    for r in chunk:
        st = "🟢" if int(r["is_enabled"]) == 1 else "🔴"
        btn_text = f"{st} {r['icon']} {r['title']} ({r['target_value']} → {r['reward_coins']}🪙)"
        kb.append([InlineKeyboardButton(text=btn_text[:60], callback_data=f"achadm:card:{r['id']}")])

    nav: list[InlineKeyboardButton] = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="⬅️ Пред.", callback_data=f"achadm:list:{cat}:{page - 1}"))
    if page + 1 < total_pages:
        nav.append(InlineKeyboardButton(text="След. ➡️", callback_data=f"achadm:list:{cat}:{page + 1}"))
    if nav:
        kb.append(nav)

    kb.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="achadm:menu")])

    with contextlib.suppress(TelegramBadRequest):
        await callback.message.edit_text(
            f"📋 <b>Настройка достижений</b> (фильтр: <code>{html.escape(cat)}</code>, стр. {page + 1}/{total_pages})\n"
            "Нажмите на ачивку ниже для редактирования:",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=kb),
            parse_mode="HTML",
        )
    await callback.answer()


@router.callback_query(F.data.startswith("achadm:card:"))
async def ach_admin_card(callback: CallbackQuery, db, settings, state: FSMContext):
    if not _is_admin(callback.from_user.id, settings):
        return
    await state.set_state(None)
    ach_id = int(callback.data.split(":", 2)[2])
    ach = await db.get_achievement_by_id(ach_id)
    if not ach:
        await callback.answer("❌ Ачивка не найдена.", show_alert=True)
        return

    enabled = int(ach["is_enabled"]) == 1
    metric_name = METRIC_LABELS.get(str(ach["metric"]), str(ach["metric"]))
    text = (
        f"{html.escape(str(ach['icon']))} <b>{html.escape(str(ach['title']))}</b>\n\n"
        f"• <b>Статус:</b> {'🟢 Активна' if enabled else '🔴 Скрыта'}\n"
        f"• <b>Метрика:</b> {html.escape(metric_name)}\n"
        f"• <b>Порог цели:</b> <code>{ach['target_value']}</code>\n"
        f"• <b>Базовая награда:</b> <code>{ach['reward_coins']} 🪙</code>\n"
        f"• <b>Описание:</b> <i>{html.escape(str(ach['description']))}</i>"
    )
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="✏️ Название", callback_data=f"achadm:edit:{ach_id}:title"),
            InlineKeyboardButton(text="📝 Описание", callback_data=f"achadm:edit:{ach_id}:description"),
        ],
        [
            InlineKeyboardButton(text="🎯 Порог цели", callback_data=f"achadm:edit:{ach_id}:target_value"),
            InlineKeyboardButton(text="💰 Награда", callback_data=f"achadm:edit:{ach_id}:reward_coins"),
        ],
        [
            InlineKeyboardButton(
                text="🔴 Выключить" if enabled else "🟢 Включить",
                callback_data=f"achadm:switch:{ach_id}",
            ),
            InlineKeyboardButton(text="🗑 Удалить", callback_data=f"achadm:del:{ach_id}"),
        ],
        [InlineKeyboardButton(text="⬅️ К списку", callback_data="achadm:list:all:0")],
    ])
    with contextlib.suppress(TelegramBadRequest):
        await callback.message.edit_text(text, reply_markup=markup, parse_mode="HTML")
    await callback.answer()


@router.callback_query(F.data.startswith("achadm:switch:"))
async def ach_admin_switch(callback: CallbackQuery, db, settings, state: FSMContext):
    if not _is_admin(callback.from_user.id, settings):
        return
    ach_id = int(callback.data.split(":", 2)[2])
    ach = await db.get_achievement_by_id(ach_id)
    if ach:
        await db.update_achievement_field(ach_id, "is_enabled", 0 if int(ach["is_enabled"]) == 1 else 1)
    callback.data = f"achadm:card:{ach_id}"
    await ach_admin_card(callback, db, settings, state)


@router.callback_query(F.data.startswith("achadm:del:"))
async def ach_admin_delete(callback: CallbackQuery, db, settings):
    if not _is_admin(callback.from_user.id, settings):
        return
    ach_id = int(callback.data.split(":", 2)[2])
    await db.delete_achievement(ach_id)
    await callback.answer("🗑 Ачивка удалена!", show_alert=True)
    callback.data = "achadm:list:all:0"
    await ach_admin_list(callback, db, settings)


@router.callback_query(F.data.startswith("achadm:edit:"))
async def ach_admin_edit_start(callback: CallbackQuery, settings, state: FSMContext):
    if not _is_admin(callback.from_user.id, settings):
        return
    _, _, ach_id_str, field = callback.data.split(":", 3)
    await state.update_data(edit_ach_id=int(ach_id_str), edit_field=field)
    await state.set_state(AchAdminStates.wait_edit_val)

    prompts = {
        "title": "Введите <b>новое название</b> ачивки:",
        "description": "Введите <b>новое описание</b> ачивки:",
        "target_value": "Введите <b>новое целевое значение</b> (целое число > 0):",
        "reward_coins": "Введите <b>новую награду</b> в монетах (целое число >= 0):",
    }
    await callback.message.edit_text(
        f"✏️ {prompts.get(field, 'Введите новое значение:')}\n(или <code>/cancel</code> для отмены)",
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(AchAdminStates.wait_edit_val)
async def ach_admin_edit_save(message: Message, db, settings, state: FSMContext):
    if not _is_admin(message.from_user.id, settings):
        await state.set_state(None)
        return
    data = await state.get_data()
    ach_id = int(data["edit_ach_id"])
    field = str(data["edit_field"])
    raw = (message.text or "").strip()

    if raw.lower() == "/cancel":
        await state.set_state(None)
        await message.answer(
            "Редактирование отменено.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="⬅️ К карточке", callback_data=f"achadm:card:{ach_id}")]
            ]),
        )
        return

    if field in ("target_value", "reward_coins"):
        if not raw.isdigit():
            await message.answer("❌ Нужно ввести целое число:")
            return
        val: int | str = int(raw)
        if field == "target_value" and val <= 0:
            await message.answer("❌ Порог цели должен быть больше 0:")
            return
    else:
        if not raw or len(raw) > 200:
            await message.answer("❌ Текст должен быть от 1 до 200 символов:")
            return
        val = raw

    await db.update_achievement_field(ach_id, field, val)
    await state.set_state(None)
    await message.answer(
        "✅ Изменения сохранены.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="⬅️ Открыть ачивку", callback_data=f"achadm:card:{ach_id}")]
        ]),
    )
# ==================== МАСТЕР СОЗДАНИЯ НОВОЙ АЧИВКИ ====================

@router.callback_query(F.data == "achadm:create")
async def ach_create_step1(callback: CallbackQuery, settings, state: FSMContext):
    if not _is_admin(callback.from_user.id, settings):
        return
    await state.set_state(AchAdminStates.create_metric)
    kb = [
        [InlineKeyboardButton(text=label, callback_data=f"achadm:newm:{m}")]
        for m, label in METRIC_LABELS.items()
    ]
    kb.append([InlineKeyboardButton(text="❌ Отмена", callback_data="achadm:menu")])
    await callback.message.edit_text(
        "➕ <b>Создание новой ачивки (Шаг 1/5)</b>\n\nВыберите событие/метрику для подсчёта:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=kb),
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(AchAdminStates.create_metric, F.data.startswith("achadm:newm:"))
async def ach_create_step2(callback: CallbackQuery, settings, state: FSMContext):
    if not _is_admin(callback.from_user.id, settings):
        return
    metric = callback.data.split(":", 2)[2]
    cat_map = {
        "kills": "pvp",
        "max_kill_distance": "pvp",
        "best_killstreak": "pvp",
        "hotzone_kills": "hotzone",
        "online_minutes": "online",
        "orders_count": "economy",
        "bounties_completed": "bounty",
    }
    await state.update_data(new_metric=metric, new_category=cat_map.get(metric, "pvp"))
    await state.set_state(AchAdminStates.create_target)
    await callback.message.edit_text(
        "➕ <b>Шаг 2/5:</b> Введите <b>целевое число</b> для выполнения (например: <code>50</code>)\n"
        "или <code>/cancel</code> для отмены:",
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(AchAdminStates.create_target)
async def ach_create_step3(message: Message, db, settings, state: FSMContext):
    if not _is_admin(message.from_user.id, settings):
        await state.set_state(None)
        return
    raw = (message.text or "").strip()
    if raw.lower() == "/cancel":
        await state.set_state(None)
        await _render_ach_admin_main(message, db)
        return
    if not raw.isdigit() or int(raw) <= 0:
        await message.answer("❌ Введите положительное целое число:")
        return
    await state.update_data(new_target=int(raw))
    await state.set_state(AchAdminStates.create_reward)
    await message.answer(
        "➕ <b>Шаг 3/5:</b> Введите <b>награду в монетах</b> (или <code>0</code> без награды):",
        parse_mode="HTML",
    )


@router.message(AchAdminStates.create_reward)
async def ach_create_step4(message: Message, db, settings, state: FSMContext):
    if not _is_admin(message.from_user.id, settings):
        await state.set_state(None)
        return
    raw = (message.text or "").strip()
    if raw.lower() == "/cancel":
        await state.set_state(None)
        await _render_ach_admin_main(message, db)
        return
    if not raw.isdigit():
        await message.answer("❌ Введите целое число >= 0:")
        return
    await state.update_data(new_reward=int(raw))
    await state.set_state(AchAdminStates.create_title)
    await message.answer(
        "➕ <b>Шаг 4/5:</b> Введите <b>название ачивки</b> (например: <code>Король СЗ</code>):",
        parse_mode="HTML",
    )


@router.message(AchAdminStates.create_title)
async def ach_create_step5(message: Message, db, settings, state: FSMContext):
    if not _is_admin(message.from_user.id, settings):
        await state.set_state(None)
        return
    title = (message.text or "").strip()
    if title.lower() == "/cancel":
        await state.set_state(None)
        await _render_ach_admin_main(message, db)
        return
    if not title or len(title) > 80:
        await message.answer("❌ Название должно быть от 1 до 80 символов:")
        return
    await state.update_data(new_title=title)
    await state.set_state(AchAdminStates.create_desc)
    await message.answer(
        "➕ <b>Шаг 5/5:</b> Введите <b>короткое описание</b> условия:",
        parse_mode="HTML",
    )


@router.message(AchAdminStates.create_desc)
async def ach_create_finish(message: Message, db, settings, state: FSMContext):
    if not _is_admin(message.from_user.id, settings):
        await state.set_state(None)
        return
    raw = (message.text or "").strip()
    if raw.lower() == "/cancel":
        await state.set_state(None)
        await _render_ach_admin_main(message, db)
        return

    desc = raw[:200]
    data = await state.get_data()
    slug_part = re.sub(r"[^a-z0-9]+", "_", str(data["new_metric"]).lower()).strip("_")
    code = f"custom_{slug_part}_{data['new_target']}_{int(message.message_id)}"

    ach_id = await db.create_achievement(
        code=code,
        category=data["new_category"],
        icon="🏆",
        title=data["new_title"],
        description=desc,
        metric=data["new_metric"],
        target_value=int(data["new_target"]),
        reward_coins=int(data["new_reward"]),
    )
    await state.set_state(None)
    await message.answer(
        f"✅ Новая ачивка <b>«{html.escape(data['new_title'])}»</b> успешно создана!",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="⚙️ Открыть карточку ачивки", callback_data=f"achadm:card:{ach_id}")],
            [InlineKeyboardButton(text="⬅️ В меню ачивок", callback_data="achadm:menu")],
        ]),
        parse_mode="HTML",
    )
# ==================== РУЧНАЯ ВЫДАЧА / СБРОС ПРОГРЕССА ИГРОКА ====================

@router.callback_query(F.data == "achadm:player")
async def ach_player_search_start(callback: CallbackQuery, settings, state: FSMContext):
    if not _is_admin(callback.from_user.id, settings):
        return
    await state.set_state(AchAdminStates.wait_player_nick)
    await callback.message.edit_text(
        "👤 <b>Управление достижениями игрока</b>\n\n"
        "Введите <b>точный игровой ник</b> игрока (или <code>/cancel</code>):",
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(AchAdminStates.wait_player_nick)
async def ach_player_search_result(message: Message, db, settings, state: FSMContext):
    if not _is_admin(message.from_user.id, settings):
        await state.set_state(None)
        return
    nick = (message.text or "").strip()
    if nick.lower() == "/cancel":
        await state.set_state(None)
        await _render_ach_admin_main(message, db)
        return

    user = await db.get_user_by_nick(nick)
    if not user:
        await message.answer("❌ Игрок с таким ником не найден. Попробуйте ещё раз:")
        return

    await state.set_state(None)
    uid = int(user["id"])
    unlocked = await db.get_user_unlocked_ids(uid)
    all_ach = await db.get_all_achievements(only_enabled=False)

    kb: list[list[InlineKeyboardButton]] = []
    for a in all_ach[:20]:
        aid = int(a["id"])
        has = aid in unlocked
        mark = "✅" if has else "➕ Выдать:"
        kb.append([InlineKeyboardButton(
            text=f"{mark} {a['icon']} {a['title']}",
            callback_data=f"achadm:pgrant:{uid}:{aid}",
        )])
    kb.append([InlineKeyboardButton(text="🗑 Сбросить все ачивки игрока", callback_data=f"achadm:preset:{uid}")])
    kb.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="achadm:menu")])

    await message.answer(
        f"👤 <b>Игрок:</b> <code>{html.escape(str(user['game_nick']))}</code>\n"
        f"🏆 Открыто достижений: <b>{len(unlocked)}/{len(all_ach)}</b>\n\n"
        "Нажмите на ачивку, чтобы выдать её вручную (с начислением награды):",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=kb),
        parse_mode="HTML",
    )


@router.callback_query(F.data.startswith("achadm:pgrant:"))
async def ach_player_grant(callback: CallbackQuery, db, settings):
    if not _is_admin(callback.from_user.id, settings):
        return
    _, _, uid_s, aid_s = callback.data.split(":", 3)
    uid, aid = int(uid_s), int(aid_s)
    ach = await db.get_achievement_by_id(aid)
    if not ach:
        await callback.answer("❌ Ачивка не найдена.", show_alert=True)
        return
    ok = await db.grant_achievement_manual(uid, aid, reward_coins=int(ach["reward_coins"] or 0))
    if ok:
        await callback.answer(f"✅ Выдано: {ach['title']} (+{ach['reward_coins']} 🪙)", show_alert=True)
    else:
        await callback.answer("ℹ️ У игрока уже есть это достижение.", show_alert=True)


@router.callback_query(F.data.startswith("achadm:preset:"))
async def ach_player_reset(callback: CallbackQuery, db, settings):
    if not _is_admin(callback.from_user.id, settings):
        return
    uid = int(callback.data.split(":", 2)[2])
    cnt = await db.revoke_user_achievements(uid)
    await callback.answer(f"🗑 Сброшено достижений: {cnt}", show_alert=True)

