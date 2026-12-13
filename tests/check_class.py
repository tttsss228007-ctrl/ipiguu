import asyncio
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

TMP = Path(tempfile.mkdtemp(prefix="ipiguu_class_"))
os.environ["DB_PATH"] = str(TMP / "class.db")
os.environ["ADMIN_ID"] = "999"
os.environ["RESOLVE_LINKS"] = "0"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import db  # noqa: E402
from handlers import admin, user  # noqa: E402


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
            id=user_id, username="tester", first_name="Тест", last_name="Тестов"
        )
        self.chat = SimpleNamespace(id=user_id)
        self.message_id = 7
        self.answers = []
        self.markups = []

    async def answer(self, text, **kwargs):
        self.answers.append(text)
        self.markups.append(kwargs.get("reply_markup"))


def buttons(markup):
    if markup is None:
        return []
    return [b.text for row in markup.inline_keyboard for b in row]


async def main():
    await db.init_db()

    # 1. Классов у пользователя ещё нет.
    assert await db.get_user_class(42) is None

    # 2. Без класса заявка не принимается, показываются кнопки.
    bot = FakeBot()
    message = FakeMessage("Мираж — Музыка нас связала")
    await user._save_song(message, bot, kind="text", title=message.text)
    assert await db.count_songs() == 0, "заявка не должна сохраниться"
    labels = buttons(message.markups[-1])
    print("кнопки:", labels)
    assert labels == list(user.CLASSES), labels
    assert "выбери свой класс" in message.answers[-1].lower()
    assert not bot.messages, "админу ничего не должно уйти"

    # 3. Старая заявка «без класса» должна подтянуться при выборе класса.
    legacy_id = await db.add_song(
        user_id=42,
        username="tester",
        full_name="Тест Тестов",
        chat_id=42,
        message_id=6,
        kind="text",
        title="Старая песня",
        url=None,
        file_id=None,
        created_at=db.now_str(),
        class_name=None,
    )

    class FakeCallback:
        def __init__(self, data):
            self.data = data
            self.from_user = SimpleNamespace(
                id=42, username="tester", first_name="Тест", last_name="Тестов"
            )
            self.message = FakeMessage()
            self.answers = []

        async def answer(self, text=None, **kwargs):
            self.answers.append(text)

    callback = FakeCallback("cls:11б")
    await user.callback_class(callback)
    assert await db.get_user_class(42) == "11б"
    assert callback.answers[-1] == "Класс: 11б"
    legacy = await db.get_song(legacy_id)
    print("старая заявка:", dict(legacy))
    assert legacy["class"] == "11б", "старая заявка должна получить класс"

    # 4. Теперь заявка сохраняется с классом и уходит админу.
    message = FakeMessage("Мираж — Музыка нас связала")
    await user._save_song(message, bot, kind="text", title=message.text)
    rows = await db.all_songs()
    assert len(rows) == 2 and all(r["class"] == "11б" for r in rows), rows
    admin_text = bot.messages[-1][1]
    print("админ:", admin_text.splitlines()[:3])
    assert "11б" in admin_text
    assert bot.copies == 1

    # 5. Пакет заявок тоже получает класс.
    user._last_submission.clear()
    batch = FakeMessage("Песня раз\nПесня два")
    await user._save_batch(batch, bot, ["Песня раз", "Песня два"])
    rows = await db.all_songs()
    assert len(rows) == 4
    assert all(row["class"] == "11б" for row in rows)

    # 6. Смена класса переносит и старые заявки.
    moved = await db.set_user_class(
        42, "10а", full_name="Тест", username="tester"
    )
    print("перенесено:", moved)
    assert moved == 4
    assert all(r["class"] == "10а" for r in await db.all_songs())
    user._last_submission.clear()
    new_msg = FakeMessage("Новая песня")
    await user._save_song(new_msg, bot, kind="text", title="Новая песня")
    newest = await db.get_song(5)
    assert newest["class"] == "10а"

    # 7. Сводка по классам.
    stats = await db.class_song_stats()
    print("stats:", [dict(r) for r in stats])
    counts = {r["class"]: r["songs"] for r in stats}
    assert counts["10а"] == 5 and "11б" not in counts
    chosen = await db.class_user_counts()
    assert chosen == {"10а": 1}

    summary = FakeMessage()
    await admin.cmd_classes(summary)
    print("classes:", summary.answers[-1])
    assert "10а" in summary.answers[-1] and "11б" in summary.answers[-1]

    # 8. CSV: ссылка, текст, класс, кто и без времени.
    data = admin._build_csv(await db.all_songs()).decode("utf-8-sig")
    lines = [line for line in data.splitlines() if line]
    print("csv header:", lines[0])
    print("csv row:", lines[1])
    assert lines[0] == "Ссылка;Текст;Класс;Кто"
    assert "Тест Тестов @tester" in data
    assert "202" not in data.splitlines()[0]

    # 9. /class со значением: все заявки переезжают на новый класс.
    msg = FakeMessage()
    await user.cmd_class(msg, SimpleNamespace(args="11Б"))
    assert await db.get_user_class(42) == "11б"
    assert "11б" in msg.answers[-1]
    assert "Старые заявки тоже отнесены к 11б: 5." in msg.answers[-1]
    assert all(r["class"] == "11б" for r in await db.all_songs())

    msg = FakeMessage()
    await user.cmd_class(msg, SimpleNamespace(args="12г"))
    assert await db.get_user_class(42) == "11б"
    assert "Такого класса нет" in msg.answers[-1]

    print("CLASS OK")


asyncio.run(main())
