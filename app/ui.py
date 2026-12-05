"""Klaviaturalar, callback ma'lumotlari, filtrlar va umumiy yordamchilar."""
from __future__ import annotations

import html
import time

from aiogram import BaseMiddleware
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Filter
from aiogram.filters.callback_data import CallbackData
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, KeyboardButton, ReplyKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from .config import ADMIN_IDS

e = html.escape

# ---------------------------------------------------------------- tugmalar matni
BTN_ATT = "📝 Davomat olish"
BTN_MY = "📋 Mening davomatlarim"
BTN_HELP = "ℹ️ Yordam"
BTN_TODAY = "📊 Bugungi holat"
BTN_TEACHERS = "👨‍🏫 O'qituvchilar"
BTN_REQUESTS = "⏳ So'rovlar"
BTN_GROUPS = "🏫 Guruhlar"
BTN_IMPORT = "📥 Import"
BTN_REPORT = "📈 Hisobot"
BTN_AUDIT = "📜 Audit jurnali"
ALL_MENU = {BTN_ATT, BTN_MY, BTN_HELP, BTN_TODAY, BTN_TEACHERS, BTN_REQUESTS, BTN_GROUPS, BTN_IMPORT,
            BTN_REPORT, BTN_AUDIT}


def is_admin(u) -> bool:
    return bool(u) and u["role"] == "admin" and u["status"] == "active"


def main_menu(u) -> ReplyKeyboardMarkup:
    k = KeyboardButton
    if is_admin(u):
        rows = [[k(text=BTN_ATT), k(text=BTN_TODAY)],
                [k(text=BTN_TEACHERS), k(text=BTN_REQUESTS)],
                [k(text=BTN_GROUPS), k(text=BTN_IMPORT)],
                [k(text=BTN_REPORT), k(text=BTN_AUDIT)],
                [k(text=BTN_MY), k(text=BTN_HELP)]]
    else:
        rows = [[k(text=BTN_ATT)], [k(text=BTN_MY), k(text=BTN_HELP)]]
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


# ---------------------------------------------------------------- callback data
class GroupCB(CallbackData, prefix="g"):
    ctx: str            # att | adm
    a: str              # page | pick
    gid: int = 0
    p: int = 0


class ParaCB(CallbackData, prefix="p"):
    gid: int
    para: int


class MarkCB(CallbackData, prefix="m"):
    a: str              # t(toggle) | all | none | save | cancel | pg
    sid: int = 0


class ExistCB(CallbackData, prefix="x"):
    a: str              # edit | req | back | reqsaved
    gid: int
    para: int


class RegCB(CallbackData, prefix="r"):
    a: str              # ok | no
    uid: int


class TeacherCB(CallbackData, prefix="t"):
    a: str              # list | view | block | act | acts
    uid: int = 0
    p: int = 0


class ReqCB(CallbackData, prefix="q"):
    a: str              # view | ok | no
    rid: int


class TodayCB(CallbackData, prefix="d"):
    a: str              # refresh | miss | xlsx
    para: int = 0


class AdmGroupCB(CallbackData, prefix="ag"):
    a: str              # view | st | sttog | hist | arch | unarch
    gid: int
    sid: int = 0
    p: int = 0


class AdmAttCB(CallbackData, prefix="aa"):
    a: str              # view | edit | del | delok
    aid: int


class ReportCB(CallbackData, prefix="rp"):
    period: str         # today | yday | week | month | pmonth | custom


class ImportCB(CallbackData, prefix="im"):
    a: str              # ok | no


class AuditCB(CallbackData, prefix="au"):
    a: str              # xlsx


# ---------------------------------------------------------------- holatlar
class Reg(StatesGroup):
    full_name = State()


class Att(StatesGroup):
    group = State()
    marking = State()


class AdmGroups(StatesGroup):
    browsing = State()


class Imp(StatesGroup):
    confirm = State()


class Rep(StatesGroup):
    custom = State()


# ---------------------------------------------------------------- filtrlar
class Active(Filter):
    async def __call__(self, event, db_user=None) -> bool:
        return bool(db_user) and db_user["status"] == "active"


class Admin(Filter):
    async def __call__(self, event, db_user=None) -> bool:
        return is_admin(db_user)


# ---------------------------------------------------------------- middleware
class UserMiddleware(BaseMiddleware):
    """Har bir xabar/tugma uchun foydalanuvchini bazadan olib, data['db_user'] ga qo'yadi."""

    def __init__(self):
        self._seen: dict[int, float] = {}

    async def __call__(self, handler, event, data):
        db = data["db"]
        tg = data.get("event_from_user")
        user = None
        if tg:
            if tg.id in ADMIN_IDS:
                user = await db.ensure_admin(tg.id, tg.full_name, tg.username)
            else:
                user = await db.get_user(tg.id)
            if user and time.monotonic() - self._seen.get(tg.id, 0) > 300:
                self._seen[tg.id] = time.monotonic()
                await db.touch(tg.id)
        data["db_user"] = user
        return await handler(event, data)


# ---------------------------------------------------------------- yordamchilar
async def edit(cb: CallbackQuery, text: str, kb=None):
    try:
        await cb.message.edit_text(text, reply_markup=kb)
    except TelegramBadRequest as ex:
        if "not modified" not in str(ex):
            await cb.message.answer(text, reply_markup=kb)


def chunks(lines: list[str], limit: int = 3800):
    buf = ""
    for ln in lines:
        if len(buf) + len(ln) + 1 > limit:
            yield buf
            buf = ""
        buf += ln + "\n"
    if buf:
        yield buf


def short_name(full: str) -> str:
    parts = full.split()
    return " ".join(parts[:2]) if len(parts) > 2 else full


def nav_row(kb: InlineKeyboardBuilder, page: int, pages: int, make):
    if pages <= 1:
        return
    btns = []
    from aiogram.types import InlineKeyboardButton
    if page > 0:
        btns.append(InlineKeyboardButton(text="◀️", callback_data=make(page - 1)))
    btns.append(InlineKeyboardButton(text=f"{page + 1}/{pages}", callback_data=make(page)))
    if page < pages - 1:
        btns.append(InlineKeyboardButton(text="▶️", callback_data=make(page + 1)))
    kb.row(*btns)


GROUPS_PER_PAGE = 24


def groups_kb(rows, ctx: str, page: int = 0, total: int | None = None):
    kb = InlineKeyboardBuilder()
    for g in rows:
        label = f"{g['name']} ({g['n']})"
        if ctx == "adm" and not g["is_active"]:
            label = "🗄 " + label
        kb.button(text=label, callback_data=GroupCB(ctx=ctx, a="pick", gid=g["id"]).pack())
    kb.adjust(3)
    if total is not None:
        pages = max(1, -(-total // GROUPS_PER_PAGE))
        nav_row(kb, page, pages, lambda p: GroupCB(ctx=ctx, a="page", p=p).pack())
    return kb.as_markup()


STATUS_ICON = {"active": "🟢", "pending": "🟡", "blocked": "🔴", "rejected": "⚪️"}
STATUS_TEXT = {"active": "faol", "pending": "kutilmoqda", "blocked": "bloklangan", "rejected": "rad etilgan"}
