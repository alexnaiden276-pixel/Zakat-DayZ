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

    # Временный кэш содержимого скачанных через API файлов (на 4 сек),
    # чтобы соседние фоновые задачи не качали один и тот же файл 4 раза подряд.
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
            base_url: str = getattr(self, "BASE_URL", "https://nitrado.net")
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

            # 3. Скачиваем каждый из нужных .ADM файлов через file_server/download
            dl_endpoint = f"{base_url}/services/{service_id}/gameservers/file_server/download"
            result_files: list[tuple[str, str]] = []

            for fname, fpath in sorted_files:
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
        """Синхронно скачивает `limit` свежих .ADM файлов через FTP (от НОВОГО к СТАРОМУ)."""
        ftp = NitradoFTPMixin._open_ftp(host, port, username, password)
        try:
            target_dir, recent_files = NitradoFTPMixin._find_adm_files_on_ftp(ftp, limit=limit)
            if not recent_files:
                return []

            ftp.cwd("/")
            ftp.cwd(target_dir)
            result: list[tuple[str, str]] = []
            for fname in recent_files:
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
        2) Если API вернул ошибку — логирует причину и переключается на FTP.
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

    async def get_latest_adm_filename(self) -> str | None:
        """Возвращает имя самого свежего .ADM лог-файла на сервере (API -> fallback FTP)."""
        files = await self._get_recent_adm_files(limit=1, context="LATEST_ADM")
        return files[0][0] if files else None
    @staticmethod
    def _extract_player_from_line(line: str) -> tuple[str, str] | None:
        """Извлекает (full_id, nick) из строки подключения, позиции или отключения."""
        for pattern in (PLAYER_POS_PATTERN, DISCONNECT_PATTERN, *CONNECT_PATTERNS):
            match = pattern.search(line)
            if match:
                groups = match.groupdict()
                raw_nick = groups.get("nick")
                raw_id = groups.get("id")
                if raw_nick and raw_id:
                    nick = raw_nick.strip()
                    full_id = raw_id.strip()
                    if len(full_id) >= 8 and nick:
                        return full_id, nick
        return None

    async def find_player_by_short_id(self, short_id_suffix: str) -> tuple[str, str] | None:
        target_suffix = short_id_suffix.strip().lower()
        recent_files = await self._get_recent_adm_files(limit=3, context="FIND_SHORT_ID")
        for _, text in recent_files:
            for line in reversed(text.splitlines()):
                extracted = self._extract_player_from_line(line)
                if extracted:
                    full_id, nick = extracted
                    if full_id.lower().endswith(target_suffix):
                        return nick, full_id
        return None

    async def collect_recent_players_from_adm(self, limit: int = 2) -> list[tuple[str, str]]:
        """Асинхронно собирает список (full_id, nick) из свежих .ADM логов."""
        recent_files = await self._get_recent_adm_files(limit=limit, context="COLLECT_PLAYERS")
        if not recent_files:
            return []

        players_by_short_id: dict[str, tuple[str, str]] = {}
        for _, text in reversed(recent_files):
            for line in text.splitlines():
                extracted = self._extract_player_from_line(line)
                if extracted:
                    full_id, nick = extracted
                    players_by_short_id[full_id[-8:].lower()] = (full_id, nick)

        return list(players_by_short_id.values())

    async def find_player_id_in_logs(self, nick: str) -> str | None:
        """Ищет уникальный ID игрока по его нику в последних .ADM логах."""
        clean_target = nick.strip().lower()
        recent_files = await self._get_recent_adm_files(limit=4, context="FIND_ID_BY_NICK")
        for _, text in recent_files:
            for line in reversed(text.splitlines()):
                extracted = self._extract_player_from_line(line)
                if extracted:
                    full_id, found_nick = extracted
                    if found_nick.lower() == clean_target:
                        return full_id
        return None
    @staticmethod
    def _parse_online_from_texts(recent_files: list[tuple[str, str]]) -> list[str]:
        """Парсит список ников онлайн из списка файлов (от нового к старому)."""
        if not recent_files:
            return []

        online_map: dict[str, str] = {}
        for _, text in reversed(recent_files):
            online_map.clear()  # Новый .ADM файл = новый запуск после рестарта
            for line in text.splitlines():
                low = line.lower()
                disc = DISCONNECT_PATTERN.search(line)
                if disc:
                    nick_key = disc.group("nick").strip().lower()
                    online_map.pop(nick_key, None)
                    continue

                if "(dead)" in low:
                    continue

                connected_nick: str | None = None
                for pattern in CONNECT_PATTERNS:
                    m = pattern.search(line)
                    if m:
                        connected_nick = m.group("nick").strip()
                        break

                if not connected_nick and "disconnected" not in low:
                    pos_m = PLAYER_POS_PATTERN.search(line)
                    if pos_m:
                        connected_nick = pos_m.group("nick").strip()

                if connected_nick:
                    online_map[connected_nick.lower()] = connected_nick

        return list(online_map.values())

    async def get_online_players(self) -> tuple[int, list[str]]:
        """Возвращает (количество_онлайн, список_ников_онлайн)."""
        recent_files = await self._get_recent_adm_files(limit=3, context="ONLINE")
        nicks = self._parse_online_from_texts(recent_files)

        api_count = 0
        gs = await self.get_server_status()
        if gs:
            query = gs.get("query") or {}
            api_count = int(query.get("player_current") or 0)

        if (api_count > 0 and len(nicks) < api_count) or not nicks:
            get_api_players = getattr(self, "get_nitrado_online_player_names", None)
            if callable(get_api_players):
                api_nicks = await get_api_players()
                if api_nicks:
                    existing_lower = {n.lower() for n in nicks}
                    for an in api_nicks:
                        if an.lower() not in existing_lower:
                            nicks.append(an)
                            existing_lower.add(an.lower())

        if api_count > 0 and not nicks:
            logger.warning(
                "[ONLINE] Nitrado API показывает %d игроков, но ни в .ADM, ни в Player API ники не найдены.",
                api_count,
            )

        return max(api_count, len(nicks)), nicks

    @staticmethod
    def _parse_online_positions_from_texts(
        recent_files: list[tuple[str, str]],
    ) -> dict[str, tuple[float, float] | None]:
        """Возвращает словарь {game_nick: (x, z) или None} для игроков на сервере."""
        if not recent_files:
            return {}

        online_pos: dict[str, tuple[str, tuple[float, float] | None]] = {}
        for _, text in reversed(recent_files):
            online_pos.clear()
            for line in text.splitlines():
                low = line.lower()
                disc = DISCONNECT_PATTERN.search(line)
                if disc:
                    nick_key = disc.group("nick").strip().lower()
                    online_pos.pop(nick_key, None)
                    continue

                if "(dead)" in low:
                    continue

                pos_m = PLAYER_POS_PATTERN.search(line)
                if pos_m and "disconnected" not in low:
                    nick = pos_m.group("nick").strip()
                    x_str, z_str = pos_m.group("x"), pos_m.group("z")
                    coords = (float(x_str), float(z_str)) if (x_str is not None and z_str is not None) else None
                    prev = online_pos.get(nick.lower())
                    prev_coords = prev[1] if prev else None
                    online_pos[nick.lower()] = (nick, coords if coords is not None else prev_coords)
                    continue

                for pattern in CONNECT_PATTERNS:
                    m = pattern.search(line)
                    if m:
                        nick = m.group("nick").strip()
                        prev = online_pos.get(nick.lower())
                        prev_coords = prev[1] if prev else None
                        online_pos[nick.lower()] = (nick, prev_coords)
                        break

        return {nick: coords for nick, coords in online_pos.values()}

    async def get_online_players_with_positions(self) -> tuple[int, dict[str, tuple[float, float] | None]]:
        """Возвращает (количество_онлайн, {nick: (x, z) | None})."""
        recent_files = await self._get_recent_adm_files(limit=3, context="ONLINE_POS")
        pos_map = self._parse_online_positions_from_texts(recent_files)

        api_count = 0
        gs = await self.get_server_status()
        if gs:
            query = gs.get("query") or {}
            api_count = int(query.get("player_current") or 0)

        if (api_count > 0 and len(pos_map) < api_count) or not pos_map:
            get_api_players = getattr(self, "get_nitrado_online_player_names", None)
            if callable(get_api_players):
                api_nicks = await get_api_players()
                if api_nicks:
                    existing_lower = {n.lower() for n in pos_map}
                    for an in api_nicks:
                        if an.lower() not in existing_lower:
                            pos_map[an] = None
                            existing_lower.add(an.lower())

        if api_count > 0 and not pos_map:
            logger.warning(
                "[ONLINE] Nitrado API показывает %d игроков, но ни в .ADM, ни в Player API ники не найдены.",
                api_count,
            )

        return max(api_count, len(pos_map)), pos_map


    @staticmethod
    def _extract_player_live_position_from_texts(
        recent_files: list[tuple[str, str]],
        game_nick: str,
        player_id: str | None = None,
        max_age_seconds: int = 300,
    ) -> dict[str, Any]:
        """Ищет последнюю 3D-позицию живого игрока в скачанных .ADM файлах."""
        if not recent_files:
            return {"is_fresh": False, "reason": "Лог-файлы сервера не найдены."}

        target_nick = game_nick.strip().lower()
        target_id = (player_id or "").strip().lower()

        lines: list[str] = []
        for _, text in reversed(recent_files):
            lines.extend(ln.strip() for ln in text.splitlines() if ln.strip())

        if not lines:
            return {"is_fresh": False, "reason": "Лог-файл сервера пуст."}

        latest_adm_time: str | None = None
        for ln in reversed(lines):
            tm = re.match(r"^(\d{2}:\d{2}:\d{2})\s*\|", ln)
            if tm:
                latest_adm_time = tm.group(1)
                break

        if not latest_adm_time:
            return {"is_fresh": False, "reason": "Не удалось определить текущее время лога сервера."}

        is_online = False
        is_dead = False
        last_coords: tuple[float, float, float] | None = None
        last_pos_time: str | None = None

        for line in lines:
            tm = re.match(r"^(\d{2}:\d{2}:\d{2})\s*\|", line)
            line_time = tm.group(1) if tm else None
            low = line.lower()

            disc = DISCONNECT_PATTERN.search(line)
            if disc:
                d_nick = disc.group("nick").strip().lower()
                d_id = (disc.group("id") or "").strip().lower()
                if (target_id and d_id == target_id) or (target_nick and d_nick == target_nick):
                    is_online = False
                    last_coords = None
                    last_pos_time = None
                continue

            if "(dead)" in low:
                death_m = ANY_DEATH_PATTERN.match(line)
                if death_m:
                    v_nick = death_m.group("victim").strip().lower()
                    if v_nick == target_nick:
                        is_dead = True
                        last_coords = None
                        last_pos_time = None
                continue

            pos_m = PLAYER_POS_PATTERN.search(line)
            if pos_m and "disconnected" not in low:
                p_nick = pos_m.group("nick").strip().lower()
                p_id = (pos_m.group("id") or "").strip().lower()
                if (target_id and p_id == target_id) or (target_nick and p_nick == target_nick):
                    is_online = True
                    is_dead = False
                    if None not in (pos_m.group("x"), pos_m.group("z"), pos_m.group("y")) and line_time:
                        last_coords = (
                            float(pos_m.group("x")),
                            float(pos_m.group("z")),
                            float(pos_m.group("y")),
                        )
                        last_pos_time = line_time
                continue

            for pattern in CONNECT_PATTERNS:
                m = pattern.search(line)
                if m:
                    c_nick = m.group("nick").strip().lower()
                    c_id = m.group("id").strip().lower()
                    if (target_id and c_id == target_id) or (target_nick and c_nick == target_nick):
                        is_online = True
                        is_dead = False
                    break

        if not is_online:
            return {
                "is_fresh": False,
                "reason": "Вы не найдены онлайн в логах сервера. Если вы уже в игре — сделайте любую эмоцию и подождите 15 сек.",
            }
        if is_dead:
            return {"is_fresh": False, "reason": "Ваш персонаж мёртв. Возродитесь и выйдите на открытое место."}
        if not last_coords or not last_pos_time:
            return {
                "is_fresh": False,
                "reason": "Сервер ещё не записал ваши координаты в лог. Сделайте любую эмоцию персонажем, подождите 15 сек. и нажмите «Обновить».",
            }

        age_sec = adm_elapsed_seconds(last_pos_time, latest_adm_time)
        if age_sec is None or age_sec > max_age_seconds:
            return {
                "is_fresh": False,
                "reason": f"Координаты устарели ({age_sec or '?'} сек. назад). Сделайте любую эмоцию в игре, подождите 15 сек. и нажмите «Обновить».",
            }

        coord_x, coord_z, coord_y_height = last_coords
        return {
            "is_fresh": True,
            "x": coord_x,
            "y_height": coord_y_height,
            "z": coord_z,
            "age_seconds": age_sec,
            "adm_time": last_pos_time,
        }

    async def get_player_live_position(
        self,
        game_nick: str,
        player_id: str | None = None,
        max_age_seconds: int = 300,
    ) -> dict[str, Any]:
        """Возвращает актуальную 3D-позицию игрока (x, y_height, z) и статус её свежести из .ADM лога."""
        gs = await self.get_server_status()
        if not gs or str(gs.get("status", "")).lower() != "started":
            return {"is_fresh": False, "reason": "Игровой сервер сейчас перезагружается или выключен."}

        recent_files = await self._get_recent_adm_files(limit=3, context="LIVE_POS")
        if not recent_files:
            return {"is_fresh": False, "reason": "Не удалось получить логи сервера ни через API, ни через FTP."}

        return self._extract_player_live_position_from_texts(
            recent_files,
            game_nick,
            player_id,
            max_age_seconds,
        )
    @staticmethod
    def _parse_adm_events_from_texts(
        recent_files: list[tuple[str, str]],
        last_file: str | None,
        last_hash: str | None,
        parser_fn: Callable[[str, str, str | None], tuple[list[dict[str, Any]], str | None]],
    ) -> tuple[list[dict[str, Any]], str | None, str | None, bool]:
        if not recent_files:
            return [], last_file, last_hash, False

        if not last_file:
            latest_name, text = recent_files[0]
            lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
            newest_hash = line_hash(lines[-1]) if lines else None
            return [], latest_name, newest_hash, True

        chronological_files = list(reversed(recent_files))
        file_names = [f[0] for f in chronological_files]

        if last_file in file_names:
            start_idx = file_names.index(last_file)
            files_to_read = chronological_files[start_idx:]
        else:
            files_to_read = chronological_files

        all_events: list[dict[str, Any]] = []
        final_file = last_file
        final_hash = last_hash

        for fname, text in files_to_read:
            stop_hash = last_hash if fname == last_file else None
            file_events, f_newest_hash = parser_fn(fname, text, stop_hash)
            all_events.extend(file_events)

            final_file = fname
            if f_newest_hash:
                final_hash = f_newest_hash

        return all_events, final_file, final_hash, False

    async def get_new_kills(
        self,
        last_file_name: str | None = None,
        last_line_hash: str | None = None,
        last_file: str | None = None,
        last_hash: str | None = None,
    ) -> tuple[list[dict[str, Any]], str | None, str | None]:
        file_arg = last_file_name if last_file_name is not None else last_file
        hash_arg = last_line_hash if last_line_hash is not None else last_hash

        recent_files = await self._get_recent_adm_files(limit=3, context="KILLFEED")
        if not recent_files:
            return [], file_arg, hash_arg

        events, final_file, final_hash, _ = self._parse_adm_events_from_texts(
            recent_files,
            file_arg,
            hash_arg,
            parse_adm_kills_and_deaths,
        )
        return events, final_file, final_hash

    async def get_new_autoban_events(
        self,
        last_file_name: str | None = None,
        last_line_hash: str | None = None,
        last_file: str | None = None,
        last_hash: str | None = None,
    ) -> tuple[list[dict[str, Any]], str | None, str | None]:
        """Возвращает новые события постройки и PvP-убийств из .ADM логов для проверки гео-автобана."""
        file_arg = last_file_name if last_file_name is not None else last_file
        hash_arg = last_line_hash if last_line_hash is not None else last_hash

        recent_files = await self._get_recent_adm_files(limit=3, context="AUTOBAN")
        if not recent_files:
            return [], file_arg, hash_arg

        events, final_file, final_hash, _ = self._parse_adm_events_from_texts(
            recent_files,
            file_arg,
            hash_arg,
            parse_adm_autoban_events,
        )
        return events, final_file, final_hash

    @staticmethod
    def _calc_minutes_from_texts(
        recent_files: list[tuple[str, str]],
        last_file: str | None,
        last_hash: str | None,
    ) -> tuple[dict[str, tuple[float, tuple[float, float] | None]], str | None, str | None]:
        """Считает фактические минуты онлайна игроков по новым строкам .ADM логов."""
        if not recent_files:
            return {}, last_file, last_hash

        chronological_files = list(reversed(recent_files))
        file_names = [f[0] for f in chronological_files]

        if not last_file:
            latest_name, text = chronological_files[-1]
            lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
            newest_hash = line_hash(lines[-1]) if lines else None
            return {}, latest_name, newest_hash

        if last_file in file_names:
            start_idx = file_names.index(last_file)
            files_to_read = chronological_files[start_idx:]
        else:
            files_to_read = chronological_files

        total_seconds: dict[str, int] = {}
        display_nicks: dict[str, str] = {}
        last_coords: dict[str, tuple[float, float] | None] = {}

        final_file = last_file
        final_hash = last_hash

        for fname, text in files_to_read:
            lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
            if not lines:
                final_file = fname
                continue

            f_newest_hash = line_hash(lines[-1])
            stop_hash = last_hash if fname == last_file else None

            start_line_idx = 0
            if stop_hash:
                for idx in range(len(lines) - 1, -1, -1):
                    if line_hash(lines[idx]) == stop_hash:
                        start_line_idx = idx + 1
                        break

            new_lines = lines[start_line_idx:]
            if not new_lines:
                final_file = fname
                final_hash = f_newest_hash
                continue

            active_since: dict[str, int] = {}
            last_seen: dict[str, int] = {}
            file_last_sec: int | None = None
            days_offset = 0
            prev_raw_sec: int | None = None

            if start_line_idx > 0:
                cursor_sec: int | None = None
                online_at_cursor: dict[str, tuple[str, tuple[float, float] | None]] = {}

                for old_line in lines[:start_line_idx]:
                    tm_old = re.match(r"^(\d{2}:\d{2}:\d{2})\s*\|", old_line)
                    if tm_old:
                        raw_s = parse_adm_seconds(tm_old.group(1))
                        if raw_s is not None:
                            if prev_raw_sec is not None and raw_s < prev_raw_sec - 43200:
                                days_offset += 86400
                            prev_raw_sec = raw_s
                            cursor_sec = raw_s + days_offset

                    low_old = old_line.lower()
                    disc_old = DISCONNECT_PATTERN.search(old_line)
                    if disc_old:
                        online_at_cursor.pop(disc_old.group("nick").strip().lower(), None)
                        continue
                    if "(dead)" in low_old:
                        d_old = ANY_DEATH_PATTERN.match(old_line)
                        if d_old:
                            online_at_cursor.pop(d_old.group("victim").strip().lower(), None)
                        continue

                    pos_old = PLAYER_POS_PATTERN.search(old_line)
                    if pos_old and "disconnected" not in low_old:
                        n_old = pos_old.group("nick").strip()
                        xs, zs = pos_old.group("x"), pos_old.group("z")
                        c_old = (float(xs), float(zs)) if (xs is not None and zs is not None) else None
                        prev_c = online_at_cursor.get(n_old.lower(), (n_old, None))[1]
                        online_at_cursor[n_old.lower()] = (n_old, c_old if c_old is not None else prev_c)
                        continue

                    for pat in CONNECT_PATTERNS:
                        m_old = pat.search(old_line)
                        if m_old:
                            n_old = m_old.group("nick").strip()
                            prev_c = online_at_cursor.get(n_old.lower(), (n_old, None))[1]
                            online_at_cursor[n_old.lower()] = (n_old, prev_c)
                            break

                if cursor_sec is not None:
                    file_last_sec = cursor_sec
                    for n_key, (n_disp, c_prev) in online_at_cursor.items():
                        active_since[n_key] = cursor_sec
                        last_seen[n_key] = cursor_sec
                        display_nicks[n_key] = n_disp
                        if c_prev is not None:
                            last_coords[n_key] = c_prev
                        elif n_key not in last_coords:
                            last_coords[n_key] = None

            for line in new_lines:
                tm = re.match(r"^(\d{2}:\d{2}:\d{2})\s*\|", line)
                if not tm:
                    continue
                raw_sec = parse_adm_seconds(tm.group(1))
                if raw_sec is None:
                    continue

                if prev_raw_sec is not None and raw_sec < prev_raw_sec - 43200:
                    days_offset += 86400
                prev_raw_sec = raw_sec
                sec = raw_sec + days_offset
                file_last_sec = sec
                low = line.lower()

                disc = DISCONNECT_PATTERN.search(line)
                if disc:
                    n_key = disc.group("nick").strip().lower()
                    if n_key in active_since:
                        total_seconds[n_key] = total_seconds.get(n_key, 0) + max(0, sec - active_since[n_key])
                        active_since.pop(n_key, None)
                        last_seen.pop(n_key, None)
                    continue

                if "(dead)" in low:
                    death_m = ANY_DEATH_PATTERN.match(line)
                    if death_m:
                        n_key = death_m.group("victim").strip().lower()
                        if n_key in active_since:
                            total_seconds[n_key] = total_seconds.get(n_key, 0) + max(0, sec - active_since[n_key])
                            active_since.pop(n_key, None)
                            last_seen.pop(n_key, None)
                    continue

                nick_found: str | None = None
                coords_found: tuple[float, float] | None = None

                pos_m = PLAYER_POS_PATTERN.search(line)
                if pos_m and "disconnected" not in low:
                    nick_found = pos_m.group("nick").strip()
                    x_s, z_s = pos_m.group("x"), pos_m.group("z")
                    if x_s is not None and z_s is not None:
                        coords_found = (float(x_s), float(z_s))
                else:
                    for pattern in CONNECT_PATTERNS:
                        m = pattern.search(line)
                        if m:
                            nick_found = m.group("nick").strip()
                            break

                if nick_found:
                    n_key = nick_found.lower()
                    display_nicks[n_key] = nick_found
                    if coords_found is not None:
                        last_coords[n_key] = coords_found
                    elif n_key not in last_coords:
                        last_coords[n_key] = None

                    if n_key not in active_since:
                        active_since[n_key] = sec
                    last_seen[n_key] = sec

            if file_last_sec is not None:
                for n_key, start_sec in active_since.items():
                    end_sec = last_seen.get(n_key, file_last_sec)
                    if file_last_sec - end_sec <= 360:
                        end_sec = file_last_sec
                    total_seconds[n_key] = total_seconds.get(n_key, 0) + max(0, end_sec - start_sec)

            final_file = fname
            final_hash = f_newest_hash

        result: dict[str, tuple[float, tuple[float, float] | None]] = {}
        for n_key, secs in total_seconds.items():
            mins = round(secs / 60.0, 2)
            if mins > 0:
                result[display_nicks[n_key]] = (mins, last_coords.get(n_key))

        return result, final_file, final_hash

    async def get_salary_session_minutes(
        self,
        last_file: str | None,
        last_hash: str | None,
    ) -> tuple[dict[str, tuple[float, tuple[float, float] | None]], str | None, str | None]:
        """Асинхронно возвращает накопленные минуты онлайна по новым записям .ADM логов."""
        recent_files = await self._get_recent_adm_files(limit=4, context="ONLINE_SALARY")
        if not recent_files:
            return {}, last_file, last_hash

        return self._calc_minutes_from_texts(recent_files, last_file, last_hash)
