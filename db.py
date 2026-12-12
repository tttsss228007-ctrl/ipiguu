from __future__ import annotations

import logging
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
    status TEXT NOT NULL DEFAULT 'new'
);
CREATE INDEX IF NOT EXISTS idx_songs_user_id ON songs(user_id);
CREATE INDEX IF NOT EXISTS idx_songs_status ON songs(status);
"""


def now_str() -> str:
    return datetime.now(_TZ).strftime("%Y-%m-%d %H:%M:%S")


async def init_db() -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.executescript(SCHEMA)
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
) -> int:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            """
            INSERT INTO songs
                (user_id, username, full_name, chat_id, message_id,
                 kind, title, url, file_id, created_at, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'new')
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
            ),
        )
        await db.commit()
        return int(cursor.lastrowid)


async def count_user_songs(user_id: int) -> int:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "SELECT COUNT(*) FROM songs WHERE user_id = ?", (user_id,)
        )
        row = await cursor.fetchone()
        return int(row[0]) if row else 0


async def get_user_songs(user_id: int, limit: int = 100) -> list[aiosqlite.Row]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            "SELECT * FROM songs WHERE user_id = ? ORDER BY id ASC LIMIT ?",
            (user_id, limit),
        )
        return list(await cursor.fetchall())


async def count_songs() -> int:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute("SELECT COUNT(*) FROM songs")
        row = await cursor.fetchone()
        return int(row[0]) if row else 0


async def list_songs(offset: int, limit: int) -> list[aiosqlite.Row]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            "SELECT * FROM songs ORDER BY id ASC LIMIT ? OFFSET ?",
            (limit, offset),
        )
        return list(await cursor.fetchall())


async def get_song(song_id: int) -> aiosqlite.Row | None:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute("SELECT * FROM songs WHERE id = ?", (song_id,))
        return await cursor.fetchone()


async def set_status(song_id: int, status: str) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "UPDATE songs SET status = ? WHERE id = ?", (status, song_id)
        )
        await db.commit()
        return cursor.rowcount > 0


async def delete_song(song_id: int) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute("DELETE FROM songs WHERE id = ?", (song_id,))
        await db.commit()
        return cursor.rowcount > 0


async def stats() -> dict[str, int]:
    today = datetime.now(_TZ).strftime("%Y-%m-%d") + " 00:00:00"
    async with aiosqlite.connect(DB_PATH) as db:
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
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute("SELECT * FROM songs ORDER BY id ASC")
        return list(await cursor.fetchall())
