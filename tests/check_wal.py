import asyncio
import os
import sys
import tempfile
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="ipiguu_wal_"))
os.environ["DB_PATH"] = str(TMP / "wal.db")
os.environ["ADMIN_ID"] = "999"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import db  # noqa: E402


async def main():
    await db.init_db()

    async with db._connect() as con:
        cursor = await con.execute("PRAGMA journal_mode")
        mode = (await cursor.fetchone())[0]
        cursor = await con.execute("PRAGMA busy_timeout")
        timeout = (await cursor.fetchone())[0]

    assert str(mode).lower() == "wal", mode
    assert int(timeout) == 5000, timeout

    async with db._connect() as first, db._connect() as second:
        await first.execute(
            "INSERT INTO songs (user_id, username, full_name, chat_id, message_id,"
            " kind, title, created_at, status) VALUES (1, NULL, '', 1, 1,"
            " 'text', 'Песня', '2026-12-13 00:00:00', 'new')"
        )
        await first.commit()
        cursor = await second.execute("SELECT COUNT(*) FROM songs")
        assert (await cursor.fetchone())[0] == 1

    print("WAL OK")


asyncio.run(main())
