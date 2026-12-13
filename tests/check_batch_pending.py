import asyncio
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

TMP = Path(tempfile.mkdtemp(prefix="ipiguu_batch_pending_"))
os.environ["DB_PATH"] = str(TMP / "batch_pending.db")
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

    async def edit_text(self, text, **kwargs):
        self.answers.append(text)

    async def edit_reply_markup(self, **kwargs):
        pass


class FakeCallback:
    def __init__(self, data, user_id=42):
        self.data = data
        self.from_user = SimpleNamespace(
            id=user_id, username="tester", first_name="Тест", last_name=None
        )
        self.message = FakeMessage("", user_id=user_id)
        self.answers = []

    async def answer(self, text=None, **kwargs):
        self.answers.append(text)


def buttons(markup):
    if markup is None:
        return []
    return [button.text for row in markup.inline_keyboard for button in row]


async def main():
    await db.init_db()
    await db.set_user_class(42, "11а")
    bot = FakeBot()

    batch = FakeMessage(
        "Мираж — Музыка нас связала\n"
        "https://youtu.be/aaaaaaaaaaa\n"
        "https://youtu.be/bbbbbbbbbbb"
    )
    await user.handle_text(batch, bot)
    rows = await db.all_songs()
    assert len(rows) == 3, rows
    answer = batch.answers[-1]
    assert "№2" in answer and "№3" in answer, answer
    assert "не прочитал" in answer.lower(), answer
    assert user._pending_title.get(42, (None,))[0] == 2, user._pending_title

    title = FakeMessage("Мираж — Музыка нас связала")
    await user.handle_text(title, bot)
    labels = buttons(title.markups[-1])
    assert "Подписать №2" in labels[0], labels

    callback = FakeCallback("pt:sign")
    await user.callback_pending(callback, bot)
    rows = await db.all_songs()
    assert rows[1]["title"] == "Мираж — Музыка нас связала", rows[1]["title"]
    assert rows[2]["title"].startswith("https://"), rows[2]["title"]
    assert 42 not in user._pending_title

    print("BATCH PENDING OK")


asyncio.run(main())
