"""Ссылки на треки: ключи для склейки и получение названия.

Название берём без API-ключей: oEmbed у YouTube/SoundCloud, embed-страница
Spotify, iTunes Lookup у Apple Music, открытый API Deezer и Яндекс.Музыки,
а для остальных сайтов — OpenGraph-теги обычной страницы.
"""

from __future__ import annotations

import asyncio
import html as html_lib
import ipaddress
import json
import logging
import re
import socket
import time
from urllib.parse import urljoin, urlparse

import aiohttp

from config import (
    RESOLVE_LINKS,
    RESOLVE_TIMEOUT,
    YANDEX_PROXY_KEY,
    YANDEX_PROXY_URL,
)

logger = logging.getLogger(__name__)

URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)

# Один трек на разных площадках/с параметрами — приводим к одному ключу.
URL_PATTERNS = (
    (
        re.compile(
            r"(?:youtube\.com/(?:watch\?[^#]*?v=|shorts/|embed/|live/)|"
            r"youtu\.be/)([A-Za-z0-9_-]{6,})",
            re.IGNORECASE,
        ),
        "yt",
    ),
    (re.compile(r"open\.spotify\.com/(?:intl-[\w-]+/)?track/([A-Za-z0-9]+)", re.IGNORECASE), "sp"),
    (
        re.compile(
            r"music\.yandex\.[a-z.]+/(?:album/\d+/)?track/(\d+)",
            re.IGNORECASE,
        ),
        "ya",
    ),
    (re.compile(r"soundcloud\.com/([^/?#]+/[^/?#]+)", re.IGNORECASE), "sc"),
    (re.compile(r"music\.apple\.com/[^/]+/song/[^/]+/(\d+)", re.IGNORECASE), "am"),
)

# Просто «вот трек» без названия — не повод склеивать разные заявки.
GENERIC_TEXTS = {
    "вот", "трек", "песня", "ссылка", "слушай", "это", "держи", "музыка",
    "music", "song", "track", "audio", "video",
    "вот трек", "это трек", "эта песня", "вот песня", "слушай трек",
    "вот ссылка", "ссылка на трек",
    "список", "список песен", "треки", "песни", "заявки", "плейлист",
    "аудиофайл", "аудио файл", "audio file",
    "привет", "здравствуйте", "здравствуй", "хай", "ку", "спасибо",
    "спасибо!", "спс", "ок", "окей", "тест", "проверка",
}

MAX_TITLE_LENGTH = 200
MAX_RESPONSE_BYTES = 512 * 1024
# Страница Яндекс.Музыки большая, а og:title в ней может быть глубоко в <head>.
YANDEX_PAGE_LIMIT = 1024 * 1024
MAX_REDIRECTS = 2
REDIRECT_STATUSES = {301, 302, 303, 307, 308}
CACHE_LIMIT = 512

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)

# «Track | YouTube», «Track — слушать онлайн на Яндекс Музыке» и подобное.
SITE_SUFFIX_RE = re.compile(
    r"\s*[|\-–—]\s*(?:youtube(?:\s+music)?|spotify|soundcloud|apple\s+music|"
    r"deezer|bandcamp|вконтакте|vk|яндекс\.?\s*музыка)\s*$",
    re.IGNORECASE,
)
LISTEN_TAIL_RE = re.compile(
    r"\s*[-–—|]?\s*(?:слушать|послушать|скачать)\b.*$", re.IGNORECASE
)
SONG_BY_RE = re.compile(
    r"^(?P<title>.+?)\s*[-–—]\s*song\s+by\s+(?P<artist>.+)$", re.IGNORECASE
)
META_TAG_RE = re.compile(r"<meta\b[^>]*>", re.IGNORECASE)
META_CONTENT_RE = re.compile(
    r"""content\s*=\s*(?:"([^"]*)"|'([^']*)')""", re.IGNORECASE
)
META_TITLE_RE = re.compile(
    r"""(?:property|name)\s*=\s*["'](?:og:title|twitter:title)["']""", re.IGNORECASE
)
HTML_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)

