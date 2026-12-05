"""Har kuni belgilangan vaqtda adminlarga davomat olinmagan guruhlar haqida xabar."""
import asyncio
import logging
from datetime import timedelta

from aiogram import Bot

from .config import DAILY_REPORT_TIME, PARA_COUNT, WORK_DAYS, fmt_d, now
from .ui import chunks, e

log = logging.getLogger(__name__)


async def send_daily_summary(bot: Bot, db):
    d = now().date()
    rows = await db.day_overview(d)
    if not rows:
        return
    none_ = [r for r in rows if not r["paras"]]
    partial = [r for r in rows if r["paras"] and len(r["paras"]) < PARA_COUNT]
    lines = [f"🔔 <b>Kunlik nazorat · {fmt_d(d)}</b>",
             f"Faol guruhlar: {len(rows)}",
             f"Kamida 1 para olingan: {len(rows) - len(none_)}",
             f"❗ Umuman olinmagan: <b>{len(none_)}</b>\n"]
    if none_:
        lines.append("<b>Davomat olinmagan guruhlar:</b>")
        lines += [f"• {e(r['name'])}" for r in none_]
    if partial:
        lines.append("\n<b>Qisman olingan (olingan paralar):</b>")
        lines += [f"• {e(r['name'])}: {', '.join(map(str, r['paras']))}" for r in partial]
    for aid in await db.active_admin_ids():
        for part in chunks(lines):
            try:
                await bot.send_message(aid, part)
            except Exception:  # noqa: BLE001
                break


async def daily_loop(bot: Bot, db):
    if not DAILY_REPORT_TIME:
        return
    hh, mm = map(int, DAILY_REPORT_TIME.split(":"))
    while True:
        n = now()
        target = n.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if target <= n:
            target += timedelta(days=1)
        await asyncio.sleep((target - n).total_seconds())
        if target.isoweekday() in WORK_DAYS:
            try:
                await send_daily_summary(bot, db)
            except Exception:  # noqa: BLE001
                log.exception("Kunlik hisobotda xato")
