import contextlib
import html

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup

router = Router()


def _summary_markup() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🟢 Онлайн сервера", callback_data="summary:online")],
        [InlineKeyboardButton(text="🎯 Цели в розыске (Bounty)", callback_data="summary:bounty")],
        [InlineKeyboardButton(text="🏆 Лидеры группировок", callback_data="summary:groups")],
        [InlineKeyboardButton(text="🔪 Убийства", callback_data="summary:kills")],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="menu")],
    ])


def _back_to_summary_markup() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="summary")]
    ])


async def _safe_edit_or_answer(
    callback: CallbackQuery,
    text: str,
    markup: InlineKeyboardMarkup | None = None,
    parse_mode: str | None = "HTML",
) -> None:
    if callback.id == "0":
        await callback.message.answer(text, reply_markup=markup, parse_mode=parse_mode)
    else:
        with contextlib.suppress(TelegramBadRequest):
            await callback.message.edit_text(text, reply_markup=markup, parse_mode=parse_mode)
        with contextlib.suppress(TelegramBadRequest):
            await callback.answer()


@router.callback_query(F.data == "summary")
async def summary_menu(callback: CallbackQuery, db):
    overview = await db.get_global_bounty_overview(top_limit=3)
    total_bank = overview["total_bank"]
    total_targets = overview["total_targets"]
    top_targets = overview["top_targets"]

    bounty_lines = [
        "\n🎯 <b>Активная охота (Bounty):</b>",
        f"• Целей в розыске: <b>{total_targets}</b> | Общий банк: <b>{total_bank} 🪙</b>",
    ]
    if top_targets:
        medals = {1: "🥇", 2: "🥈", 3: "🥉"}
        for idx, t in enumerate(top_targets, start=1):
            nick = html.escape(str(t["target_nick"]))
            rew = int(t["total_reward"] or 0)
            sys_tag = " 🚨" if int(t["has_system"] or 0) == 1 else ""
            bounty_lines.append(f"  {medals.get(idx, f'{idx}.')} <code>{nick}</code> — <b>{rew} 🪙</b>{sys_tag}")

    text = "📊 <b>Сводка сервера</b>\n" + "\n".join(bounty_lines) + "\n\nВыберите раздел для подробностей:"
    await _safe_edit_or_answer(
        callback,
        text=text,
        markup=_summary_markup(),
    )


@router.callback_query(F.data == "summary:bounty")
async def summary_bounty(callback: CallbackQuery, db):
    targets = await db.get_active_bounty_targets()
    if not targets:
        text = "🎯 <b>Цели в розыске (Bounty):</b>\n\n<i>Сейчас на сервере нет активных заказов на головы.</i>"
    else:
        total_bank = sum(int(t["total_reward"] or 0) for t in targets)
        lines = [
            f"🎯 <b>Цели в розыске ({len(targets)}):</b>",
            f"💰 Общий призовой фонд: <b>{total_bank} 🪙</b>\n",
        ]
        for idx, t in enumerate(targets[:15], start=1):
            nick = html.escape(str(t["target_nick"]))
            rew = int(t["total_reward"] or 0)
            cnt = int(t["contracts_count"] or 1)
            sys_tag = " 🚨 <i>[Синдикат]</i>" if int(t["has_system"] or 0) == 1 else ""
            lines.append(f"{idx}. <code>{nick}</code> — <b>{rew} 🪙</b> (контрактов: {cnt}){sys_tag}")
        text = "\n".join(lines)

    await _safe_edit_or_answer(
        callback,
        text=text,
        markup=_back_to_summary_markup(),
    )


@router.callback_query(F.data == "summary:online")
async def online(callback: CallbackQuery, nitrado_api):
    with contextlib.suppress(TelegramBadRequest):
        await callback.answer("⏳ Загружаем список игроков...")

    count, nicks = await nitrado_api.get_online_players()
    if nicks:
        safe_nicks = [f"• <code>{html.escape(str(n))}</code>" for n in nicks]
        text = "<b>Игроки онлайн:</b>\n" + "\n".join(safe_nicks)
    elif count > 0:
        text = "<i>Список ников временно недоступен (обновляется в логах раз в 5 мин.).</i>"
    else:
        text = "<i>Сейчас на сервере никого нет.</i>"

    await _safe_edit_or_answer(
        callback,
        text=f"🟢 <b>Онлайн: {count}</b>\n\n{text}",
        markup=_back_to_summary_markup(),
    )


