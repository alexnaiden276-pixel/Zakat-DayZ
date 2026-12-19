import asyncio
from ftplib import FTP, error_perm
from io import BytesIO
import logging
import re
from typing import Any

logger = logging.getLogger(__name__)


class NitradoFTPMixin:
    """Низкоуровневая работа с FTP-сервером Nitrado: подключения, запись, поиск директорий."""

    service_id: str
    ftp_host: str | None
    ftp_port: int
    ftp_user: str | None
    ftp_pass: str | None
    _ftp_semaphore: asyncio.Semaphore

    async def get_server_status(self) -> dict[str, Any] | None:
        raise NotImplementedError

    async def _get_ftp_credentials(self) -> tuple[str, int, str, str] | None:
        if all([self.ftp_host, self.ftp_user, self.ftp_pass]):
            return self.ftp_host, self.ftp_port, self.ftp_user, self.ftp_pass  # type: ignore[return-value]

        gs = await self.get_server_status()
        if not gs:
            return None
        creds = gs.get("credentials", {}).get("ftp", {})
        host = creds.get("hostname")
        port = int(creds.get("port", 21))
        username = creds.get("username")
        password = creds.get("password")
        if not all([host, username, password]):
            logger.error("Nitrado не вернул FTP-реквизиты для сервера %s", self.service_id)
            return None
        return host, port, username, password

    @staticmethod
    def _open_ftp(host: str, port: int, username: str, password: str, timeout: int = 8) -> FTP:
        ftp = FTP()
        ftp.encoding = "utf-8"
        try:
            ftp.connect(host, port, timeout=timeout)
            ftp.login(username, password)
            ftp.set_pasv(True)
            return ftp
        except Exception:
            try:
                ftp.close()
            except Exception:
                pass
            raise

    @staticmethod
    def _close_ftp(ftp: FTP | None) -> None:
        if ftp is None:
            return
        try:
            ftp.quit()
        except Exception:
            try:
                ftp.close()
            except Exception:
                pass

    @staticmethod
    def _atomic_ftp_write(ftp: FTP, remote_path: str, data: bytes) -> None:
        """Безопасно перезаписывает файл на FTP через временный файл (защита от обрыва связи)."""
        tmp_path = f"{remote_path}.tmp"
        ftp.storbinary(f"STOR {tmp_path}", BytesIO(data))
        try:
            ftp.delete(remote_path)
        except Exception:
            pass
        ftp.rename(tmp_path, remote_path)

    @staticmethod
    def _adm_sort_key(filename: str) -> tuple[int, str]:
        """Активный .ADM без даты в имени всегда идёт первым, архивные — по убыванию даты."""
        has_date = bool(re.search(r"\d{4}-\d{2}-\d{2}", filename))
        return (0 if has_date else 1, filename)

    @classmethod
    def _sort_adm_filenames(cls, filenames: list[str]) -> list[str]:
        return sorted(filenames, key=cls._adm_sort_key, reverse=True)

    @classmethod
    def _find_adm_files_on_ftp(cls, ftp: FTP, limit: int = 3) -> tuple[str, list[str]]:
        candidate_dirs = [
            "/dayzps/config",
            "/dayzxb/config",
            "/dayz/config",
            "/config",
            "dayzps/config",
            "dayzxb/config",
            "dayz/config",
            "config",
            "/",
        ]
        target_dir = ""
        adm_files: list[str] = []

        for folder in candidate_dirs:
            try:
                ftp.cwd("/")
                ftp.cwd(folder)
                files = [f.rstrip("/").split("/")[-1] for f in ftp.nlst()]
                found = [f for f in files if f.lower().endswith(".adm")]
                if found:
                    target_dir = ftp.pwd()
                    adm_files = found
                    break
            except error_perm:
                continue

        if not adm_files:
            return "", []

        sorted_files = cls._sort_adm_filenames(adm_files)
        return target_dir, sorted_files[:limit]

    @staticmethod
    def _find_mission_dir_sync(ftp: FTP) -> str | None:
        """Ищет папку активной миссии, в которой подключены кастомные спавнеры в cfggameplay.json."""
        mission_roots = [
            "/dayzps_missions",
            "dayzps_missions",
            "/dayzps/mpmissions",
            "/dayzxb_missions",
            "dayzxb_missions",
            "/dayzxb/mpmissions",
            "/dayz/mpmissions",
            "/mpmissions",
        ]
        fallback_dir: str | None = None

        for root in mission_roots:
            try:
                ftp.cwd("/")
                ftp.cwd(root)
                root_pwd = ftp.pwd().rstrip("/")
                for entry in ftp.nlst():
                    clean_entry = entry.rstrip("/").split("/")[-1]
                    if clean_entry in (".", "..", ""):
                        continue
                    candidate = f"{root_pwd}/{clean_entry}"
                    try:
                        ftp.cwd("/")
                        ftp.cwd(candidate)
                        files = {f.rstrip("/").split("/")[-1].lower() for f in ftp.nlst()}
                        if "cfggameplay.json" in files:
                            if not fallback_dir:
                                fallback_dir = candidate
                            buf = BytesIO()
                            ftp.retrbinary("RETR cfggameplay.json", buf.write)
                            cfg_txt = buf.getvalue().decode("utf-8", errors="ignore")
                            if "bunkerelektro" in cfg_txt.lower() or "save_zone" in cfg_txt.lower():
                                return candidate
                        elif "cfgeventspawns.xml" in files and not fallback_dir:
                            fallback_dir = candidate
                    except error_perm:
                        continue
            except error_perm:
                continue

        return fallback_dir

    @classmethod
    def _find_custom_dir_sync(cls, ftp: FTP) -> str | None:
        """Находит папку custom внутри активной миссии (или по резервным путям)."""
        mission_dir = cls._find_mission_dir_sync(ftp)
        candidates: list[str] = []
        if mission_dir:
            candidates.append(f"{mission_dir.rstrip('/')}/custom")

        candidates.extend([
            "/dayzps_missions/dayzOffline.chernarusplus/custom",
            "dayzps_missions/dayzOffline.chernarusplus/custom",
            "/dayzps/mpmissions/dayzOffline.chernarusplus/custom",
            "/dayzxb_missions/dayzOffline.chernarusplus/custom",
        ])

        for candidate in candidates:
            try:
                ftp.cwd("/")
                ftp.cwd(candidate)
                return ftp.pwd().rstrip("/")
            except error_perm:
                continue

        logger.error("Не найдена папка custom на FTP Nitrado")
        return None