# Отдельные идентификаторы для резолверов.
YOUTUBE_RE = re.compile(
    r"(?:youtube\.com/(?:watch\?[^#]*?v=|shorts/|embed/|live/|v/)|"
    r"youtu\.be/)([A-Za-z0-9_-]{6,})",
    re.IGNORECASE,
)
YANDEX_RE = re.compile(
    r"music\.yandex\.[a-z.]+/(?:album/\d+/)?track/(\d+)", re.IGNORECASE
)
SPOTIFY_RE = re.compile(
    r"open\.spotify\.com/(?:intl-[\w-]+/)?track/([A-Za-z0-9]+)", re.IGNORECASE
)
APPLE_SONG_RE = re.compile(
    r"music\.apple\.com/(?:[a-z]{2}/)?song/(?:[^/?#]+/)?(\d+)", re.IGNORECASE
)
DEEZER_RE = re.compile(
    r"(?:deezer\.com/(?:[a-z]{2}/)?track/)(\d+)", re.IGNORECASE
)
SOUNDCLOUD_RE = re.compile(
    r"soundcloud\.com/[^/?#]+/[^/?#]+", re.IGNORECASE
)

_CACHE: dict[str, tuple[float, tuple[str, str] | None]] = {}
# Неудачу помним недолго: после починки прокси ссылку можно проверить снова.
CACHE_FAIL_TTL = 600

# Заголовки страниц-заглушек и самих сайтов — не названия треков.
JUNK_TITLES = {
    "youtube",
    "spotify",
    "spotify – web player",
    "soundcloud",
    "apple music",
    "deezer",
    "bandcamp",
    "вконтакте",
    "vk",
    "яндекс музыка",
    "yandex music",
    "ошибка",
    "before you continue to youtube",
}

# Фразы из заглушек геоблокировки: под ними настоящего названия нет.
JUNK_CONTAINS = (
    "собираем музыку для вас",
    "we collect music for you",
    "selecting music and podcasts",
    "not available in your region",
    "недоступна в вашем регионе",
    "недоступно в вашем регионе",
)


def url_key(url: str) -> str:
    """Ключ, по которому один и тот же трек считается одной ссылкой."""
    value = url.strip()
    for pattern, kind in URL_PATTERNS:
        match = pattern.search(value)
        if match:
            ids = ":".join(group.lower() for group in match.groups())
            return f"u:{kind}:{ids}"
    base = re.sub(r"[?#].*$", "", value).rstrip("/").lower()
    return "u:" + base


def meaningful_text(value: str) -> str:
    """Текст заявки без ссылки, если в нём есть что-то кроме «вот трек»."""
    rest = URL_RE.sub(" ", value or "")
    rest = re.sub(r"\s+", " ", rest).strip(" -–—|")
    key = rest.lower().strip(" .,!?:;…")
    if (
        len(rest) >= 2
        and re.search(r"\w", rest)
        and key not in GENERIC_TEXTS
    ):
        return rest
    return ""


def clean_title(value: str) -> str:
    """Название трека без хвостов сайта: «Track | Spotify», «слушать онлайн»."""
    title = html_lib.unescape(value or "")
    title = re.sub(r"\s+", " ", title).strip()
    for _ in range(2):
        title = SITE_SUFFIX_RE.sub("", title).strip()
    title = LISTEN_TAIL_RE.sub("", title).strip()

    match = SONG_BY_RE.match(title)
    if match:
        # Spotify в og:title пишет «Track - song by Artist».
        title = f"{match.group('artist').strip()} — {match.group('title').strip()}"

    title = title.strip(" -–—|")
    return title[:MAX_TITLE_LENGTH].strip()


FILENAME_BRACKETS_RE = re.compile(r"[\(\[\{]([^\)\]\}]*)[\)\]\}]")
FILENAME_NOISE_RE = re.compile(
    r"(?i)official|lyric|lyrics|remaster|audio|video|клип|премьера|"
    r"\bhd\b|\bhq\b|\b4k\b|\d{2,3}\s*kbps|web[- ]?rip|flac"
)
FILENAME_TAIL_RE = re.compile(
    r"(?i)\s*[-–—|]\s*(?:official.*|lyrics?.*|audio|video|hd|hq|4k)\s*$"
)
FILENAME_TRACK_NUMBER_RE = re.compile(r"^\s*\d{1,3}\s*[-.)\]]?\s+")