@router.callback_query(F.data == "summary:groups")
async def group_leaders(callback: CallbackQuery, db):
    rows = await db.fetchall(
        """
        WITH kills_agg AS (
            SELECT LOWER(TRIM(killer_nick)) AS nick_key,
                   COUNT(*) AS kills
            FROM pvp_kills
            WHERE killer_nick IS NOT NULL
              AND victim_nick IS NOT NULL
              AND LOWER(TRIM(killer_nick)) != LOWER(TRIM(victim_nick))
              AND LOWER(TRIM(killer_nick)) != '__legacy_killer__'
            GROUP BY LOWER(TRIM(killer_nick))
        )
        SELECT g.name,
               g.tag,
               u.game_nick,
               COALESCE(k.kills, u.kills, 0) AS kills
        FROM groups g
        JOIN users u ON u.id = g.leader_id
        LEFT JOIN kills_agg k ON k.nick_key = LOWER(TRIM(u.game_nick))
        ORDER BY kills DESC, g.name ASC
        LIMIT 10
        """
    )
    lines = [
        f"• <b>{html.escape(str(r['name']))} [{html.escape(str(r['tag']))}]</b> — "
        f"лидер <code>{html.escape(str(r['game_nick']))}</code>, убийств: <b>{r['kills']}</b>"
        for r in rows
    ]
    await _safe_edit_or_answer(
        callback,
        text="🏆 <b>Лидеры группировок:</b>\n" + ("\n".join(lines) or "<i>Данных пока нет.</i>"),
        markup=_back_to_summary_markup(),
    )


@router.callback_query(F.data == "summary:kills")
async def kill_leaders(callback: CallbackQuery, db):
    rows = await db.fetchall(
        """
        SELECT MIN(TRIM(killer_nick)) AS game_nick,
               COUNT(*) AS kills
        FROM pvp_kills
        WHERE killer_nick IS NOT NULL
          AND victim_nick IS NOT NULL
          AND LOWER(TRIM(killer_nick)) != LOWER(TRIM(victim_nick))
          AND LOWER(TRIM(killer_nick)) != '__legacy_killer__'
        GROUP BY LOWER(TRIM(killer_nick))
        HAVING COUNT(*) > 0
        ORDER BY kills DESC, game_nick ASC
        LIMIT 10
        """
    )
    medals = {1: "🥇", 2: "🥈", 3: "🥉"}
    lines = [
        f"{medals.get(idx, f'{idx}.')} <code>{html.escape(str(r['game_nick']))}</code> — <b>{r['kills']}</b>"
        for idx, r in enumerate(rows, start=1)
    ]
    await _safe_edit_or_answer(
        callback,
        text="🔪 <b>Топ игроков по убийствам:</b>\n" + ("\n".join(lines) or "<i>Данных пока нет.</i>"),
        markup=_back_to_summary_markup(),
    )


@router.callback_query(F.data == "restart")
async def restart(callback: CallbackQuery, settings):
    if callback.from_user.id not in settings.admin_ids:
        if callback.id != "0":
            await callback.answer("Недостаточно прав.", show_alert=True)
        else:
            await callback.message.answer("Недостаточно прав.")
        return

    markup = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Запросить рестарт", callback_data="restart:confirm")],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="menu")],
    ])
    text = (
        f"🕒 <b>Плановый рестарт:</b> {html.escape(str(settings.restart_at))}\n\n"
        "Отправить запрос немедленного рестарта сервера Nitrado?"
    )
    await _safe_edit_or_answer(callback, text=text, markup=markup)


@router.callback_query(F.data == "restart:confirm")
async def restart_confirm(callback: CallbackQuery, settings, nitrado_api):
    if callback.from_user.id not in settings.admin_ids:
        await callback.answer("Недостаточно прав.", show_alert=True)
        return

    with contextlib.suppress(TelegramBadRequest):
        await callback.message.edit_text("⏳ Отправляем запрос на рестарт сервера Nitrado...")
    with contextlib.suppress(TelegramBadRequest):
        await callback.answer()

    ok = await nitrado_api.restart_server()
    with contextlib.suppress(TelegramBadRequest):
        await callback.message.edit_text(
            "✅ Запрос рестарта успешно отправлен на сервер Nitrado."
            if ok
            else "❌ Не удалось отправить запрос рестарта (проверьте токен Nitrado или статус сервера)."
        )
