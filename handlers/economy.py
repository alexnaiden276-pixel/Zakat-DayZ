import asyncio
import html
import logging
import math
import re

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from database.db import DEFAULT_ECONOMY_CONFIG
from services.achievements_service import track_achievement_metric
from utils.ui import chunk_buttons, notify_balance_change, safe_render_menu

router = Router(name="economy")
logger = logging.getLogger(__name__)

COORDS_INPUT_RE = re.compile(r"^\s*(-?\d+(?:[.,]\d+)?)\s*[,;/\s]+\s*(-?\d+(?:[.,]\d+)?)\s*$")
MAX_CART_ITEM_QTY = 20
CAT_PAGE_SIZE = 10
SEARCH_PAGE_SIZE = 8
SEARCH_CTX_KEY = "__search__"

_checkout_locks: dict[int, asyncio.Lock] = {}


class CheckoutOrder(StatesGroup):
    enter_manual_coords = State()
    confirm_position = State()


class ShopSearch(StatesGroup):
    waiting_query = State()


class Transfer(StatesGroup):
    nick = State()
    amount = State()
    confirm = State()


async def _check_shop_orders_allowed(db, nitrado_api) -> tuple[bool, str]:
    """
    Проверяет, можно ли сейчас оформлять заказы в терминале.
    Блокирует заказы во время рестарта и до полной очистки файла заказов после рестарта.
    """
    if nitrado_api is None:
        return False, "⚠️ Ошибка подключения к API сервера Nitrado. Попробуйте позже."

    pending_cleanup = await db.get_setting("monitor_pending_xml_cleanup")
    if str(pending_cleanup or "0").strip() == "1":
        return (
            False,
            "⏳ Приём заказов временно закрыт: после рестарта сервера прогружаются предыдущие "
            "посылки и очищается файл заказов.\n\nПопробуйте оформить заказ через пару минут.",
        )

    try:
        server_data = await nitrado_api.get_server_status()
    except Exception:
        server_data = None

    if server_data:
        status_raw = str(server_data.get("status", "")).lower()
        if status_raw and status_raw != "started":
            return (
                False,
                "⏳ Сервер сейчас перезагружается или оставлен.\n"
                "Новые заказы станут доступны после запуска сервера и очистки старых заказов.",
            )

    return True, ""
# ==========================================
# 1. ТЕРМИНАЛ, ПОДКАТЕГОРИИ И КОРЗИНА ПОКУПАТЕЛЯ
# ==========================================


async def _build_category_view(
    db,
    state: FSMContext,
    key: str,
    sub_id: int | None = None,
    page: int = 0,
) -> tuple[str, InlineKeyboardMarkup]:
    data = await state.get_data()
    cart = data.get("cart", {})
    rows: list[list[InlineKeyboardButton]] = []

    cat_row = await db.get_shop_category_by_slug(key)
    cat_title_raw = str(cat_row["title"]) if cat_row else key
    cat_title = html.escape(cat_title_raw)

    if sub_id is None:
        subcats = await db.get_subcategories(key)
        sub_btns = [
            InlineKeyboardButton(text=f"📁 {sc['name']}", callback_data=f"subcat:{key}:{sc['id']}:0")
            for sc in subcats
        ]
        rows.extend(chunk_buttons(sub_btns, cols=2))
        items = await db.get_shop_items(key, subcategory_id=None)
        header = f"<b>{cat_title}</b>"
    else:
        subcat = await db.get_subcategory(sub_id)
        sub_title = html.escape(str(subcat["name"])) if subcat else "Группа"
        items = await db.get_shop_items(key, subcategory_id=sub_id)
        header = f"<b>{cat_title} → 📁 {sub_title}</b>"

    has_content = bool(rows or items)

    total_items = len(items)
    total_pages = max(1, math.ceil(total_items / CAT_PAGE_SIZE))
    page = max(0, min(page, total_pages - 1))
    page_items = items[page * CAT_PAGE_SIZE : (page + 1) * CAT_PAGE_SIZE]

    sub_suffix = str(sub_id) if sub_id is not None else "0"
    for item in page_items:
        in_cart = cart.get(str(item["id"]), 0)
        badge = f" [в корзине: {in_cart}]" if in_cart else ""
        pic_icon = "🖼 " if item["photo_file_id"] else ""
        rows.append([
            InlineKeyboardButton(
                text=f"{pic_icon}{item['display_name']} — {item['price']} 🪙{badge}",
                callback_data=f"item_view:{item['id']}:{key}:{sub_suffix}:{page}",
            )
        ])

    if total_pages > 1:
        nav_row: list[InlineKeyboardButton] = []
        base_cb = f"cat:{key}" if sub_id is None else f"subcat:{key}:{sub_id}"
        if page > 0:
            nav_row.append(InlineKeyboardButton(text="⬅️ Пред.", callback_data=f"{base_cb}:{page - 1}"))
        nav_row.append(InlineKeyboardButton(text=f"📄 {page + 1}/{total_pages}", callback_data="cart:noop"))
        if page + 1 < total_pages:
            nav_row.append(InlineKeyboardButton(text="След. ➡️", callback_data=f"{base_cb}:{page + 1}"))
        rows.append(nav_row)

    total_in_cart = sum(cart.values())
    rows.append([InlineKeyboardButton(text=f"🛒 Перейти в корзину ({total_in_cart})", callback_data="cart:view")])

    if sub_id is not None:
        rows.append([InlineKeyboardButton(text=f"⬅️ Назад в «{cat_title_raw}»", callback_data=f"cat:{key}:0")])
    rows.append([InlineKeyboardButton(text="⬅️ Все категории", callback_data="terminal")])

    if has_content:
        page_note = f" (стр. {page + 1}/{total_pages})" if total_pages > 1 else ""
        text = f"{header}{page_note}\nВыберите группу или товар для просмотра и покупки:"
    else:
        text = f"{header}\n\n<i>В этом разделе пока пусто.</i>"

    return text, InlineKeyboardMarkup(inline_keyboard=rows)


