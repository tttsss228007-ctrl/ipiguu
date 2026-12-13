import asyncio
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="ipiguu_cleanup_"))
os.environ["DB_PATH"] = str(TMP / "cleanup.db")
os.environ["ADMIN_ID"] = "999"
os.environ["RESOLVE_LINKS"] = "0"
sys.path.insert(0, str(ROOT))

import db  # noqa: E402
import links  # noqa: E402
from handlers import admin, user  # noqa: E402


class FakeMessage:
    def __init__(self, user_id=999):
        self.from_user = SimpleNamespace(
            id=user_id, username="admin", first_name="Админ", last_name=None
        )
        self.chat = SimpleNamespace(id=user_id)
        self.message_id = 1
        self.answers = []

    async def answer(self, text, **kwargs):
        self.answers.append(text)


async def main():
    assert not (ROOT / "disco_bot.zip").exists(), "disco_bot.zip остался"
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "disco_bot.zip" not in readme, "README всё ещё предлагает архив"
    assert "Загрузить из архива" not in readme

    assert not hasattr(links, "_translate_url"), "translate-фолбэк остался"
    assert not hasattr(links, "_yandex_page_urls"), "translate-фолбэк остался"
    assert "translate.goog" not in Path(links.__file__).read_text(encoding="utf-8")

    await db.init_db()
    message = FakeMessage()
    await user.cmd_start(message)
    text = message.answers[-1]
    assert "/dupes" in text, text
    assert "/admin" in text, text
    for line in admin.ADMIN_HELP_TEXT.splitlines():
        command = line.split(" ", 1)[0]
        if command.startswith("/"):
            assert command in text, (command, text)

    print("CLEANUP OK")


asyncio.run(main())
