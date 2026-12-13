import asyncio
import os
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

TMP = Path(tempfile.mkdtemp(prefix="ipiguu_pending_"))
os.environ["DB_PATH"] = str(TMP / "pending.db")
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
    def __init__(self, text="", user_id=42):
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
        self.message = FakeMessage(user_id=user_id)
        self.answers = []

    async def answer(self, text=None, **kwargs):
        self.answers.append(text)


def buttons(markup):
    if markup is None:
        return []
    return [button.text for row in markup.inline_keyboard for button in row]


async def send(text, bot=None):
    message = FakeMessage(text)
    await user.handle_text(message, bot or FakeBot())
    return message


async def press(data, bot):
    callback = FakeCallback(data)
    await user.callback_pending(callback, bot)
    return callback


async def main():
    await db.init_db()
    await db.set_user_class(42, "11а")
    bot = FakeBot()

    link_one = await send("https://music.yandex.ru/album/1/track/2")
    assert "Принято" in link_one.answers[-1], link_one.answers[-1]
    assert user._pending_title.get(42, (None,))[0] == 1, user._pending_title
    rows = await db.all_songs()
    assert len(rows) == 1 and rows[0]["title"].startswith("https://"), rows

    title_one = await send("Мираж — Музыка нас связала")
    labels = buttons(title_one.markups[-1])
    assert labels and "Подписать №1" in labels[0], labels
    assert "Это новая заявка" in labels[1], labels
    rows = await db.all_songs()
    assert len(rows) == 1, rows
    assert rows[0]["title"].startswith("https://"), rows
    assert user._pending_title.get(42, (None,))[0] == 1

    signed = await press("pt:sign", bot)
    assert signed.answers, signed.answers
    rows = await db.all_songs()
    assert len(rows) == 1, rows
    assert rows[0]["title"] == "Мираж — Музыка нас связала", rows[0]["title"]
    assert 42 not in user._pending_title

    await send("https://music.yandex.ru/album/3/track/4")
    second_title = await send("Кино — Группа крови")
    assert "Подписать №2" in buttons(second_title.markups[-1])[0]
    await press("pt:new", bot)
    rows = await db.all_songs()
    assert len(rows) == 3, rows
    assert rows[1]["title"].startswith("https://"), rows[1]["title"]
    assert rows[2]["title"] == "Кино — Группа крови", rows[2]["title"]

    await send("https://music.yandex.ru/album/5/track/6")
    assert user._pending_title.get(42, (None,))[0] == 4, user._pending_title
    original_resolve = user._resolve_link

    async def fake_resolve(url):
        return "Rick Astley — Never Gonna Give You Up", "test", "u:yt:test"

    user._resolve_link = fake_resolve
    try:
        resolved = await send("https://youtu.be/dQw4w9WgXcQ")
    finally:
        user._resolve_link = original_resolve
    assert "Принято" in resolved.answers[-1], resolved.answers[-1]
    assert user._pending_title.get(42, (None,))[0] == 4, user._pending_title
    rows = await db.all_songs()
    assert len(rows) == 5, rows

    old_title = await send("Ария — Беспечный ангел")
    assert "Подписать №4" in buttons(old_title.markups[-1])[0]
    await press("pt:sign", bot)
    rows = await db.all_songs()
    assert rows[3]["title"] == "Ария — Беспечный ангел", rows[3]["title"]

    user._pending_title[42] = (5, time.monotonic() - user.PENDING_TITLE_SECONDS - 1)
    expired = await send("Бутырка — Запахло весной")
    assert "Принято" in expired.answers[-1], expired.answers[-1]
    rows = await db.all_songs()
    assert len(rows) == 6, rows
    assert 42 not in user._pending_title

    await send("https://music.yandex.ru/album/7/track/8")
    long_title = "Длинное название " + "x" * 300
    long_message = await send(long_title)
    assert buttons(long_message.markups[-1]), long_message.answers[-1]
    await press("pt:sign", bot)
    last = (await db.all_songs())[-1]
    assert len(last["title"]) == user.MAX_TITLE_LENGTH, len(last["title"])

    print("PENDING OK")


asyncio.run(main())