@router.callback_query(F.data == "terminal")
async def terminal(callback: CallbackQuery, db, state: FSMContext | None = None):
    total_count = 0
    if state:
        await state.set_state(None)
        data = await state.get_data()
        cart = data.get("cart", {})
        total_count = sum(cart.values())

    cats = await db.get_shop_categories()
    cat_buttons = [
        InlineKeyboardButton(text=str(c["title"]), callback_data=f"cat:{c['slug']}:0")
        for c in cats
    ]
    rows = chunk_buttons(cat_buttons, cols=2)
    rows.append([InlineKeyboardButton(text="🔍 Поиск товара", callback_data="shop_search:start")])
    rows.append([InlineKeyboardButton(text=f"🛒 Корзина ({total_count} шт.)", callback_data="cart:view")])
    rows.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="menu")])

    markup = InlineKeyboardMarkup(inline_keyboard=rows)
    text = "🖥 <b>Терминал снабжения</b>\nВыберите категорию или воспользуйтесь поиском:"

    if getattr(callback, "id", None) == "0":
        await callback.message.answer(text, reply_markup=markup, parse_mode="HTML")
    else:
        await safe_render_menu(callback, text, markup)
        await callback.answer()


@router.callback_query(F.data.startswith("cat:"))
async def open_category(callback: CallbackQuery, db, state: FSMContext):
    parts = callback.data.split(":")
    key = parts[1]
    page = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0

    cat_row = await db.get_shop_category_by_slug(key)
    if not cat_row:
        await callback.answer("Категория не найдена", show_alert=True)
        return

    text, markup = await _build_category_view(db, state, key, sub_id=None, page=page)
    await safe_render_menu(callback, text, markup)
    await callback.answer()


@router.callback_query(F.data.startswith("subcat:"))
async def open_subcategory(callback: CallbackQuery, db, state: FSMContext):
    parts = callback.data.split(":")
    key = parts[1]
    sub_id = int(parts[2])
    page = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 0

    cat_row = await db.get_shop_category_by_slug(key)
    if not cat_row:
        await callback.answer("Категория не найдена", show_alert=True)
        return

    text, markup = await _build_category_view(db, state, key, sub_id=sub_id, page=page)
    await safe_render_menu(callback, text, markup)
    await callback.answer()

# ==========================================
# 1.0 ПОИСК ТОВАРОВ В МАГАЗИНЕ
# ==========================================


def _build_search_results_view(
    items: list,
    query: str,
    cart: dict[str, int],
    page: int = 0,
) -> tuple[str, InlineKeyboardMarkup]:
    total = len(items)
    total_pages = max(1, math.ceil(total / SEARCH_PAGE_SIZE))
    page = max(0, min(page, total_pages - 1))

    start_idx = page * SEARCH_PAGE_SIZE
    page_items = items[start_idx : start_idx + SEARCH_PAGE_SIZE]

    rows: list[list[InlineKeyboardButton]] = []
    for item in page_items:
        in_cart = int(cart.get(str(item["id"]), 0))
        badge = f" [в корзине: {in_cart}]" if in_cart else ""
        pic_icon = "🖼 " if item["photo_file_id"] else ""
        rows.append([
            InlineKeyboardButton(
                text=f"{pic_icon}{item['display_name']} — {item['price']} 🪙{badge}",
                callback_data=f"item_view:{item['id']}:{SEARCH_CTX_KEY}:{page}:0",
            )
        ])

    if total_pages > 1:
        nav_row: list[InlineKeyboardButton] = []
        if page > 0:
            nav_row.append(InlineKeyboardButton(text="⬅️", callback_data=f"shop_search:page:{page - 1}"))
        nav_row.append(InlineKeyboardButton(text=f"📄 {page + 1}/{total_pages}", callback_data="cart:noop"))
        if page < total_pages - 1:
            nav_row.append(InlineKeyboardButton(text="➡️", callback_data=f"shop_search:page:{page + 1}"))
        rows.append(nav_row)

    total_in_cart = sum(cart.values())
    rows.append([
        InlineKeyboardButton(text="🔍 Новый поиск", callback_data="shop_search:start"),
        InlineKeyboardButton(text=f"🛒 Корзина ({total_in_cart})", callback_data="cart:view"),
    ])
    rows.append([InlineKeyboardButton(text="⬅️ Все категории", callback_data="terminal")])

    text = (
        f"🔍 <b>Результаты поиска:</b> «{html.escape(query)}»\n"
        f"Найдено товаров: <b>{total}</b>\n\n"
        "Нажмите на нужный товар для просмотра и добавления в корзину:"
    )
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


