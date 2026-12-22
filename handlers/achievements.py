import contextlib
import html

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup

router = Router()

CATEGORY_LABELS: dict[str, str] = {
    "all": "Все",
    "pvp": "⚔️ PvP",
    "hotzone": "☢️ Опасные зоны",
    "online": "⏱ Онлайн",
    "economy": "🛒 Магазин",
    "bounty": "🎯 Bounty",
}


def _progress_bar(current: float, target: int, length: int = 8) -> str:
    if target <= 0:
        return "■" * length
    ratio = min(1.0, max(0.0, float(current) / float(target)))
    filled = int(round(ratio * length))
    return "■" * filled + "□" * (length - filled)


def _format_online_time(minutes: int) -> str:
    total = max(0, int(minutes))
    hours, mins = divmod(total, 60)
    return f"{hours} ч. {mins} мин."


@router.callback_query(F.data == "stats:me")
async def player_stats_view(callback: CallbackQuery, db):
    user = await db.fetchone("SELECT * FROM users WHERE telegram_id = ?", (callback.from_user.id,))
    if not user:
        await callback.answer("Сначала зарегистрируйтесь через /start", show_alert=True)
        return

    kills = int(user["kills"] or 0)
    deaths = int(user["deaths"] or 0)
    headshots = int(user["headshots"] or 0)
    kd = round(kills / deaths, 2) if deaths > 0 else float(kills)
    max_dist = int(round(float(user["max_kill_distance"] or 0)))
    cur_streak = int(user["killstreak"] or 0)
    best_streak = max(cur_streak, int(user["best_killstreak"] or 0))
    hz_kills = int(user["hotzone_kills"] or 0)
    online_min = int(user["online_minutes"] or 0)
    orders = int(user["orders_count"] or 0)
    bounties = int(user["bounties_completed"] or 0)
    balance = int(user["balance"] or 0)

    all_ach = await db.get_user_achievements_detail(int(user["id"]))
    unlocked_cnt = sum(1 for a in all_ach if a["unlocked_at"] is not None)

    text = (
        f"📊 <b>Личное досье: {html.escape(str(user['game_nick']))}</b>\n\n"
        f"⚔️ <b>Боевая сводка:</b>\n"
        f"• Убийств: <b>{kills}</b> (в голову: <b>{headshots}</b>)\n"
        f"• Смертей: <b>{deaths}</b> | K/D: <b>{kd:.2f}</b>\n"
        f"• Серия убийств: <b>{cur_streak}</b> (рекорд: <b>{best_streak}</b>)\n"
        f"• Дальний выстрел: <b>{max_dist} м</b>\n"
        f"• Киллов в Опасных зонах ☢️: <b>{hz_kills}</b>\n\n"
        f"🏕 <b>Активность и экономика:</b>\n"
        f"• Время на сервере: <b>{_format_online_time(online_min)}</b>\n"
        f"• Заказов в магазине: <b>{orders}</b>\n"
        f"• Контрактов Bounty выполнено: <b>{bounties}</b>\n"
        f"• Баланс: <b>{balance} 🪙</b>\n\n"
        f"🏆 <b>Достижения:</b> открыто <b>{unlocked_cnt} из {len(all_ach)}</b>"
    )

    markup = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(
                text=f"🏆 Список достижений ({unlocked_cnt}/{len(all_ach)})",
                callback_data="ach:list:all:0",
            )
        ],
        [InlineKeyboardButton(text="⬅️ В сводку сервера", callback_data="summary")],
    ])

    with contextlib.suppress(TelegramBadRequest):
        await callback.message.edit_text(text, reply_markup=markup, parse_mode="HTML")
    await callback.answer()


