import time
from typing import TYPE_CHECKING

import aiosqlite

if TYPE_CHECKING:
    from database.db import Database


class ShopMixin:
    # ==================== МАГАЗИН: КАТЕГОРИИ ====================

    async def get_shop_categories(self: "Database") -> list[aiosqlite.Row]:
        return await self.fetchall(
            "SELECT * FROM shop_categories ORDER BY sort_order ASC, id ASC"
        )

    async def get_shop_category_by_id(self: "Database", cat_id: int) -> aiosqlite.Row | None:
        return await self.fetchone("SELECT * FROM shop_categories WHERE id = ?", (cat_id,))

    async def get_shop_category_by_slug(self: "Database", slug: str) -> aiosqlite.Row | None:
        return await self.fetchone(
            "SELECT * FROM shop_categories WHERE slug = ? COLLATE NOCASE",
            (slug.strip(),),
        )

    async def add_shop_category(self: "Database", title: str, slug: str | None = None) -> int:
        clean_title = title.strip()
        row = await self.fetchone("SELECT COALESCE(MAX(sort_order), 0) AS max_ord FROM shop_categories")
        next_ord = int(row["max_ord"] or 0) + 10
        if not slug:
            slug = f"cat_{int(time.time() * 1000)}"
        return await self.execute(
            "INSERT INTO shop_categories (slug, title, sort_order) VALUES (?, ?, ?)",
            (slug.strip(), clean_title, next_ord),
        )

    async def rename_shop_category(self: "Database", cat_id: int, new_title: str) -> None:
        await self.execute(
            "UPDATE shop_categories SET title = ? WHERE id = ?",
            (new_title.strip(), cat_id),
        )

    async def move_shop_category(self: "Database", cat_id: int, direction: str) -> None:
        """Меняет категорию местами с соседней ('up' или 'down')."""
        cats = await self.get_shop_categories()
        idx = next((i for i, c in enumerate(cats) if int(c["id"]) == cat_id), None)
        if idx is None:
            return
        swap_idx = idx - 1 if direction == "up" else idx + 1
        if swap_idx < 0 or swap_idx >= len(cats):
            return

        c1, c2 = cats[idx], cats[swap_idx]
        ord1, ord2 = int(c1["sort_order"]), int(c2["sort_order"])
        if ord1 == ord2:
            ord1, ord2 = idx * 10, swap_idx * 10

        async with self.transaction() as db:
            await db.execute("UPDATE shop_categories SET sort_order = ? WHERE id = ?", (ord2, c1["id"]))
            await db.execute("UPDATE shop_categories SET sort_order = ? WHERE id = ?", (ord1, c2["id"]))

    async def count_category_contents(self: "Database", slug: str) -> tuple[int, int]:
        r_items = await self.fetchone(
            "SELECT COUNT(*) AS cnt FROM shop_items WHERE category = ? COLLATE NOCASE", (slug,)
        )
        r_subs = await self.fetchone(
            "SELECT COUNT(*) AS cnt FROM shop_subcategories WHERE category = ? COLLATE NOCASE", (slug,)
        )
        return int(r_items["cnt"] or 0), int(r_subs["cnt"] or 0)

    async def delete_shop_category(self: "Database", cat_id: int, cascade: bool = False) -> bool:
        cat = await self.get_shop_category_by_id(cat_id)
        if not cat:
            return False
        slug = str(cat["slug"])
        items_cnt, subs_cnt = await self.count_category_contents(slug)
        if (items_cnt > 0 or subs_cnt > 0) and not cascade:
            return False

        async with self.transaction() as db:
            if cascade:
                await db.execute("DELETE FROM shop_items WHERE category = ? COLLATE NOCASE", (slug,))
                await db.execute("DELETE FROM shop_subcategories WHERE category = ? COLLATE NOCASE", (slug,))
            await db.execute("DELETE FROM shop_categories WHERE id = ?", (cat_id,))
            return True

    # ==================== МАГАЗИН: ПОДКАТЕГОРИИ ====================

    async def get_subcategories(self: "Database", category: str) -> list[aiosqlite.Row]:
        return await self.fetchall(
            "SELECT * FROM shop_subcategories WHERE category = ? COLLATE NOCASE ORDER BY name ASC",
            (category,),
        )

    async def get_subcategory(self: "Database", sub_id: int) -> aiosqlite.Row | None:
        return await self.fetchone("SELECT * FROM shop_subcategories WHERE id = ?", (sub_id,))

    async def add_subcategory(self: "Database", category: str, name: str) -> int:
        clean_name = name.strip()
        existing = await self.fetchone(
            "SELECT id FROM shop_subcategories WHERE category = ? COLLATE NOCASE AND name = ? COLLATE NOCASE",
            (category, clean_name),
        )
        if existing:
            return int(existing["id"])
        return await self.execute(
            "INSERT INTO shop_subcategories (category, name) VALUES (?, ?)",
            (category, clean_name),
        )

    async def rename_subcategory(self: "Database", sub_id: int, new_name: str) -> None:
        await self.execute(
            "UPDATE shop_subcategories SET name = ? WHERE id = ?",
            (new_name.strip(), sub_id),
        )

    async def delete_subcategory(self: "Database", sub_id: int) -> None:
        """Удаляет подкатегорию; товары из неё остаются в корне категории (subcategory_id = NULL)."""
        await self.execute("DELETE FROM shop_subcategories WHERE id = ?", (sub_id,))
    # ==================== МАГАЗИН: ТОВАРЫ ====================

    async def get_shop_items(self: "Database", category: str, subcategory_id: int | None = None) -> list[aiosqlite.Row]:
        if subcategory_id is None:
            return await self.fetchall(
                "SELECT * FROM shop_items WHERE category = ? COLLATE NOCASE AND subcategory_id IS NULL ORDER BY id ASC",
                (category,),
            )
        return await self.fetchall(
            "SELECT * FROM shop_items WHERE category = ? COLLATE NOCASE AND subcategory_id = ? ORDER BY id ASC",
            (category, subcategory_id),
        )

    async def get_all_category_items_with_sub(self: "Database", category: str) -> list[aiosqlite.Row]:
        """Возвращает все товары категории вместе с названием подкатегории (для админ-списка)."""
        return await self.fetchall(
            """
            SELECT i.*, s.name AS sub_name
            FROM shop_items i
            LEFT JOIN shop_subcategories s ON s.id = i.subcategory_id
            WHERE i.category = ? COLLATE NOCASE
            ORDER BY COALESCE(s.name, ''), i.id ASC
            """,
            (category,),
        )

    async def get_shop_item(self: "Database", item_id: int) -> aiosqlite.Row | None:
        return await self.fetchone("SELECT * FROM shop_items WHERE id = ?", (item_id,))

    async def add_shop_item(
        self: "Database",
        category: str,
        display_name: str,
        game_classname: str,
        price: int,
        subcategory_id: int | None = None,
        photo_file_id: str | None = None,
    ) -> int:
        return await self.execute(
            """INSERT INTO shop_items (category, subcategory_id, display_name, game_classname, price, photo_file_id)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (
                category.strip(),
                subcategory_id,
                display_name.strip(),
                game_classname.strip(),
                max(0, int(price)),
                photo_file_id,
            ),
        )

    async def duplicate_shop_item(self: "Database", item_id: int) -> int | None:
        item = await self.get_shop_item(item_id)
        if not item:
            return None
        return await self.add_shop_item(
            category=str(item["category"]),
            display_name=f"{item['display_name']} (копия)",
            game_classname=str(item["game_classname"]),
            price=int(item["price"]),
            subcategory_id=item["subcategory_id"],
            photo_file_id=item["photo_file_id"],
        )

    async def update_shop_item_field(self: "Database", item_id: int, field: str, value: str | int | None) -> None:
        if field not in ("category", "subcategory_id", "display_name", "game_classname", "price", "photo_file_id"):
            raise ValueError(f"Недопустимое поле товара: {field}")
        await self.execute(f"UPDATE shop_items SET {field} = ? WHERE id = ?", (value, item_id))

    async def delete_shop_item(self: "Database", item_id: int) -> None:
        await self.execute("DELETE FROM shop_items WHERE id = ?", (item_id,))

    # ==================== МАГАЗИН: УМНЫЙ ПОИСК ТОВАРОВ ====================

    async def search_shop_items(self: "Database", query: str, limit: int = 80) -> list[aiosqlite.Row]:
        """
        Умный поиск товаров по названию, game_classname, категории и подкатегории.
        Решает проблему SQLite с регистром кириллицы и понимает игровой сленг DayZ.
        """
        raw = (query or "").strip().lower()
        if not raw:
            return []

        norm_query = " ".join(raw.replace("ё", "е").split())

        aliases: dict[str, tuple[str, ...]] = {
            "калаш": ("ак", "ak", "akm", "ak74", "aks74u", "ka-"),
            "ак": ("ak", "калаш", "ka-"),
            "мка": ("m4", "m16", "м4", "м16"),
            "эмка": ("m4", "m16", "м4", "м16"),
            "свд": ("vsd", "svd"),
            "всс": ("vss", "винторез"),
            "винторез": ("vss", "всс"),
            "вал": ("asval", "val"),
            "мосинка": ("mosin", "мосин"),
            "тундра": ("winchester", "tundra", "винчестер"),
            "блейзер": ("b95", "blaze"),
            "глушак": ("suppressor", "глушитель"),
            "прицел": ("optic", "scope", "псо", "acog", "kashtan", "hunting"),
            "пнв": ("nvg", "ночного"),
            "гвозди": ("nail", "nailbox"),
            "пластид": ("plastic", "explosive", "взрывчатка"),
            "детонатор": ("detonator", "remote"),
            "замок": ("codelock", "combinationlock"),
            "бочка": ("barrel",),
            "палатка": ("tent",),
            "машина": ("ada", "olga", "sarka", "gunter", "humvee", "truck", "авто"),
            "колесо": ("wheel",),
            "аккум": ("battery", "аккумулятор"),
            "радиатор": ("radiator",),
            "свеча": ("sparkplug", "glowplug"),
            "медицина": ("bandage", "saline", "morphine", "epinephrine", "tetracycline", "бинт", "морфин"),
            "еда": ("bacon", "beans", "peaches", "spaghetti", "tuna", "canteen"),
        }
        search_variants: set[str] = {norm_query}
        for key_word, syns in aliases.items():
            if key_word in norm_query:
                for syn in syns:
                    search_variants.add(norm_query.replace(key_word, syn))

        rows = await self.fetchall(
            """
            SELECT
                i.*,
                c.title AS cat_title,
                s.name AS sub_name
            FROM shop_items i
            LEFT JOIN shop_categories c ON c.slug = i.category COLLATE NOCASE
            LEFT JOIN shop_subcategories s ON s.id = i.subcategory_id
            ORDER BY i.id ASC
            """
        )

        scored: list[tuple[int, aiosqlite.Row]] = []

        for row in rows:
            name_norm = str(row["display_name"] or "").lower().replace("ё", "е")
            cls_norm = str(row["game_classname"] or "").lower().replace("ё", "е")
            cat_norm = str(row["cat_title"] or row["category"] or "").lower().replace("ё", "е")
            sub_norm = str(row["sub_name"] or "").lower().replace("ё", "е")
            full_blob = f"{name_norm} {class_norm if (class_norm := cls_norm) else ''} {cat_norm} {sub_norm}"

            best_score = 0
            for variant in search_variants:
                tokens = [t for t in variant.split() if len(t) >= 1]
                if not tokens:
                    continue
                if not all(tok in full_blob for tok in tokens):
                    continue

                if name_norm == variant or cls_norm == variant:
                    score = 100
                elif name_norm.startswith(variant) or cls_norm.startswith(variant):
                    score = 80
                elif variant in name_norm:
                    score = 60
                elif variant in cls_norm:
                    score = 50
                else:
                    score = 30

                if score > best_score:
                    best_score = score

            if best_score > 0:
                scored.append((best_score, row))

        scored.sort(key=lambda pair: (-pair[0], str(pair[1]["display_name"] or "").lower()))
        return [row for _, row in scored[:limit]]

    # ==================== МАГАЗИН: ЗАКАЗЫ ====================

    async def create_shop_order(
        self: "Database",
        user_id: int,
        telegram_id: int,
        items_summary: str,
        x: float,
        z: float,
    ) -> int:
        return await self.execute(
            """INSERT INTO shop_orders (user_id, telegram_id, items_summary, x, z, status)
               VALUES (?, ?, ?, ?, ?, 'pending')""",
            (user_id, telegram_id, items_summary, x, z),
        )

    async def pop_pending_shop_orders(self: "Database") -> list[dict]:
        """Атомарно извлекает все pending-заказы и переводит их в статус delivered."""
        async with self.transaction() as db:
            cur = await db.execute(
                "SELECT * FROM shop_orders WHERE status = 'pending' ORDER BY id ASC"
            )
            rows = [dict(r) for r in await cur.fetchall()]
            if rows:
                ids = [r["id"] for r in rows]
                placeholders = ",".join("?" for _ in ids)
                await db.execute(
                    f"UPDATE shop_orders SET status = 'delivered' WHERE id IN ({placeholders})",
                    tuple(ids),
                )
            return rows