@router.callback_query(F.data == "shop_search:start")
async def shop_search_start(callback: CallbackQuery, state: FSMContext):
    await state.set_state(ShopSearch.waiting_query)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="❌ Отмена", callback_data="terminal")],
    ])
    await safe_render_menu(
        callback,
        "🔍 <b>Поиск по магазину</b>\n\n"
        "Введите название товара, калибр или класс предмета из игры.\n"
        "<i>Например: калаш, M4, гвозди, 5.56, бочка, глушак, палатка</i>",
        kb,
    )
    await callback.answer()


@router.message(ShopSearch.waiting_query)
async def shop_search_process(message: Message, db, state: FSMContext):
    query = (message.text or "").strip()
    if query.lower() == "/cancel":
        await state.set_state(None)
        await message.answer("❌ Поиск отменён. Откройте терминал из главного меню.")
        return

    if len(query) < 2:
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="❌ Отмена", callback_data="terminal")],
        ])
        await message.answer(
            "⚠️ Введите минимум <b>2 символа</b> для поиска:",
            reply_markup=kb,
            parse_mode="HTML",
        )
        return

    items = await db.search_shop_items(query)
    if not items:
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="⬅️ Вернуться в терминал", callback_data="terminal")],
        ])
        await message.answer(
            f"😕 По запросу «<b>{html.escape(query)}</b>» ничего не найдено.\n\n"
            "Попробуйте ввести другое слово (например, часть названия или класс предмета):",
            reply_markup=kb,
            parse_mode="HTML",
        )
        return

    await state.set_state(None)
    await state.update_data(shop_search_query=query)
    data = await state.get_data()
    cart = data.get("cart", {})

    # Если найден ровно 1 товар — сразу открываем его карточку без лишнего списка
    if len(items) == 1:
        item = items[0]
        item_id = int(item["id"])
        qty = int(cart.get(str(item_id), 0))
        subtotal = int(item["price"]) * qty
        cat_label = html.escape(str(item["cat_title"] or item["category"] or ""))
        sub_label = f" → {html.escape(str(item['sub_name']))}" if item["sub_name"] else ""

        text = (
            f"📦 <b>{html.escape(str(item['display_name']))}</b>\n"
            f"📁 Раздел: <i>{cat_label}{sub_label}</i>\n\n"
            f"💰 Цена за 1 шт.: <b>{item['price']} 🪙</b>\n"
            f"🛒 В вашей корзине: <b>{qty} / {MAX_CART_ITEM_QTY} шт.</b> ({subtotal} 🪙)"
        )
        rows = [
            [
                InlineKeyboardButton(text="➕ 1", callback_data=f"cart:add:1:{item_id}:{SEARCH_CTX_KEY}:0:0"),
                InlineKeyboardButton(text="➕ 2", callback_data=f"cart:add:2:{item_id}:{SEARCH_CTX_KEY}:0:0"),
                InlineKeyboardButton(text="➕ 5", callback_data=f"cart:add:5:{item_id}:{SEARCH_CTX_KEY}:0:0"),
            ],
            [
                InlineKeyboardButton(text="➖ 1", callback_data=f"cart:dec:{item_id}:{SEARCH_CTX_KEY}:0:0"),
                InlineKeyboardButton(text=f"{qty} шт.", callback_data="cart:noop"),
                InlineKeyboardButton(text="🗑 Убрать", callback_data=f"cart:rem:{item_id}:{SEARCH_CTX_KEY}:0:0"),
            ],
            [InlineKeyboardButton(text="🔍 Новый поиск", callback_data="shop_search:start")],
            [InlineKeyboardButton(text="🛒 Перейти в корзину", callback_data="cart:view")],
            [InlineKeyboardButton(text="⬅️ Все категории", callback_data="terminal")],
        ]
        markup = InlineKeyboardMarkup(inline_keyboard=rows)
        if item["photo_file_id"]:
            await message.answer_photo(
                photo=item["photo_file_id"],
                caption=text,
                reply_markup=markup,
                parse_mode="HTML",
            )
        else:
            await message.answer(text, reply_markup=markup, parse_mode="HTML")
        return

    text, markup = _build_search_results_view(items, query, cart, page=0)
    await message.answer(text, reply_markup=markup, parse_mode="HTML")


@router.callback_query(F.data.startswith("shop_search:page:"))
async def shop_search_page(callback: CallbackQuery, db, state: FSMContext):
    page = int(callback.data.split(":")[2])
    data = await state.get_data()
    query = str(data.get("shop_search_query") or "").strip()
    if not query:
        await terminal(callback, db, state)
        return

    items = await db.search_shop_items(query)
    if not items:
        await callback.answer("По этому запросу товаров больше нет", show_alert=True)
        await terminal(callback, db, state)
        return

    cart = data.get("cart", {})
    text, markup = _build_search_results_view(items, query, cart, page=page)
    await safe_render_menu(callback, text, markup)
    await callback.answer()


