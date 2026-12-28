import asyncio
from ftplib import FTP, error_perm
from io import BytesIO
import json
import logging
import math
import os
from pathlib import Path
import re
import tempfile
from typing import Any

from services.nitrado.ftp_client import NitradoFTPMixin

logger = logging.getLogger(__name__)


class NitradoControlMixin(NitradoFTPMixin):
    """Управление сервером: бан-лист, JSON-спавны магазина, ограждения/калибровка территорий, рейд-тайм, вайпы и погода."""

    SHOP_JSON_FILENAME = "custom/shop_spawns.json"
    TERRITORY_JSON_FILENAME = "custom/territory_event.json"

    backup_dir: Path
    _bans_lock: asyncio.Lock
    _xml_lock: asyncio.Lock

    async def restart_server(self, message: str | None = None) -> bool:
        raise NotImplementedError

    async def stop_server(self) -> bool:
        raise NotImplementedError

    async def start_server(self) -> bool:
        raise NotImplementedError

    async def get_settings(self) -> dict[str, Any] | None:
        raise NotImplementedError

    async def update_setting(self, category: str, key: str, value: str) -> bool:
        raise NotImplementedError

    # ==================== БАН-ЛИСТ NITRADO ====================

    async def get_ban_list(self) -> list[str]:
        """Возвращает актуальный список забаненных игроков из настроек Nitrado (general.bans)."""
        settings_dict = await self.get_settings()
        if not settings_dict:
            return []
        raw_bans = (settings_dict.get("general") or {}).get("bans", "") or ""
        return [line.strip() for line in str(raw_bans).splitlines() if line.strip()]

    async def get_banned_players(self) -> list[str]:
        """Алиас для совместимости с handlers/ban_admin.py."""
        return await self.get_ban_list()

    async def ban_player(self, identifier: str) -> bool:
        """Добавляет 44-символьный Bohemia/PSN ID (или ник) игрока в бан-лист Nitrado (general.bans)."""
        clean_id = identifier.strip()
        if not clean_id:
            return False

        target_id = clean_id
        find_id = getattr(self, "find_player_id_in_logs", None)
        if callable(find_id) and len(clean_id) < 30:
            resolved_id = await find_id(clean_id)
            if resolved_id:
                target_id = resolved_id

        async with self._bans_lock:
            settings_dict = await self.get_settings()
            if settings_dict is None:
                logger.error(
                    "Не удалось загрузить текущие настройки Nitrado перед баном %s — отмена во избежание затирания бан-листа",
                    target_id,
                )
                return False
            raw_bans = (settings_dict.get("general") or {}).get("bans", "") or ""
            current = [line.strip() for line in str(raw_bans).splitlines() if line.strip()]
            if any(item.lower() in (clean_id.lower(), target_id.lower()) for item in current):
                return True
            current.append(target_id)
            ok = await self.update_setting("general", "bans", "\n".join(current))
            if ok:
                await asyncio.sleep(0.5)
            return ok

    async def unban_player(self, identifier: str, db: Any = None) -> bool:
        """Удаляет ник и/или 44-символьный Bohemia/PSN ID игрока из бан-листа Nitrado (general.bans)."""
        clean_id = identifier.strip()
        if not clean_id:
            return False

        candidates = {clean_id}
        if len(clean_id) < 30:
            find_id = getattr(self, "find_player_id_in_logs", None)
            if callable(find_id):
                resolved_id = await find_id(clean_id)
                if resolved_id:
                    candidates.add(resolved_id)

            if db is not None and hasattr(db, "get_known_player_full_id_by_nick"):
                cached_id = await db.get_known_player_full_id_by_nick(clean_id)
                if cached_id:
                    candidates.add(cached_id)

        candidates_lower = {c.lower() for c in candidates}

        async with self._bans_lock:
            settings_dict = await self.get_settings()
            if settings_dict is None:
                logger.error("Не удалось загрузить текущие настройки Nitrado перед разбаном %s", clean_id)
                return False
            raw_bans = (settings_dict.get("general") or {}).get("bans", "") or ""
            current = [line.strip() for line in str(raw_bans).splitlines() if line.strip()]
            updated = [item for item in current if item.lower() not in candidates_lower]
            if len(updated) == len(current):
                return True
            ok = await self.update_setting("general", "bans", "\n".join(updated))
            if ok:
                await asyncio.sleep(0.5)
            return ok
    # ==================== УПРАВЛЕНИЕ JSON-СПАВНАМИ МАГАЗИНА ====================

    @staticmethod
    def _append_json_spawns_sync(
        host: str,
        port: int,
        username: str,
        password: str,
        items: list[dict[str, Any]],
        x: float,
        y_height: float,
        z: float,
        radius: float = 4.0,
        terrain_map: Any = None,
    ) -> bool:
        ftp = NitradoFTPMixin._open_ftp(host, port, username, password, timeout=8)
        try:
            custom_dir = NitradoFTPMixin._find_custom_dir_sync(ftp)
            if not custom_dir:
                return False

            ftp.cwd("/")
            ftp.cwd(custom_dir)

            existing_objects: list[dict[str, Any]] = []
            try:
                buf = BytesIO()
                ftp.retrbinary("RETR shop_spawns.json", buf.write)
                raw_text = buf.getvalue().decode("utf-8", errors="ignore").strip()
                if raw_text:
                    parsed = json.loads(raw_text)
                    if isinstance(parsed, dict) and isinstance(parsed.get("Objects"), list):
                        existing_objects = parsed["Objects"]
            except Exception:
                existing_objects = []

            idx = 0
            max_radius = max(radius, 1.5)
            for item in items:
                safe_cls = re.sub(r"[^A-Za-z0-9_]", "", str(item["game_classname"]).strip())
                if not safe_cls:
                    continue
                qty = max(1, int(item.get("qty", 1)))
                for _ in range(qty):
                    if idx == 0:
                        px, pz = round(x, 3), round(z, 3)
                    else:
                        ring = (idx - 1) // 6 + 1
                        slot = (idx - 1) % 6
                        angle = (slot * (2 * math.pi / 6)) + (ring * 0.5)
                        offset = min(max_radius, ring * 1.2)
                        px = round(x + math.cos(angle) * offset, 3)
                        pz = round(z + math.sin(angle) * offset, 3)

                    if terrain_map is not None and getattr(terrain_map, "is_loaded", False):
                        ground_y = terrain_map.get_height(px, pz)
                        base_y = ground_y if ground_y is not None else y_height
                        py = round(base_y + 0.25, 3)
                    else:
                        py = round(y_height + 0.15, 3)

                    existing_objects.append({
                        "name": safe_cls,
                        "pos": [px, py, pz],
                        "ypr": [0.0, 0.0, 0.0],
                        "scale": 1.0,
                        "enableCEPersistency": 0,
                        "customString": "",
                    })
                    idx += 1

            payload = json.dumps({"Objects": existing_objects}, ensure_ascii=False, indent=4).encode("utf-8")
            NitradoFTPMixin._atomic_ftp_write(ftp, "shop_spawns.json", payload)
            logger.info("Записано %d объектов в %s/shop_spawns.json (всего в файле: %d)", idx, custom_dir, len(existing_objects))
            return True
        finally:
            NitradoFTPMixin._close_ftp(ftp)

    async def append_json_spawn_orders(
        self,
        items: list[dict[str, Any]],
        x: float,
        y_height: float,
        z: float,
        radius: float = 4.0,
        terrain_map: Any = None,
    ) -> bool:
        """Добавляет заказанные товары в custom/shop_spawns.json с 3D-координатами [X, Высота, Z]."""
        creds = await self._get_ftp_credentials()
        if not creds:
            return False
        try:
            async with self._xml_lock, self._ftp_semaphore:
                return await asyncio.wait_for(
                    asyncio.to_thread(
                        self._append_json_spawns_sync,
                        *creds,
                        items,
                        x,
                        y_height,
                        z,
                        radius,
                        terrain_map,
                    ),
                    timeout=12.0,
                )
        except Exception as e:
            logger.error("Ошибка при записи позиций в %s: %s", self.SHOP_JSON_FILENAME, e)
            return False

    @staticmethod
    def _clear_json_spawns_sync(host: str, port: int, username: str, password: str) -> bool:
        ftp = NitradoFTPMixin._open_ftp(host, port, username, password, timeout=8)
        try:
            custom_dir = NitradoFTPMixin._find_custom_dir_sync(ftp)
            if not custom_dir:
                return False

            ftp.cwd("/")
            ftp.cwd(custom_dir)

            empty_payload = json.dumps({"Objects": []}, ensure_ascii=False, indent=4).encode("utf-8")
            NitradoFTPMixin._atomic_ftp_write(ftp, "shop_spawns.json", empty_payload)
            logger.info("Файл %s/shop_spawns.json успешно очищен после рестарта.", custom_dir)
            return True
        finally:
            NitradoFTPMixin._close_ftp(ftp)

    async def clear_json_spawn_orders(self) -> bool:
        """Очищает custom/shop_spawns.json после рестарта сервера."""
        creds = await self._get_ftp_credentials()
        if not creds:
            return False
        try:
            async with self._xml_lock, self._ftp_semaphore:
                return await asyncio.wait_for(
                    asyncio.to_thread(self._clear_json_spawns_sync, *creds),
                    timeout=12.0,
                )
        except Exception as e:
            logger.error("Ошибка при очистке %s: %s", self.SHOP_JSON_FILENAME, e)
            return False
    # ==================== ОГРАЖДЕНИЯ И КАЛИБРОВКА ТЕРРИТОРИЙ (JSON) ====================

    @staticmethod
    def _ensure_spawner_in_cfggameplay(ftp: FTP, mission_dir: str, spawner_rel_path: str) -> None:
        """Гарантирует, что путь к JSON-файлу территорий прописан в objectSpawnersArr внутри cfggameplay.json."""
        try:
            ftp.cwd("/")
            ftp.cwd(mission_dir)
            buf = BytesIO()
            ftp.retrbinary("RETR cfggameplay.json", buf.write)
            raw_json = buf.getvalue().decode("utf-8", errors="ignore")
            data = json.loads(raw_json)
            if not isinstance(data, dict):
                return

            worlds_data = data.setdefault("WorldsData", {})
            spawners = worlds_data.get("objectSpawnersArr")
            if not isinstance(spawners, list):
                spawners = []
                worlds_data["objectSpawnersArr"] = spawners

            if spawner_rel_path not in spawners:
                spawners.append(spawner_rel_path)
                updated_bytes = json.dumps(data, ensure_ascii=False, indent=4).encode("utf-8")
                NitradoFTPMixin._atomic_ftp_write(ftp, "cfggameplay.json", updated_bytes)
                logger.info("[TERRITORY] Добавлен %s в objectSpawnersArr (cfggameplay.json)", spawner_rel_path)
        except Exception as err:
            logger.warning("[TERRITORY] Не удалось проверить/обновить cfggameplay.json: %s", err)

    @staticmethod
    def _sync_territory_enclosures_sync(
        host: str,
        port: int,
        username: str,
        password: str,
        presets: list[dict[str, Any]],
        open_preset_ids: set[int],
        calibration_preset: dict[str, Any] | None = None,
        enclosures_enabled: bool = True,
        y_fallback: float = 100.0,
        terrain_map: Any = None,
    ) -> bool:
        ftp = NitradoFTPMixin._open_ftp(host, port, username, password, timeout=10)
        try:
            mission_dir = NitradoFTPMixin._find_mission_dir_sync(ftp)
            custom_dir = NitradoFTPMixin._find_custom_dir_sync(ftp)
            if not custom_dir:
                return False

            has_any_objects = bool(calibration_preset) or (
                enclosures_enabled and any(int(p["id"]) not in open_preset_ids for p in presets)
            )
            if mission_dir and has_any_objects:
                NitradoControlMixin._ensure_spawner_in_cfggameplay(
                    ftp, mission_dir, NitradoControlMixin.TERRITORY_JSON_FILENAME
                )

            ftp.cwd("/")
            ftp.cwd(custom_dir)

            def _get_y(px: float, pz: float, offset: float = 0.0) -> float:
                if terrain_map is not None and getattr(terrain_map, "is_loaded", False):
                    gy = terrain_map.get_height(px, pz)
                    if gy is not None:
                        return round(float(gy) + offset, 3)
                return round(float(y_fallback) + offset, 3)

            objects: list[dict[str, Any]] = []
            cal_pid = int(calibration_preset["id"]) if calibration_preset else None

            # 1. Режим калибровки: спавним разметку TerritoryFlag + полный комплект стройматериалов и инструментов
            if calibration_preset:
                kx = round(float(calibration_preset["x"]), 3)
                kz = round(float(calibration_preset["z"]), 3)
                objects.append({
                    "name": "TerritoryFlag",
                    "pos": [kx, _get_y(kx, kz, 0.0), kz],
                    "ypr": [0.0, 0.0, 0.0],
                    "scale": 1.0,
                    "enableCEPersistency": 0,
                    "customString": "territory_calibration_kit",
                })

                kit_items: list[tuple[str, int]] = [
                    ("Sledgehammer", 1),
                    ("Hammer", 1),
                    ("Shovel", 1),
                    ("Rope", 1),
                    ("MetalWire", 1),
                    ("NailBox", 2),
                    ("WoodenLog", 10),
                    ("Stone", 32),
                ]
                idx = 0
                for cls_name, qty in kit_items:
                    for _ in range(qty):
                        ring = idx // 12 + 1
                        slot = idx % 12
                        angle = (slot * (2 * math.pi / 12)) + (ring * 0.25)
                        dist = 1.6 + (ring - 1) * 0.85
                        ix = round(kx + math.cos(angle) * dist, 3)
                        iz = round(kz + math.sin(angle) * dist, 3)
                        objects.append({
                            "name": cls_name,
                            "pos": [ix, _get_y(ix, iz, 0.15), iz],
                            "ypr": [0.0, 0.0, 0.0],
                            "scale": 1.0,
                            "enableCEPersistency": 0,
                            "customString": "",
                        })
                        idx += 1

            # 2. Бетонные саркофаги вокруг всех закрытых флагштоков (4 стены + бетонная крыша сверху)
            if enclosures_enabled:
                for p in presets:
                    pid = int(p["id"])
                    if pid in open_preset_ids or (cal_pid is not None and pid == cal_pid):
                        continue

                    cx = round(float(p["x"]), 3)
                    cz = round(float(p["z"]), 3)
                    base_y = _get_y(cx, cz, 0.0)

                    wall_offsets = (
                        (0.0, 2.1, 0.0),
                        (0.0, -2.1, 180.0),
                        (2.1, 0.0, 90.0),
                        (-2.1, 0.0, -90.0),
                    )
                    for dx, dz, yaw in wall_offsets:
                        wx = round(cx + dx, 3)
                        wz = round(cz + dz, 3)
                        objects.append({
                            "name": "Land_Mil_ConcreteWall",
                            "pos": [wx, base_y, wz],
                            "ypr": [yaw, 0.0, 0.0],
                            "scale": 1.0,
                            "enableCEPersistency": 0,
                            "customString": "territory_enclosure",
                        })

                    objects.append({
                        "name": "Land_Mil_ConcreteWall",
                        "pos": [cx, round(base_y + 3.4, 3), cz],
                        "ypr": [0.0, 90.0, 0.0],
                        "scale": 1.0,
                        "enableCEPersistency": 0,
                        "customString": "territory_enclosure_roof",
                    })

            payload = json.dumps({"Objects": objects}, ensure_ascii=False, indent=4).encode("utf-8")
            NitradoFTPMixin._atomic_ftp_write(ftp, "territory_event.json", payload)
            logger.info(
                "[TERRITORY] Обновлён %s/territory_event.json: объектов=%d (защита=%s, открыто=%s, калибровка=%s)",
                custom_dir,
                len(objects),
                enclosures_enabled,
                sorted(open_preset_ids),
                cal_pid,
            )
            return True
        finally:
            NitradoFTPMixin._close_ftp(ftp)
    async def sync_territory_enclosures(
        self,
        presets: list[dict[str, Any]],
        open_preset_ids: set[int] | None = None,
        calibration_preset: dict[str, Any] | None = None,
        enclosures_enabled: bool = True,
        y_fallback: float = 100.0,
        terrain_map: Any = None,
    ) -> bool:
        """Синхронизирует бетонные ограждения флагштоков и тест-разметку в custom/territory_event.json."""
        creds = await self._get_ftp_credentials()
        if not creds:
            return False
        try:
            async with self._xml_lock, self._ftp_semaphore:
                return await asyncio.wait_for(
                    asyncio.to_thread(
                        self._sync_territory_enclosures_sync,
                        *creds,
                        presets,
                        open_preset_ids or set(),
                        calibration_preset,
                        enclosures_enabled,
                        y_fallback,
                        terrain_map,
                    ),
                    timeout=15.0,
                )
        except Exception as err:
            logger.error("[TERRITORY] Ошибка синхронизации ограждений/разметки: %s", err)
            return False

    # ==================== УПРАВЛЕНИЕ РЕЙД-ТАЙМОМ (cfggameplay.json) ====================

    @staticmethod
    def _set_raid_mode_sync(
        host: str,
        port: int,
        username: str,
        password: str,
        raid_enabled: bool,
    ) -> bool:
        ftp = NitradoFTPMixin._open_ftp(host, port, username, password, timeout=8)
        try:
            mission_dir = NitradoFTPMixin._find_mission_dir_sync(ftp)
            if not mission_dir:
                logger.error("Не найдена папка миссии для изменения cfggameplay.json")
                return False

            ftp.cwd("/")
            ftp.cwd(mission_dir)
            buf = BytesIO()
            ftp.retrbinary("RETR cfggameplay.json", buf.write)
            raw_json = buf.getvalue().decode("utf-8", errors="ignore")

            flag_val = "false" if raid_enabled else "true"
            updated_json, count1 = re.subn(
                r'("disableBaseDamage"\s*:\s*)(?:true|false|0|1)',
                rf'\g<1>{flag_val}',
                raw_json,
                flags=re.IGNORECASE,
            )
            updated_json, count2 = re.subn(
                r'("disableContainerDamage"\s*:\s*)(?:true|false|0|1)',
                rf'\g<1>{flag_val}',
                updated_json,
                flags=re.IGNORECASE,
            )

            if count1 == 0 and count2 == 0:
                logger.warning("В cfggameplay.json не найдены ключи disableBaseDamage / disableContainerDamage")
                return False

            NitradoFTPMixin._atomic_ftp_write(ftp, "cfggameplay.json", updated_json.encode("utf-8"))
            logger.info(
                "Обновлён cfggameplay.json: raid_enabled=%s (disableBaseDamage=%s)",
                raid_enabled,
                flag_val,
            )
            return True
        finally:
            NitradoFTPMixin._close_ftp(ftp)

    async def set_raid_mode(self, raid_enabled: bool) -> bool:
        """Включает или отключает урон по постройкам и палаткам в cfggameplay.json."""
        creds = await self._get_ftp_credentials()
        if not creds:
            return False
        try:
            async with self._xml_lock, self._ftp_semaphore:
                return await asyncio.wait_for(
                    asyncio.to_thread(self._set_raid_mode_sync, *creds, raid_enabled),
                    timeout=12.0,
                )
        except Exception as e:
            logger.error("Ошибка при обновлении cfggameplay.json: %s", e)
            return False
    # ==================== УПРАВЛЕНИЕ ВАЙПАМИ (КОНСОЛЬНЫЙ DAYZ PS4/PS5) ====================

    def _get_economy_backup_path(self) -> Path:
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        return self.backup_dir / f"economy_backup_{self.service_id}.xml"

    def _save_backup_to_disk_sync(self, xml_content: str) -> None:
        path = self._get_economy_backup_path()
        fd, tmp_path = tempfile.mkstemp(dir=str(self.backup_dir), suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(xml_content)
            os.replace(tmp_path, path)
        except Exception:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
            raise

    def _load_backup_from_disk_sync(self) -> str | None:
        path = self._get_economy_backup_path()
        if path.exists():
            return path.read_text(encoding="utf-8")
        return None

    def _remove_backup_from_disk_sync(self) -> None:
        path = self._get_economy_backup_path()
        if path.exists():
            try:
                path.unlink()
            except Exception as err:
                logger.warning("Не удалось удалить временный бэкап %s: %s", path, err)

    @staticmethod
    def _resolve_db_xml_path(ftp: FTP, mission_dir: str, filename: str) -> str:
        """Возвращает путь к XML-файлу экономики (db/<filename> или <filename>)."""
        for sub in ("db", ""):
            candidate_dir = f"{mission_dir}/{sub}".rstrip("/")
            try:
                ftp.cwd("/")
                ftp.cwd(candidate_dir)
                files = {f.rstrip("/").split("/")[-1].lower() for f in ftp.nlst()}
                if filename.lower() in files:
                    return f"{candidate_dir}/{filename}"
            except error_perm:
                continue
        return f"{mission_dir}/db/{filename}"

    @staticmethod
    def _resolve_events_xml_path(ftp: FTP, mission_dir: str) -> str:
        return NitradoControlMixin._resolve_db_xml_path(ftp, mission_dir, "events.xml")

    @staticmethod
    def _set_economy_vehicles_sync(
        host: str,
        port: int,
        username: str,
        password: str,
        disable_vehicles: bool,
        backup_xml: str | None = None,
    ) -> tuple[bool, str | None]:
        """
        При disable_vehicles=True выставляет <vehicles init="0" load="0" respawn="0" save="0"/> в db/economy.xml.
        При disable_vehicles=False восстанавливает исходный economy.xml из backup_xml.
        """
        ftp = NitradoFTPMixin._open_ftp(host, port, username, password, timeout=15)
        try:
            mission_dir = NitradoFTPMixin._find_mission_dir_sync(ftp)
            if not mission_dir:
                return False, None

            economy_path = NitradoControlMixin._resolve_db_xml_path(ftp, mission_dir, "economy.xml")
            if not disable_vehicles and backup_xml:
                NitradoFTPMixin._atomic_ftp_write(ftp, economy_path, backup_xml.encode("utf-8"))
                return True, None

            buf = BytesIO()
            ftp.retrbinary(f"RETR {economy_path}", buf.write)
            original_xml = buf.getvalue().decode("utf-8", errors="ignore")

            vehicles_re = re.compile(r"<vehicles\b[^>]*/>", flags=re.IGNORECASE)
            if not vehicles_re.search(original_xml):
                logger.error("В %s не найден тег <vehicles .../>", economy_path)
                return False, None

            modified_xml = vehicles_re.sub(
                '<vehicles init="0" load="0" respawn="0" save="0"/>',
                original_xml,
                count=1,
            )
            NitradoFTPMixin._atomic_ftp_write(ftp, economy_path, modified_xml.encode("utf-8"))
            return True, original_xml
        finally:
            NitradoFTPMixin._close_ftp(ftp)

    async def _wait_for_status(self, target_statuses: tuple[str, ...], max_wait: int = 120) -> bool:
        """Ожидает перехода сервера Nitrado в один из целевых статусов."""
        elapsed = 0
        targets = {s.lower() for s in target_statuses}
        while elapsed < max_wait:
            await asyncio.sleep(5)
            elapsed += 5
            gs = await self.get_server_status()
            if gs and str(gs.get("status", "")).lower() in targets:
                return True
        return False

    async def restore_pending_events_backup(self) -> bool:
        """
        Проверяет при старте бота, не остался ли незавершённый бэкап db/economy.xml после вайпа авто.
        Если бэкап найден на диске, останавливает сервер, возвращает economy.xml и запускает сервер.
        """
        backup_xml = await asyncio.to_thread(self._load_backup_from_disk_sync)
        if not backup_xml:
            return False

        creds = await self._get_ftp_credentials()
        if not creds:
            logger.error("Найден незавершённый бэкап economy.xml, но не удалось получить FTP-реквизиты")
            return False

        try:
            await self.stop_server()
            await self._wait_for_status(("stopped",), max_wait=90)
            await asyncio.sleep(5)
            async with self._xml_lock, self._ftp_semaphore:
                ok_restore, _ = await asyncio.wait_for(
                    asyncio.to_thread(self._set_economy_vehicles_sync, *creds, False, backup_xml),
                    timeout=15.0,
                )
            if ok_restore:
                await asyncio.to_thread(self._remove_backup_from_disk_sync)
                await self.start_server()
                logger.info("Незавершённый бэкап economy.xml успешно восстановлен после перезапуска бота")
                return True
        except Exception as e:
            logger.error("Ошибка при восстановлении бэкапа economy.xml при старте: %s", e)
        return False

    async def _wipe_cars_console_economy_xml(self) -> tuple[bool, str]:
        """
        Консольный вайп автомобилей (DayZ PS4/PS5):
        1. Останавливает сервер и ставит <vehicles init="0" load="0" respawn="0" save="0"/> в db/economy.xml.
        2. Запускает сервер и ждёт загрузки миссии, чтобы движок удалил весь транспорт (включая базы).
        3. Останавливает сервер, возвращает исходный economy.xml и запускает сервер для нового спавна.
        """
        if not await self.stop_server():
            return False, "Не удалось остановить сервер перед вайпом автомобилей."

        if not await self._wait_for_status(("stopped",), max_wait=90):
            return False, "Сервер не остановился за 90 секунд. Вайп авто отменён."

        await asyncio.sleep(5)

        creds = await self._get_ftp_credentials()
        if not creds:
            await self.start_server()
            return False, "Не удалось получить FTP-реквизиты Nitrado."

        async with self._xml_lock:
            async with self._ftp_semaphore:
                ok_disable, backup_xml = await asyncio.wait_for(
                    asyncio.to_thread(self._set_economy_vehicles_sync, *creds, True, None),
                    timeout=15.0,
                )
            if not ok_disable or not backup_xml:
                await self.start_server()
                return False, "Не удалось обновить тег <vehicles> в db/economy.xml."

            await asyncio.to_thread(self._save_backup_to_disk_sync, backup_xml)

            if not await self.start_server():
                async with self._ftp_semaphore:
                    ok_rb, _ = await asyncio.wait_for(
                        asyncio.to_thread(self._set_economy_vehicles_sync, *creds, False, backup_xml),
                        timeout=15.0,
                    )
                if ok_rb:
                    await asyncio.to_thread(self._remove_backup_from_disk_sync)
                return False, "Не удалось запустить сервер после изменения economy.xml."

        # Ждём полной загрузки миссии и сохранения пустого списка транспорта
        started_ok = await self._wait_for_status(("started",), max_wait=240)
        await asyncio.sleep(45 if started_ok else 120)

        # Останавливаем сервер, возвращаем исходный economy.xml и запускаем финально
        await self.stop_server()
        await self._wait_for_status(("stopped",), max_wait=90)
        await asyncio.sleep(5)

        creds_after = await self._get_ftp_credentials() or creds
        async with self._xml_lock, self._ftp_semaphore:
            ok_restore, _ = await asyncio.wait_for(
                asyncio.to_thread(self._set_economy_vehicles_sync, *creds_after, False, backup_xml),
                timeout=15.0,
            )
        if not ok_restore:
            await self.start_server()
            return False, "Старые авто удалены, но не удалось вернуть исходный economy.xml (бэкап сохранён на диске)!"

        await asyncio.to_thread(self._remove_backup_from_disk_sync)
        await self.start_server()
        return True, (
            "Транспорт очищен через db/economy.xml (включая базы и пустой онлайн), "
            "штатный спавн восстановлен. Сервер запускается."
        )

    async def wipe_server(self, wipe_type: str = "full") -> tuple[bool, str]:
        """Выполняет полный вайп ('full') или вайп автомобилей ('cars') для консольного сервера Nitrado."""
        if wipe_type == "cars":
            try:
                return await self._wipe_cars_console_economy_xml()
            except Exception as e:
                logger.error("Ошибка при консольном вайпе авто: %s", e, exc_info=True)
                return False, f"Ошибка при вайпе транспорта: {e}"

        # Полный вайп консольного сервера через Nitrado Wipe/Reset API
        if not await self.stop_server():
            return False, "Не удалось остановить сервер перед полным вайпом."

        if not await self._wait_for_status(("stopped",), max_wait=90):
            return False, "Сервер не успел остановиться за 90 секунд. Полный вайп отменён."

        await asyncio.sleep(5)
        req_fn = getattr(self, "_request", None)
        if callable(req_fn):
            ok_wipe, _ = await req_fn(
                "POST",
                "gameservers/games/wipe",
                action_label="полный вайп консольного сервера",
            )
            if ok_wipe:
                await asyncio.sleep(5)
                await self.start_server()
                return True, "Полный вайп миссии и персонажей выполнен через Nitrado API. Сервер запускается."

        await self.start_server()
        return False, "Nitrado API отклонил запрос полного вайпа (проверьте права токена или выполните в панели Nitrado)."

    # ==================== УПРАВЛЕНИЕ СЕЗОНАМИ И ПОГОДОЙ ====================

    @staticmethod
    def _build_cfgweather_xml(
        overcast_min: float,
        overcast_max: float,
        fog_min: float,
        fog_max: float,
        rain_chance: int,
        wind_max: float,
        is_winter: bool = False,
    ) -> str:
        """Генерирует валидный cfgweather.xml для DayZ Chernarus (PS4/PS5) со сбросом кэша погоды (reset="1")."""
        ov_min = max(0.0, min(1.0, round(overcast_min, 2)))
        ov_max = max(ov_min, min(1.0, round(overcast_max, 2)))
        fg_min = max(0.0, min(1.0, round(fog_min, 2)))
        fg_max = max(fg_min, min(1.0, round(fog_max, 2)))
        w_max = max(1.0, min(20.0, round(float(wind_max), 1)))
        w_min = round(max(0.5, w_max * 0.25), 1)

        if is_winter:
            # Только для зимы: дождь и грозы строго выключены, процент идёт в <snowfall>
            r_current, r_max, r_change, r_thresh = 0.0, 0.0, 0.0, 1.0
            s_max = 1.0 if rain_chance > 0 else 0.0
            s_current = round(s_max * 0.3, 2)
            s_change = s_max
            s_thresh = round(max(0.25, min(0.95, 1.0 - (rain_chance / 125.0))), 2)
            storm_density = 0.0
        else:
            # Весна, лето, осень — без изменений
            r_max = 1.0 if rain_chance > 0 else 0.0
            r_current = round(r_max * 0.3, 2)
            r_change = 1.0
            r_thresh = round(max(0.25, min(0.95, 1.0 - (rain_chance / 125.0))), 2)
            s_current, s_max, s_change, s_thresh = 0.0, 0.0, 0.0, 1.0
            storm_density = 0.8 if rain_chance >= 40 else (0.3 if rain_chance > 0 else 0.0)

        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes" ?>\n'
            '<weather reset="1" enable="1">\n'
            "    <overcast>\n"
            f'        <current actual="{round((ov_min + ov_max) / 2, 2)}" time="120" duration="240" />\n'
            f'        <limits min="{ov_min}" max="{ov_max}" />\n'
            '        <timelimits min="900" max="1500" />\n'
            '        <changelimits min="0.0" max="0.8" />\n'
            "    </overcast>\n"
            "    <fog>\n"
            f'        <current actual="{round((fg_min + fg_max) / 2, 2)}" time="120" duration="240" />\n'
            f'        <limits min="{fg_min}" max="{fg_max}" />\n'
            '        <timelimits min="900" max="1500" />\n'
            '        <changelimits min="0.0" max="0.8" />\n'
            "    </fog>\n"
            "    <rain>\n"
            f'        <current actual="{r_current}" time="120" duration="240" />\n'
            f'        <limits min="0.0" max="{r_max}" />\n'
            '        <timelimits min="300" max="900" />\n'
            f'        <changelimits min="0.0" max="{r_change}" />\n'
            f'        <thresholds min="{r_thresh}" max="1.0" end="120" />\n'
            "    </rain>\n"
            "    <windMagnitude>\n"
            f'        <current actual="{round((w_min + w_max) / 2, 1)}" time="120" duration="240" />\n'
            f'        <limits min="{w_min}" max="{w_max}" />\n'
            '        <timelimits min="120" max="240" />\n'
            '        <changelimits min="0.0" max="5.0" />\n'
            "    </windMagnitude>\n"
            "    <windDirection>\n"
            '        <current actual="0.0" time="120" duration="240" />\n'
            '        <limits min="-3.14" max="3.14" />\n'
            '        <timelimits min="60" max="120" />\n'
            '        <changelimits min="-1.0" max="1.0" />\n'
            "    </windDirection>\n"
            "    <snowfall>\n"
            f'        <current actual="{s_current}" time="0" duration="32768" />\n'
            f'        <limits min="0.0" max="{s_max}" />\n'
            '        <timelimits min="300" max="3600" />\n'
            f'        <changelimits min="0.0" max="{s_change}" />\n'
            f'        <thresholds min="{s_thresh}" max="1.0" end="120" />\n'
            "    </snowfall>\n"
            f'    <storm density="{storm_density}" threshold="0.88" timeout="60"/>\n'
            "</weather>\n"
        )
    @staticmethod
    def _update_gameplay_cfg_in_ftp(ftp: FTP, temp_c: int, night_darkness: int) -> bool:
        """Обновляет температуру (все 12 месяцев) и lightingConfig в cfggameplay.json (DayZ 1.30)."""
        buf = BytesIO()
        try:
            ftp.retrbinary("RETR cfggameplay.json", buf.write)
        except Exception as err:
            logger.warning("Не удалось скачать cfggameplay.json: %s", err)
            return False

        raw_json = buf.getvalue().decode("utf-8", errors="ignore")
        try:
            data = json.loads(raw_json)
        except Exception as err:
            logger.warning("Ошибка парсинга cfggameplay.json: %s", err)
            return False

        worlds_data = data.get("WorldsData")
        if not isinstance(worlds_data, dict):
            logger.warning("В cfggameplay.json отсутствует блок WorldsData")
            return False

        max_temp = float(temp_c)
        min_temp = float(round(temp_c - 10.0, 1))

        # Заполняем все 12 месяцев, чтобы работало при включённом «Системном времени»
        worlds_data["environmentMinTemps"] = [min_temp] * 12
        worlds_data["environmentMaxTemps"] = [max_temp] * 12
        worlds_data["lightingConfig"] = 1 if night_darkness else 0

        updated_json = json.dumps(data, ensure_ascii=False, indent=4)
        NitradoFTPMixin._atomic_ftp_write(ftp, "cfggameplay.json", updated_json.encode("utf-8"))
        return True

    @staticmethod
    def _apply_season_ftp_sync(
        host: str,
        port: int,
        username: str,
        password: str,
        weather_xml: str,
        christmas_events_enabled: bool,
        temp_c: int,
        night_darkness: int,
    ) -> tuple[bool, str]:
        ftp = NitradoFTPMixin._open_ftp(host, port, username, password, timeout=12)
        try:
            mission_dir = NitradoFTPMixin._find_mission_dir_sync(ftp)
            if not mission_dir:
                return False, "Не найдена папка миссии на FTP Nitrado."

            # 1. Записываем cfgweather.xml и обновляем температуру/ночь в cfggameplay.json
            ftp.cwd("/")
            ftp.cwd(mission_dir)
            NitradoFTPMixin._atomic_ftp_write(ftp, "cfgweather.xml", weather_xml.encode("utf-8"))
            gameplay_ok = NitradoControlMixin._update_gameplay_cfg_in_ftp(ftp, temp_c, night_darkness)

            # 2. Переключаем новогодние ивенты (ёлки и сани Санты) в events.xml
            events_path = NitradoControlMixin._resolve_events_xml_path(ftp, mission_dir)
            buf = BytesIO()
            ftp.retrbinary(f"RETR {events_path}", buf.write)
            events_xml = buf.getvalue().decode("utf-8", errors="ignore")

            active_val = "1" if christmas_events_enabled else "0"
            xmas_names = (
                "StaticChristmasTree",
                "StaticSantaCrash",
                "ChristmasTree",
                "ChristmasTree_1",
                "StaticSanta",
                "SantaSleigh",
                "Sleigh",
            )

            def _toggle_xmas_block(m: re.Match) -> str:
                block = m.group(0)
                if "<active>" in block:
                    block = re.sub(r"<active>\d+</active>", f"<active>{active_val}</active>", block)
                return block

            pattern = r'<event\s+name="(?:' + "|".join(xmas_names) + r')"[^>]*>.*?</event>'
            updated_events, changed_count = re.subn(
                pattern,
                _toggle_xmas_block,
                events_xml,
                flags=re.DOTALL | re.IGNORECASE,
            )

            if changed_count > 0:
                NitradoFTPMixin._atomic_ftp_write(ftp, events_path, updated_events.encode("utf-8"))

            gp_note = f"cfggameplay.json ({temp_c:+d}°C): {'OK' if gameplay_ok else 'ошибка'}."
            xmas_note = (
                f"Новогодние ивенты (ёлки/Санта): {'ВКЛ' if christmas_events_enabled else 'ВЫКЛ'} "
                f"(обновлено блоков: {changed_count})."
            )
            return True, f"cfgweather.xml обновлён. {gp_note} {xmas_note}"
        finally:
            NitradoFTPMixin._close_ftp(ftp)

    async def apply_season_settings(self, season_preset: dict[str, Any]) -> tuple[bool, str]:
        """
        Применяет настройки сезона на сервере Nitrado:
        - lightingConfig, serverNightTimeAcceleration через Settings API (без перезаписи системного времени)
        - cfggameplay.json (температура + ночь), cfgweather.xml и events.xml через FTP
        """
        night_darkness = int(season_preset.get("night_darkness", 1))
        night_accel = float(season_preset.get("night_accel", 4.0))
        rain_chance = int(season_preset.get("rain_chance", 30))
        fog_density = int(season_preset.get("fog_density", 20))
        wind_max = float(season_preset.get("wind_max", 10.0))
        temp_c = int(season_preset.get("temp_c", 18))
        christmas_events = bool(season_preset.get("christmas_events", False))
        is_winter = bool(season_preset.get("is_winter", False))

        ov_min = 0.05 if temp_c >= 20 else (0.25 if temp_c >= 5 else 0.45)
        ov_max = min(1.0, max(ov_min + 0.15, (rain_chance / 100.0) + 0.25))
        fg_max = round(max(0.05, min(0.85, fog_density / 100.0)), 2)
        fg_min = round(fg_max * 0.15, 2)

        weather_xml = self._build_cfgweather_xml(
            overcast_min=ov_min,
            overcast_max=ov_max,
            fog_min=fg_min,
            fog_max=fg_max,
            rain_chance=rain_chance,
            wind_max=wind_max,
            is_winter=is_winter,
        )

        # 1. Обновляем параметры ночи в Nitrado Settings API (системное время не трогаем)
        light_ok = await self.update_setting("config", "lightingConfig", str(1 if night_darkness else 0))
        accel_ok = await self.update_setting("config", "serverNightTimeAcceleration", str(night_accel))

        api_status = "OK" if (light_ok and accel_ok) else (
            f"частично (ночь={light_ok}, ускорение={accel_ok})"
        )
        api_note = f"Настройки ночи Nitrado: {api_status}."

        # 2. Обновляем cfggameplay.json, cfgweather.xml и events.xml по FTP
        creds = await self._get_ftp_credentials()
        if not creds:
            return False, f"{api_note} Не удалось получить FTP-реквизиты."

        try:
            async with self._xml_lock, self._ftp_semaphore:
                ok_ftp, ftp_msg = await asyncio.wait_for(
                    asyncio.to_thread(
                        self._apply_season_ftp_sync,
                        *creds,
                        weather_xml,
                        christmas_events,
                        temp_c,
                        night_darkness,
                    ),
                    timeout=15.0,
                )
            return ok_ftp, f"{ftp_msg} {api_note}"
        except Exception as e:
            logger.error("Ошибка при применении сезона по FTP: %s", e, exc_info=True)
            return False, f"{api_note} Ошибка FTP при обновлении сезона: {e}"
