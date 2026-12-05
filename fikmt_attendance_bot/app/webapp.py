"""Telegram Mini App: davomatni ism-familiya bo'yicha + / − bilan belgilash (bot bilan bir jarayonda ishlaydi)."""
import hashlib
import hmac
import json
import os
import time
from pathlib import Path
from urllib.parse import parse_qsl

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message, WebAppInfo
from aiohttp import web

from .config import BOT_TOKEN, PARA_COUNT, WEBAPP_URL, today
from .ui import Active

router = Router()
INDEX = Path(__file__).parent / "web" / "index.html"


def _verify(init_data: str) -> int | None:
    """Telegram initData imzosini tekshiradi va foydalanuvchi ID sini qaytaradi."""
    try:
        pairs = dict(parse_qsl(init_data, keep_blank_values=True))
        got = pairs.pop("hash")
        check = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
        secret = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
        if not hmac.compare_digest(hmac.new(secret, check.encode(), hashlib.sha256).hexdigest(), got):
            return None
        if time.time() - int(pairs["auth_date"]) > 86400:
            return None
        return int(json.loads(pairs["user"])["id"])
    except Exception:  # noqa: BLE001
        return None


def _err(status: int, msg: str):
    return web.Response(
        status=status, text=json.dumps({"error": msg}, ensure_ascii=False), content_type="application/json")


def make_app(db) -> web.Application:
    async def auth(request):
        body = await request.json()
        uid = _verify(body.get("initData", ""))
        user = await db.get_user(uid) if uid else None
        if not user or user["status"] != "active":
            raise web.HTTPForbidden(text=json.dumps({"error": "Ruxsat yo'q. Botda ro'yxatdan o'ting."}),
                                    content_type="application/json")
        return uid, body

    async def health(_):
        return web.Response(text="ok")

    async def index(_):
        return web.FileResponse(INDEX)

    async def groups(request):
        await auth(request)
        rows, _t = await db.groups_page(0, 2000)
        return web.json_response({"para_count": PARA_COUNT,
                                  "groups": [{"id": r["id"], "name": r["name"], "n": r["n"]} for r in rows]})

    async def group(request):
        _, b = await auth(request)
        gid = int(b["gid"])
        studs = await db.students(gid)
        taken = {p: {"teacher": a["teacher_name"], "absent": await db.absent_names(a["id"])}
                 for p, a in (await db.para_status(gid, today())).items()}
        return web.json_response({"students": [{"id": s["id"], "name": s["full_name"]} for s in studs],
                                  "taken": taken})

    async def save(request):
        uid, b = await auth(request)
        gid, para, d = int(b["gid"]), int(b["para"]), today()
        if not 1 <= para <= PARA_COUNT:
            return _err(400, "Para noto'g'ri")
        holder = await db.acquire_lock(gid, d, para, uid)
        if holder:
            return _err(409, f"{holder} hozir shu paraning davomatini olmoqda.")
        ok, _aid = await db.create_attendance(gid, d, para, uid, [int(x) for x in b.get("absent", [])])
        if not ok:
            await db.release_lock(gid, d, para, uid)
            ex = await db.get_attendance(gid, d, para)
            return _err(409, f"Bu davomatni {ex['teacher_name']} allaqachon saqlagan.")
        return web.json_response({"ok": True})

    app = web.Application()
    app.add_routes([web.get("/", index), web.get("/health", health),
                    web.post("/api/groups", groups), web.post("/api/group", group), web.post("/api/save", save)])
    return app


async def start_server(db) -> web.AppRunner:
    runner = web.AppRunner(make_app(db))
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", int(os.getenv("PORT", "8080"))).start()
    return runner


@router.message(Active(), Command("app"))
async def open_app(m: Message):
    if not WEBAPP_URL:
        await m.answer("Mini ilova hali sozlanmagan (WEBAPP_URL kerak).")
        return
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(
        text="📱 Davomat ilovasini ochish", web_app=WebAppInfo(url=WEBAPP_URL))]])
    await m.answer("Davomatni ism-familiya bo'yicha + / − bilan belgilang:", reply_markup=kb)