@router.callback_query(F.data.startswith("item_view:"))
async def view_shop_item(callback: CallbackQuery, db, state: FSMContext):
    parts = callback.data.split(":")
    item_id = int(parts[1])
    key = parts[2]
    sub_suffix = parts[3]
    cat_page = parts[4] if len(parts) > 4 else "0"

    item = await db.get_shop_item(item_id)
    if not item:
        await callback.answer("Товар не найден", show_alert=True)
        return

    data = await state.get_data()
    cart = data.get("cart", {})
    qty = int(cart.get(str(item_id), 0))
    subtotal = int(item["price"]) * qty

    text = (
        f"📦 <b>{html.escape(str(item['display_name']))}</b>\n\n"
        f"💰 Цена за 1 шт.: <b>{item['price']} 🪙</b>\n"
        f"🛒 В вашей корзине: <b>{qty} / {MAX_CART_ITEM_QTY} шт.</b> ({subtotal} 🪙)"
    )

    if key == SEARCH_CTX_KEY:
        back_cb = f"shop_search:page:{sub_suffix}"
    elif sub_suffix != "0":
        back_cb = f"subcat:{key}:{sub_suffix}:{cat_page}"
    else:
        back_cb = f"cat:{key}:{cat_page}"

    rows = [
        [
            InlineKeyboardButton(text="➕ 1", callback_data=f"cart:add:1:{item_id}:{key}:{sub_suffix}:{cat_page}"),
            InlineKeyboardButton(text="➕ 2", callback_data=f"cart:add:2:{item_id}:{key}:{sub_suffix}:{cat_page}"),
            InlineKeyboardButton(text="➕ 5", callback_data=f"cart:add:5:{item_id}:{key}:{sub_suffix}:{cat_page}"),
        ],
        [
            InlineKeyboardButton(text="➖ 1", callback_data=f"cart:dec:{item_id}:{key}:{sub_suffix}:{cat_page}"),
            InlineKeyboardButton(text=f"{qty} шт.", callback_data="cart:noop"),
            InlineKeyboardButton(text="🗑 Убрать", callback_data=f"cart:rem:{item_id}:{key}:{sub_suffix}:{cat_page}"),
        ],
        [InlineKeyboardButton(text="🛒 Перейти в корзину", callback_data="cart:view")],
        [InlineKeyboardButton(text="⬅️ Назад к списку", callback_data=back_cb)],
    ]
    await safe_render_menu(
        callback,
        text,
        InlineKeyboardMarkup(inline_keyboard=rows),
        photo_id=item["photo_file_id"],
    )
    await callback.answer()


@router.callback_query(F.data.startswith("cart:"))
async def cart_actions(callback: CallbackQuery, db, state: FSMContext):
    parts = callback.data.split(":")
    action = parts[1]

    if action == "noop":
        await callback.answer()
        return

    data = await state.get_data()
    cart: dict[str, int] = dict(data.get("cart", {}))

    if action == "add":
        delta = int(parts[2])
        item_id_str, key, sub_suffix = parts[3], parts[4], parts[5]
        cat_page = parts[6] if len(parts) > 6 else "0"
        cur_qty = int(cart.get(item_id_str, 0))

        if cur_qty >= MAX_CART_ITEM_QTY:
            await callback.answer(
                f"Максимум {MAX_CART_ITEM_QTY} шт. одного товара за заказ",
                show_alert=True,
            )
            return

        item_exists = await db.get_shop_item(int(item_id_str))
        if not item_exists:
            cart.pop(item_id_str, None)
            await state.update_data(cart=cart)
            await callback.answer("Этот товар больше не продаётся", show_alert=True)
            return

        new_qty = min(MAX_CART_ITEM_QTY, cur_qty + delta)
        cart[item_id_str] = new_qty
        await state.update_data(cart=cart)

        fake_cb = callback.model_copy(
            update={"data": f"item_view:{item_id_str}:{key}:{sub_suffix}:{cat_page}"}
        )
        await view_shop_item(fake_cb, db, state)
        return
    if action in ("inc", "dec", "rem"):
        item_id_str, key, sub_suffix = parts[2], parts[3], parts[4]
        cat_page = parts[5] if len(parts) > 5 else "0"
        cur_qty = int(cart.get(item_id_str, 0))

        if action == "inc":
            if cur_qty >= MAX_CART_ITEM_QTY:
                await callback.answer(
                    f"Максимум {MAX_CART_ITEM_QTY} шт. одного товара за заказ",
                    show_alert=True,
                )
                return
            item_exists = await db.get_shop_item(int(item_id_str))
            if not item_exists:
                cart.pop(item_id_str, None)
                await state.update_data(cart=cart)
                await callback.answer("Этот товар больше не продаётся", show_alert=True)
                return
            cart[item_id_str] = cur_qty + 1
        elif action == "dec" and cur_qty > 1:
            cart[item_id_str] = cur_qty - 1
        else:
            cart.pop(item_id_str, None)

        await state.update_data(cart=cart)
        fake_cb = callback.model_copy(
            update={"data": f"item_view:{item_id_str}:{key}:{sub_suffix}:{cat_page}"}
        )
        await view_shop_item(fake_cb, db, state)
        return

    if action == "clear":
        await state.update_data(cart={})
        await callback.answer("🗑 Корзина очищена")
        cart = {}

    if action in ("view", "clear"):
        if not cart:
            kb = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="🖥 В терминал", callback_data="terminal")],
                [InlineKeyboardButton(text="⬅️ В меню", callback_data="menu")],
            ])
            await safe_render_menu(callback, "🛒 <b>Ваша корзина пуста.</b>", kb)
            if action == "view":
                await callback.answer()
            return

        lines = ["🛒 <b>Ваша корзина:</b>\n"]
        total_sum = 0
        valid_cart: dict[str, int] = {}

        for str_id, qty in cart.items():
            item = await db.get_shop_item(int(str_id))
            if not item:
                continue
            q = min(MAX_CART_ITEM_QTY, int(qty))
            if q <= 0:
                continue
            subtotal = int(item["price"]) * q
            total_sum += subtotal
            valid_cart[str_id] = q
            lines.append(f"• {html.escape(str(item['display_name']))} × {q} = <b>{subtotal} 🪙</b>")

        if valid_cart != cart:
            await state.update_data(cart=valid_cart)

        if not valid_cart:
            kb = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="🖥 В терминал", callback_data="terminal")],
                [InlineKeyboardButton(text="⬅️ В меню", callback_data="menu")],
            ])
            await safe_render_menu(callback, "🛒 <b>Ваша корзина пуста.</b>", kb)
            await callback.answer()
            return

        lines.append(f"\n💰 <b>Итого к оплате: {total_sum} 🪙</b>")
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="✅ Оформить заказ", callback_data="checkout:start")],
            [InlineKeyboardButton(text="🗑 Очистить корзину", callback_data="cart:clear")],
            [InlineKeyboardButton(text="⬅️ Продолжить покупки", callback_data="terminal")],
        ])
        await safe_render_menu(callback, "\n".join(lines), kb)
        if action == "view":
            await callback.answer()


