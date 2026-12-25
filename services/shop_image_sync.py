import asyncio
import html
import logging
import re
from typing import Any

import aiohttp
from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter
from aiogram.types import BufferedInputFile

logger = logging.getLogger(__name__)

WIKI_API_URL = "https://wiki.gg"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json,image/webp,image/png,*/*;q=0.8",
}

# Прямые зеркала иконок предметов DayZ на GitHub (без Cloudflare)
GITHUB_ICON_TEMPLATES = (
    "https://githubusercontent.com{cls}.png",
    "https://githubusercontent.com{cls}.png",
    "https://githubusercontent.com{cls}.png",
    "https://githubusercontent.com{cls}.png",
)

COLOR_SUFFIXES = (
    "_Black", "_Green", "_Tan", "_Camo", "_Olive", "_Brown",
    "_Blue", "_Red", "_Yellow", "_White", "_Grey", "_Pink", "_Orange",
    "_Beige", "_Khaki", "_Dark", "_Light", "_Camo1", "_Camo2",
)


def _strip_color_suffix(classname: str) -> str:
    for suffix in COLOR_SUFFIXES:
        if classname.endswith(suffix):
            return classname[: -len(suffix)]
    return classname


async def _find_direct_github_icon(
    session: aiohttp.ClientSession,
    classname: str,
) -> bytes | None:
    """Проверяет прямые ссылки на PNG-иконки по точному game_classname."""
    variants = [classname]
    base = _strip_color_suffix(classname)
    if base != classname:
        variants.append(base)

    for variant in variants:
        for tpl in GITHUB_ICON_TEMPLATES:
            url = tpl.format(cls=variant)
            try:
                async with session.get(url, headers=HEADERS, timeout=10) as resp:
                    if resp.status == 200:
                        data = await resp.read()
                        if len(data) > 500:
                            return data
            except Exception:
                continue
    return None


async def _fetch_wiki_image_url(
    session: aiohttp.ClientSession,
    query: str,
    diag: dict[str, str],
) -> str | None:
    params = {
        "action": "query",
        "generator": "search",
        "gsrsearch": query,
        "gsrlimit": 3,
        "prop": "pageimages",
        "piprop": "original",
        "format": "json",
        "formatversion": 2,
    }
    try:
        async with session.get(WIKI_API_URL, params=params, headers=HEADERS, timeout=15) as resp:
            if resp.status != 200:
                diag.setdefault("wiki_err", f"Wiki HTTP {resp.status}")
                return None
            data = await resp.json()
    except Exception as err:
        diag.setdefault("wiki_err", f"Wiki net: {type(err).__name__}")
        return None

    pages = data.get("query", {}).get("pages", [])
    pages.sort(key=lambda p: p.get("index", 999))

    for page in pages:
        img_url = page.get("original", {}).get("source")
        if img_url and img_url.lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
            return img_url
    return None


async def _download_bytes(session: aiohttp.ClientSession, url: str) -> bytes | None:
    try:
        async with session.get(url, headers=HEADERS, timeout=20) as resp:
            if resp.status == 200:
                data = await resp.read()
                return data if len(data) > 500 else None
    except Exception as err:
        logger.debug("Download error for %s: %s", url, err)
    return None


async def _get_telegram_file_id(
    bot: Bot,
    storage_chat_id: int,
    img_bytes: bytes,
    filename: str,
    diag: dict[str, str],
) -> str | None:
    for attempt in range(2):
        try:
            photo = BufferedInputFile(img_bytes, filename=filename)
            msg = await bot.send_photo(
                chat_id=storage_chat_id,
                photo=photo,
                disable_notification=True,
            )
            file_id = msg.photo[-1].file_id
            try:
                await bot.delete_message(chat_id=storage_chat_id, message_id=msg.message_id)
            except Exception:
                pass
            return file_id
        except TelegramRetryAfter as retry_err:
            await asyncio.sleep(retry_err.retry_after + 1)
        except Exception as err:
            diag.setdefault("tg_err", f"TG upload ({storage_chat_id}): {err}")
            logger.warning("Ошибка загрузки %s в Telegram: %s", filename, err)
            if attempt == 0:
                await asyncio.sleep(1.5)
    return None


async def sync_missing_shop_images(
    bot: Bot,
    db: Any,
    status_chat_id: int,
    status_message_id: int,
    storage_chat_id: int,
) -> None:
    """Фоновая задача: ищет иконки для товаров без photo_file_id и обновляет БД."""
    rows = await db.fetchall(
        """
        SELECT id, display_name, game_classname
        FROM shop_items
        WHERE photo_file_id IS NULL OR TRIM(photo_file_id) = ''
        ORDER BY id ASC
        """
    )
    total = len(rows)
    if total == 0:
        await _safe_edit_status(
            bot,
            status_chat_id,
            status_message_id,
            "✅ <b>Все товары в магазине уже имеют картинки!</b>",
        )
        return

    updated = 0
    missing: list[str] = []
    diag: dict[str, str] = {}

    async with aiohttp.ClientSession() as http:
        for idx, row in enumerate(rows, start=1):
            item_id = int(row["id"])
            classname = str(row["game_classname"] or "").strip()
            display_name = str(row["display_name"] or "").strip()

            if idx == 1 or idx % 10 == 0 or idx == total:
                await _safe_edit_status(
                    bot,
                    status_chat_id,
                    status_message_id,
                    (
                        f"⏳ <b>Загрузка картинок для магазина...</b>\n\n"
                        f"• Обработано: <b>{idx} / {total}</b>\n"
                        f"• Загружено фото: <b>{updated}</b>\n"
                        f"• Не найдено: <b>{len(missing)}</b>\n"
                        f"• Текущий: <code>{html.escape(classname or display_name)}</code>"
                    ),
                )

            img_bytes: bytes | None = None

            # 1. Пробуем прямые зеркала PNG-иконок на GitHub
            if classname:
                img_bytes = await _find_direct_github_icon(http, classname)

            # 2. Если на GitHub нет — ищем через DayZ Wiki API
            if not img_bytes:
                img_url: str | None = None
                if classname:
                    img_url = await _fetch_wiki_image_url(http, classname, diag)
                    if not img_url:
                        base_cls = _strip_color_suffix(classname)
                        if base_cls != classname:
                            img_url = await _fetch_wiki_image_url(http, base_cls, diag)

                if not img_url and display_name:
                    clean_title = re.sub(r"\(.*?\)", "", display_name).strip()
                    if clean_title:
                        img_url = await _fetch_wiki_image_url(http, clean_title, diag)

                if img_url:
                    img_bytes = await _download_bytes(http, img_url)

            if not img_bytes:
                missing.append(f"{classname} ({display_name})")
                await asyncio.sleep(0.25)
                continue

            file_id = await _get_telegram_file_id(
                bot=bot,
                storage_chat_id=storage_chat_id,
                img_bytes=img_bytes,
                filename=f"{classname or item_id}.png",
                diag=diag,
            )
            if file_id:
                await db.execute(
                    "UPDATE shop_items SET photo_file_id = ? WHERE id = ?",
                    (file_id, item_id),
                )
                updated += 1
            else:
                missing.append(f"{classname} ({display_name})")

            await asyncio.sleep(1.1)

    diag_block = ""
    if updated == 0 and diag:
        reasons = "\n".join(f"• <code>{html.escape(v)}</code>" for v in diag.values())
        diag_block = f"\n\n🩺 <b>Диагностика сбоев:</b>\n{reasons}"

    missing_preview = ""
    if missing:
        sample = "\n".join(f"• <code>{html.escape(m)}</code>" for m in missing[:15])
        extra = f"\n<i>...и ещё {len(missing) - 15} шт.</i>" if len(missing) > 15 else ""
        missing_preview = f"\n\n⚠️ <b>Не нашлись ({len(missing)}):</b>\n{sample}{extra}"

    await _safe_edit_status(
        bot,
        status_chat_id,
        status_message_id,
        (
            f"✅ <b>Синхронизация картинок завершена!</b>\n\n"
            f"• Всего проверено: <b>{total}</b>\n"
            f"• Успешно привязано: <b>{updated}</b>\n"
            f"• Остались без фото: <b>{len(missing)}</b>"
            f"{diag_block}"
            f"{missing_preview}"
        ),
    )


async def _safe_edit_status(bot: Bot, chat_id: int, message_id: int, text: str) -> None:
    try:
        await bot.edit_message_text(
            chat_id=chat_id,
            message_id=message_id,
            text=text,
            parse_mode="HTML",
        )
    except TelegramBadRequest:
        pass
    except Exception as err:
        logger.debug("Не удалось обновить статус загрузки фото: %s", err)
