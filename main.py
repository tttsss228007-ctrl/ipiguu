import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramUnauthorizedError

import db
from config import ADMIN_IDS, BOT_TOKEN, DB_PATH, EVENT_NAME
from handlers import admin, user

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


async def main() -> None:
    if not BOT_TOKEN:
        raise SystemExit(
            "BOT_TOKEN не задан. На Bothost добавь переменную BOT_TOKEN, "
            "локально — создай .env по примеру .env.example."
        )

    if not ADMIN_IDS:
        logger.warning(
            "ADMIN_ID не задан: уведомления и админ-команды будут отключены."
        )

    await db.init_db()
    logger.info("База данных: %s", DB_PATH)

    bot = Bot(
        token=BOT_TOKEN,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dispatcher = Dispatcher()
    dispatcher.include_router(admin.router)
    dispatcher.include_router(user.router)

    try:
        # На случай, если у бота был включён webhook — polling с ним не работает.
        await bot.delete_webhook(drop_pending_updates=False)
        logger.info("Бот запущен. Событие: %s", EVENT_NAME)
        enrich_task = asyncio.create_task(admin.enrich_on_startup(bot))
        try:
            await dispatcher.start_polling(bot)
        finally:
            enrich_task.cancel()
            try:
                await enrich_task
            except asyncio.CancelledError:
                pass
            except Exception:
                logger.exception("Фоновый разбор ссылок при старте сорвался")
    finally:
        await bot.session.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except TelegramUnauthorizedError:
        logger.error(
            "Telegram отклонил BOT_TOKEN. Проверь переменную BOT_TOKEN в панели "
            "Bothost: токен должен быть от нужного бота и без лишних пробелов."
        )
        raise SystemExit(1)
    except (KeyboardInterrupt, SystemExit):
        pass