# ==========================================
# 1.1 ОФОРМЛЕНИЕ ЗАКАЗА (ТОЛЬКО РУЧНЫЕ КООРДИНАТЫ X Z)
# ==========================================

@router.callback_query(F.data.in_({"checkout:start", "checkout:manual"}))
async def checkout_manual_start(
    callback: CallbackQuery,
    db,
    state: FSMContext,
    terrain_map=None,
    nitrado_api=None,
    nitrado=None,
):
    api = nitrado_api or nitrado
    allowed, block_reason = await _check_shop_orders_allowed(db, api)
    if not allowed:
        await callback.answer(block_reason, show_alert=True)
        return

    data = await state.get_data()
    cart: dict[str, int] = data.get("cart", {})
    if not cart:
        await state.set_state(None)
        await callback.answer("Корзина пуста!", show_alert=True)
        return

    user = await db.get_user(callback.from_user.id)
    if not user:
        await callback.answer("Сначала зарегистрируйтесь через /start", show_alert=True)
        return

    total_sum = 0
    valid_items_count = 0
    for str_id, qty in cart.items():
        item = await db.get_shop_item(int(str_id))
        if item:
            q = min(MAX_CART_ITEM_QTY, int(qty))
            if q > 0:
                total_sum += int(item["price"]) * q
                valid_items_count += 1

    if valid_items_count == 0:
        await state.update_data(cart={})
        await state.set_state(None)
        await callback.answer("Выбранные товары больше недоступны.", show_alert=True)
        return

    if int(user["balance"] or 0) < total_sum:
        await callback.answer(
            f"Недостаточно средств! Нужно {total_sum} 🪙, на балансе {user['balance']} 🪙.",
            show_alert=True,
        )
        return

    if not terrain_map or not terrain_map.is_loaded:
        await callback.answer("Карта высот временно недоступна на сервере.", show_alert=True)
        return

    await state.set_state(CheckoutOrder.enter_manual_coords)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⬅️ Вернуться в корзину", callback_data="cart:view")],
    ])
    await safe_render_menu(
        callback,
        f"🧭 <b>Ввод координат доставки (X и Z)</b>\n"
        f"💰 Сумма заказа: <b>{total_sum} 🪙</b>\n\n"
        "Отправьте сообщением координаты точки на карте Черноруси через пробел (например: <code>7520 5410</code> или <code>4512.5 10240.0</code>).\n\n"
        "⚠️ <b>Важно:</b> указывайте только открытую ровную поверхность (поляну, дорогу, двор). "
        "Не указывайте координаты внутри многоэтажных зданий, на мостах или в воде.",
        kb,
    )
    await callback.answer()


