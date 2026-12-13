import asyncio
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="ipiguu_check_"))
os.environ["DB_PATH"] = str(TMP / "test.db")
os.environ.setdefault("ADMIN_ID", "")
os.environ.setdefault("TIMEZONE", "Europe/Moscow")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import db  # noqa: E402
import dedupe  # noqa: E402
import links  # noqa: E402
from handlers import admin  # noqa: E402

ok = True


def check(name, got, expected):
    global ok
    if got != expected:
        ok = False
        print(f"FAIL {name}: got={got!r} expected={expected!r}")
    else:
        print(f"ok   {name}")


# --- ключи ссылок ---
check("yt watch", links.url_key("https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=10"), "u:yt:dqw4w9wgxcq")
check("yt short", links.url_key("https://youtu.be/dQw4w9WgXcQ?si=abc"), "u:yt:dqw4w9wgxcq")
check("spotify intl", links.url_key("https://open.spotify.com/intl-ru/track/4cOdK2wGLETKBW3PvgPWqT?si=1"), "u:sp:4codk2wgletkbw3pvgpwqt")
check("yandex album", links.url_key("https://music.yandex.ru/album/123/track/456?from=1"), "u:ya:456")
check("apple", links.url_key("https://music.apple.com/us/song/blinding-lights/1499378607"), "u:am:1499378607")
check("generic", links.url_key("https://example.com/a?b=1#c"), "u:https://example.com/a")

# --- чистка названий ---
check("suffix youtube", links.clean_title("Мираж — Музыка нас связала - YouTube"), "Мираж — Музыка нас связала")
check("suffix spotify", links.clean_title("Blinding Lights | Spotify"), "Blinding Lights")
check("song by", links.clean_title("Blinding Lights - song by The Weeknd"), "The Weeknd — Blinding Lights")
check("listen tail", links.clean_title("Мираж — Музыка нас связала — слушать онлайн на Яндекс Музыке"), "Мираж — Музыка нас связала")
check("html", links.clean_title("Rock &amp; Roll"), "Rock & Roll")

# --- имена файлов ---
check("file", links.clean_file_name("01. Мираж - Музыка нас связала (Official Audio).mp3"), "Мираж — Музыка нас связала")
check("file underscores", links.clean_file_name("Daft_Punk_-_Get_Lucky.mp3"), "Daft Punk — Get Lucky")
check("file plain", links.clean_file_name("track01_final.mp3"), "track01 final")
check("file empty", links.clean_file_name(""), "")

# --- текст заявки ---
check("bare link", links.meaningful_text("https://youtu.be/dQw4w9WgXcQ"), "")
check("generic", links.meaningful_text("вот трек https://youtu.be/dQw4w9WgXcQ"), "")
check("real text", links.meaningful_text("Мираж - Музыка нас связала https://youtu.be/x"), "Мираж - Музыка нас связала")
check("empty", links.meaningful_text(""), "")


async def db_checks():
    await db.init_db()
    for created in ("2026-12-12 20:00:00", "2026-12-12 20:01:00"):
        await db.add_song(
            user_id=1, username="u", full_name="U", chat_id=1, message_id=1,
            kind="link", title="https://youtu.be/dQw4w9WgXcQ", url="https://youtu.be/dQw4w9WgXcQ",
            file_id=None, created_at=created,
            resolved_title="Rick Astley — Never Gonna Give You Up", resolved_via="youtube",
            link_key=links.url_key("https://youtu.be/dQw4w9WgXcQ"),
        )
    rows = await db.all_songs()
    check("resolved saved", rows[0]["resolved_title"], "Rick Astley — Never Gonna Give You Up")
    check("url_key saved", rows[0]["url_key"], "u:yt:dqw4w9wgxcq")
    check("find by key", await db.find_title_by_url_key("u:yt:dqw4w9wgxcq"), "Rick Astley — Never Gonna Give You Up")
    check("missing count", await db.count_songs_missing_titles(), 0)
    await db.add_song(
        user_id=2, username=None, full_name="B", chat_id=1, message_id=2,
        kind="link", title="https://open.spotify.com/track/x", url="https://open.spotify.com/track/x",
        file_id=None, created_at="2026-12-12 20:02:00",
    )
    check("missing count 2", await db.count_songs_missing_titles(), 1)
    missing = await db.songs_missing_titles()
    check("missing row id", missing[0]["id"], 3)
    check("set title", await db.set_resolved_title(3, "X — Y", "spotify"), True)
    check("missing gone", await db.count_songs_missing_titles(), 0)

    # миграция старой базы без колонок
    old = TMP / "old.db"
    con = sqlite3.connect(old)
    con.execute(
        "CREATE TABLE songs (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,"
        " username TEXT, full_name TEXT NOT NULL DEFAULT '', chat_id INTEGER NOT NULL,"
        " message_id INTEGER NOT NULL, kind TEXT NOT NULL, title TEXT, url TEXT,"
        " file_id TEXT, created_at TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'new')"
    )
    con.commit()
    con.close()
    import subprocess
    result = subprocess.run(
        [sys.executable, "-c", "import asyncio, db; asyncio.run(db.init_db())"],
        cwd=r"D:\ipiguu",
        env={**os.environ, "DB_PATH": str(old)},
        capture_output=True,
        text=True,
    )
    check("migration run", result.returncode, 0)
    con = sqlite3.connect(old)
    cols = {row[1] for row in con.execute("PRAGMA table_info(songs)")}
    con.close()
    check("migration cols", {"resolved_title", "resolved_via", "url_key", "class"} <= cols, True)


def grouping_checks():
    def row(id_, title, resolved=None, url=None, file_id=None, status="new"):
        return {"id": id_, "title": title, "resolved_title": resolved, "url": url,
                "file_id": file_id, "status": status, "username": None, "full_name": "",
                "created_at": "", "class": ""}

    rows = [
        row(1, "https://youtu.be/dQw4w9WgXcQ", "Rick Astley — Never Gonna Give You Up", "https://youtu.be/dQw4w9WgXcQ"),
        row(2, "Rick Astley - Never Gonna Give You Up", None, None),
        row(3, "https://open.spotify.com/track/abc", "Never Gonna Give You Up — Rick Astley", "https://open.spotify.com/track/abc"),
        row(4, "Мираж - Музыка нас связала", None, None),
    ]
    groups = admin._song_groups(rows)
    sizes = sorted((len(g) for g in groups), reverse=True)
    check("groups sizes", sizes, [3, 1])
    label = admin._display_label(max(groups, key=len))
    check("group label", label, "Rick Astley — Never Gonna Give You Up")
    check("song text link", dedupe.row_text(rows[0]), "Rick Astley — Never Gonna Give You Up")
    check("song text typed", dedupe.row_text(rows[1]), "Rick Astley - Never Gonna Give You Up")
    check("csv", b"Rick Astley" in admin._build_csv(rows), True)


async def net_checks():
    cases = [
        "https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT",
        "https://music.apple.com/us/album/blinding-lights/1499378108?i=1499378607",
        "https://api.deezer.com/track/3135556",
        "https://soundcloud.com/forss/flickermood",
        "https://youtu.be/dQw4w9WgXcQ",
        "https://example.com/",
    ]
    for url in cases:
        try:
            found = await links.resolve_title(url)
        except Exception as error:  # noqa: BLE001
            found = f"EXC {error}"
        print(f"net  {url} -> {found}")


async def main():
    await db_checks()
    grouping_checks()
    await net_checks()
    print("RESULT:", "OK" if ok else "FAIL")

asyncio.run(main())
