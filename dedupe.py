"""Одинаковые заявки: нормализация названий и поиск дублей.

Один трек может прийти текстом, ссылкой или файлом — и с разным порядком
«артист — название». Здесь собираем набор ключей, по которым заявки
считаются одной песней. Используется в /top, в защите от повторов и в /dupes.
"""

from __future__ import annotations

import re

from links import GENERIC_TEXTS, URL_RE, meaningful_text, url_key

# Слова-украшения, которые не меняют песню: «(Official Video)», «lyrics», «клип»…
NOISE_RE = re.compile(
    r"\b(?:official\s+(?:video|audio|music\s+video)|lyric\s+video|lyrics|"
    r"клип|премьера|видео|video|audio|mv|hd|hq|4k|remaster(?:ed)?|"
    r"официальн\w*|лирик\w*|текст\s+песни)\b",
    re.IGNORECASE,
)


def norm_title(text: str) -> str:
    """Название песни в сравнимом виде: без ссылок, регистра и мусора."""
    value = (text or "").lower().replace("ё", "е").replace("_", " ")
    value = URL_RE.sub(" ", value)
    value = re.sub(
        r"[\(\[]([^)\]]*)[\)\]]",
        lambda m: " " + NOISE_RE.sub(" ", m.group(1)) + " ",
        value,
    )
    value = NOISE_RE.sub(" ", value)
    value = re.sub(r"[^\w\s]+", " ", value)
    value = re.sub(r"\s+", " ", value).strip()
    return value


def song_text(
    title: str | None, resolved_title: str | None, url: str | None
) -> str:
    """Что человек прислал: текст заявки или ссылку."""
    raw = (title or "").strip()
    resolved = (resolved_title or "").strip()
    if resolved and not meaningful_text(raw):
        return resolved
    return raw or resolved or (url or "").strip()


# Ссылки известных площадок приводим к короткому ключу u:<площадка>:<id>.
# Для остальных сайтов сравниваем полный URL: разные страницы одного сайта
# (например, два плейлиста) — это разные заявки.
URL_ALIAS_PREFIXES = ("u:yt:", "u:sp:", "u:ya:", "u:sc:", "u:am:")


def song_aliases(
    *,
    title: str | None = None,
    resolved_title: str | None = None,
    url: str | None = None,
    file_id: str | None = None,
) -> list[str]:
    """Все варианты, по которым заявку можно узнать: название и ссылка."""
    aliases: list[str] = []
    for value in (title or "", resolved_title or ""):
        normalized = norm_title(value)
        if len(normalized) < 3 or normalized in GENERIC_TEXTS:
            continue
        aliases.append("t:" + normalized)
        # «Артист — трек» и «трек — артист» — одна песня.
        words = normalized.split()
        if len(words) >= 4:
            aliases.append("s:" + " ".join(sorted(words)))
    if url:
        key = url_key(url)
        if key.startswith(URL_ALIAS_PREFIXES):
            aliases.append(key)
        else:
            aliases.append("l:" + url.strip().rstrip("/").lower())
    if not aliases and file_id:
        aliases.append("f:" + str(file_id))
    return aliases


def row_text(row) -> str:
    return song_text(row["title"], row["resolved_title"], row["url"])


def row_aliases(row) -> list[str]:
    return song_aliases(
        title=row["title"],
        resolved_title=row["resolved_title"],
        url=row["url"],
        file_id=row["file_id"],
    )


def find_duplicate(rows: list, aliases: list[str]):
    """Первая заявка из rows, которая совпадает с aliases, или None."""
    wanted = set(aliases)
    if not wanted:
        return None
    for row in rows:
        if wanted & set(row_aliases(row)):
            return row
    return None
