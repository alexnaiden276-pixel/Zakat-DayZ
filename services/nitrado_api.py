import asyncio
import logging
from pathlib import Path
from typing import Any

import aiohttp

from services.nitrado.game_control import NitradoControlMixin
from services.nitrado.logs_service import NitradoLogsMixin

logger = logging.getLogger(__name__)


class NitradoAPI(NitradoLogsMixin, NitradoControlMixin):
    """Единый клиент для работы с REST API и FTP игрового сервера Nitrado."""

    BASE_URL = "https://api.nitrado.net"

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
    ):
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

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            timeout = aiohttp.ClientTimeout(total=15)
            self._session = aiohttp.ClientSession(headers=self.headers, timeout=timeout)
        return self._session

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()
            self._session = None

    async def get_server_status(self) -> dict[str, Any] | None:
        url = f"{self.BASE_URL}/services/{self.service_id}/gameservers"
        session = await self._get_session()
        try:
            async with session.get(url) as resp:
                if resp.status != 200:
                    text = await resp.text()
                    logger.error("Nitrado API error [%s]: %s", resp.status, text)
                    return None
                payload = await resp.json()
                return payload.get("data", {}).get("gameserver", {})
        except asyncio.TimeoutError:
            logger.error("Таймаут при запросе статуса к Nitrado API")
            return None
        except Exception as e:
            logger.error("Ошибка при запросе статуса к Nitrado API: %r", e)
            return None

    async def get_nitrado_online_player_names(self) -> list[str]:
        """Возвращает список ников онлайн напрямую из Nitrado Player Management API (резерв при задержке .ADM)."""
        url = f"{self.BASE_URL}/services/{self.service_id}/gameservers/games/players"
        session = await self._get_session()
        try:
            async with session.get(url) as resp:
                if resp.status != 200:
                    return []
                payload = await resp.json()
                players = payload.get("data", {}).get("players", [])
                online_nicks: list[str] = []
                for p in players:
                    if isinstance(p, dict) and p.get("online"):
                        name = str(p.get("name") or "").strip()
                        if name:
                            online_nicks.append(name)
                return online_nicks
        except Exception as e:
            logger.debug("Ошибка запроса списка игроков из Nitrado Player API: %r", e)
            return []

    async def restart_server(self) -> bool:
        url = f"{self.BASE_URL}/services/{self.service_id}/gameservers/restart"
        session = await self._get_session()
        try:
            async with session.post(url, json={"message": "Server restart requested by Telegram Bot"}) as resp:
                if resp.status in (200, 201, 202):
                    return True
                text = await resp.text()
                logger.error("Ошибка рестарта Nitrado [%s]: %s", resp.status, text)
                return False
        except asyncio.TimeoutError:
            logger.error("Таймаут при запросе рестарта Nitrado")
            return False
        except Exception as e:
            logger.error("Исключение при рестарте Nitrado: %r", e)
            return False

    async def stop_server(self) -> bool:
        """Останавливает игровой сервер через Nitrado API."""
        url = f"{self.BASE_URL}/services/{self.service_id}/gameservers/stop"
        session = await self._get_session()
        try:
            async with session.post(url, json={"message": "Server stop for scheduled wipe"}) as resp:
                if resp.status in (200, 201, 202):
                    return True
                text = await resp.text()
                logger.error("Ошибка остановки Nitrado [%s]: %s", resp.status, text)
                return False
        except asyncio.TimeoutError:
            logger.error("Таймаут при запросе остановки Nitrado")
            return False
        except Exception as e:
            logger.error("Исключение при остановке Nitrado: %r", e)
            return False

    async def start_server(self) -> bool:
        """Запускает остановленный игровой сервер через Nitrado API с проверкой выхода из stopped."""
        ok = await self.restart_server()
        if not ok:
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
        url = f"{self.BASE_URL}/services/{self.service_id}/gameservers/settings"
        session = await self._get_session()
        try:
            async with session.post(url, json={"category": category, "key": key, "value": value}) as resp:
                if resp.status in (200, 201, 202):
                    return True
                text = await resp.text()
                logger.error("Ошибка обновления настройки Nitrado [%s/%s]: %s", category, key, text)
                return False
        except asyncio.TimeoutError:
            logger.error("Таймаут при обновлении настройки Nitrado [%s/%s]", category, key)
            return False
        except Exception as e:
            logger.error("Исключение при обновлении настройки Nitrado [%s/%s]: %r", category, key, e)
            return False
