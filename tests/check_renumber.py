import asyncio
import os
import sys
import tempfile
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="ipiguu_renumber_"))
os.environ["DB_PATH"] = str(TMP / "renumber.db")
os.environ["ADMIN_ID"] = ""
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import db  # noqa: E402


async def add(title):
    return await db.add_song(
        user_id=1, username=None, full_name="T", chat_id=1, message_id=1,
        kind="text", title=title, url=None, file_id=None,
        created_at=db.now_str(),
    )


async def main():
    await db.init_db()

    ids = [await add(f"Песня {i}") for i in range(1, 6)]
    print("созданы:", ids)
    assert ids == [1, 2, 3, 4, 5]

    await db.delete_song(2)
    await db.delete_song(4)
    print("после удалений:", [r["id"] for r in await db.all_songs()])

    total = await db.renumber_songs()
    rows = await db.all_songs()
    print("после renumber:", total, [(r["id"], r["title"]) for r in rows])
    assert total == 3
    assert [r["id"] for r in rows] == [1, 2, 3]
    assert [r["title"] for r in rows] == ["Песня 1", "Песня 3", "Песня 5"]

    new_id = await add("Песня 6")
    print("новая заявка:", new_id)
    assert new_id == 4

    await db.delete_song(4)
    await db.delete_song(3)
    await db.delete_song(2)
    await db.delete_song(1)
    total = await db.renumber_songs()
    assert total == 0
    first = await add("Первая после очистки")
    print("после полной очистки:", total, first)
    assert first == 1

    # Рестарт бота после удаления всех заявок без /renumber.
    await db.delete_song(1)
    await db.init_db()
    restarted = await add("После рестарта")
    print("после рестарта:", restarted)
    assert restarted == 1

    print("RENUMBER OK")


asyncio.run(main())