def clean_file_name(name: str) -> str:
    """Имя файла как название: «01. Artist - Track (Official Audio).mp3»."""
    base = re.split(r"[\\/]", name or "")[-1]
    stem = re.sub(r"\s*\.[A-Za-z0-9]{2,5}$", "", base).strip()
    value = stem.replace("_", " ").replace("\u00a0", " ")
    value = FILENAME_BRACKETS_RE.sub(
        lambda m: " " if FILENAME_NOISE_RE.search(m.group(1)) else m.group(0),
        value,
    )
    value = FILENAME_TAIL_RE.sub("", value)
    value = FILENAME_TRACK_NUMBER_RE.sub("", value)
    value = re.sub(r"\s*[-–—]\s*", " — ", value)
    value = re.sub(r"\s+", " ", value).strip(" -–—|")
    if meaningful_text(value):
        return value[:MAX_TITLE_LENGTH].strip()
    # Совсем «track01» — оставляем как было, только без расширения.
    return stem[:MAX_TITLE_LENGTH].strip()


def _is_public_ip(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        return _is_public_ip(address.ipv4_mapped)
    return not (
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_reserved
        or address.is_multicast
        or address.is_unspecified
    )


async def _resolve_host(host: str, port: int) -> list[str]:
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos]


async def _is_safe_url(url: str) -> bool:
    """Не ходим по localhost и приватным адресам (SSRF)."""
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    if parsed.scheme not in {"http", "https"}:
        return False
    host = (parsed.hostname or "").lower().strip(".")
    if not host:
        return False
    if (
        host in {"localhost", "localhost.localdomain"}
        or host.endswith(".local")
        or host.endswith(".localhost")
    ):
        return False
    try:
        port = parsed.port
    except ValueError:
        return False
    if port is None:
        port = 443 if parsed.scheme == "https" else 80
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        try:
            resolved = await asyncio.wait_for(
                _resolve_host(host, port), timeout=RESOLVE_TIMEOUT
            )
        except (asyncio.TimeoutError, OSError, UnicodeError):
            return False
        if not resolved:
            return False
        for value in resolved:
            try:
                address = ipaddress.ip_address(value)
            except ValueError:
                return False
            if not _is_public_ip(address):
                return False
        return True
    return _is_public_ip(address)


def _meta_charset(raw: bytes) -> str | None:
    match = re.search(rb"""charset\s*=\s*["']?([\w-]+)""", raw[:4096], re.IGNORECASE)
    return match.group(1).decode("ascii", "ignore") if match else None


def _decode(raw: bytes, charset: str | None) -> str:
    for encoding in (charset, _meta_charset(raw), "utf-8", "cp1251"):
        if not encoding:
            continue
        try:
            return raw.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("utf-8", "replace")


def _json_string(raw: str) -> str:
    try:
        return json.loads(f'"{raw}"')
    except ValueError:
        return raw


def _session() -> aiohttp.ClientSession:
    return aiohttp.ClientSession(
        headers={
            "User-Agent": USER_AGENT,
            "Accept-Language": "ru,en;q=0.8",
            "Accept": "application/json, text/html;q=0.9, */*;q=0.8",
        },
        timeout=aiohttp.ClientTimeout(total=RESOLVE_TIMEOUT),
    )


async def _read_body(response: aiohttp.ClientResponse, limit: int) -> bytes:
    """Читает тело ответа целиком (до limit байт).

    Просто response.content.read(n) отдаёт лишь первый доступный кусок,
    а не n байт, поэтому большие страницы обрезались.
    """
    chunks: list[bytes] = []
    total = 0
    while total < limit:
        chunk = await response.content.read(min(65536, limit - total))
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
    return b"".join(chunks)


async def _fetch(
    session: aiohttp.ClientSession,
    url: str,
    params: dict | None = None,
    *,
    timeout: float | None = None,
    limit: int = MAX_RESPONSE_BYTES,
    guard: bool = True,
) -> tuple[bytes, str | None] | None:
    for _ in range(MAX_REDIRECTS + 1):
        try:
            parsed = urlparse(url)
        except ValueError:
            return None
        if parsed.scheme not in {"http", "https"}:
            return None
        if guard and not await _is_safe_url(url):
            return None
        options: dict = {"params": params, "allow_redirects": False}
        if timeout is not None:
            options["timeout"] = aiohttp.ClientTimeout(total=timeout)
        async with session.get(url, **options) as response:
            if response.status in REDIRECT_STATUSES:
                location = response.headers.get("Location")
                if not location:
                    return None
                url = urljoin(url, location)
                params = None
                continue
            if response.status != 200:
                return None
            raw = await _read_body(response, limit)
            return raw, response.charset
    return None


