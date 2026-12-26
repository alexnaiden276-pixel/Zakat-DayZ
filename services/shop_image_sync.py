import asyncio
import html
import logging
import re
import socket
from typing import Any

import aiohttp
from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter
from aiogram.types import BufferedInputFile

logger = logging.getLogger(__name__)

WIKIGG_API = "https://dayz.wiki.gg/api.php"
FANDOM_API = "https://dayz.fandom.com/api.php"

WIKI_ENDPOINTS = (WIKIGG_API, FANDOM_API)

HEADERS = {
    "User-Agent": "ZakatDayZBot/1.0 (https://t.me; DayZ Server Shop Sync)",
    "Api-User-Agent": "ZakatDayZBot/1.0 (DayZ Server Shop Sync)",
    "Accept": "application/json",
}

IMG_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "image/avif,image/webp,image/apng,image/png,image/*,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

COLOR_SUFFIXES = (
    "_Black", "_Green", "_Tan", "_Camo", "_Olive", "_Brown",
    "_Blue", "_Red", "_Yellow", "_White", "_Grey", "_Gray", "_Pink", "_Orange",
    "_Beige", "_Khaki", "_Dark", "_Light", "_Camo1", "_Camo2",
    "_Desert", "_Winter", "_Gold", "_Natural", "_Woodland", "_Autumn", "_Summer",
    "_Wine", "_DarkGrey", "_NavyBlue", "_TK",
    "_BackLeft", "_BackRight", "_FrontLeft", "_FrontRight", "_Driver", "_CoDriver",
)

# Точечные соответствия игровых classname -> названий страниц на DayZ Wiki
CLASSNAME_ALIASES: dict[str, str] = {
    "AliceBag": "Field Backpack",
    "AmmoBox": "300 Round Box",
    "AmmoBox_00buck_10rnd": "12ga 00 Buckshots",
    "AmmoBox_12gaSlug_10rnd": "12ga Rifled Slugs",
    "AmmoBox_12gaRubberSlug_10Rnd": "12ga Rubber Slugs",
    "CivSedanDoors": "Olga 24",
    "CivSedanHood": "Olga 24",
    "HatchbackDoors": "Ada 4x4",
    "Hatchback_02_Door": "Gunter 2",
    "Sedan_02_Door": "Sarka 120",
    "Truck_01_Door": "M3S",
    "Offroad_02_Door": "M1025",
    "MilitaryBeret": "Military Beret",
    "LinenVest": "Linen Vest",
    "AyranBottle": "Ayran Bottle",
    "PileOfBricks": "Pile of Bricks",
    "SaltyMix": "Salty Mix",
    "SarmaCan": "Sarma Can",
    "SmallGlassBottle": "Small Glass Bottle",
    "SmallGlassBottle_Afza": "Afza",
    "SmallGlassBottle_Jallab": "Jallab",
    "SodaCan_Takola": "Takola",
    "SodaCan_ZumZam": "ZumZam",
    "Lassi_Mango": "Lassi",
    "Lassi_Masala": "Lassi",
    "Lassi_Mint": "Lassi",
}


def _strip_color_suffix(classname: str) -> str:
    cleaned = classname
    changed = True
    while changed:
        changed = False
        for suffix in COLOR_SUFFIXES:
            if cleaned.endswith(suffix):
                cleaned = cleaned[: -len(suffix)]
                changed = True
    return cleaned


def _build_query_variants(classname: str, display_name: str) -> list[str]:
    """Генерирует упорядоченный список поисковых запросов для Wiki."""
    variants: list[str] = []

    def _add(q: str) -> None:
        q = q.strip()
        if q and q not in variants:
            variants.append(q)

    if classname:
        base_cls = _strip_color_suffix(classname)

        if classname in CLASSNAME_ALIASES:
            _add(CLASSNAME_ALIASES[classname])
        if base_cls in CLASSNAME_ALIASES:
            _add(CLASSNAME_ALIASES[base_cls])

        _add(classname)
        if base_cls != classname:
            _add(base_cls)

        # Разделение CamelCase пробелами: AyranBottle -> Ayran Bottle
        for src in (classname, base_cls):
            camel_spaced = re.sub(r"([a-z])([A-Z])", r"\1 \2", src).replace("_", " ")
            _add(camel_spaced)

        # Разделение букв и цифр дефисом и пробелом: AK101 -> AK-101 / AK 101, CZ527 -> CZ-527 / CZ 527
        for src in (classname, base_cls):
            hyphenated = re.sub(r"([A-Za-z])(\d)", r"\1-\2", src).replace("_", " ")
            spaced = re.sub(r"([A-Za-z])(\d)", r"\1 \2", src).replace("_", " ")
            _add(hyphenated)
            _add(spaced)

        # Для коробок патронов вида AmmoBox_556x45_20Rnd -> пробовать центральную часть (556x45)
        if classname.startswith("AmmoBox_"):
            parts = classname.split("_")
            if len(parts) >= 2:
                _add(parts[1])

    if display_name:
        clean_title = re.sub(r"\(.*?\)", "", display_name).strip()
        _add(clean_title)

    return variants


