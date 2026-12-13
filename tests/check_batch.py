import asyncio
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

TMP = Path(tempfile.mkdtemp(prefix="ipiguu_batch_"))
os.environ["DB_PATH"] = str(TMP / "batch.db")
os.environ["ADMIN_ID"] = "999"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import db  # noqa: E402
from handlers import user  # noqa: E402


class FakeBot:
    def __init__(self):
        self.messages = []
        self.copies = 0

    async def send_message(self, chat_id, text, **kwargs):
        self.messages.append((chat_id, text))

    async def copy_message(self, **kwargs):
        self.copies += 1


class FakeMessage:
    def __init__(self, text):
        self.text = text
        self.from_user = SimpleNamespace(
            id=42, username="tester", first_name="Тест", last_name=None
        )
        self.chat = SimpleNamespace(id=42)
        self.message_id = 7
        self.answers = []

    async def answer(self, text, **kwargs):
        self.answers.append(text)


async def main():
    await db.init_db()
    await db.set_user_class(42, "11б")
    bot = FakeBot()
    message = FakeMessage("")
    parts = user.split_songs(
        "1. Мираж - Музыка нас связала\n"
        "2. Руки Вверх - Крошка моя\n"
        "3. https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT"
    )
    assert len(parts) == 3, parts
    await user._save_batch(message, bot, parts)

    rows = await db.all_songs()
    print("rows:", [(r["id"], r["kind"], r["title"], r["resolved_title"]) for r in rows])
    assert len(rows) == 3
    assert rows[0]["title"] == "Мираж - Музыка нас связала"
    assert rows[1]["title"] == "Руки Вверх - Крошка моя"
    assert rows[2]["kind"] == "link"
    assert rows[2]["resolved_title"] == "Rick Astley — Never Gonna Give You Up"
    assert rows[2]["url_key"] == "u:sp:4codk2wgletkbw3pvgpwqt"
    print("answer:", message.answers[-1])
    print("admin msg:", bot.messages[-1][1])
    assert bot.messages and bot.copies == 1
    print("BATCH OK")


asyncio.run(main())