async def _get_json(
    session: aiohttp.ClientSession,
    url: str,
    params: dict | None = None,
    timeout: float | None = None,
    *,
    guard: bool = True,
):
    fetched = await _fetch(
        session, url, params, timeout=timeout, guard=guard
    )
    if fetched is None:
        return None
    raw, _ = fetched
    try:
        return json.loads(raw.decode("utf-8", "replace"))
    except ValueError:
        return None


async def _get_text(
    session: aiohttp.ClientSession,
    url: str,
    params: dict | None = None,
    limit: int = MAX_RESPONSE_BYTES,
    *,
    guard: bool = True,
) -> str | None:
    fetched = await _fetch(session, url, params, limit=limit, guard=guard)
    if fetched is None:
        return None
    raw, charset = fetched
    return _decode(raw, charset)


def _meta_title(page: str) -> str | None:
    for tag in META_TAG_RE.finditer(page):
        text = tag.group(0)
        if not META_TITLE_RE.search(text):
            continue
        match = META_CONTENT_RE.search(text)
        if match:
            value = html_lib.unescape(match.group(1) or match.group(2) or "").strip()
            if value:
                return value
    match = HTML_TITLE_RE.search(page)
    if match:
        value = html_lib.unescape(re.sub(r"\s+", " ", match.group(1))).strip()
        if value:
            return value
    return None


def _meta_content(page: str, *names: str) -> str | None:
    """Значение meta-тега по property/name: og:title, description и т.п.

    Аргументы задают приоритет: og:description важнее обычного description,
    даже если последний стоит в странице раньше.
    """
    wanted = {name.lower() for name in names}
    found: dict[str, str] = {}
    for tag in META_TAG_RE.finditer(page):
        text = tag.group(0)
        match = re.search(
            r"""(?:property|name)\s*=\s*(["'])(.*?)\1""", text, re.IGNORECASE
        )
        if not match:
            continue
        key = match.group(2).lower()
        if key in found or key not in wanted:
            continue
        content = META_CONTENT_RE.search(text)
        if content:
            value = html_lib.unescape(
                content.group(1) or content.group(2) or ""
            ).strip()
            if value:
                found[key] = value
    for name in names:
        if name.lower() in found:
            return found[name.lower()]
    return None


def _is_junk_title(title: str) -> bool:
    low = (title or "").strip().lower()
    if not low or low in JUNK_TITLES:
        return True
    if low.startswith("яндекс музыка") or low.startswith("yandex music"):
        return True
    # «122757592» — это ID из заглушки, а не название песни. Короткие числа
    # вроде «505» или «911» — нормальные названия, их не трогаем.
    if re.fullmatch(r"\d{6,}", low):
        return True
    return any(phrase in low for phrase in JUNK_CONTAINS)


def _yandex_page_title(page: str) -> str | None:
    """Название трека из OG-тегов страницы Яндекс.Музыки."""
    title = clean_title(_meta_content(page, "og:title", "twitter:title") or "")
    if not title or _is_junk_title(title):
        match = HTML_TITLE_RE.search(page)
        if match:
            title = clean_title(re.sub(r"\s+", " ", match.group(1)))
    if not title or _is_junk_title(title):
        return None

    # og:description у трека: «Михаил Круг • Трек • 1999».
    description = _meta_content(
        page, "og:description", "twitter:description", "description"
    ) or ""
    artist = clean_title(re.split(r"[•|]", description)[0])
    if (
        artist
        and artist.lower() not in {"трек", "track", "альбом", "album"}
        and artist.lower() not in title.lower()
    ):
        return clean_title(f"{artist} — {title}")
    return title


async def _bare_og(session: aiohttp.ClientSession, url: str) -> str | None:
    page = await _get_text(session, url)
    if not page:
        return None
    title = _meta_title(page)
    if not title:
        return None
    title = clean_title(title)
    if _is_junk_title(title):
        return None
    return title


async def _youtube(session: aiohttp.ClientSession, url: str) -> str | None:
    data = await _get_json(
        session, "https://www.youtube.com/oembed", {"url": url, "format": "json"}
    )
    title = clean_title((data or {}).get("title") or "")
    return title or None


