import asyncio
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

TMP = Path(tempfile.mkdtemp(prefix="ipiguu_race_"))
os.environ["DB_PATH"] = str(TMP / "race.db")
os.environ["ADMIN_ID"] = "999"
os.environ["RESOLVE_LINKS"] = "0"
os.environ["RATE_LIMIT_SECONDS"] = "0"
os.environ["MAX_SONGS_PER_USER"] = "0"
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
    def __init__(self, text, message_id=7, user_id=42):
        self.text = text
        self.from_user = SimpleNamespace(
            id=user_id, username="tester", first_name="Тест", last_name=None
        )
        self.chat = SimpleNamespace(id=user_id)
        self.message_id = message_id
        self.answers = []

    async def answer(self, text, **kwargs):
        self.answers.append(text)


async def main():
    await db.init_db()
    await db.set_user_class(42, "11а")
    bot = FakeBot()

    first = FakeMessage("Мираж — Музыка нас связала", message_id=10)
    second = FakeMessage("Мираж — Музыка нас связала", message_id=11)
    await asyncio.gather(
        user.handle_text(first, bot),
        user.handle_text(second, bot),
    )

    rows = await db.all_songs()
    assert len(rows) == 1, [(row["id"], row["title"]) for row in rows]
    answers = first.answers + second.answers
    assert any("Принято" in answer or "уже есть" in answer.lower() for answer in answers), answers

    print("RACE OK")


asyncio.run(main())
