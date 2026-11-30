import asyncio
import json
import logging
import math
import os
import re
import tempfile
from ftplib import FTP, error_perm
from io import BytesIO
from pathlib import Path
from typing import Any

from services.nitrado.ftp_client import NitradoFTPMixin

logger = logging.getLogger(__name__)


class NitradoControlMixin(NitradoFTPMixin):
    """Управление сервером: бан-лист, JSON-спавны магазина, рейд-тайм и вайпы."""

    SHOP_JSON_FILENAME = "custom/shop_spawns.json"

    backup_dir: Path
    _bans_lock: asyncio.Lock
    _xml_lock: asyncio.Lock

    async def restart_server(self) -> bool:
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

    async def ban_player(self, identifier: str) -> bool:
        """Добавляет ник/ID игрока в бан-лист Nitrado (general.bans) с защитой от затирания при сбое сети."""
        clean_id = identifier.strip()
        if not clean_id:
            return False
        async with self._bans_lock:
            settings_dict = await self.get_settings()
            if settings_dict is None:
                logger.error(
                    "Не удалось загрузить текущие настройки Nitrado перед баном %s — отмена во избежание затирания бан-листа",
                    clean_id,
                )
                return False
            raw_bans = (settings_dict.get("general") or {}).get("bans", "") or ""
            current = [line.strip() for line in str(raw_bans).splitlines() if line.strip()]
            if any(item.lower() == clean_id.lower() for item in current):
                return True
            current.append(clean_id)
            ok = await self.update_setting("general", "bans", "\n".join(current))
            if ok:
                await asyncio.sleep(0.5)
            return ok

    async def unban_player(self, identifier: str) -> bool:
        """Удаляет ник/ID игрока из бан-листа Nitrado (general.bans)."""
        clean_id = identifier.strip()
        if not clean_id:
            return False
        async with self._bans_lock:
            settings_dict = await self.get_settings()
            if settings_dict is None:
                logger.error("Не удалось загрузить текущие настройки Nitrado перед разбаном %s", clean_id)
                return False
            raw_bans = (settings_dict.get("general") or {}).get("bans", "") or ""
            current = [line.strip() for line in str(raw_bans).splitlines() if line.strip()]
            updated = [item for item in current if item.lower() != clean_id.lower()]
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
        ftp = NitradoFTPMixin._open_ftp(host, port, username, password)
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
                return await asyncio.to_thread(
                    self._append_json_spawns_sync,
                    *creds,
                    items,
                    x,
                    y_height,
                    z,
                    radius,
                    terrain_map,
                )
        except Exception as e:
            logger.error("Ошибка при записи позиций в %s: %s", self.SHOP_JSON_FILENAME, e)
            return False

    @staticmethod
    def _clear_json_spawns_sync(host: str, port: int, username: str, password: str) -> bool:
        ftp = NitradoFTPMixin._open_ftp(host, port, username, password)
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
                return await asyncio.to_thread(self._clear_json_spawns_sync, *creds)
        except Exception as e:
            logger.error("Ошибка при очистке %s: %s", self.SHOP_JSON_FILENAME, e)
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
        ftp = NitradoFTPMixin._open_ftp(host, port, username, password)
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
                return await asyncio.to_thread(self._set_raid_mode_sync, *creds, raid_enabled)
        except Exception as e:
            logger.error("Ошибка при обновлении cfggameplay.json: %s", e)
            return False

    # ==================== УПРАВЛЕНИЕ ВАЙПАМИ (ПОЛНЫЙ И АВТО) ====================

    def _get_events_backup_path(self) -> Path:
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        return self.backup_dir / f"events_backup_{self.service_id}.xml"

    def _save_backup_to_disk(self, xml_content: str) -> None:
        path = self._get_events_backup_path()
        fd, tmp_path = tempfile.mkstemp(dir=str(self.backup_dir), suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(xml_content)
            os.replace(tmp_path, path)
        except Exception:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
            raise

    def _load_backup_from_disk(self) -> str | None:
        path = self._get_events_backup_path()
        if path.exists():
            return path.read_text(encoding="utf-8")
        return None

    def _remove_backup_from_disk(self) -> None:
        path = self._get_events_backup_path()
        if path.exists():
            try:
                path.unlink()
            except Exception as err:
                logger.warning("Не удалось удалить временный бэкап %s: %s", path, err)

    @staticmethod
    def _resolve_events_xml_path(ftp: FTP, mission_dir: str) -> str:
        """Возвращает путь к events.xml внутри активной миссии (db/events.xml или events.xml)."""
        for sub in ("db", ""):
            candidate_dir = f"{mission_dir}/{sub}".rstrip("/")
            try:
                ftp.cwd("/")
                ftp.cwd(candidate_dir)
                files = {f.rstrip("/").split("/")[-1].lower() for f in ftp.nlst()}
                if "events.xml" in files:
                    return f"{candidate_dir}/events.xml"
            except error_perm:
                continue
        return f"{mission_dir}/db/events.xml"

    @staticmethod
    def _wipe_storage_via_ftp_sync(
        host: str,
        port: int,
        username: str,
        password: str,
    ) -> tuple[bool, str]:
        """Удаляет файлы базы данных и хранилища миссии DayZ (storage_1) для полного вайпа."""
        ftp = NitradoFTPMixin._open_ftp(host, port, username, password, timeout=20)
        try:
            mission_dir = NitradoFTPMixin._find_mission_dir_sync(ftp)
            if not mission_dir:
                return False, "Не найдена папка миссии на FTP Nitrado."

            storage_dir = f"{mission_dir}/storage_1"
            try:
                ftp.cwd("/")
                ftp.cwd(storage_dir)
            except error_perm:
                return False, f"Папка хранилища {storage_dir} не найдена."

            def _clean_dir_recursive(path: str) -> int:
                deleted = 0
                ftp.cwd("/")
                ftp.cwd(path)
                entries = ftp.nlst()
                for entry in entries:
                    clean_entry = entry.rstrip("/").split("/")[-1]
                    if clean_entry in (".", "..", ""):
                        continue
                    full_path = f"{path}/{clean_entry}"
                    try:
                        ftp.delete(full_path)
                        deleted += 1
                    except error_perm:
                        deleted += _clean_dir_recursive(full_path)
                        try:
                            ftp.cwd("/")
                            ftp.cwd(path)
                            ftp.rmd(full_path)
                        except error_perm:
                            pass
                return deleted

            removed_files = _clean_dir_recursive(storage_dir)
            logger.info("Полный вайп: очищено %d файлов в %s", removed_files, storage_dir)
            return True, f"Очищено файлов сохранения: {removed_files}."
        finally:
            NitradoFTPMixin._close_ftp(ftp)
    @staticmethod
    def _set_vehicles_nominal_sync(
        host: str,
        port: int,
        username: str,
        password: str,
        zero_mode: bool,
        backup_xml: str | None = None,
    ) -> tuple[bool, str | None]:
        """Временно обнуляет nominal/min/max у Vehicle* событий в events.xml без удаления XML-комментариев."""
        ftp = NitradoFTPMixin._open_ftp(host, port, username, password, timeout=20)
        try:
            mission_dir = NitradoFTPMixin._find_mission_dir_sync(ftp)
            if not mission_dir:
                return False, None

            events_path = NitradoFTPMixin._resolve_events_xml_path(ftp, mission_dir)
            if not zero_mode and backup_xml:
                NitradoFTPMixin._atomic_ftp_write(ftp, events_path, backup_xml.encode("utf-8"))
                return True, None

            buf = BytesIO()
            ftp.retrbinary(f"RETR {events_path}", buf.write)
            original_xml = buf.getvalue().decode("utf-8", errors="ignore")

            changed = 0

            def _zero_vehicle_block(m: re.Match) -> str:
                nonlocal changed
                block = m.group(0)
                block = re.sub(r"<nominal>\d+</nominal>", "<nominal>0</nominal>", block)
                block = re.sub(r"<min>\d+</min>", "<min>0</min>", block)
                block = re.sub(r"<max>\d+</max>", "<max>0</max>", block)
                changed += 1
                return block

            modified_xml = re.sub(
                r'<event\s+name="Vehicle[^"]*"\s*>.*?</event>',
                _zero_vehicle_block,
                original_xml,
                flags=re.DOTALL,
            )

            if changed == 0:
                return False, None

            NitradoFTPMixin._atomic_ftp_write(ftp, events_path, modified_xml.encode("utf-8"))
            return True, original_xml
        finally:
            NitradoFTPMixin._close_ftp(ftp)

    async def restore_pending_events_backup(self) -> bool:
        """
        Проверяет при старте бота, не остался ли незавершённый бэкап events.xml после вайпа авто.
        Если бэкап найден на диске, восстанавливает его на FTP и удаляет локальный файл.
        """
        backup_xml = self._load_backup_from_disk()
        if not backup_xml:
            return False

        creds = await self._get_ftp_credentials()
        if not creds:
            logger.error("Найден незавершённый бэкап events.xml, но не удалось получить FTP-реквизиты")
            return False

        try:
            async with self._xml_lock, self._ftp_semaphore:
                ok_restore, _ = await asyncio.to_thread(
                    self._set_vehicles_nominal_sync, *creds, False, backup_xml
                )
            if ok_restore:
                self._remove_backup_from_disk()
                await self.restart_server()
                logger.info("Незавершённый бэкап events.xml успешно восстановлен после перезапуска бота")
                return True
        except Exception as e:
            logger.error("Ошибка при восстановлении бэкапа events.xml при старте: %s", e)
        return False

    async def _wipe_cars_via_events_xml(self) -> tuple[bool, str]:
        """Выполняет вайп автомобилей: обнуляет Vehicle-эвенты, перезапускает сервер и возвращает штатный events.xml."""
        creds = await self._get_ftp_credentials()
        if not creds:
            return False, "Не удалось получить FTP-реквизиты Nitrado."

        async with self._xml_lock:
            async with self._ftp_semaphore:
                ok_zero, backup_xml = await asyncio.to_thread(
                    self._set_vehicles_nominal_sync, *creds, True, None
                )
            if not ok_zero or not backup_xml:
                return False, "Не удалось обновить Vehicle-события в events.xml."

            self._save_backup_to_disk(backup_xml)

            if not await self.restart_server():
                async with self._ftp_semaphore:
                    ok_rollback, _ = await asyncio.to_thread(
                        self._set_vehicles_nominal_sync, *creds, False, backup_xml
                    )
                if ok_rollback:
                    self._remove_backup_from_disk()
                return False, "Не удалось отправить команду рестарта в Nitrado."

        await asyncio.sleep(150)

        creds_after = await self._get_ftp_credentials() or creds
        async with self._xml_lock, self._ftp_semaphore:
            ok_restore, _ = await asyncio.to_thread(
                self._set_vehicles_nominal_sync, *creds_after, False, backup_xml
            )
        if not ok_restore:
            return False, "Старые авто удалены, но не удалось восстановить исходный events.xml (бэкап сохранён на диске)!"

        self._remove_backup_from_disk()
        await self.restart_server()
        return True, "Транспорт очищен, штатный спавн восстановлен, сервер перезапускается."

    async def _wait_until_stopped(self, max_wait: int = 90) -> bool:
        """Ожидает перехода сервера в статус stopped перед очисткой файлов сохранения."""
        elapsed = 0
        while elapsed < max_wait:
            await asyncio.sleep(5)
            elapsed += 5
            gs = await self.get_server_status()
            if gs and str(gs.get("status", "")).lower() == "stopped":
                return True
        return False

    async def wipe_server(self, wipe_type: str = "full") -> tuple[bool, str]:
        """Выполняет полный вайп ('full') или вайп автомобилей ('cars')."""
        if wipe_type == "cars":
            try:
                return await self._wipe_cars_via_events_xml()
            except Exception as e:
                logger.error("Ошибка при вайпе авто: %s", e, exc_info=True)
                return False, f"Ошибка при вайпе транспорта: {e}"

        # Полный вайп сервера
        if not await self.stop_server():
            return False, "Не удалось остановить сервер перед полным вайпом."

        is_stopped = await self._wait_until_stopped(max_wait=90)
        if not is_stopped:
            logger.error("Сервер не перешёл в статус stopped за 90 секунд; полный вайп отменён для защиты файлов.")
            return False, "Сервер не успел остановиться за 90 секунд. Вайп отменён во избежание повреждения базы."

        creds = await self._get_ftp_credentials()
        if not creds:
            await self.start_server()
            return False, "Не удалось получить FTP-реквизиты Nitrado после остановки сервера."

        try:
            async with self._xml_lock, self._ftp_semaphore:
                ok_clean, msg = await asyncio.to_thread(self._wipe_storage_via_ftp_sync, *creds)
        except Exception as e:
            logger.error("Ошибка очистки хранилища при полном вайпе: %s", e, exc_info=True)
            await self.start_server()
            return False, f"Ошибка при очистке файлов сохранения: {e}"

        await self.start_server()
        if not ok_clean:
            return False, msg
        return True, f"Полный вайп завершён. {msg} Сервер запускается."

