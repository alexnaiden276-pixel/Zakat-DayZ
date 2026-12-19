import asyncio
from io import BytesIO
import logging
import re
import time
from typing import Any, Callable

import aiohttp

from services.nitrado.adm_parser import (
    ANY_DEATH_PATTERN,
    CONNECT_PATTERNS,
    DISCONNECT_PATTERN,
    PLAYER_POS_PATTERN,
    adm_elapsed_seconds,
    line_hash,
    parse_adm_autoban_events,
    parse_adm_kills_and_deaths,
    parse_adm_seconds,
)
from services.nitrado.ftp_client import NitradoFTPMixin

logger = logging.getLogger(__name__)


class NitradoLogsMixin(NitradoFTPMixin):
    """
    Чтение и анализ .ADM логов: онлайн игроков, координаты, убийства и гео-автобан.
    Приоритетный источник — Nitrado REST API (в реальном времени).
    Резервный источник (fallback) — FTP при любых сбоях API.
    """

    _api_adm_cache_ts: float = 0.0
    _api_adm_cache_limit: int = 0
    _api_adm_cache_files: list[tuple[str, str]] = []
    _api_adm_lock: asyncio.Lock | None = None
    _cached_ni_username: str | None = None

    def _get_api_lock(self) -> asyncio.Lock:
        if self._api_adm_lock is None:
            self._api_adm_lock = asyncio.Lock()
        return self._api_adm_lock
    async def _resolve_nitrado_username(self) -> str | None:
        """Возвращает системное имя вида ni13568293_1 из статуса сервера или FTP-логина."""
        if self._cached_ni_username:
            return self._cached_ni_username

        ftp_user = getattr(self, "ftp_user", None)
        if ftp_user and str(ftp_user).startswith("ni"):
            self._cached_ni_username = str(ftp_user).strip()
            return self._cached_ni_username

        get_status = getattr(self, "get_server_status", None)
        if callable(get_status):
            gs = await get_status()
            if isinstance(gs, dict):
                uname = str(gs.get("username") or "").strip()
                if uname:
                    self._cached_ni_username = uname
                    return uname

        return None

    async def _read_adm_via_seek(
        self,
        session: aiohttp.ClientSession,
        base_url: str,
        service_id: str,
        fpath: str,
    ) -> str | None:
        """
        Пытается прочитать активный .ADM файл напрямую через file_server/seek,
        который подтягивает свежие строки из контейнера игры быстрее file_server/download.
        """
        seek_url = f"{base_url}/services/{service_id}/gameservers/file_server/seek"
        try:
            async with session.get(
                seek_url,
                params={"file": fpath, "offset": "0", "length": "5242880"},
            ) as resp:
                if resp.status != 200:
                    return None
                payload = await resp.json()
                data = payload.get("data") if isinstance(payload, dict) else None
                if isinstance(data, dict):
                    content = data.get("content") or data.get("data") or data.get("text")
                    if isinstance(content, str) and content.strip():
                        return content
                elif isinstance(data, str) and data.strip():
                    return data
        except Exception as err:
            logger.debug("file_server/seek недоступен для %s: %s", fpath, err)
        return None

    async def _fetch_recent_adm_via_api(self, limit: int = 3) -> list[tuple[str, str]]:
        """
        Скачивает `limit` самых свежих .ADM файлов через Nitrado API в реальном времени.
        Возвращает список кортежей [(имя_файла, текст_файла), ...] от НОВОГО к СТАРОМУ.
        При любой ошибке API выбрасывает исключение для активации FTP-резерва.
        """
        lock = self._get_api_lock()
        async with lock:
            now = time.monotonic()
            if (
                self._api_adm_cache_files
                and self._api_adm_cache_limit >= limit
                and (now - self._api_adm_cache_ts) < 4.0
            ):
                return self._api_adm_cache_files[:limit]

            session: aiohttp.ClientSession = await self._get_session()
            base_url: str = getattr(self, "BASE_URL", "https://api.nitrado.net")
            service_id: str = str(getattr(self, "service_id"))

            ni_user = await self._resolve_nitrado_username()
            if not ni_user:
                raise RuntimeError("Не удалось определить системное имя пользователя Nitrado (ni...)")

            adm_paths: list[tuple[str, str]] = []
            # 1. Пробуем получить список из системного журнала (/gameservers/logs),
            # так как на PS4 активный лог до рестарта виден именно там.
            logs_url = f"{base_url}/services/{service_id}/gameservers/logs"
            async with session.get(logs_url) as resp:
                if resp.status == 200:
                    payload = await resp.json()
                    data_block = payload.get("data") or {}
                    raw_logs = data_block.get("logs") if isinstance(data_block, dict) else data_block
                    if isinstance(raw_logs, list):
                        for item in raw_logs:
                            rel_path = ""
                            if isinstance(item, str):
                                rel_path = item.strip()
                            elif isinstance(item, dict):
                                rel_path = str(
                                    item.get("path") or item.get("file") or item.get("name") or ""
                                ).strip()

                            if rel_path.lower().endswith(".adm"):
                                fname = rel_path.split("/")[-1]
                                if rel_path.startswith("/games/"):
                                    full_path = rel_path
                                else:
                                    clean_rel = rel_path.lstrip("/")
                                    full_path = f"/games/{ni_user}/noftp/{clean_rel}"
                                adm_paths.append((fname, full_path))

            # 2. Если /gameservers/logs не вернул .ADM файлы, берем список из file_server/list
            if not adm_paths:
                config_dir = f"/games/{ni_user}/noftp/dayzps/config"
                list_url = f"{base_url}/services/{service_id}/gameservers/file_server/list"
                async with session.get(list_url, params={"dir": config_dir}) as resp:
                    if resp.status != 200:
                        body = await resp.text()
                        raise RuntimeError(f"Ошибка file_server/list [{resp.status}]: {body[:200]}")
                    payload = await resp.json()
                    entries = (payload.get("data") or {}).get("entries") or []
                    adm_entries = [
                        e for e in entries
                        if isinstance(e, dict) and str(e.get("name") or "").lower().endswith(".adm")
                    ]
                    adm_entries.sort(
                        key=lambda x: (int(x.get("modified_at") or 0), str(x.get("name") or "")),
                        reverse=True,
                    )
                    for entry in adm_entries:
                        fname = str(entry["name"])
                        fpath = str(entry.get("path") or f"{config_dir}/{fname}")
                        adm_paths.append((fname, fpath))

            if not adm_paths:
                raise RuntimeError("Nitrado API вернул пустой список .ADM лог-файлов")

            # Убираем возможные дубли и сортируем по имени файла от самого свежего к старому
            unique_map: dict[str, str] = {}
            for fname, fpath in adm_paths:
                unique_map[fname] = fpath

            sorted_files = sorted(unique_map.items(), key=lambda x: x[0], reverse=True)[:limit]

            # 3. Скачиваем каждый из нужных .ADM файлов (самый свежий пробуем через seek, остальные через download)
            dl_endpoint = f"{base_url}/services/{service_id}/gameservers/file_server/download"
            result_files: list[tuple[str, str]] = []

            for idx, (fname, fpath) in enumerate(sorted_files):
                if idx == 0:
                    seek_text = await self._read_adm_via_seek(session, base_url, service_id, fpath)
                    if seek_text is not None:
                        result_files.append((fname, seek_text))
                        continue

                async with session.get(dl_endpoint, params={"file": fpath}) as resp:
                    if resp.status != 200:
                        body = await resp.text()
                        raise RuntimeError(f"Ошибка file_server/download для {fname} [{resp.status}]: {body[:200]}")
                    dl_payload = await resp.json()
                    token_url = ((dl_payload.get("data") or {}).get("token") or {}).get("url")
                    if not token_url:
                        raise RuntimeError(f"API не вернул временную ссылку token.url для файла {fname}")

                # Скачиваем сырой текст без заголовка Authorization Nitrado
                async with session.get(token_url, headers={"Authorization": ""}) as file_resp:
                    if file_resp.status != 200:
                        raise RuntimeError(f"Ошибка скачивания контента {fname} по token.url [{file_resp.status}]")
                    text = await file_resp.text(encoding="utf-8", errors="ignore")
                    result_files.append((fname, text))

            self._api_adm_cache_files = result_files
            self._api_adm_cache_limit = limit
            self._api_adm_cache_ts = time.monotonic()
            return result_files

    @staticmethod
    def _fetch_recent_adm_via_ftp_sync(
        host: str,
        port: int,
        username: str,
        password: str,
        limit: int = 3,
    ) -> list[tuple[str, str]]:
        """Резервная синхронная загрузка `limit` самых свежих .ADM файлов через FTP."""
        ftp = NitradoFTPMixin._open_ftp(host, port, username, password)
        try:
            config_dir = NitradoFTPMixin._find_config_dir_sync(ftp)
            if not config_dir:
                return []

            ftp.cwd("/")
            ftp.cwd(config_dir)

            files = ftp.nlst()
            adm_files = sorted(
                [f.rstrip("/").split("/")[-1] for f in files if f.lower().endswith(".adm")],
                reverse=True,
            )
            if not adm_files:
                return []

            result: list[tuple[str, str]] = []
            for fname in adm_files[:limit]:
                buf = BytesIO()
                ftp.retrbinary(f"RETR {fname}", buf.write)
                text = buf.getvalue().decode("utf-8", errors="ignore")
                result.append((fname, text))

            return result
        finally:
            NitradoFTPMixin._close_ftp(ftp)

    async def _get_recent_adm_files(self, limit: int = 3, context: str = "ADM") -> list[tuple[str, str]]:
        """
        Универсальный загрузчик свежих .ADM логов:
        1) Пытается скачать через Nitrado API.
        2) Если API вернул ошибку — логирует причину и переключается на резервный FTP.
        Возвращает [(fname, text), ...] от НОВОГО к СТАРОМУ.
        """
        try:
            return await self._fetch_recent_adm_via_api(limit=limit)
        except Exception as api_err:
            logger.error(
                "[%s] Сбой чтения логов через Nitrado API (%s) — переключаемся на резервный FTP.",
                context,
                api_err,
            )

        creds = await self._get_ftp_credentials()
        if not creds:
            logger.error("[%s] Резервный FTP недоступен: не заданы учетные данные.", context)
            return []

        try:
            async with self._ftp_semaphore:
                return await asyncio.to_thread(
                    self._fetch_recent_adm_via_ftp_sync,
                    *creds,
                    limit,
                )
        except Exception as ftp_err:
            logger.error("[%s] Критическая ошибка резервного чтения логов через FTP: %s", context, ftp_err)
            return []


    @staticmethod
    def _extract_players_from_texts(recent_files: list[tuple[str, str]]) -> dict[str, str]:
        """Возвращает {nick: full_id} из переданного списка .ADM файлов."""
        found: dict[str, str] = {}
        for _, text in recent_files:
            for line in reversed(text.splitlines()):
                line = line.strip()
                if not line:
                    continue

                pos_m = PLAYER_POS_PATTERN.search(line)
                if pos_m:
                    nick = pos_m.group("nick").strip()
                    pid = (pos_m.group("id") or "").strip()
                    if nick and pid and len(pid) >= 8 and nick not in found:
                        found[nick] = pid
                    continue

                for pattern in CONNECT_PATTERNS:
                    m = pattern.search(line)
                    if m:
                        nick = m.group("nick").strip()
                        pid = (m.group("id") or "").strip()
                        if nick and pid and len(pid) >= 8 and nick not in found:
                            found[nick] = pid
                        break
        return found

    async def get_recent_players_from_logs(self, limit: int = 3) -> dict[str, str]:
        """Возвращает словарь {game_nick: full_id} всех игроков из последних .ADM логов."""
        recent_files = await self._get_recent_adm_files(limit=limit, context="RECENT_PLAYERS")
        if not recent_files:
            return {}
        return self._extract_players_from_texts(recent_files)

    @staticmethod
    def _find_player_by_short_id_in_texts(
        recent_files: list[tuple[str, str]],
        short_id: str,
    ) -> tuple[str, str] | None:
        target = short_id.strip().lower()
        if len(target) < 4:
            return None

        for _, text in recent_files:
            for line in reversed(text.splitlines()):
                line = line.strip()
                if not line:
                    continue

                pos_m = PLAYER_POS_PATTERN.search(line)
                if pos_m:
                    pid = (pos_m.group("id") or "").strip()
                    if pid.lower().endswith(target):
                        return pos_m.group("nick").strip(), pid

                for pattern in CONNECT_PATTERNS:
                    m = pattern.search(line)
                    if m:
                        pid = (m.group("id") or "").strip()
                        if pid.lower().endswith(target):
                            return m.group("nick").strip(), pid
        return None

    async def find_player_by_short_id_in_logs(self, short_id: str) -> tuple[str, str] | None:
        """Ищет игрока в .ADM логах по последним символам ID. Возвращает (nick, full_id) или None."""
        target = short_id.strip().lower()
        if len(target) < 4:
            return None

        recent_files = await self._get_recent_adm_files(limit=3, context="REG_LOOKUP")
        if not recent_files:
            return None
        return self._find_player_by_short_id_in_texts(recent_files, target)

    async def find_player_id_in_logs(self, nick: str) -> str | None:
        target = nick.strip().lower()
        if not target:
            return None

        players = await self.get_recent_players_from_logs(limit=3)
        for p_nick, full_id in players.items():
            if p_nick.lower() == target:
                return full_id
        return None


    @staticmethod
    def _extract_online_from_texts(
        recent_files: list[tuple[str, str]],
    ) -> tuple[list[str], dict[str, tuple[float, float] | None]]:
        if not recent_files:
            return [], {}

        newest_name, text = recent_files[0]
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        if not lines:
            return [], {}

        last_time_str: str | None = None
        for ln in reversed(lines):
            tm = re.match(r"^(\d{2}:\d{2}:\d{2})\s*\|", ln)
            if tm:
                last_time_str = tm.group(1)
                break

        online: dict[str, tuple[str, tuple[float, float] | None]] = {}

        for line in lines:
            low = line.lower()
            tm = re.match(r"^(\d{2}:\d{2}:\d{2})\s*\|", line)
            cur_time = tm.group(1) if tm else None

            if cur_time and last_time_str:
                elapsed = adm_elapsed_seconds(cur_time, last_time_str)
                if elapsed > 600:
                    for key in list(online.keys()):
                        if online[key][1] is not None:
                            online[key] = (online[key][0], None)

            disc = DISCONNECT_PATTERN.search(line)
            if disc:
                online.pop(disc.group("nick").strip().lower(), None)
                continue

            if "(dead)" in low:
                death_m = ANY_DEATH_PATTERN.match(line)
                if death_m:
                    online.pop(death_m.group("victim").strip().lower(), None)
                continue

            pos_m = PLAYER_POS_PATTERN.search(line)
            if pos_m and "disconnected" not in low:
                nick = pos_m.group("nick").strip()
                x_str, z_str = pos_m.group("x"), pos_m.group("z")
                coords = (float(x_str), float(z_str)) if (x_str is not None and z_str is not None) else None
                prev_coords = online.get(nick.lower(), (nick, None))[1]
                online[nick.lower()] = (nick, coords if coords is not None else prev_coords)
                continue

            for pattern in CONNECT_PATTERNS:
                m = pattern.search(line)
                if m:
                    nick = m.group("nick").strip()
                    prev_coords = online.get(nick.lower(), (nick, None))[1]
                    online[nick.lower()] = (nick, prev_coords)
                    break

        nicks = [val[0] for val in online.values()]
        coords_map = {val[0]: val[1] for val in online.values()}
        return nicks, coords_map

    async def get_online_players_with_positions(
        self,
    ) -> tuple[list[str], dict[str, tuple[float, float] | None]]:
        recent_files = await self._get_recent_adm_files(limit=1, context="ONLINE_POS")
        if not recent_files:
            return [], {}
        return self._extract_online_from_texts(recent_files)

    async def get_online_players_from_logs(self) -> list[str]:
        nicks, _ = await self.get_online_players_with_positions()
        return nicks
    @staticmethod
    def _collect_new_items_from_texts(
        recent_files: list[tuple[str, str]],
        last_file_name: str | None,
        last_line_hash: str | None,
        line_parser: Callable[[str, str], Any],
    ) -> tuple[list[dict[str, Any]], str | None, str | None]:
        """
        Универсальный инкрементальный обход .ADM файлов (от старых к новым)
        с восстановлением позиции по (last_file_name, last_line_hash).
        """
        if not recent_files:
            return [], last_file_name, last_line_hash

        # recent_files отсортирован от нового к старому -> разворачиваем
        ordered = list(reversed(recent_files))
        newest_fname, newest_text = ordered[-1]
        newest_lines = [ln.strip() for ln in newest_text.splitlines() if ln.strip()]
        newest_hash = line_hash(newest_lines[-1]) if newest_lines else None

        if not last_file_name:
            return [], newest_fname, newest_hash

        start_idx = 0
        found_anchor_file = False
        for i, (fname, _) in enumerate(ordered):
            if fname == last_file_name:
                start_idx = i
                found_anchor_file = True
                break

        collected: list[dict[str, Any]] = []
        final_file = last_file_name
        final_hash = last_line_hash

        for i in range(start_idx, len(ordered)):
            fname, text = ordered[i]
            lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
            if not lines:
                continue

            begin_line = 0
            if found_anchor_file and fname == last_file_name and last_line_hash:
                for idx, ln in enumerate(lines):
                    if line_hash(ln) == last_line_hash:
                        begin_line = idx + 1
                        break

            new_lines = lines[begin_line:]
            if new_lines:
                res = line_parser(fname, "\n".join(new_lines))
                items = res[0] if isinstance(res, tuple) else res
                if isinstance(items, list):
                    for item in items:
                        if isinstance(item, dict):
                            collected.append(item)

            final_file = fname
            final_hash = line_hash(lines[-1])

        return collected, final_file, final_hash

    async def get_new_kills_and_deaths(
        self,
        last_file_name: str | None = None,
        last_line_hash: str | None = None,
    ) -> tuple[list[dict[str, Any]], str | None, str | None]:
        """Возвращает новые события убийств и смертей (PvP и PvE) для килл-фида и экономики."""
        recent_files = await self._get_recent_adm_files(limit=3, context="KILLFEED")
        if not recent_files:
            return [], last_file_name, last_line_hash

        return self._collect_new_items_from_texts(
            recent_files,
            last_file_name,
            last_line_hash,
            parse_adm_kills_and_deaths,
        )

    async def get_new_autoban_events(
        self,
        last_file_name: str | None = None,
        last_line_hash: str | None = None,
    ) -> tuple[list[dict[str, Any]], str | None, str | None]:
        """Возвращает новые события для гео-автобана (вход, постройка, убийство, выход)."""
        recent_files = await self._get_recent_adm_files(limit=3, context="AUTOBAN")
        if not recent_files:
            return [], last_file_name, last_line_hash

        return self._collect_new_items_from_texts(
            recent_files,
            last_file_name,
            last_line_hash,
            parse_adm_autoban_events,
        )

    @staticmethod
    def _collect_online_seconds_from_texts(
        recent_files: list[tuple[str, str]],
        last_file_name: str | None,
        last_line_hash: str | None,
    ) -> tuple[dict[str, int], str | None, str | None]:
        """Подсчитывает набранные секунды онлайна для каждого игрока из .ADM логов."""
        if not recent_files:
            return {}, last_file_name, last_line_hash

        ordered = list(reversed(recent_files))
        newest_fname, newest_text = ordered[-1]
        newest_lines = [ln.strip() for ln in newest_text.splitlines() if ln.strip()]
        newest_hash = line_hash(newest_lines[-1]) if newest_lines else None

        if not last_file_name:
            return {}, newest_fname, newest_hash

        start_idx = 0
        found_anchor_file = False
        for i, (fname, _) in enumerate(ordered):
            if fname == last_file_name:
                start_idx = i
                found_anchor_file = True
                break

        seconds_by_nick: dict[str, int] = {}
        final_file = last_file_name
        final_hash = last_line_hash

        for i in range(start_idx, len(ordered)):
            fname, text = ordered[i]
            lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
            if not lines:
                continue

            begin_line = 0
            if found_anchor_file and fname == last_file_name and last_line_hash:
                for idx, ln in enumerate(lines):
                    if line_hash(ln) == last_line_hash:
                        begin_line = idx + 1
                        break

            active_players: dict[str, tuple[str, int | None]] = {}
            last_sec_seen: int | None = None

            for prev_ln in lines[:begin_line]:
                low_prev = prev_ln.lower()
                sec_prev = parse_adm_seconds(prev_ln)
                if sec_prev is not None:
                    last_sec_seen = sec_prev

                disc_m = DISCONNECT_PATTERN.search(prev_ln)
                if disc_m:
                    active_players.pop(disc_m.group("nick").strip().lower(), None)
                    continue

                if "(dead)" in low_prev:
                    death_m = ANY_DEATH_PATTERN.match(prev_ln)
                    if death_m:
                        active_players.pop(death_m.group("victim").strip().lower(), None)
                    continue

                pos_m = PLAYER_POS_PATTERN.search(prev_ln)
                if pos_m and "disconnected" not in low_prev:
                    nick = pos_m.group("nick").strip()
                    active_players[nick.lower()] = (nick, sec_prev)
                    continue

                for pattern in CONNECT_PATTERNS:
                    m = pattern.search(prev_ln)
                    if m:
                        nick = m.group("nick").strip()
                        active_players[nick.lower()] = (nick, sec_prev)
                        break

            for ln in lines[begin_line:]:
                low = ln.lower()
                cur_sec = parse_adm_seconds(ln)

                if cur_sec is not None and last_sec_seen is not None:
                    delta = cur_sec - last_sec_seen
                    if delta < 0:
                        delta += 86400
                    if 0 < delta <= 3600:
                        for p_key, (orig_nick, _) in active_players.items():
                            seconds_by_nick[orig_nick] = seconds_by_nick.get(orig_nick, 0) + delta
                    last_sec_seen = cur_sec
                elif cur_sec is not None:
                    last_sec_seen = cur_sec

                disc_m = DISCONNECT_PATTERN.search(ln)
                if disc_m:
                    active_players.pop(disc_m.group("nick").strip().lower(), None)
                    continue

                if "(dead)" in low:
                    death_m = ANY_DEATH_PATTERN.match(ln)
                    if death_m:
                        active_players.pop(death_m.group("victim").strip().lower(), None)
                    continue

                pos_m = PLAYER_POS_PATTERN.search(ln)
                if pos_m and "disconnected" not in low:
                    nick = pos_m.group("nick").strip()
                    active_players[nick.lower()] = (nick, cur_sec)
                    continue

                for pattern in CONNECT_PATTERNS:
                    m = pattern.search(ln)
                    if m:
                        nick = m.group("nick").strip()
                        active_players[nick.lower()] = (nick, cur_sec)
                        break

            final_file = fname
            final_hash = line_hash(lines[-1])

        return seconds_by_nick, final_file, final_hash

    async def get_new_online_seconds(
        self,
        last_file_name: str | None = None,
        last_line_hash: str | None = None,
    ) -> tuple[dict[str, int], str | None, str | None]:
        """Возвращает {game_nick: набранные_секунды_онлайна} с момента прошлой проверки."""
        recent_files = await self._get_recent_adm_files(limit=3, context="ONLINE_SALARY")
        if not recent_files:
            return {}, last_file_name, last_line_hash

        return self._collect_online_seconds_from_texts(
            recent_files,
            last_file_name,
            last_line_hash,
        )
    @staticmethod
    def _collect_salary_sessions_from_texts(
        recent_files: list[tuple[str, str]],
        last_file_name: str | None,
        last_line_hash: str | None,
    ) -> tuple[
        dict[str, tuple[float, tuple[float, float] | None]],
        str | None,
        str | None,
    ]:
        """
        Подсчитывает набранные минуты онлайна и последние координаты (X, Z)
        для каждого игрока с момента (last_file_name, last_line_hash).
        Возвращает ({nick: (minutes, coords)}, updated_file, updated_hash).
        """
        if not recent_files:
            return {}, last_file_name, last_line_hash

        ordered = list(reversed(recent_files))
        newest_fname, newest_text = ordered[-1]
        newest_lines = [ln.strip() for ln in newest_text.splitlines() if ln.strip()]
        newest_hash = line_hash(newest_lines[-1]) if newest_lines else None

        if not last_file_name:
            return {}, newest_fname, newest_hash

        start_idx = 0
        found_anchor_file = False
        for i, (fname, _) in enumerate(ordered):
            if fname == last_file_name:
                start_idx = i
                found_anchor_file = True
                break

        seconds_by_nick: dict[str, int] = {}
        display_nick: dict[str, str] = {}
        latest_coords: dict[str, tuple[float, float] | None] = {}

        final_file = last_file_name
        final_hash = last_line_hash

        for i in range(start_idx, len(ordered)):
            fname, text = ordered[i]
            lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
            if not lines:
                continue

            begin_line = 0
            if found_anchor_file and fname == last_file_name and last_line_hash:
                for idx, ln in enumerate(lines):
                    if line_hash(ln) == last_line_hash:
                        begin_line = idx + 1
                        break

            active_players: dict[str, tuple[str, int | None]] = {}
            last_sec_seen: int | None = None

            # 1. Восстанавливаем игроков онлайн и координаты до begin_line
            for prev_ln in lines[:begin_line]:
                low_prev = prev_ln.lower()
                sec_prev = parse_adm_seconds(prev_ln)
                if sec_prev is not None:
                    last_sec_seen = sec_prev

                disc_m = DISCONNECT_PATTERN.search(prev_ln)
                if disc_m:
                    key = disc_m.group("nick").strip().lower()
                    active_players.pop(key, None)
                    latest_coords.pop(key, None)
                    continue

                if "(dead)" in low_prev:
                    death_m = ANY_DEATH_PATTERN.match(prev_ln)
                    if death_m:
                        key = death_m.group("victim").strip().lower()
                        active_players.pop(key, None)
                        latest_coords.pop(key, None)
                    continue

                pos_m = PLAYER_POS_PATTERN.search(prev_ln)
                if pos_m and "disconnected" not in low_prev:
                    nick = pos_m.group("nick").strip()
                    key = nick.lower()
                    display_nick[key] = nick
                    active_players[key] = (nick, sec_prev)
                    x_str, z_str = pos_m.group("x"), pos_m.group("z")
                    if x_str is not None and z_str is not None:
                        latest_coords[key] = (float(x_str), float(z_str))
                    continue

                for pattern in CONNECT_PATTERNS:
                    m = pattern.search(prev_ln)
                    if m:
                        nick = m.group("nick").strip()
                        key = nick.lower()
                        display_nick[key] = nick
                        active_players[key] = (nick, sec_prev)
                        break

            # 2. Обрабатываем новые строки и суммируем секунды по тикам лога
            for ln in lines[begin_line:]:
                low = ln.lower()
                cur_sec = parse_adm_seconds(ln)

                if cur_sec is not None and last_sec_seen is not None:
                    delta = cur_sec - last_sec_seen
                    if delta < 0:
                        delta += 86400
                    if 0 < delta <= 3600:
                        for p_key, (orig_nick, _) in active_players.items():
                            display_nick[p_key] = orig_nick
                            seconds_by_nick[p_key] = seconds_by_nick.get(p_key, 0) + delta
                    last_sec_seen = cur_sec
                elif cur_sec is not None:
                    last_sec_seen = cur_sec

                disc_m = DISCONNECT_PATTERN.search(ln)
                if disc_m:
                    key = disc_m.group("nick").strip().lower()
                    active_players.pop(key, None)
                    latest_coords.pop(key, None)
                    continue

                if "(dead)" in low:
                    death_m = ANY_DEATH_PATTERN.match(ln)
                    if death_m:
                        key = death_m.group("victim").strip().lower()
                        active_players.pop(key, None)
                        latest_coords.pop(key, None)
                    continue

                pos_m = PLAYER_POS_PATTERN.search(ln)
                if pos_m and "disconnected" not in low:
                    nick = pos_m.group("nick").strip()
                    key = nick.lower()
                    display_nick[key] = nick
                    active_players[key] = (nick, cur_sec)
                    x_str, z_str = pos_m.group("x"), pos_m.group("z")
                    if x_str is not None and z_str is not None:
                        latest_coords[key] = (float(x_str), float(z_str))
                    continue

                for pattern in CONNECT_PATTERNS:
                    m = pattern.search(ln)
                    if m:
                        nick = m.group("nick").strip()
                        key = nick.lower()
                        display_nick[key] = nick
                        active_players[key] = (nick, cur_sec)
                        break

            final_file = fname
            final_hash = line_hash(lines[-1])

        session_data: dict[str, tuple[float, tuple[float, float] | None]] = {}
        for key, total_secs in seconds_by_nick.items():
            mins = round(total_secs / 60.0, 2)
            if mins > 0:
                nick = display_nick.get(key, key)
                session_data[nick] = (mins, latest_coords.get(key))

        # Передаём игроков со свежими координатами даже при 0.0 мин, чтобы сработали сигнализации
        for key, coords in latest_coords.items():
            nick = display_nick.get(key, key)
            if nick not in session_data and coords is not None:
                session_data[nick] = (0.0, coords)

        return session_data, final_file, final_hash

    async def get_salary_session_minutes(
        self,
        last_file: str | None = None,
        last_hash: str | None = None,
    ) -> tuple[
        dict[str, tuple[float, tuple[float, float] | None]],
        str | None,
        str | None,
    ]:
        """Возвращает ({nick: (earned_minutes, coords)}, updated_file, updated_hash) для online_salary."""
        recent_files = await self._get_recent_adm_files(limit=3, context="ONLINE_SALARY")
        if not recent_files:
            return {}, last_file, last_hash

        return self._collect_salary_sessions_from_texts(
            recent_files,
            last_file,
            last_hash,
        )

    async def get_new_kills(
        self,
        last_file_name: str | None = None,
        last_line_hash: str | None = None,
    ) -> tuple[list[dict[str, Any]], str | None, str | None]:
        """Алиас для совместимости с services/kill_logging.py."""
        return await self.get_new_kills_and_deaths(
            last_file_name=last_file_name,
            last_line_hash=last_line_hash,
        )

    async def get_latest_adm_filename(self) -> str | None:
        """Возвращает имя самого свежего .ADM лог-файла (для отслеживания рестарта в monitoring.py)."""
        recent_files = await self._get_recent_adm_files(limit=1, context="MONITOR_ADM")
        if not recent_files:
            return None
        return recent_files[0][0]

    async def collect_recent_players_from_adm(self, limit: int = 2) -> list[tuple[str, str]]:
        """Возвращает [(full_id, game_nick), ...] из свежих .ADM логов для db.cache_known_players_batch."""
        players_map = await self.get_recent_players_from_logs(limit=limit)
        return [(full_id, game_nick) for game_nick, full_id in players_map.items()]
