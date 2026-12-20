
import html
import re

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from filters.admin import IsAdmin
from utils.ui import cancel_kb, safe_render_menu

router = Router(name="hunting_admin")
router.message.filter(IsAdmin())
router.callback_query.filter(IsAdmin())

ANIMAL_CLASS_RE = re.compile(r"^Animal_[A-Za-z0-9_]+$")


class AdminHunting(StatesGroup):
    add_classname = State()
    add_display_name = State()
    add_reward = State()
    edit_reward = State()


async def _render_hunting_menu(event: Message | CallbackQuery, db) -> None:
    animals = await db.get_hunting_animals()
    rows: list[list[InlineKeyboardButton]] = []

    for a in animals:
        rows.append([
            InlineKeyboardButton(
                text=f"{a['display_name']} — {a['reward']} 🪙",
                callback_data=f"ahunt:view:{a['id']}",
            )
        ])

    rows.append([InlineKeyboardButton(text="➕ Добавить зверя вручную", callback_data="ahunt:add")])
    rows.append([InlineKeyboardButton(text="⬅️ Назад в финансы", callback_data="admin_finance")])

    text = (
        f"🏹 <b>Награды за охоту на зверей</b> (видов: {len(animals)})\n\n"
        "Нажмите на животное, чтобы изменить его цену или удалить, либо добавьте новый вид вручную:"
    )
    kb = InlineKeyboardMarkup(inline_keyboard=rows)

    if isinstance(event, Message):
        await event.answer(text, reply_markup=kb, parse_mode="HTML")
    else:
        await safe_render_menu(event, text, kb)


@router.callback_query(F.data == "ahunt:menu")
async def ahunt_menu(callback: CallbackQuery, db, state: FSMContext):
    await state.set_state(None)
    await _render_hunting_menu(callback, db)
    await callback.answer()


@router.callback_query(F.data == "ahunt:add")
async def ahunt_add_start(callback: CallbackQuery, state: FSMContext):
    await state.set_state(AdminHunting.add_classname)
    await safe_render_menu(
        callback,
        "➕ <b>Добавление животного (Шаг 1/3)</b>\n\n"
        "Введите игровой <b>classname</b> животного (или его общий префикс) из логов DayZ:\n"
        "• <code>Animal_UrsusArctos</code> — поймает всех медведей\n"
        "• <code>Animal_CanisLupus_White</code> — только белого волка",
        cancel_kb("ahunt:menu"),
    )
    await callback.answer()


@router.message(AdminHunting.add_classname)
async def ahunt_add_classname(message: Message, state: FSMContext):
    raw = (message.text or "").strip()
    if raw.lower() == "/cancel":
        await state.set_state(None)
        await message.answer("❌ Добавление животного отменено.")
        return

    if not ANIMAL_CLASS_RE.match(raw):
        await message.answer(
            "❌ Некорректный classname. Он должен начинаться с <code>Animal_</code> и содержать только латиницу, цифры и <code>_</code>:",
            reply_markup=cancel_kb("ahunt:menu"),
            parse_mode="HTML",
        )
        return

    await state.update_data(hunt_class_prefix=raw)
    await state.set_state(AdminHunting.add_display_name)
    await message.answer(
        "➕ <b>Добавление животного (Шаг 2/3)</b>\n\n"
        "Введите <b>отображаемое название</b> для игроков (можно с эмодзи, например: <code>🐻 Бурый медведь</code>):",
        reply_markup=cancel_kb("ahunt:menu"),
        parse_mode="HTML",
    )


@router.message(AdminHunting.add_display_name)
async def ahunt_add_display_name(message: Message, state: FSMContext):
    name = (message.text or "").strip()
    if name.lower() == "/cancel":
        await state.set_state(None)
        await message.answer("❌ Добавление животного отменено.")
        return

    if not name or len(name) > 40:
        await message.answer(
            "❌ Название должно быть от 1 до 40 символов:",
            reply_markup=cancel_kb("ahunt:menu"),
        )
        return

    await state.update_data(hunt_display_name=name)
    await state.set_state(AdminHunting.add_reward)
    await message.answer(
        "➕ <b>Добавление животного (Шаг 3/3)</b>\n\n"
        "Введите <b>награду за добычу</b> в монетах (целое число ≥ 0, например: <code>350</code>):",
        reply_markup=cancel_kb("ahunt:menu"),
        parse_mode="HTML",
    )


