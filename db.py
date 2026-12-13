from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from datetime import datetime
from zoneinfo import ZoneInfo

import aiosqlite

from config import DB_PATH, TIMEZONE

logger = logging.getLogger(__name__)

try:
    _TZ = ZoneInfo(TIMEZONE)
except Exception:  # Windows без tzdata — работаем по локальному времени
    logger.warning("Часовой пояс %s недоступен, использую локальное время", TIMEZONE)
    _TZ = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS songs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    username TEXT,
    full_name TEXT NOT NULL DEFAULT '',
    chat_id INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    title TEXT,
    url TEXT,
    file_id TEXT,
    created_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'new',
    resolved_title TEXT,
    resolved_via TEXT,
    url_key TEXT,
    enrich_failed_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_songs_user_id ON songs(user_id);
CREATE INDEX IF NOT EXISTS idx_songs_status ON songs(status);
CREATE TABLE IF NOT EXISTS users (
    user_id INTEGER PRIMARY KEY,
    class TEXT,
    full_name TEXT NOT NULL DEFAULT '',
    username TEXT,
    chosen_at TEXT NOT NULL
);
"""

# Колонки, которые появились позже: добавляем в старую базу на месте.
MIGRATIONS = (
    ("resolved_title", "TEXT"),
    ("resolved_via", "TEXT"),
    ("url_key", "TEXT"),
    ("class", "TEXT"),
    ("enrich_failed_at", "TEXT"),
)


@asynccontextmanager
async def _connect():
    connection = await aiosqlite.connect(DB_PATH, timeout=5)
    try:
        await connection.execute("PRAGMA busy_timeout=5000")
        await connection.execute("PRAGMA journal_mode=WAL")
        yield connection
    finally:
        await connection.close()


def now_str() -> str:
    return datetime.now(_TZ).strftime("%Y-%m-%d %H:%M:%S")


async def _migrate(db: aiosqlite.Connection) -> None:
    cursor = await db.execute("PRAGMA table_info(songs)")
    columns = {row[1] for row in await cursor.fetchall()}
    for name, ddl in MIGRATIONS:
        if name in columns:
            continue
        await db.execute(f"ALTER TABLE songs ADD COLUMN {name} {ddl}")


async def init_db() -> None:
    async with _connect() as db:
        await db.executescript(SCHEMA)
        await _migrate(db)
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_songs_url_key ON songs(url_key)"
        )
        # Пустая база после удалений должна начинать нумерацию с 1.
        cursor = await db.execute("SELECT COUNT(*) FROM songs")
        row = await cursor.fetchone()
        cursor = await db.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type = 'table' AND name = 'sqlite_sequence'"
        )
        has_sequence = await cursor.fetchone()
        if has_sequence and row and int(row[0]) == 0:
            await db.execute("DELETE FROM sqlite_sequence WHERE name = 'songs'")
        await db.commit()


async def add_song(
    *,
    user_id: int,
    username: str | None,
    full_name: str,
    chat_id: int,
    message_id: int,
    kind: str,
    title: str | None,
    url: str | None,
    file_id: str | None,
    created_at: str,
    resolved_title: str | None = None,
    resolved_via: str | None = None,
    link_key: str | None = None,
    class_name: str | None = None,
) -> int:
    async with _connect() as db:
        cursor = await db.execute(
            """
            INSERT INTO songs
                (user_id, username, full_name, chat_id, message_id,
                 kind, title, url, file_id, created_at, status,
                 resolved_title, resolved_via, url_key, class)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'new', ?, ?, ?, ?)
            """,
            (
                user_id,
                username,
                full_name,
                chat_id,
                message_id,
                kind,
                title,
                url,
                file_id,
                created_at,
                resolved_title,
                resolved_via,
                link_key,
                class_name,
            ),
        )
        await db.commit()
        return int(cursor.lastrowid)


async def count_user_songs(user_id: int) -> int:
    async with _connect() as db:
        cursor = await db.execute(
            "SELECT COUNT(*) FROM songs WHERE user_id = ?", (user_id,)
        )
        row = await cursor.fetchone()
        return int(row[0]) if row else 0


async def get_user_songs(user_id: int, limit: int = 100) -> list[aiosqlite.Row]:
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            "SELECT * FROM songs WHERE user_id = ? ORDER BY id ASC LIMIT ?",
            (user_id, limit),
        )
        return list(await cursor.fetchall())


async def count_songs() -> int:
    async with _connect() as db:
        cursor = await db.execute("SELECT COUNT(*) FROM songs")
        row = await cursor.fetchone()
        return int(row[0]) if row else 0


async def list_songs(offset: int, limit: int) -> list[aiosqlite.Row]:
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            "SELECT * FROM songs ORDER BY id ASC LIMIT ? OFFSET ?",
            (limit, offset),
        )
        return list(await cursor.fetchall())


async def get_song(song_id: int) -> aiosqlite.Row | None:
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute("SELECT * FROM songs WHERE id = ?", (song_id,))
        return await cursor.fetchone()


async def set_status(song_id: int, status: str) -> bool:
    async with _connect() as db:
        cursor = await db.execute(
            "UPDATE songs SET status = ? WHERE id = ?", (status, song_id)
        )
        await db.commit()
        return cursor.rowcount > 0


async def delete_song(song_id: int) -> bool:
    async with _connect() as db:
        cursor = await db.execute("DELETE FROM songs WHERE id = ?", (song_id,))
        await db.commit()
        return cursor.rowcount > 0


async def stats() -> dict[str, int]:
    today = datetime.now(_TZ).strftime("%Y-%m-%d") + " 00:00:00"
    async with _connect() as db:
        total = (await (await db.execute("SELECT COUNT(*) FROM songs")).fetchone())[0]
        users = (
            await (
                await db.execute("SELECT COUNT(DISTINCT user_id) FROM songs")
            ).fetchone()
        )[0]
        played = (
            await (
                await db.execute("SELECT COUNT(*) FROM songs WHERE status = 'played'")
            ).fetchone()
        )[0]
        today_count = (
            await (
                await db.execute(
                    "SELECT COUNT(*) FROM songs WHERE created_at >= ?", (today,)
                )
            ).fetchone()
        )[0]
    return {
        "total": int(total),
        "users": int(users),
        "played": int(played),
        "new": int(total) - int(played),
        "today": int(today_count),
    }


async def all_songs() -> list[aiosqlite.Row]:
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute("SELECT * FROM songs ORDER BY id ASC")
        return list(await cursor.fetchall())


async def find_title_by_url_key(link_key: str) -> str | None:
    """Если этот трек уже разбирали — берём название из базы, без сети."""
    async with _connect() as db:
        cursor = await db.execute(
            """
            SELECT resolved_title FROM songs
            WHERE url_key = ? AND resolved_title IS NOT NULL AND resolved_title != ''
            ORDER BY id DESC LIMIT 1
            """,
            (link_key,),
        )
        row = await cursor.fetchone()
        return str(row[0]) if row else None


def _missing_titles_query(force: bool) -> str:
    query = "SELECT * FROM songs WHERE url IS NOT NULL AND url != ''"
    if not force:
        query += " AND (resolved_title IS NULL OR resolved_title = '')"
        query += " AND enrich_failed_at IS NULL"
    return query + " ORDER BY id ASC"


async def songs_missing_titles(force: bool = False) -> list[aiosqlite.Row]:
    """Заявки-ссылки, у которых ещё нет названия трека."""
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(_missing_titles_query(force))
        return list(await cursor.fetchall())


async def count_songs_missing_titles(force: bool = False) -> int:
    query = _missing_titles_query(force)
    query = "SELECT COUNT(*) FROM (" + query + ")"
    async with _connect() as db:
        cursor = await db.execute(query)
        row = await cursor.fetchone()
        return int(row[0]) if row else 0


async def set_resolved_title(song_id: int, title: str, via: str | None) -> bool:
    async with _connect() as db:
        cursor = await db.execute(
            """
            UPDATE songs
            SET resolved_title = ?, resolved_via = ?, enrich_failed_at = NULL
            WHERE id = ?
            """,
            (title, via, song_id),
        )
        await db.commit()
        return cursor.rowcount > 0


async def mark_enrich_failed(song_id: int) -> None:
    async with _connect() as db:
        await db.execute(
            "UPDATE songs SET enrich_failed_at = ? WHERE id = ?",
            (now_str(), song_id),
        )
        await db.commit()


async def set_song_title(song_id: int, title: str) -> bool:
    """Человек прислал название текстом — подписываем уже сохранённую ссылку."""
    async with _connect() as db:
        cursor = await db.execute(
            "UPDATE songs SET title = ? WHERE id = ?", (title, song_id)
        )
        await db.commit()
        return cursor.rowcount > 0


async def get_user_class(user_id: int) -> str | None:
    async with _connect() as db:
        cursor = await db.execute(
            "SELECT class FROM users WHERE user_id = ?", (user_id,)
        )
        row = await cursor.fetchone()
        return str(row[0]) if row and row[0] else None


async def set_user_class(
    user_id: int,
    class_name: str,
    *,
    full_name: str = "",
    username: str | None = None,
) -> int:
    """Запоминает класс и переносит на него все заявки человека.

    Возвращает, сколько старых заявок сменило класс.
    """
    async with _connect() as db:
        await db.execute(
            """
            INSERT INTO users (user_id, class, full_name, username, chosen_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                class = excluded.class,
                full_name = excluded.full_name,
                username = excluded.username,
                chosen_at = excluded.chosen_at
            """,
            (user_id, class_name, full_name, username, now_str()),
        )
        cursor = await db.execute(
            """
            UPDATE songs SET class = ?
            WHERE user_id = ? AND COALESCE(class, '') != ?
            """,
            (class_name, user_id, class_name),
        )
        moved = int(cursor.rowcount or 0)
        await db.commit()
        return moved


async def class_song_stats() -> list[aiosqlite.Row]:
    """Сколько заявок и участников у каждого класса (пустой класс — '')."""
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            """
            SELECT COALESCE(class, '') AS class,
                   COUNT(*) AS songs,
                   COUNT(DISTINCT user_id) AS users
            FROM songs
            GROUP BY COALESCE(class, '')
            ORDER BY songs DESC
            """
        )
        return list(await cursor.fetchall())


async def class_user_counts() -> dict[str, int]:
    """Сколько человек выбрали каждый класс."""
    async with _connect() as db:
        cursor = await db.execute(
            "SELECT COALESCE(class, ''), COUNT(*) FROM users "
            "GROUP BY COALESCE(class, '')"
        )
        return {str(row[0]): int(row[1]) for row in await cursor.fetchall()}


async def renumber_songs() -> int:
    """Делает номера заявок плотными: 1..N, без дырок после удалений."""
    async with _connect() as db:
        await db.execute("BEGIN IMMEDIATE")
        try:
            cursor = await db.execute("SELECT COUNT(*) FROM songs")
            row = await cursor.fetchone()
            total = int(row[0]) if row else 0

            if total:
                # Сначала сдвигаем все id, чтобы не столкнуться при пересчёте.
                await db.execute("UPDATE songs SET id = id + 1000000")
                await db.execute(
                    """
                    WITH mapping AS (
                        SELECT id AS old_id,
                               ROW_NUMBER() OVER (ORDER BY id) AS new_id
                        FROM songs
                    )
                    UPDATE songs
                    SET id = (SELECT new_id FROM mapping WHERE mapping.old_id = songs.id)
                    """
                )

            cursor = await db.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type = 'table' AND name = 'sqlite_sequence'"
            )
            if await cursor.fetchone():
                await db.execute("DELETE FROM sqlite_sequence WHERE name = 'songs'")
                if total:
                    await db.execute(
                        "INSERT INTO sqlite_sequence (name, seq) VALUES ('songs', ?)",
                        (total,),
                    )
            await db.commit()
        except Exception:
            await db.rollback()
            raise
    return total