async def _soundcloud(session: aiohttp.ClientSession, url: str) -> str | None:
    data = await _get_json(
        session, "https://soundcloud.com/oembed", {"url": url, "format": "json"}
    )
    if not isinstance(data, dict):
        return None
    title = clean_title(data.get("title") or "")
    author = clean_title(data.get("author_name") or "")
    if not title:
        return author or None
    if author:
        match = re.match(rf"^(?P<track>.*?)\s+by\s+{re.escape(author)}$", title, re.I)
        if match:
            title = f"{author} — {match.group('track').strip()}"
        elif author.lower() not in title.lower():
            title = f"{author} — {title}"
    return clean_title(title) or None


def _spotify_entity(page: str) -> dict | None:
    match = re.search(
        r'<script[^>]*id="__NEXT_DATA__"[^>]*>(.*?)</script>', page, re.DOTALL
    )
    if not match:
        return None
    try:
        data = json.loads(match.group(1))
    except ValueError:
        return None

    stack = [data]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            if node.get("name") and isinstance(node.get("artists"), list):
                return node
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return None


def _spotify_page_title(page: str) -> str | None:
    """Запасной путь: в <title> страницы «Трек - Артист | Spotify»."""
    match = HTML_TITLE_RE.search(page)
    if not match:
        return None
    raw = html_lib.unescape(re.sub(r"\s+", " ", match.group(1))).strip()
    raw = SITE_SUFFIX_RE.sub("", raw).strip()
    if raw.lower() in JUNK_TITLES:
        return None
    if " - " in raw:
        track, artist = raw.rsplit(" - ", 1)
        if track.strip() and artist.strip():
            return clean_title(f"{artist.strip()} — {track.strip()}") or None
    return clean_title(raw) or None


async def _spotify(session: aiohttp.ClientSession, url: str, track_id: str) -> str | None:
    page = await _get_text(session, f"https://open.spotify.com/embed/track/{track_id}")
    if page:
        entity = _spotify_entity(page)
        if entity:
            name = clean_title(str(entity.get("name") or ""))
            artists = [
                clean_title(str(artist.get("name") or ""))
                for artist in entity.get("artists", [])
                if isinstance(artist, dict)
            ]
            artists = [artist for artist in artists if artist]
            if name and artists:
                return clean_title(f"{', '.join(artists)} — {name}")
            if name:
                return name
        if (title := _spotify_page_title(page)):
            return title

    # Запасной вариант — официальный oEmbed: там только название.
    data = await _get_json(
        session, "https://open.spotify.com/oembed", {"url": url}
    )
    title = clean_title((data or {}).get("title") or "")
    return title or None


async def _apple(session: aiohttp.ClientSession, song_id: str) -> str | None:
    data = await _get_json(
        session, "https://itunes.apple.com/lookup", {"id": song_id, "entity": "song"}
    )
    for item in (data or {}).get("results") or []:
        if item.get("kind") != "song":
            continue
        artist = clean_title(item.get("artistName") or "")
        track = clean_title(item.get("trackName") or "")
        if track and artist:
            return clean_title(f"{artist} — {track}")
        if track or artist:
            return track or artist
    return None


async def _deezer(session: aiohttp.ClientSession, track_id: str) -> str | None:
    data = await _get_json(session, f"https://api.deezer.com/track/{track_id}")
    if not isinstance(data, dict) or data.get("error"):
        return None
    artist = clean_title((data.get("artist") or {}).get("name") or "")
    track = clean_title(data.get("title") or "")
    if track and artist:
        return clean_title(f"{artist} — {track}")
    return track or artist or None


async def _yandex_proxy(
    session: aiohttp.ClientSession, track_id: str
) -> str | None:
    """Название через российскую функцию-прокси (Yandex Cloud Functions).

    Нужна, когда бот стоит за границей: api.music.yandex.net отдаёт 451.
    """
    if not YANDEX_PROXY_URL:
        return None
    params = {"id": track_id}
    if YANDEX_PROXY_KEY:
        params["key"] = YANDEX_PROXY_KEY
    try:
        data = await _get_json(
            session,
            YANDEX_PROXY_URL,
            params,
            timeout=max(RESOLVE_TIMEOUT, 8.0),
            guard=False,
        )
    except (aiohttp.ClientError, TimeoutError) as error:
        # Прокси недоступен — пробуем API и страницу, а не роняем разбор.
        logger.info("Прокси Яндекс.Музыки не ответил: %s", error)
        return None
    if not isinstance(data, dict):
        return None

    title = clean_title(str(data.get("title") or ""))
    artists = [
        clean_title(str(artist))
        for artist in data.get("artists") or []
        if isinstance(artist, str)
    ]
    artists = [artist for artist in artists if artist]
    if title and _is_junk_title(title):
        return None
    if title and artists:
        return clean_title(f"{', '.join(artists)} — {title}")
    return title or None