@router.message(AdminHunting.add_reward)
async def ahunt_add_save(message: Message, db, state: FSMContext):
    raw = (message.text or "").strip()
    if raw.lower() == "/cancel":
        await state.set_state(None)
        await message.answer("❌ Добавление животного отменено.")
        return

    try:
        reward = int(raw)
        if reward < 0:
            raise ValueError
    except ValueError:
        await message.answer(
            "❌ Введите целое неотрицательное число (≥ 0):",
            reply_markup=cancel_kb("ahunt:menu"),
        )
        return

    data = await state.get_data()
    await state.set_state(None)
    prefix = str(data["hunt_class_prefix"])
    display_name = str(data["hunt_display_name"])

    await db.upsert_hunting_animal(prefix, display_name, reward)
    await message.answer(
        f"✅ Животное сохранено!\n"
        f"• Название: <b>{html.escape(display_name)}</b>\n"
        f"• Classname: <code>{html.escape(prefix)}</code>\n"
        f"• Награда: <b>{reward} 🪙</b>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🏹 К списку зверей", callback_data="ahunt:menu")]
        ]),
        parse_mode="HTML",
    )


@router.callback_query(F.data.startswith("ahunt:view:"))
async def ahunt_view_item(callback: CallbackQuery, db):
    animal_id = int(callback.data.split(":")[2])
    animal = await db.get_hunting_animal(animal_id)
    if not animal:
        await callback.answer("Животное не найдено", show_alert=True)
        return

    text = (
        f"🏹 <b>Настройка животного</b>\n\n"
        f"• Название: <b>{html.escape(str(animal['display_name']))}</b>\n"
        f"• Classname: <code>{html.escape(str(animal['class_prefix']))}</code>\n"
        f"• Награда за убийство: <b>{animal['reward']} 🪙</b>"
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="💰 Изменить цену", callback_data=f"ahunt:price:{animal_id}")],
        [InlineKeyboardButton(text="🗑 Удалить зверя", callback_data=f"ahunt:del:{animal_id}")],
        [InlineKeyboardButton(text="⬅️ Назад к списку", callback_data="ahunt:menu")],
    ])
    await safe_render_menu(callback, text, kb)
    await callback.answer()


@router.callback_query(F.data.startswith("ahunt:price:"))
async def ahunt_price_prompt(callback: CallbackQuery, state: FSMContext):
    animal_id = int(callback.data.split(":")[2])
    await state.update_data(edit_hunt_id=animal_id)
    await state.set_state(AdminHunting.edit_reward)
    await safe_render_menu(
        callback,
        "💰 Введите новую сумму награды за добычу этого зверя (целое число ≥ 0; если <code>0</code> — начисление отключено):",
        cancel_kb(f"ahunt:view:{animal_id}"),
    )
    await callback.answer()


@router.message(AdminHunting.edit_reward)
async def ahunt_price_save(message: Message, db, state: FSMContext):
    raw = (message.text or "").strip()
    data = await state.get_data()
    animal_id = int(data.get("edit_hunt_id", 0))

    if raw.lower() == "/cancel":
        await state.set_state(None)
        await message.answer("❌ Изменение цены отменено.")
        return

    try:
        reward = int(raw)
        if reward < 0:
            raise ValueError
    except ValueError:
        await message.answer(
            "❌ Введите целое число ≥ 0:",
            reply_markup=cancel_kb(f"ahunt:view:{animal_id}"),
        )
        return

    await db.update_hunting_animal_reward(animal_id, reward)
    await state.set_state(None)
    await message.answer(
        f"✅ Новая награда за добычу установлена: <b>{reward} 🪙</b>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="⬅️ К настройке зверя", callback_data=f"ahunt:view:{animal_id}")]
        ]),
        parse_mode="HTML",
    )


@router.callback_query(F.data.startswith("ahunt:del:"))
async def ahunt_delete(callback: CallbackQuery, db, state: FSMContext):
    animal_id = int(callback.data.split(":")[2])
    await db.delete_hunting_animal(animal_id)
    await callback.answer("🗑 Животное удалёнo из списка охоты", show_alert=True)
    await state.set_state(None)
    await _render_hunting_menu(callback, db)
