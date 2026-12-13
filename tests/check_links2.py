import asyncio
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

TMP = Path(tempfile.mkdtemp(prefix="ipiguu_links2_"))
os.environ["DB_PATH"] = str(TMP / "links2.db")
os.environ["ADMIN_ID"] = "999"
os.environ["RESOLVE_LINKS"] = "1"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import db  # noqa: E402
import links  # noqa: E402
from handlers import admin, user  # noqa: E402


class FakeMessage:
    def __init__(self, user_id=42):
        self.from_user = SimpleNamespace(
            id=user_id, username="tester", first_name="Тест", last_name=None
        )
        self.chat = SimpleNamespace(id=user_id)
        self.message_id = 1
        self.answers = []

    async def answer(self, text, **kwargs):
        self.answers.append(text)


async def main():
    await db.init_db()

    # 1. YouTube: обычная ссылка watch?v=... должна находиться.
    yt = "https://www.youtube.com/watch?v=fvJREjH7GUs&list=RDfvJREjH7GUs&start_radio=1"
    match = links.YOUTUBE_RE.search(yt)
    print("youtube id:", match.group(1) if match else None)
    assert match and match.group(1) == "fvJREjH7GUs"
    assert links.url_key(yt) == "u:yt:fvjrejh7gus"

    # 2. Яндекс: ключ один и тот же у альбомной и трековой ссылки.
    ya_album = (
        "https://music.yandex.ru/album/11277/track/25996081"
        "?ref_id=608B4C35-D4BB-42D7-BB50-21279D4E7471&utm_medium=copy_link"
    )
    ya_track = "https://music.yandex.com/track/25996081"
    print("yandex keys:", links.url_key(ya_album), links.url_key(ya_track))
    assert links.url_key(ya_album) == "u:ya:25996081"
    assert links.url_key(ya_track) == "u:ya:25996081"
    assert links.YANDEX_RE.search(ya_album).group(1) == "25996081"

    # 3. Живой разбор ссылки Яндекс.Музыки.
    found = await links.resolve_title(ya_album)
    print("yandex:", found)
    assert found is not None, "Яндекс не отдал название"
    assert found[1] == "yandex"
    assert "Михаил Круг" in found[0] and "Владимирский централ" in found[0]

    # 4. /help: админу — все команды, гостю — только гостевые.
    guest = FakeMessage(user_id=42)
    await user.cmd_help(guest)
    guest_text = guest.answers[-1]
    assert "/class" in guest_text and "/my" in guest_text
    assert "/enrich" not in guest_text and "/export" not in guest_text

    boss = FakeMessage(user_id=999)
    await user.cmd_help(boss)
    boss_text = boss.answers[-1]
    print("help admin tail:", boss_text.splitlines()[-6:])
    for command in (
        "/list", "/top", "/classes", "/export", "/stats",
        "/played", "/del", "/renumber", "/resolve", "/enrich", "/admin",
    ):
        assert command in boss_text, command
    assert "/class" in boss_text and "/my" in boss_text

    # 5. /admin и /ahelp используют тот же список.
    admin_msg = FakeMessage(user_id=999)
    await admin.cmd_admin_help(admin_msg)
    assert admin.ADMIN_HELP_TEXT in admin_msg.answers[-1]

    print("LINKS2 OK")


asyncio.run(main())
