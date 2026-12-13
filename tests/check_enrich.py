import asyncio
import os
import sys
import tempfile
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="ipiguu_enrich_"))
os.environ["DB_PATH"] = str(TMP / "enrich.db")
os.environ["ADMIN_ID"] = "999"
os.environ["RESOLVE_LINKS"] = "1"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import db  # noqa: E402
from handlers import admin  # noqa: E402


class FakeBot:
    def __init__(self):
        self.messages = []

    async def send_message(self, chat_id, text, **kwargs):
        self.messages.append((chat_id, text))


async def main():
    await db.init_db()
    song_id = await db.add_song(
        user_id=42,
        username="tester",
        full_name="Тест",
        chat_id=42,
        message_id=1,
        kind="link",
        title="https://example.com/track",
        url="https://example.com/track",
        file_id=None,
        created_at=db.now_str(),
    )
    bot = FakeBot()
    original = admin.resolve_title

    async def fail(url):
        return None

    admin.resolve_title = fail
    try:
        await admin._run_enrich(bot, force=False)
        assert len(bot.messages) == 1, bot.messages
        row = await db.get_song(song_id)
        assert row["enrich_failed_at"], dict(row)
        assert await db.count_songs_missing_titles() == 0
        assert await db.count_songs_missing_titles(force=True) == 1

        await admin._run_enrich(bot, force=False)
        assert len(bot.messages) == 1, bot.messages

        await admin.enrich_on_startup(bot)
        assert len(bot.messages) == 1, bot.messages

        async def success(url):
            return "Артист — Трек", "test"

        admin.resolve_title = success
        await admin._run_enrich(bot, force=True)
        row = await db.get_song(song_id)
        assert row["resolved_title"] == "Артист — Трек", dict(row)
        assert not row["enrich_failed_at"], dict(row)
        assert len(bot.messages) == 2, bot.messages
    finally:
        admin.resolve_title = original

    print("ENRICH OK")


asyncio.run(main())
