import asyncio
from aiogram import Bot, Dispatcher
from aiogram.fsm.storage.memory import MemoryStorage
from app.config import load_settings
from app.crypto import Cipher
from app.db import Database
from app.handlers import router
from app.health import start_health_server
from app.monitor import monitor_loop


async def main() -> None:
    settings = load_settings()
    cipher = Cipher(settings.encryption_key)
    db = Database(settings.database_url)
    await db.connect()

    runner = await start_health_server(settings.port)
    bot = Bot(token=settings.bot_token)
    dp = Dispatcher(storage=MemoryStorage())
    dp.include_router(router)

    monitor = asyncio.create_task(monitor_loop(bot, db, cipher, settings))
    try:
        await dp.start_polling(bot, db=db, cipher=cipher, settings=settings)
    finally:
        monitor.cancel()
        await runner.cleanup()
        await db.close()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
