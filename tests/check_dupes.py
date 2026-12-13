import asyncio
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

TMP = Path(tempfile.mkdtemp(prefix="ipiguu_dupes_"))
os.environ["DB_PATH"] = str(TMP / "dupes.db")
os.environ["ADMIN_ID"] = "999"
os.environ["RESOLVE_LINKS"] = "0"
os.environ["RATE_LIMIT_SECONDS"] = "0"
os.environ["MAX_SONGS_PER_USER"] = "0"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import db  # noqa: E402
from dedupe import find_duplicate, norm_title, song_aliases  # noqa: E402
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
    def __init__(self, text, user_id=42, username="tester"):
        self.text = text
        self.from_user = SimpleNamespace(
            id=user_id, username=username, first_name="Тест", last_name=None
        )
        self.chat = SimpleNamespace(id=user_id)
        self.message_id = 7
        self.answers = []

    async def answer(self, text, **kwargs):
        self.answers.append(text)


async def send(text, user_id=42, username="tester"):
    message = FakeMessage(text, user_id=user_id, username=username)
    await user._save_batch(message, FakeBot(), user.split_songs(text))
    return message


async def main():
    await db.init_db()
    await db.set_user_class(42, "11б")
    await db.set_user_class(43, "10а")

    # Нормализация: скобки и украшения не мешают.
    assert norm_title("Мираж - Музыка нас связала (Official Video)") == norm_title(
        "мираж - музыка нас связала"
    ), norm_title("Мираж - Музыка нас связала (Official Video)")

    first = await send("Мираж - Музыка нас связала")
    assert "Принято" in first.answers[-1], first.answers[-1]

    # Повтор с мусором в скобках — пропуск.
    again = await send("Мираж - Музыка нас связала (Official Video)")
    assert "уже есть" in again.answers[-1], again.answers[-1]
    assert "№1" in again.answers[-1], again.answers[-1]

    # «Трек — артист» — та же песня.
    reversed_order = await send("Музыка нас связала — Мираж")
    assert "уже есть" in reversed_order.answers[-1], reversed_order.answers[-1]

    # Ссылка на тот же трек с другими параметрами.
    url_one = "https://music.yandex.ru/album/11277/track/25996081?from=serp"
    await send(url_one)
    url_two = "https://music.yandex.com/track/25996081"
    duplicate_url = await send(url_two)
    assert "уже есть" in duplicate_url.answers[-1], duplicate_url.answers[-1]

    # В одном списке два одинаковых трека — второй пропущен.
    batch = await send("Руки Вверх - Крошка моя\nКрошка моя — Руки Вверх")
    assert "Пропустил дубли" in batch.answers[-1], batch.answers[-1]

    # Другой человек может заявить ту же песню.
    other = await send("Мираж - Музыка нас связала", user_id=43, username="other")
    assert "Принято" in other.answers[-1], other.answers[-1]

    rows = await db.all_songs()
    print("rows:", [(r["id"], r["user_id"], r["title"]) for r in rows])
    assert len(rows) == 4, len(rows)

    # find_duplicate ловит по url_key и по названию.
    aliases = song_aliases(title=None, url="https://music.yandex.ru/track/25996081")
    found = find_duplicate(list(rows), aliases)
    assert found is not None and found["id"] == 2, found

    groups = admin._duplicate_groups(list(rows))
    print("dupe groups:", [[row["id"] for row in group] for group in groups])
    assert groups == [], groups

    print("DUPES OK")


asyncio.run(main())