async def _query_mediawiki_urls(
    session: aiohttp.ClientSession,
    api_url: str,
    query: str,
    diag: dict[str, str],
) -> list[str]:
    params = {
        "action": "query",
        "generator": "search",
        "gsrsearch": query,
        "gsrlimit": 5,
        "prop": "pageimages",
        "piprop": "original|thumbnail",
        "pithumbsize": 512,
        "format": "json",
        "formatversion": 2,
    }
    try:
        async with session.get(api_url, params=params, headers=HEADERS, timeout=15) as resp:
            ctype = (resp.headers.get("Content-Type") or "").lower()
            if resp.status != 200 or "json" not in ctype:
                diag.setdefault(
                    f"err_{api_url}",
                    f"{api_url}: HTTP {resp.status} ({ctype.split(';')[0]})",
                )
                return []
            data = await resp.json(content_type=None)
    except Exception as err:
        diag.setdefault(f"err_{api_url}", f"{api_url}: {type(err).__name__}: {err}")
        return []

    pages = data.get("query", {}).get("pages", [])
    pages.sort(key=lambda p: p.get("index", 999))

    urls: list[str] = []
    for page in pages:
        for key in ("original", "thumbnail"):
            img_url = page.get(key, {}).get("source")
            if img_url and any(ext in img_url.lower() for ext in (".png", ".jpg", ".jpeg", ".webp")):
                if img_url not in urls:
                    urls.append(img_url)
    return urls
async def _download_bytes(
    session: aiohttp.ClientSession,
    url: str,
    diag: dict[str, str],
) -> bytes | None:
    headers = dict(IMG_HEADERS)
    if "wiki.gg" in url:
        headers["Referer"] = "https://wiki.gg"
    elif "wikia.nocookie.net" in url or "fandom.com" in url:
        headers["Referer"] = "https://fandom.com"

    try:
        async with session.get(url, headers=headers, timeout=20, allow_redirects=True) as resp:
            ctype = (resp.headers.get("Content-Type") or "").lower()
            if resp.status == 200 and "image" in ctype:
                data = await resp.read()
                if len(data) > 500:
                    return data
            diag.setdefault("dl_err", f"DL HTTP {resp.status} ({ctype.split(';')[0]})")
    except Exception as err:
        diag.setdefault("dl_err", f"DL {type(err).__name__}: {err}")
    return None

async def _fetch_and_download_any_wiki(
    session: aiohttp.ClientSession,
    query: str,
    diag: dict[str, str],
) -> bytes | None:
    for api_url in WIKI_ENDPOINTS:
        urls = await _query_mediawiki_urls(session, api_url, query, diag)
        for img_url in urls[:3]:
            img_bytes = await _download_bytes(session, img_url, diag)
            if img_bytes:
                return img_bytes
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
            diag.setdefault("tg_err", f"TG ({storage_chat_id}): {err}")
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
    """Фоновая задача: ищет иконки на DayZ Wiki.gg / Fandom и обновляет БД."""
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

    connector = aiohttp.TCPConnector(family=socket.AF_INET, ssl=False)
    async with aiohttp.ClientSession(connector=connector) as http:
        for idx, row in enumerate(rows, start=1):
            item_id = int(row["id"])
            classname = str(row["game_classname"] or "").strip()
            display_name = str(row["display_name"] or "").strip()

            if idx == 1 or idx % 5 == 0 or idx == total:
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
            for query_variant in _build_query_variants(classname, display_name):
                img_bytes = await _fetch_and_download_any_wiki(http, query_variant, diag)
                if img_bytes:
                    break

            if not img_bytes:
                missing.append(f"{classname} ({display_name})")
                await asyncio.sleep(0.4)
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

            await asyncio.sleep(1.0)

    if missing:
        logger.warning(
            "[IMAGE_SYNC] Полный список ненайденных товаров (%d шт.):\n%s",
            len(missing),
            "\n".join(missing),
        )

    diag_block = ""
    if updated == 0 and diag:
        reasons = "\n".join(f"• <code>{html.escape(v)}</code>" for v in diag.values())
        diag_block = f"\n\n🩺 <b>Диагностика сбоев:</b>\n{reasons}"

    missing_preview = ""
    if missing:
        sample = "\n".join(f"• <code>{html.escape(m)}</code>" for m in missing[:20])
        extra = (
            f"\n<i>...и ещё {len(missing) - 20} шт. (полный список записан в логи сервера)</i>"
            if len(missing) > 20
            else ""
        )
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
