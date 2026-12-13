import asyncio
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

TMP = Path(tempfile.mkdtemp(prefix="ipiguu_dupes_clean_"))
os.environ["DB_PATH"] = str(TMP / "dupes.db")
os.environ["ADMIN_ID"] = "999"
os.environ["RESOLVE_LINKS"] = "0"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import db  # noqa: E402
from handlers import admin  # noqa: E402


class FakeMessage:
    def __init__(self):
        self.answers = []

    async def answer(self, text, **kwargs):
        self.answers.append(text)
        return SimpleNamespace(message_id=1)


async def add(title, url=None, user_id=42):
    return await db.add_song(
        user_id=user_id,
        username="tester",
        full_name="Тест",
        chat_id=user_id,
        message_id=1,
        kind="link" if url else "text",
        title=title,
        url=url,
        file_id=None,
        created_at=db.now_str(),
    )


async def main():
    await db.init_db()
    await add("Мираж - Музыка нас связала")
    await add("Музыка нас связала — Мираж")
    await add(
        "https://music.yandex.ru/album/11277/track/25996081?from=serp",
        "https://music.yandex.ru/album/11277/track/25996081?from=serp",
    )
    await add("https://music.yandex.com/track/25996081", "https://music.yandex.com/track/25996081")
    await add("Руки Вверх - Крошка моя")
    await add("Мираж - Музыка нас связала", user_id=43)

    rows = await db.all_songs()
    groups = admin._duplicate_groups(list(rows))
    print("groups:", [[row["id"] for row in group] for group in groups])
    assert [[row["id"] for row in group] for group in groups] == [[1, 2], [3, 4]]

    message = FakeMessage()
    await admin.cmd_dupes(message, SimpleNamespace(args=""))
    print("show:", message.answers[0])
    assert "Дубли заявок" in message.answers[0]

    message = FakeMessage()
    await admin.cmd_dupes(message, SimpleNamespace(args="del"))
    print("del:", message.answers[0])
    assert "Удалено дублей: 2" in message.answers[0]

    rows = await db.all_songs()
    print("after:", [(r["id"], r["user_id"], r["title"]) for r in rows])
    assert [(r["id"], r["user_id"]) for r in rows] == [
        (1, 42),
        (2, 42),
        (3, 42),
        (4, 43),
    ]
    assert admin._duplicate_groups(list(rows)) == []

    print("DUPES CLEAN OK")


asyncio.run(main())
