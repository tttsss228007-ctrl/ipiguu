import asyncio
import csv
import io
import os
import sys
import tempfile
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="ipiguu_csv_"))
os.environ["DB_PATH"] = str(TMP / "csv.db")
os.environ["ADMIN_ID"] = "999"
os.environ["RESOLVE_LINKS"] = "0"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import db  # noqa: E402
from handlers import admin  # noqa: E402


async def add(title, user_id=42):
    return await db.add_song(
        user_id=user_id,
        username="tester",
        full_name="Тест",
        chat_id=user_id,
        message_id=1,
        kind="text",
        title=title,
        url=None,
        file_id=None,
        created_at=db.now_str(),
    )


def parse(data):
    text = data.decode("utf-8-sig")
    return list(csv.reader(io.StringIO(text), delimiter=";"))


async def main():
    await db.init_db()
    await add("=1+1")
    await add("=HYPERLINK(\"http://example.com\")")
    await add("+7 (999) 000-00-00")
    await add("-5 утра")
    await add("@username")
    await add("Обычная песня")

    rows = await db.all_songs()
    data = admin._build_csv(rows)
    parsed = parse(data)
    titles = [row[1] for row in parsed[1:]]
    for title in titles:
        if title and title[0] in "=+-@\t":
            raise AssertionError(f"не экранировано: {title!r}")
    for expected in (
        "'=1+1",
        "'=HYPERLINK(\"http://example.com\")",
        "'+7 (999) 000-00-00",
        "'-5 утра",
        "'@username",
    ):
        assert expected in titles, (expected, titles)
    assert "Обычная песня" in titles, titles
    assert "Ссылка" in parsed[0] and "Текст" in parsed[0], parsed[0]

    escaped = admin._csv_cell("=1+1")
    assert escaped == "'=1+1", escaped
    assert admin._csv_cell("Обычная песня") == "Обычная песня"
    assert admin._csv_cell("") == ""
    assert admin._csv_cell("\tтаб") == "'\tтаб"
    assert admin._csv_cell("\rстрока") == "'\rстрока"

    print("CSV OK")


asyncio.run(main())