@router.callback_query(F.data.startswith("ach:list:"))
async def player_achievements_list(callback: CallbackQuery, db):
    parts = callback.data.split(":")
    # Поддержка формата ach:list:<cat>:<page> и запасного ach:list:<page>
    if len(parts) >= 4:
        cat = parts[2]
        page = int(parts[3])
    else:
        cat = "all"
        page = int(parts[2])

    per_page = 6

    user = await db.fetchone("SELECT * FROM users WHERE telegram_id = ?", (callback.from_user.id,))
    if not user:
        await callback.answer("Профиль не найден.", show_alert=True)
        return

    all_rows = await db.get_user_achievements_detail(int(user["id"]))
    rows = [r for r in all_rows if cat == "all" or str(r["category"]) == cat]

    total_pages = max(1, (len(rows) + per_page - 1) // per_page)
    page = max(0, min(page, total_pages - 1))
    chunk = rows[page * per_page : (page + 1) * per_page]

    cat_title = CATEGORY_LABELS.get(cat, cat)
    lines = [f"🏆 <b>Достижения ({html.escape(cat_title)}) — стр. {page + 1}/{total_pages}</b>\n"]

    if not chunk:
        lines.append("<i>В этой категории пока нет достижений.</i>")
    else:
        for r in chunk:
            icon = html.escape(str(r["icon"] or "🏆"))
            title = html.escape(str(r["title"]))
            desc = html.escape(str(r["description"] or ""))
            metric = str(r["metric"])
            target = int(r["target_value"])
            reward = int(r["reward_coins"] or 0)

            cur_val = float(user[metric] or 0) if metric in user.keys() else 0.0

            if r["unlocked_at"]:
                rew_str = f" (+{reward} 🪙)" if reward > 0 else ""
                status = f"✅ <b>ПОЛУЧЕНО</b>{rew_str}"
            else:
                bar = _progress_bar(cur_val, target)
                cur_disp = int(round(cur_val))
                rew_str = f" | награда: <b>{reward} 🪙</b>" if reward > 0 else ""
                status = f"<code>[{bar}]</code> <b>{cur_disp}/{target}</b>{rew_str}"

            lines.append(f"{icon} <b>{title}</b> — <i>{desc}</i>\n   {status}")

    kb: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(
                text=("• Все" if cat == "all" else "Все"),
                callback_data="ach:list:all:0",
            ),
            InlineKeyboardButton(
                text=("• ⚔️ PvP" if cat == "pvp" else "⚔️ PvP"),
                callback_data="ach:list:pvp:0",
            ),
            InlineKeyboardButton(
                text=("• ☢️ Зоны" if cat == "hotzone" else "☢️ Зоны"),
                callback_data="ach:list:hotzone:0",
            ),
        ],
        [
            InlineKeyboardButton(
                text=("• ⏱ Онлайн" if cat == "online" else "⏱ Онлайн"),
                callback_data="ach:list:online:0",
            ),
            InlineKeyboardButton(
                text=("• 🛒 Магазин" if cat == "economy" else "🛒 Магазин"),
                callback_data="ach:list:economy:0",
            ),
            InlineKeyboardButton(
                text=("• 🎯 Bounty" if cat == "bounty" else "🎯 Bounty"),
                callback_data="ach:list:bounty:0",
            ),
        ],
    ]

    nav_row: list[InlineKeyboardButton] = []
    if page > 0:
        nav_row.append(InlineKeyboardButton(text="⬅️ Пред.", callback_data=f"ach:list:{cat}:{page - 1}"))
    if page + 1 < total_pages:
        nav_row.append(InlineKeyboardButton(text="След. ➡️", callback_data=f"ach:list:{cat}:{page + 1}"))
    if nav_row:
        kb.append(nav_row)

    kb.append([InlineKeyboardButton(text="⬅️ К моей статистике", callback_data="stats:me")])

    with contextlib.suppress(TelegramBadRequest):
        await callback.message.edit_text(
            "\n\n".join(lines),
            reply_markup=InlineKeyboardMarkup(inline_keyboard=kb),
            parse_mode="HTML",
        )
    await callback.answer()