@router.message(CheckoutOrder.enter_manual_coords)
async def checkout_manual_receive(
    message: Message,
    db,
    state: FSMContext,
    terrain_map=None,
    nitrado_api=None,
    nitrado=None,
):
    api = nitrado_api or nitrado
    raw = (message.text or "").strip()
    if raw.lower() == "/cancel":
        await state.set_state(None)
        await message.answer("❌ Оформление заказа отменено.")
        return

    allowed, block_reason = await _check_shop_orders_allowed(db, api)
    if not allowed:
        await state.set_state(None)
        await message.answer(block_reason)
        return

    match = COORDS_INPUT_RE.match(raw)
    if not match:
        await message.answer(
            "❌ Неверный формат. Введите два числа <b>X</b> и <b>Z</b> через пробел (например: <code>6540 8120</code>):",
            parse_mode="HTML",
        )
        return

    try:
        x = float(match.group(1).replace(",", "."))
        z = float(match.group(2).replace(",", "."))
        if not (math.isfinite(x) and math.isfinite(z)):
            raise ValueError
    except ValueError:
        await message.answer("❌ Некорректные числовые координаты. Попробуйте снова:")
        return

    if not terrain_map or not terrain_map.is_loaded:
        await state.set_state(None)
        await message.answer("❌ Карта высот временно недоступна. Попробуйте оформить заказ позже.")
        return

    y_height = terrain_map.get_height(x, z)
    if y_height is None:
        await message.answer(
            "❌ Координаты выходят за пределы карты Черноруси (<code>0 .. 15360</code>). Введите корректные X и Z:",
            parse_mode="HTML",
        )
        return

    if y_height < 0.5:
        await message.answer(
            f"⚠️ Точка <code>X={round(x, 1)} / Z={round(z, 1)}</code> находится в море или под водой "
            f"(высота <code>{round(y_height, 2)} м</code>). Укажите координаты на суше:",
            parse_mode="HTML",
        )
        return

    data = await state.get_data()
    cart: dict[str, int] = data.get("cart", {})
    if not cart:
        await state.set_state(None)
        await message.answer("🛒 Ваша корзина пуста.")
        return

    total_sum = 0
    for str_id, qty in cart.items():
        item = await db.get_shop_item(int(str_id))
        if item:
            q = min(MAX_CART_ITEM_QTY, int(qty))
            if q > 0:
                total_sum += int(item["price"]) * q

    await state.update_data(
        checkout_pos={
            "x": round(x, 2),
            "y_height": round(y_height, 3),
            "z": round(z, 2),
        }
    )
    await state.set_state(CheckoutOrder.confirm_position)

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Подтвердить и заказать сюда", callback_data="checkout:confirm")],
        [InlineKeyboardButton(text="✏️ Ввести другие X Z", callback_data="checkout:manual")],
        [InlineKeyboardButton(text="⬅️ Вернуться в корзину", callback_data="cart:view")],
    ])
    await message.answer(
        f"📍 <b>Подтверждение точки доставки ({total_sum} 🪙)</b>\n\n"
        f"🧭 Способ: <b>По координатам карты</b>\n"
        f"🗺 Координаты: <code>X={round(x, 1)} / Z={round(z, 1)}</code>\n"
        f"⛰ Высота земли по карте: <code>{round(y_height, 2)} м</code>\n\n"
        "⚠️ <i>Убедитесь, что точка находится на открытой местности (не внутри здания).</i>",
        reply_markup=kb,
        parse_mode="HTML",
    )

