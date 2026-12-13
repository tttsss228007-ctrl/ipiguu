import asyncio
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

TMP = Path(tempfile.mkdtemp(prefix="ipiguu_junk_"))
os.environ["DB_PATH"] = str(TMP / "junk.db")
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
    def __init__(self, text, user_id=42):
        self.text = text
        self.from_user = SimpleNamespace(
            id=user_id, username="tester", first_name="Тест", last_name=None
        )
        self.chat = SimpleNamespace(id=user_id)
        self.message_id = 7
        self.answers = []
        self.markups = []

    async def answer(self, text, **kwargs):
        self.answers.append(text)
        self.markups.append(kwargs.get("reply_markup"))


async def main():
    await db.init_db()
    await db.set_user_class(42, "11а")
    bot = FakeBot()

    for junk in ("👍", ".", "...", "1", "привет", "Привет!", "спасибо", "вот трек", "тест"):
        message = FakeMessage(junk)
        await user.handle_text(message, bot)
        assert not await db.all_songs(), junk
        assert message.answers, junk
        assert "не понял" in message.answers[-1].lower(), (junk, message.answers[-1])
        assert not bot.messages, junk
        assert message.markups[-1] is None, junk

    message = FakeMessage("Мираж — Музыка нас связала")
    await user.handle_text(message, bot)
    assert "Принято" in message.answers[-1], message.answers[-1]
    rows = await db.all_songs()
    assert len(rows) == 1, rows
    assert bot.messages, "уведомление админу не ушло"

    print("JUNK OK")


asyncio.run(main())
