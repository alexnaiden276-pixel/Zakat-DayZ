import asyncio
from io import BytesIO
import logging
from pathlib import Path
import re
import time
from typing import Any
import xml.etree.ElementTree as ET

import aiohttp

from services.nitrado.game_control import NitradoControlMixin
from services.nitrado.logs_service import NitradoLogsMixin

logger = logging.getLogger(__name__)


class NitradoAPI(NitradoLogsMixin, NitradoControlMixin):
    """Единый клиент для работы с REST API и FTP игрового сервера Nitrado."""

    BASE_URL = "https://api.nitrado.net"
    _FALLBACK_MESSAGES_PATHS = (
        "/dayzps_missions/dayzOffline.chernarusplus/db/messages.xml",
        "/dayzps/mpmissions/dayzOffline.chernarusplus/db/messages.xml",
        "/dayzps/mpmissions/dayzOffline.enoch/db/messages.xml",
        "/dayzps/mpmissions/dayzOffline.sakhal/db/messages.xml",
    )

    def __init__(
        self,
        token: str,
        server_id: str | int | None = None,
        service_id: str | int | None = None,
        ftp_host: str | None = None,
        ftp_port: int | str | None = None,
        ftp_user: str | None = None,
        ftp_pass: str | None = None,
        backup_dir: str | Path = "data",
        **_kwargs: Any,
    ) -> None:
        resolved_id = server_id if server_id is not None else service_id
        if resolved_id is None:
            raise ValueError("Необходимо передать server_id или service_id")

        self.token = token
        self.service_id = str(resolved_id)
        self.ftp_host = (ftp_host or "").strip() or None
        self.ftp_port = int(ftp_port) if ftp_port else 21
        self.ftp_user = (ftp_user or "").strip() or None
        self.ftp_pass = (ftp_pass or "").strip() or None
        self.backup_dir = Path(backup_dir)

        self.headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/json",
        }
        self._session: aiohttp.ClientSession | None = None
        self._bans_lock = asyncio.Lock()
        self._xml_lock = asyncio.Lock()
        self._ftp_semaphore = asyncio.Semaphore(2)
        self._cached_deadline_minutes: int | None = None
        self._cached_deadline_ts: float = 0.0

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            timeout = aiohttp.ClientTimeout(total=10)
            self._session = aiohttp.ClientSession(headers=self.headers, timeout=timeout)
        return self._session

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()
            self._session = None

    async def _request(
        self,
        method: str,
        endpoint: str,
        *,
        json_data: dict[str, Any] | None = None,
        action_label: str = "запрос к Nitrado API",
        quiet: bool = False,
    ) -> tuple[bool, dict[str, Any]]:
        """Унифицированный HTTP-запрос к Nitrado REST API."""
        url = f"{self.BASE_URL}/services/{self.service_id}/{endpoint.lstrip('/')}"
        session = await self._get_session()
        log_fn = logger.debug if quiet else logger.error

        try:
            async with session.request(method, url, json=json_data) as resp:
                if resp.status not in (200, 201, 202):
                    text = await resp.text()
                    log_fn("[NITRADO] Ошибка (%s) [%s]: %s", action_label, resp.status, text)
                    return False, {}
                try:
                    payload = await resp.json()
                except Exception:
                    payload = {}
                return True, payload if isinstance(payload, dict) else {}
        except asyncio.TimeoutError:
            log_fn("[NITRADO] Таймаут (%s)", action_label)
            return False, {}
        except Exception as err:
            log_fn("[NITRADO] Исключение (%s): %r", action_label, err)
            return False, {}

    async def get_server_status(self) -> dict[str, Any] | None:
        ok, payload = await self._request(
            "GET",
            "gameservers",
            action_label="статус сервера",
        )
        if not ok:
            return None
        return (payload.get("data") or {}).get("gameserver") or {}

    async def get_nitrado_online_player_names(self) -> list[str]:
        """Возвращает список ников онлайн напрямую из Nitrado Player Management API."""
        ok, payload = await self._request(
            "GET",
            "gameservers/games/players",
            action_label="список онлайн-игроков",
            quiet=True,
        )
        if not ok:
            return []

        players = (payload.get("data") or {}).get("players") or []
        online_nicks: list[str] = []
        for p in players:
            if isinstance(p, dict) and p.get("online"):
                name = str(p.get("name") or "").strip()
                if name:
                    online_nicks.append(name)
        return online_nicks

    async def get_online_players(self) -> tuple[int, list[str]]:
        """Возвращает кортеж (количество_онлайн, список_ников_онлайн)."""
        status_data, nicks = await asyncio.gather(
            self.get_server_status(),
            self.get_nitrado_online_player_names(),
        )
        query_count = int((status_data or {}).get("query", {}).get("player_current") or 0)
        count = max(query_count, len(nicks))
        return count, nicks
    async def restart_server(self, message: str | None = None) -> bool:
        ok, _ = await self._request(
            "POST",
            "gameservers/restart",
            json_data={"message": message or "Server restart requested by Telegram Bot"},
            action_label="рестарт сервера",
        )
        return ok

    async def stop_server(self) -> bool:
        """Останавливает игровой сервер через Nitrado API."""
        ok, _ = await self._request(
            "POST",
            "gameservers/stop",
            json_data={"message": "Server stop for scheduled wipe"},
            action_label="остановка сервера",
        )
        return ok

    async def start_server(self) -> bool:
        """Запускает остановленный игровой сервер через Nitrado API с проверкой выхода из stopped."""
        if not await self.restart_server():
            return False
        await asyncio.sleep(5)
        gs = await self.get_server_status()
        if gs and str(gs.get("status", "")).lower() == "stopped":
            return await self.restart_server()
        return True

    async def get_settings(self) -> dict[str, Any] | None:
        """Возвращает словарь настроек Nitrado (category -> key -> value)."""
        gs = await self.get_server_status()
        if not gs:
            return None
        return gs.get("settings") or {}

    async def update_setting(self, category: str, key: str, value: str) -> bool:
        """Обновляет параметр конфигурации сервера в Nitrado Settings API."""
        ok, _ = await self._request(
            "POST",
            "gameservers/settings",
            json_data={"category": category, "key": key, "value": value},
            action_label=f"обновление настройки {category}/{key}",
        )
        return ok

    @staticmethod
    def _parse_shutdown_delay_minutes(xml_text: str) -> int | None:
        """Извлекает время до рестарта (<deadline> или <delay> в минутах) у сообщения с shutdown из messages.xml."""
        def _is_shutdown_msg(msg: ET.Element) -> bool:
            for flag in msg.findall("flags"):
                if (flag.attrib.get("name") or "").lower() == "shutdown":
                    val = (flag.text or "").strip().lower()
                    if val in ("1", "true", ""):
                        return True
            sh_el = msg.find("shutdown")
            if sh_el is not None and (sh_el.text or "").strip().lower() in ("1", "true"):
                return True
            return False

        try:
            root = ET.fromstring(xml_text)
            for msg in root.findall(".//message"):
                if not _is_shutdown_msg(msg):
                    continue
                candidates: list[int] = []
                for tag in ("deadline", "delay"):
                    el = msg.find(tag)
                    if el is not None and el.text and el.text.strip().isdigit():
                        val = int(el.text.strip())
                        if val > 0:
                            candidates.append(val)
                if candidates:
                    return max(candidates)
        except ET.ParseError:
            clean_xml = re.sub(r"<!--.*?-->", "", xml_text, flags=re.DOTALL)
            messages = re.findall(r"<message>(.*?)</message>", clean_xml, flags=re.DOTALL | re.IGNORECASE)
            for msg_block in messages:
                has_shutdown = bool(
                    re.search(r"<flags[^>]*shutdown", msg_block, flags=re.IGNORECASE)
                    or re.search(r"<shutdown>\s*(?:1|true)\s*</shutdown>", msg_block, flags=re.IGNORECASE)
                )
                if not has_shutdown:
                    continue
                candidates = []
                for tag in ("deadline", "delay"):
                    m = re.search(rf"<{tag}>\s*(\d+)\s*</{tag}>", msg_block, flags=re.IGNORECASE)
                    if m and int(m.group(1)) > 0:
                        candidates.append(int(m.group(1)))
                if candidates:
                    return max(candidates)
        return None

    async def get_restart_deadline_minutes(self, cache_ttl: int = 1800) -> int | None:
        """
        Читает <deadline>/<delay> у сообщения с shutdown из messages.xml на сервере Nitrado (в минутах) через FTP.
        Кеширует результат на cache_ttl секунд (по умолчанию 30 минут).
        """
        now = time.monotonic()
        if self._cached_deadline_minutes is not None and (now - self._cached_deadline_ts) < cache_ttl:
            return self._cached_deadline_minutes

        async with self._xml_lock:
            now = time.monotonic()
            if self._cached_deadline_minutes is not None and (now - self._cached_deadline_ts) < cache_ttl:
                return self._cached_deadline_minutes

            creds = await self._get_ftp_credentials()
            if not creds:
                return self._cached_deadline_minutes

            def _worker() -> str | None:
                ftp = self._open_ftp(*creds, timeout=8)
                try:
                    raw_paths: list[str] = []
                    mission_dir = self._find_mission_dir_sync(ftp)
                    if mission_dir:
                        base = mission_dir.rstrip("/")
                        raw_paths.extend([f"{base}/db/messages.xml", f"{base}/messages.xml"])
                    raw_paths.extend(self._FALLBACK_MESSAGES_PATHS)

                    for remote_path in dict.fromkeys(raw_paths):
                        try:
                            ftp.cwd("/")
                            buf = BytesIO()
                            ftp.retrbinary(f"RETR {remote_path}", buf.write)
                            return buf.getvalue().decode("utf-8", errors="ignore")
                        except Exception:
                            continue
                    return None
                finally:
                    self._close_ftp(ftp)

            try:
                async with self._ftp_semaphore:
                    xml_text = await asyncio.wait_for(asyncio.to_thread(_worker), timeout=10.0)
            except Exception as err:
                logger.warning("[NITRADO] Не удалось прочитать messages.xml по FTP: %r", err)
                return self._cached_deadline_minutes

            if not xml_text:
                return self._cached_deadline_minutes

            found_minutes = self._parse_shutdown_delay_minutes(xml_text)
            if found_minutes:
                if self._cached_deadline_minutes != found_minutes:
                    logger.info("[NITRADO] Из messages.xml прочитан интервал рестарта: %d мин.", found_minutes)
                self._cached_deadline_minutes = found_minutes
                self._cached_deadline_ts = time.monotonic()

            return self._cached_deadline_minutes
