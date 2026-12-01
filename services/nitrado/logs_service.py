import asyncio
import logging
import re
from io import BytesIO
from typing import Any, Callable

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
    """Чтение и анализ .ADM логов: онлайн игроков, координаты, убийства и гео-автобан."""

    async def get_latest_adm_filename(self) -> str | None:
        """Возвращает имя самого свежего .ADM лог-файла на сервере."""
        creds = await self._get_ftp_credentials()
        if not creds:
            return None

        def _worker() -> str | None:
            ftp = self._open_ftp(*creds)
            try:
                _, files = self._find_adm_files_on_ftp(ftp, limit=1)
                return next(iter(files), None)
            finally:
                self._close_ftp(ftp)

        try:
            async with self._ftp_semaphore:
                return await asyncio.to_thread(_worker)
        except Exception as e:
            logger.error("Ошибка при получении имени .ADM файла: %s", e)
            return None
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

    @staticmethod
    def _search_short_id_via_ftp_sync(
        host: str,
        port: int,
        username: str,
        password: str,
        short_id_suffix: str,
    ) -> tuple[str, str] | None:
        target_suffix = short_id_suffix.strip().lower()
        ftp = NitradoFTPMixin._open_ftp(host, port, username, password)
        try:
            target_dir, recent_files = NitradoFTPMixin._find_adm_files_on_ftp(ftp, limit=3)
            if not recent_files:
                return None

            ftp.cwd("/")
            ftp.cwd(target_dir)
            for fname in recent_files:
                buf = BytesIO()
                ftp.retrbinary(f"RETR {fname}", buf.write)
                text = buf.getvalue().decode("utf-8", errors="ignore")

                for line in reversed(text.splitlines()):
                    extracted = NitradoLogsMixin._extract_player_from_line(line)
                    if extracted:
                        full_id, nick = extracted
                        if full_id.lower().endswith(target_suffix):
                            return nick, full_id
            return None
        finally:
            NitradoFTPMixin._close_ftp(ftp)

    async def find_player_by_short_id(self, short_id_suffix: str) -> tuple[str, str] | None:
        creds = await self._get_ftp_credentials()
        if not creds:
            return None
        try:
            async with self._ftp_semaphore:
                return await asyncio.to_thread(
                    self._search_short_id_via_ftp_sync,
                    *creds,
                    short_id_suffix,
                )
        except Exception as e:
            logger.error("Ошибка чтения FTP логов Nitrado: %s", e)
            return None
    @staticmethod
    def _collect_players_from_adm_sync(
        host: str,
        port: int,
        username: str,
        password: str,
        limit: int = 2,
    ) -> list[tuple[str, str]]:
        """Скачивает свежие .ADM логи и возвращает уникальные пары (full_id, nick)."""
        ftp = NitradoFTPMixin._open_ftp(host, port, username, password)
        try:
            target_dir, recent_files = NitradoFTPMixin._find_adm_files_on_ftp(ftp, limit=limit)
            if not recent_files:
                return []

            ftp.cwd("/")
            ftp.cwd(target_dir)
            players_by_short_id: dict[str, tuple[str, str]] = {}

            for fname in reversed(recent_files):
                buf = BytesIO()
                ftp.retrbinary(f"RETR {fname}", buf.write)
                text = buf.getvalue().decode("utf-8", errors="ignore")

                for line in text.splitlines():
                    extracted = NitradoLogsMixin._extract_player_from_line(line)
                    if extracted:
                        full_id, nick = extracted
                        players_by_short_id[full_id[-8:].lower()] = (full_id, nick)

            return list(players_by_short_id.values())
        finally:
            NitradoFTPMixin._close_ftp(ftp)

    async def collect_recent_players_from_adm(self, limit: int = 2) -> list[tuple[str, str]]:
        """Асинхронно собирает список (full_id, nick) из свежих .ADM логов."""
        creds = await self._get_ftp_credentials()
        if not creds:
            return []
        try:
            async with self._ftp_semaphore:
                return await asyncio.to_thread(
                    self._collect_players_from_adm_sync,
                    *creds,
                    limit,
                )
        except Exception as e:
            logger.error("Ошибка сбора игроков из FTP логов Nitrado: %s", e)
            return []

    @staticmethod
    def _search_id_by_nick_sync(
        host: str,
        port: int,
        username: str,
        password: str,
        target_nick: str,
    ) -> str | None:
        clean_target = target_nick.strip().lower()
        ftp = NitradoFTPMixin._open_ftp(host, port, username, password)
        try:
            target_dir, recent_files = NitradoFTPMixin._find_adm_files_on_ftp(ftp, limit=4)
            if not recent_files:
                return None

            ftp.cwd("/")
            ftp.cwd(target_dir)
            for fname in recent_files:
                buf = BytesIO()
                ftp.retrbinary(f"RETR {fname}", buf.write)
                text = buf.getvalue().decode("utf-8", errors="ignore")

                for line in reversed(text.splitlines()):
                    extracted = NitradoLogsMixin._extract_player_from_line(line)
                    if extracted:
                        full_id, nick = extracted
                        if nick.lower() == clean_target:
                            return full_id
            return None
        finally:
            NitradoFTPMixin._close_ftp(ftp)

    async def find_player_id_in_logs(self, nick: str) -> str | None:
        """Ищет уникальный ID игрока по его нику в последних .ADM логах."""
        creds = await self._get_ftp_credentials()
        if not creds:
            return None
        try:
            async with self._ftp_semaphore:
                return await asyncio.to_thread(self._search_id_by_nick_sync, *creds, nick)
        except Exception as e:
            logger.error("Ошибка при поиске ID игрока %s в логах: %s", nick, e)
            return None
    @staticmethod
    def _parse_online_from_adm_sync(
        host: str,
        port: int,
        username: str,
        password: str,
    ) -> list[str]:
        ftp = NitradoFTPMixin._open_ftp(host, port, username, password)
        try:
            target_dir, recent_files = NitradoFTPMixin._find_adm_files_on_ftp(ftp, limit=3)
            if not recent_files:
                return []

            ftp.cwd("/")
            ftp.cwd(target_dir)

            online_map: dict[str, str] = {}
            for fname in reversed(recent_files):
                online_map.clear()  # Новый .ADM файл = новый запуск после рестарта
                buf = BytesIO()
                ftp.retrbinary(f"RETR {fname}", buf.write)
                text = buf.getvalue().decode("utf-8", errors="ignore")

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
        finally:
            NitradoFTPMixin._close_ftp(ftp)

    async def get_online_players(self) -> tuple[int, list[str]]:
        """Возвращает (количество_онлайн, список_ников_онлайн)."""
        creds = await self._get_ftp_credentials()
        nicks: list[str] = []
        if creds:
            try:
                async with self._ftp_semaphore:
                    nicks = await asyncio.to_thread(self._parse_online_from_adm_sync, *creds)
            except Exception as e:
                logger.error("[ONLINE] Ошибка при получении списка игроков онлайн из логов: %s", e)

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
    def _parse_online_positions_from_adm_sync(
        host: str,
        port: int,
        username: str,
        password: str,
    ) -> dict[str, tuple[float, float] | None]:
        """Возвращает словарь {game_nick: (x, z) или None} для игроков на сервере."""
        ftp = NitradoFTPMixin._open_ftp(host, port, username, password)
        try:
            target_dir, recent_files = NitradoFTPMixin._find_adm_files_on_ftp(ftp, limit=3)
            if not recent_files:
                return {}

            ftp.cwd("/")
            ftp.cwd(target_dir)

            online_pos: dict[str, tuple[str, tuple[float, float] | None]] = {}
            for fname in reversed(recent_files):
                online_pos.clear()
                buf = BytesIO()
                ftp.retrbinary(f"RETR {fname}", buf.write)
                text = buf.getvalue().decode("utf-8", errors="ignore")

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
        finally:
            NitradoFTPMixin._close_ftp(ftp)

    async def get_online_players_with_positions(self) -> tuple[int, dict[str, tuple[float, float] | None]]:
        """Возвращает (количество_онлайн, {nick: (x, z) | None})."""
        creds = await self._get_ftp_credentials()
        pos_map: dict[str, tuple[float, float] | None] = {}
        if creds:
            try:
                async with self._ftp_semaphore:
                    pos_map = await asyncio.to_thread(self._parse_online_positions_from_adm_sync, *creds)
            except Exception as e:
                logger.error("[ONLINE] Ошибка при получении координат игроков онлайн из логов: %s", e)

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
    def _get_player_live_position_sync(
        host: str,
        port: int,
        username: str,
        password: str,
        game_nick: str,
        player_id: str | None = None,
        max_age_seconds: int = 300,
    ) -> dict[str, Any]:
        """Ищет последнюю 3D-позицию живого игрока в последних .ADM файлах."""
        target_nick = game_nick.strip().lower()
        target_id = (player_id or "").strip().lower()

        ftp = NitradoFTPMixin._open_ftp(host, port, username, password)
        try:
            target_dir, recent_files = NitradoFTPMixin._find_adm_files_on_ftp(ftp, limit=3)
            if not recent_files:
                return {"is_fresh": False, "reason": "Лог-файлы сервера не найдены."}

            ftp.cwd("/")
            ftp.cwd(target_dir)

            lines: list[str] = []
            for fname in reversed(recent_files):
                buf = BytesIO()
                ftp.retrbinary(f"RETR {fname}", buf.write)
                text = buf.getvalue().decode("utf-8", errors="ignore")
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
        finally:
            NitradoFTPMixin._close_ftp(ftp)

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

        creds = await self._get_ftp_credentials()
        if not creds:
            return {"is_fresh": False, "reason": "Не удалось подключиться к FTP сервера."}

        try:
            async with self._ftp_semaphore:
                return await asyncio.to_thread(
                    self._get_player_live_position_sync,
                    *creds,
                    game_nick,
                    player_id,
                    max_age_seconds,
                )
        except Exception as e:
            logger.error("Ошибка проверки позиции игрока %s: %s", game_nick, e)
            return {"is_fresh": False, "reason": "Ошибка чтения логов сервера. Попробуйте через минуту."}
    @staticmethod
    def _fetch_adm_events_sync(
        host: str,
        port: int,
        username: str,
        password: str,
        last_file: str | None,
        last_hash: str | None,
        parser_fn: Callable[[str, str, str | None], tuple[list[dict[str, Any]], str | None]],
    ) -> tuple[list[dict[str, Any]], str | None, str | None, bool]:
        ftp = NitradoFTPMixin._open_ftp(host, port, username, password)
        try:
            target_dir, recent_files = NitradoFTPMixin._find_adm_files_on_ftp(ftp, limit=3)
            if not recent_files:
                return [], last_file, last_hash, False

            ftp.cwd("/")
            ftp.cwd(target_dir)

            if not last_file:
                latest_name = recent_files[0]
                buf = BytesIO()
                ftp.retrbinary(f"RETR {latest_name}", buf.write)
                text = buf.getvalue().decode("utf-8", errors="ignore")
                lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
                newest_hash = line_hash(lines[-1]) if lines else None
                return [], latest_name, newest_hash, True

            chronological_files = list(reversed(recent_files))
            if last_file in chronological_files:
                start_idx = chronological_files.index(last_file)
                files_to_read = chronological_files[start_idx:]
            else:
                files_to_read = chronological_files

            all_events: list[dict[str, Any]] = []
            final_file = last_file
            final_hash = last_hash

            for fname in files_to_read:
                buf = BytesIO()
                ftp.retrbinary(f"RETR {fname}", buf.write)
                text = buf.getvalue().decode("utf-8", errors="ignore")

                stop_hash = last_hash if fname == last_file else None
                file_events, f_newest_hash = parser_fn(fname, text, stop_hash)
                all_events.extend(file_events)

                final_file = fname
                if f_newest_hash:
                    final_hash = f_newest_hash

            return all_events, final_file, final_hash, False
        finally:
            NitradoFTPMixin._close_ftp(ftp)

    async def get_new_kills(
        self,
        last_file_name: str | None = None,
        last_line_hash: str | None = None,
        last_file: str | None = None,
        last_hash: str | None = None,
    ) -> tuple[list[dict[str, Any]], str | None, str | None]:
        file_arg = last_file_name if last_file_name is not None else last_file
        hash_arg = last_line_hash if last_line_hash is not None else last_hash

        creds = await self._get_ftp_credentials()
        if not creds:
            return [], file_arg, hash_arg
        try:
            async with self._ftp_semaphore:
                events, final_file, final_hash, _ = await asyncio.to_thread(
                    self._fetch_adm_events_sync,
                    *creds,
                    file_arg,
                    hash_arg,
                    parse_adm_kills_and_deaths,
                )
            return events, final_file, final_hash
        except Exception as e:
            logger.error("Ошибка при парсинге убийств из FTP логов: %s", e)
            return [], file_arg, hash_arg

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

        creds = await self._get_ftp_credentials()
        if not creds:
            return [], file_arg, hash_arg
        try:
            async with self._ftp_semaphore:
                events, final_file, final_hash, _ = await asyncio.to_thread(
                    self._fetch_adm_events_sync,
                    *creds,
                    file_arg,
                    hash_arg,
                    parse_adm_autoban_events,
                )
            return events, final_file, final_hash
        except Exception as e:
            logger.error("Ошибка при парсинге событий гео-автобана из FTP логов: %s", e)
            return [], file_arg, hash_arg
    @staticmethod
    def _calc_minutes_from_adm_sync(
        host: str,
        port: int,
        username: str,
        password: str,
        last_file: str | None,
        last_hash: str | None,
    ) -> tuple[dict[str, tuple[float, tuple[float, float] | None]], str | None, str | None]:
        """
        Считает фактические минуты онлайна игроков по новым строкам .ADM логов.
        Корректно учитывает игроков, которые уже были онлайн на момент прошлого курсора,
        задержку сброса буфера и переход через рестарт сервера.
        """
        ftp = NitradoFTPMixin._open_ftp(host, port, username, password)
        try:
            target_dir, recent_files = NitradoFTPMixin._find_adm_files_on_ftp(ftp, limit=4)
            if not recent_files:
                return {}, last_file, last_hash

            ftp.cwd("/")
            ftp.cwd(target_dir)

            chronological_files = list(reversed(recent_files))

            if not last_file:
                latest_name = chronological_files[-1]
                buf = BytesIO()
                ftp.retrbinary(f"RETR {latest_name}", buf.write)
                text = buf.getvalue().decode("utf-8", errors="ignore")
                lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
                newest_hash = line_hash(lines[-1]) if lines else None
                return {}, latest_name, newest_hash

            if last_file in chronological_files:
                start_idx = chronological_files.index(last_file)
                files_to_read = chronological_files[start_idx:]
            else:
                files_to_read = chronological_files

            total_seconds: dict[str, int] = {}
            display_nicks: dict[str, str] = {}
            last_coords: dict[str, tuple[float, float] | None] = {}

            final_file = last_file
            final_hash = last_hash

            for fname in files_to_read:
                buf = BytesIO()
                ftp.retrbinary(f"RETR {fname}", buf.write)
                text = buf.getvalue().decode("utf-8", errors="ignore")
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
        finally:
            NitradoFTPMixin._close_ftp(ftp)

    async def get_salary_session_minutes(
        self,
        last_file: str | None,
        last_hash: str | None,
    ) -> tuple[dict[str, tuple[float, tuple[float, float] | None]], str | None, str | None]:
        """Асинхронно возвращает накопленные минуты онлайна по новым записям .ADM логов."""
        creds = await self._get_ftp_credentials()
        if not creds:
            return {}, last_file, last_hash
        try:
            async with self._ftp_semaphore:
                return await asyncio.to_thread(
                    self._calc_minutes_from_adm_sync,
                    *creds,
                    last_file,
                    last_hash,
                )
        except Exception as e:
            logger.error("[ONLINE_SALARY] Ошибка расчёта минут из .ADM логов: %s", e)
            return {}, last_file, last_hash
