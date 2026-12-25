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
HEADERS = {"User-Agent": "ZakatDayZBot/1.0 (Shop Image Sync)"}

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


async def _fetch_wiki_image_url(session: aiohttp.ClientSession, query: str) -> str | None:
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
                return None
            data = await resp.json()
    except Exception as err:
        logger.debug("Wiki API error for '%s': %s", query, err)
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
                return await resp.read()
    except Exception as err:
        logger.debug("Download error for %s: %s", url, err)
    return None


async def _get_telegram_file_id(
    bot: Bot,
    storage_chat_id: int,
    img_bytes: bytes,
    filename: str,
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
    """Фоновая задача: ищет на DayZ Wiki иконки для товаров без photo_file_id и обновляет БД."""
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
                        f"⏳ <b>Загрузка картинок с DayZ Wiki...</b>\n\n"
                        f"• Обработано: <b>{idx} / {total}</b>\n"
                        f"• Загружено фото: <b>{updated}</b>\n"
                        f"• Не найдено: <b>{len(missing)}</b>\n"
                        f"• Текущий: <code>{html.escape(classname or display_name)}</code>"
                    ),
                )

            img_url: str | None = None
            if classname:
                img_url = await _fetch_wiki_image_url(http, classname)
                if not img_url:
                    base_cls = _strip_color_suffix(classname)
                    if base_cls != classname:
                        img_url = await _fetch_wiki_image_url(http, base_cls)

            if not img_url and display_name:
                clean_title = re.sub(r"\(.*?\)", "", display_name).strip()
                if clean_title:
                    img_url = await _fetch_wiki_image_url(http, clean_title)

            if not img_url:
                missing.append(f"{classname} ({display_name})")
                await asyncio.sleep(0.35)
                continue

            img_bytes = await _download_bytes(http, img_url)
            if not img_bytes:
                missing.append(f"{classname} ({display_name})")
                await asyncio.sleep(0.35)
                continue

            file_id = await _get_telegram_file_id(
                bot=bot,
                storage_chat_id=storage_chat_id,
                img_bytes=img_bytes,
                filename=f"{classname or item_id}.png",
            )
            if file_id:
                await db.execute(
                    "UPDATE shop_items SET photo_file_id = ? WHERE id = ?",
                    (file_id, item_id),
                )
                updated += 1
            else:
                missing.append(f"{classname} ({display_name})")

            # Пауза 1.2 сек для защиты от лимитов Telegram и Wiki API
            await asyncio.sleep(1.2)

    missing_preview = ""
    if missing:
        sample = "\n".join(f"• <code>{html.escape(m)}</code>" for m in missing[:15])
        extra = f"\n<i>...и ещё {len(missing) - 15} шт.</i>" if len(missing) > 15 else ""
        missing_preview = f"\n\n⚠️ <b>Не нашлись на Wiki ({len(missing)}):</b>\n{sample}{extra}"

    await _safe_edit_status(
        bot,
        status_chat_id,
        status_message_id,
        (
            f"✅ <b>Синхронизация картинок завершена!</b>\n\n"
            f"• Всего проверено: <b>{total}</b>\n"
            f"• Успешно привязано: <b>{updated}</b>\n"
            f"• Остались без фото: <b>{len(missing)}</b>"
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