@router.callback_query(CheckoutOrder.confirm_position, F.data == "checkout:confirm")
async def checkout_confirm_order(
    callback: CallbackQuery,
    db,
    state: FSMContext,
    settings=None,
    terrain_map=None,
    nitrado_api=None,
    nitrado=None,
):
    api = nitrado_api or nitrado
    lock = _checkout_locks.setdefault(callback.from_user.id, asyncio.Lock())
    if lock.locked():
        await callback.answer("Заказ уже обрабатывается, подождите...", show_alert=True)
        return

    async with lock:
        allowed, block_reason = await _check_shop_orders_allowed(db, api)
        if not allowed:
            await state.set_state(None)
            await callback.answer(block_reason, show_alert=True)
            return

        user = await db.get_user(callback.from_user.id)
        if not user:
            await state.set_state(None)
            await callback.answer("Сначала зарегистрируйтесь через /start", show_alert=True)
            return

        data = await state.get_data()
        cart: dict[str, int] = data.get("cart", {})
        saved_pos: dict | None = data.get("checkout_pos")
        if not cart or not saved_pos:
            await state.set_state(None)
            await callback.answer("Данные заказа устарели. Откройте корзину заново.", show_alert=True)
            return

        x = float(saved_pos["x"])
        y_height = float(saved_pos["y_height"])
        z = float(saved_pos["z"])

        order_items = []
        summary_parts = []
        total_sum = 0
        for str_id, qty in cart.items():
            item = await db.get_shop_item(int(str_id))
            if not item:
                continue
            q = min(MAX_CART_ITEM_QTY, int(qty))
            if q <= 0:
                continue
            p = int(item["price"])
            total_sum += p * q
            summary_parts.append(f"{item['display_name']} x{q}")
            order_items.append({
                "item_id": int(item["id"]),
                "display_name": item["display_name"],
                "game_classname": item["game_classname"],
                "qty": q,
                "price": p,
            })

        if not order_items:
            await state.update_data(cart={}, checkout_pos=None)
            await state.set_state(None)
            await callback.answer("Выбранные товары больше недоступны.", show_alert=True)
            return

        if int(user["balance"] or 0) < total_sum:
            await state.set_state(None)
            await callback.answer(
                f"Недостаточно средств! Нужно {total_sum} 🪙, на балансе {user['balance']} 🪙.",
                show_alert=True,
            )
            return

        await callback.answer("⏳ Отправляем заказ на сервер...")
        await safe_render_menu(
            callback,
            f"⏳ <b>Оформляем ваш заказ ({total_sum} 🪙)...</b>\n\n"
            f"📍 Точка: <code>X={round(x, 1)} / Z={round(z, 1)}</code>\n"
            "Пожалуйста, подождите, идёт запись посылки на сервер DayZ (это может занять до 1 минуты).",
            InlineKeyboardMarkup(inline_keyboard=[]),
        )

        await state.set_state(None)

        async with db.connect() as conn:
            await conn.execute("BEGIN IMMEDIATE")
            try:
                cur = await conn.execute("SELECT balance FROM users WHERE id = ?", (int(user["id"]),))
                row = await cur.fetchone()
                current_bal = int(row["balance"] or 0) if row else 0
                if current_bal < total_sum:
                    await conn.rollback()
                    await safe_render_menu(
                        callback,
                        f"❌ <b>Недостаточно средств!</b>\nНужно <b>{total_sum} 🪙</b>, на балансе <b>{current_bal} 🪙</b>.",
                        InlineKeyboardMarkup(inline_keyboard=[
                            [InlineKeyboardButton(text="⬅️ В главное меню", callback_data="menu")],
                        ]),
                    )
                    return

                await conn.execute("UPDATE users SET balance = balance - ? WHERE id = ?", (total_sum, int(user["id"])))
                await conn.commit()
            except Exception:
                await conn.rollback()
                await state.set_state(CheckoutOrder.confirm_position)
                raise

        try:
            ok_spawn = await api.append_json_spawn_orders(
                items=order_items,
                x=x,
                y_height=y_height,
                z=z,
                radius=4.0,
                terrain_map=terrain_map,
            )
        except Exception:
            logger.exception("Сбой записи заказа на Nitrado для пользователя %s", user["id"])
            ok_spawn = False

        if not ok_spawn:
            try:
                await db.execute("UPDATE users SET balance = balance + ? WHERE id = ?", (total_sum, int(user["id"])))
            except Exception:
                logger.critical(
                    "КРИТИЧНО: Не удалось вернуть %d монет пользователю id=%s (tg=%s) после сбоя Nitrado!",
                    total_sum,
                    user["id"],
                    user["telegram_id"],
                )
            await state.set_state(CheckoutOrder.confirm_position)
            await safe_render_menu(
                callback,
                "❌ <b>Ошибка записи заказа на сервер.</b>\n"
                f"💰 <b>{total_sum} 🪙</b> возвращены на ваш баланс. Попробуйте оформить заказ ещё раз.",
                InlineKeyboardMarkup(inline_keyboard=[
                    [InlineKeyboardButton(text="🔄 Попробовать снова", callback_data="checkout:confirm")],
                    [InlineKeyboardButton(text="⬅️ Вернуться в корзину", callback_data="cart:view")],
                ]),
            )
            return

        await db.execute(
            "INSERT INTO transactions (sender_id, receiver_id, amount, kind) VALUES (?, NULL, ?, 'shop_purchase')",
            (int(user["id"]), total_sum),
        )
        await db.create_shop_order(
            user_id=int(user["id"]),
            telegram_id=int(user["telegram_id"]),
            items_summary=", ".join(summary_parts),
            x=round(x, 1),
            z=round(z, 1),
        )
        await state.update_data(cart={}, checkout_pos=None)

        if settings and callback.bot:
            try:
                await track_achievement_metric(
                    bot=callback.bot,
                    db=db,
                    settings=settings,
                    user_id=int(user["id"]),
                    metric="orders_count",
                    value=1,
                    mode="add",
                )
            except Exception:
                logger.exception("[ECONOMY] Ошибка проверки достижений после покупки:")

        new_bal = current_bal - total_sum
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🖥 Вернуться в терминал", callback_data="terminal")],
            [InlineKeyboardButton(text="⬅️ В главное меню", callback_data="menu")],
        ])
        await safe_render_menu(
            callback,
            f"✅ <b>Заказ успешно оформлен!</b>\n\n"
            f"📍 Точка спавна: <code>X={round(x, 1)} / Z={round(z, 1)}</code> (высота <code>{round(y_height, 2)} м</code>)\n"
            f"💸 Списано: <b>{total_sum} 🪙</b> | Остаток: <b>{new_bal} 🪙</b>\n"
            f"🔄 Весь заказанный лут появится на этой точке после ближайшего рестарта сервера.",
            kb,
        )


# ==========================================
# 2. КОШЕЛЁК, ЕЖЕДНЕВНЫЙ БОНУС И ПЕРЕВОДЫ
# ==========================================

