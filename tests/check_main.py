import asyncio
import os
import sys
import tempfile
import time
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="ipiguu_main_"))
os.environ["DB_PATH"] = str(TMP / "main.db")
os.environ["ADMIN_ID"] = "999"
os.environ["RESOLVE_LINKS"] = "0"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import main  # noqa: E402


class FakeSession:
    def __init__(self):
        self.closed = False

    async def close(self):
        self.closed = True


class FakeBot:
    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.session = FakeSession()
        self.webhook = None

    async def delete_webhook(self, **kwargs):
        self.webhook = kwargs


class FakeDispatcher:
    def __init__(self):
        self.routers = []
        self.polling = False

    def include_router(self, router):
        self.routers.append(router)

    async def start_polling(self, bot):
        self.polling = True


async def noop():
    return None


async def hang(bot):
    await asyncio.Event().wait()


async def main_check():
    bot = FakeBot()
    dispatcher = FakeDispatcher()

    original_bot = main.Bot
    original_dispatcher = main.Dispatcher
    original_init = main.db.init_db
    original_enrich = main.admin.enrich_on_startup
    original_token = main.BOT_TOKEN

    main.Bot = lambda **kwargs: bot
    main.Dispatcher = lambda: dispatcher
    main.db.init_db = noop
    main.admin.enrich_on_startup = hang
    main.BOT_TOKEN = "123:test"

    started = time.monotonic()
    try:
        await asyncio.wait_for(main.main(), timeout=2)
    finally:
        main.Bot = original_bot
        main.Dispatcher = original_dispatcher
        main.db.init_db = original_init
        main.admin.enrich_on_startup = original_enrich
        main.BOT_TOKEN = original_token

    elapsed = time.monotonic() - started
    assert bot.webhook is not None, "delete_webhook не вызван"
    assert bot.webhook.get("drop_pending_updates") is False, bot.webhook
    assert dispatcher.polling, "polling не запустился"
    assert elapsed < 2, elapsed
    assert bot.session.closed, "сессия не закрыта"

    print("MAIN OK")


asyncio.run(main_check())