async def _yandex(
    session: aiohttp.ClientSession, track_id: str, url: str
) -> str | None:
    """Яндекс.Музыка: прокси, открытый API, иначе OG-теги страницы трека.

    Из Европы api.music.yandex.net отдаёт 451 (геоблокировка), поэтому сначала
    спрашиваем российскую функцию, если она настроена.
    """
    if (title := await _yandex_proxy(session, track_id)):
        return title

    data = await _get_json(
        session, f"https://api.music.yandex.net/tracks/{track_id}"
    )
    tracks = (data or {}).get("result")
    if isinstance(tracks, list) and tracks and isinstance(tracks[0], dict):
        track = tracks[0]
        title = clean_title(track.get("title") or "")
        artists = [
            clean_title(artist.get("name") or "")
            for artist in track.get("artists") or []
            if isinstance(artist, dict)
        ]
        artists = [artist for artist in artists if artist]
        if title and artists:
            return clean_title(f"{', '.join(artists)} — {title}")
        if title:
            return title

    international = re.sub(r"//music\.yandex\.[a-z.]+", "//music.yandex.com", url)
    candidates = list(dict.fromkeys([url, international]))
    for page_url in candidates:
        page = await _get_text(session, page_url, limit=YANDEX_PAGE_LIMIT)
        if not page or "showcaptcha" in page:
            continue
        title = _yandex_page_title(page)
        if title:
            return title
    return None


async def _resolve(session: aiohttp.ClientSession, url: str) -> tuple[str, str] | None:
    match = YOUTUBE_RE.search(url)
    if match:
        # Плейлистные параметры (&list=, &start_radio=) oEmbed не нужны.
        clean_url = f"https://www.youtube.com/watch?v={match.group(1)}"
        if title := await _youtube(session, clean_url):
            return title, "youtube"

    if SOUNDCLOUD_RE.search(url) and (title := await _soundcloud(session, url)):
        return title, "soundcloud"

    match = SPOTIFY_RE.search(url)
    if match and (title := await _spotify(session, url, match.group(1))):
        return title, "spotify"

    apple_id = None
    if "music.apple.com" in url:
        match = re.search(r"[?&]i=(\d+)", url)
        if match:
            apple_id = match.group(1)
        else:
            match = APPLE_SONG_RE.search(url)
            if match:
                apple_id = match.group(1)
    if apple_id and (title := await _apple(session, apple_id)):
        return title, "apple"

    match = DEEZER_RE.search(url)
    if match and (title := await _deezer(session, match.group(1))):
        return title, "deezer"

    match = YANDEX_RE.search(url)
    if match and (title := await _yandex(session, match.group(1), url)):
        return title, "yandex"

    # YouTube/Spotify/Яндекс сюда не пускаем: их страницы отдают заглушки,
    # а не название трека.
    if not (
        YOUTUBE_RE.search(url)
        or SPOTIFY_RE.search(url)
        or YANDEX_RE.search(url)
    ):
        page_url = re.sub(r"//music\.yandex\.\w+", "//music.yandex.com", url)
        if (title := await _bare_og(session, page_url)):
            return title, "page"

    return None


async def resolve_title(url: str) -> tuple[str, str] | None:
    """Название трека по ссылке: (название, источник) или None."""
    if not RESOLVE_LINKS:
        return None

    value = (url or "").strip()
    key = url_key(value)
    cached = _CACHE.get(key)
    if cached is not None:
        stored_at, stored = cached
        # Найденное название не устаревает, а неудачу пробуем снова через TTL.
        if stored is not None or time.monotonic() - stored_at < CACHE_FAIL_TTL:
            return stored

    result: tuple[str, str] | None = None
    if await _is_safe_url(value):
        try:
            async with _session() as session:
                result = await _resolve(session, value)
        except (aiohttp.ClientError, TimeoutError) as error:
            logger.info("Ссылка %s не ответила: %s", value, error)
        except Exception:
            logger.exception("Ошибка разбора ссылки %s", value)

    if len(_CACHE) >= CACHE_LIMIT:
        _CACHE.clear()
    _CACHE[key] = (time.monotonic(), result)
    return result
