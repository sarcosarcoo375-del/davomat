"""FIKMT Smart Attendance — ishga tushirish nuqtasi."""
import asyncio
import logging
import sys

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand, MenuButtonWebApp, WebAppInfo

from app.config import BOT_TOKEN, DATABASE_URL, WEBAPP_URL
from app.db import db
from app import webapp
from app.handlers import admin, attendance, common
from app.scheduler import daily_loop
from app.ui import UserMiddleware


async def main():
    logging.basicConfig(level=logging.INFO, stream=sys.stdout,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if not BOT_TOKEN or not DATABASE_URL:
        raise SystemExit("BOT_TOKEN va DATABASE_URL o'zgaruvchilarini o'rnating (.env.example ga qarang).")
    await db.connect(DATABASE_URL)

    bot = Bot(BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher(storage=MemoryStorage())
    dp["db"] = db
    mw = UserMiddleware()
    dp.message.outer_middleware(mw)
    dp.callback_query.outer_middleware(mw)
    # Tartib muhim: umumiy → admin → davomat → qolgan hamma narsa
    dp.include_routers(common.router, admin.router, attendance.router, webapp.router, common.fallback)

    await bot.set_my_commands([BotCommand(command="start", description="Bosh menyu"),
                               BotCommand(command="app", description="Davomat ilovasi (+ / −)"),
                               BotCommand(command="help", description="Yordam")])
    if WEBAPP_URL:
        try:
            await bot.set_chat_menu_button(
                menu_button=MenuButtonWebApp(text="📱 Davomat", web_app=WebAppInfo(url=WEBAPP_URL)))
        except Exception:  # noqa: BLE001 — menyu tugmasi xatosi botni to'xtatmasin
            logging.getLogger(__name__).exception("Menu tugmasini o'rnatib bo'lmadi (WEBAPP_URL ni tekshiring)")
    runner = await webapp.start_server(db)
    task = asyncio.create_task(daily_loop(bot, db))
    try:
        await bot.delete_webhook(drop_pending_updates=False)
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        task.cancel()
        await runner.cleanup()
        await db.close()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