@router.callback_query(F.data == "wallet")
async def wallet(callback: CallbackQuery, db, state: FSMContext | None = None):
    if state:
        await state.set_state(None)

    user = await db.get_user(callback.from_user.id)
    if not user:
        await callback.answer("Сначала зарегистрируйтесь через /start", show_alert=True)
        return

    cfg = await db.get_economy_config()
    daily_bonus = int(cfg.get("eco_daily_bonus", DEFAULT_ECONOMY_CONFIG["eco_daily_bonus"]))
    online_reward = int(cfg.get("eco_online_reward", DEFAULT_ECONOMY_CONFIG["eco_online_reward"]))
    streak = int(user["killstreak"] or 0)
    balance = int(user["balance"] or 0)

    text = (
        f"💰 <b>Ваш кошелёк</b>\n\n"
        f"👤 Игрок: <b>{html.escape(str(user['game_nick']))}</b>\n"
        f"💵 Баланс: <b>{balance} 🪙</b>\n"
        f"🔥 Серия убийств: <b>{streak}</b>\n"
        f"⏱ Награда за онлайн: <b>+{online_reward} 🪙</b>"
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"🎁 Ежедневный бонус (+{daily_bonus} 🪙)", callback_data="daily_bonus")],
        [InlineKeyboardButton(text="💸 Перевести другому игроку", callback_data="transfer:start")],
        [InlineKeyboardButton(text="⬅️ Назад в меню", callback_data="menu")],
    ])

    if getattr(callback, "id", None) == "0":
        await callback.message.answer(text, reply_markup=kb, parse_mode="HTML")
    else:
        await safe_render_menu(callback, text, kb)
        await callback.answer()


@router.callback_query(F.data == "daily_bonus")
async def claim_daily(callback: CallbackQuery, db):
    user = await db.get_user(callback.from_user.id)
    if not user:
        await callback.answer("Сначала зарегистрируйтесь через /start", show_alert=True)
        return

    ok, msg = await db.claim_daily_bonus(callback.from_user.id)
    await callback.answer(msg, show_alert=True)
    if ok:
        await wallet(callback, db)
@router.callback_query(F.data == "transfer:start")
async def transfer_start(callback: CallbackQuery, state: FSMContext):
    await state.set_state(Transfer.nick)
    await callback.message.answer(
        "💸 <b>Перевод монет</b>\nВведите игровой ник получателя (или <code>/cancel</code> для отмены):",
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(Transfer.nick)
async def transfer_nick(message: Message, db, state: FSMContext):
    raw = (message.text or "").strip()
    if raw.lower() == "/cancel":
        await state.set_state(None)
        await message.answer("❌ Перевод отменён.")
        return

    target = await db.get_user_by_nick(raw)
    if not target:
        await message.answer("❌ Игрок с таким ником не найден. Проверьте написание или введите /cancel:")
        return

    if int(target["telegram_id"]) == message.from_user.id:
        await message.answer("❌ Нельзя переводить монеты самому себе. Введите ник другого игрока:")
        return

    await state.update_data(target_nick=str(target["game_nick"]))
    await state.set_state(Transfer.amount)
    await message.answer(
        f"👤 Получатель: <b>{html.escape(str(target['game_nick']))}</b>\n"
        "Введите сумму перевода целым положительным числом:",
        parse_mode="HTML",
    )


@router.message(Transfer.amount)
async def transfer_amount(message: Message, db, state: FSMContext):
    raw = (message.text or "").strip()
    if raw.lower() == "/cancel":
        await state.set_state(None)
        await message.answer("❌ Перевод отменён.")
        return

    try:
        amount = int(raw)
        if amount <= 0:
            raise ValueError
    except ValueError:
        await message.answer("❌ Введите положительное целое число (например: <code>100</code>):", parse_mode="HTML")
        return

    sender = await db.get_user(message.from_user.id)
    if not sender or int(sender["balance"] or 0) < amount:
        bal = int(sender["balance"] or 0) if sender else 0
        await message.answer(f"❌ Недостаточно средств. Ваш баланс: <b>{bal} 🪙</b>.", parse_mode="HTML")
        return

    data = await state.get_data()
    await state.update_data(amount=amount)
    await state.set_state(Transfer.confirm)

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="✅ Подтвердить", callback_data="transfer:yes"),
            InlineKeyboardButton(text="❌ Отмена", callback_data="transfer:no"),
        ]
    ])
    await message.answer(
        f"Подтвердите перевод:\n"
        f"👤 Кому: <b>{html.escape(str(data['target_nick']))}</b>\n"
        f"💰 Сумма: <b>{amount} 🪙</b>",
        reply_markup=kb,
        parse_mode="HTML",
    )


@router.callback_query(Transfer.confirm, F.data == "transfer:no")
async def transfer_no(callback: CallbackQuery, state: FSMContext):
    await state.set_state(None)
    await callback.message.edit_text("❌ Перевод отменён.")
    await callback.answer()


@router.callback_query(Transfer.confirm, F.data == "transfer:yes")
async def transfer_yes(callback: CallbackQuery, db, state: FSMContext):
    data = await state.get_data()
    await state.set_state(None)

    sender = await db.get_user(callback.from_user.id)
    target_nick = str(data.get("target_nick", ""))
    amount = int(data.get("amount", 0))

    if not sender or not target_nick or amount <= 0:
        await callback.message.edit_text("❌ Ошибка выполнения перевода (данные устарели).")
        await callback.answer()
        return

    ok, msg = await db.transfer(int(sender["id"]), target_nick, amount)
    await callback.message.edit_text(html.escape(msg))
    await callback.answer()

    if ok:
        target = await db.get_user_by_nick(target_nick)
        if target and target["telegram_id"]:
            await notify_balance_change(
                bot=callback.bot,
                telegram_id=int(target["telegram_id"]),
                delta=amount,
                reason=f"Перевод от игрока {sender['game_nick']}",
                new_balance=int(target["balance"] or 0),
            )
