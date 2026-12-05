"""Davomat olish: guruh → para → o'quvchilarni belgilash → saqlash.

Parallel yozishdan himoya 3 qatlamli:
  1) Para tanlanganda vaqtinchalik qulf (attendance_locks) — boshqa o'qituvchi shu paytda boshlay olmaydi.
  2) Bazada UNIQUE(group_id, att_date, para) + INSERT ... ON CONFLICT DO NOTHING — ikkinchi yozuv hech qachon tushmaydi.
  3) Tahrirlashda versiya tekshiruvi (optimistic lock) + SELECT ... FOR UPDATE.
"""
from datetime import date

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from ..config import PARA_COUNT, fmt_d, fmt_time, today
from ..notify import attendance_card, edit_request_kb, edit_request_text, notify_admins
from ..ui import (ALL_MENU, BTN_ATT, BTN_MY, GROUPS_PER_PAGE, Active, AdmAttCB, Att, ExistCB, GroupCB, MarkCB,
                  ParaCB, e, edit, groups_kb, is_admin, nav_row, short_name)

router = Router(name="attendance")

PER_PAGE = 40
MODE_TITLE = {"new": "🆕 Yangi davomat", "own": "✏️ Tahrirlash", "admin": "🛠 Admin tahriri",
              "req": "📨 O'zgartirish so'rovi (admin tasdig'iga)"}


async def cleanup(state: FSMContext, db, uid: int):
    """Tugallanmagan yangi davomatning qulfini bo'shatish va holatni tozalash."""
    data = await state.get_data()
    if data.get("mode") == "new" and data.get("gid"):
        await db.release_lock(data["gid"], date.fromisoformat(data["date"]), data["para"], uid)
    await state.clear()


# ------------------------------------------------------------------------- guruh tanlash
async def show_groups(target, db, page: int = 0, edit_cb: CallbackQuery | None = None):
    rows, total = await db.groups_page(page * GROUPS_PER_PAGE, GROUPS_PER_PAGE)
    if total == 0:
        text = "Hali guruhlar yuklanmagan. Admin guruhlar ro'yxatini (Excel/Word) botga yuborishi kerak."
        kb = None
    else:
        text = (f"🏫 <b>Guruhni tanlang</b> (jami {total} ta)\n"
                "Yoki guruh nomini yozing, masalan: <code>7-25</code>")
        kb = groups_kb(rows, "att", page, total)
    if edit_cb:
        await edit(edit_cb, text, kb)
    else:
        await target.answer(text, reply_markup=kb)


@router.message(Active(), F.text == BTN_ATT)
async def att_start(m: Message, state: FSMContext, db, db_user):
    await cleanup(state, db, db_user["tg_id"])
    await state.set_state(Att.group)
    await show_groups(m, db)


@router.callback_query(Active(), GroupCB.filter((F.ctx == "att") & (F.a == "page")))
async def att_page(cb: CallbackQuery, callback_data: GroupCB, state: FSMContext, db, db_user):
    await cleanup(state, db, db_user["tg_id"])
    await state.set_state(Att.group)
    await show_groups(cb.message, db, callback_data.p, edit_cb=cb)
    await cb.answer()


@router.message(Active(), Att.group, F.text, ~F.text.in_(ALL_MENU), ~F.text.startswith("/"))
async def att_search(m: Message, db):
    rows = await db.search_groups(m.text)
    if not rows:
        await m.answer(f"«{e(m.text)}» bo'yicha guruh topilmadi. Boshqacha yozib ko'ring (masalan: 7-25).")
        return
    await m.answer(f"🔎 Topildi: {len(rows)} ta guruh", reply_markup=groups_kb(rows, "att"))


# ------------------------------------------------------------------------- para tanlash
async def para_screen(db, gid: int, uid: int):
    g = await db.get_group(gid)
    if not g:
        return "Guruh topilmadi.", None
    d = today()
    st = await db.para_status(gid, d)
    locks = await db.active_locks(gid, d)
    lines = [f"🏫 <b>{e(g['name'])}</b> guruhi · {fmt_d(d)}", f"O'quvchilar: {g['n']} nafar\n"]
    kb = InlineKeyboardBuilder()
    for p in range(1, PARA_COUNT + 1):
        if p in st:
            r = st[p]
            who = "siz" if r["teacher_id"] == uid else e(r["teacher_name"])
            lines.append(f"✅ <b>{p}-para</b> — {who}, {fmt_time(r['created_at'])} · "
                         f"keldi {r['present_count']}/{r['total']}, kelmadi {r['absent_count']}")
            icon = "✅"
        elif p in locks and locks[p]["teacher_id"] != uid:
            lines.append(f"⏳ <b>{p}-para</b> — {e(locks[p]['full_name'])} hozir olmoqda")
            icon = "⏳"
        else:
            lines.append(f"⬜️ <b>{p}-para</b> — olinmagan")
            icon = "⬜️"
        kb.button(text=f"{icon} {p}-para", callback_data=ParaCB(gid=gid, para=p).pack())
    kb.adjust(3)
    from aiogram.types import InlineKeyboardButton as B
    kb.row(B(text="⬅️ Guruhlar", callback_data=GroupCB(ctx="att", a="page", p=0).pack()))
    lines.append("\nParani tanlang:")
    return "\n".join(lines), kb.as_markup()


@router.callback_query(Active(), GroupCB.filter((F.ctx == "att") & (F.a == "pick")))
async def att_pick_group(cb: CallbackQuery, callback_data: GroupCB, state: FSMContext, db, db_user):
    await cleanup(state, db, db_user["tg_id"])
    await state.set_state(Att.group)
    text, kb = await para_screen(db, callback_data.gid, db_user["tg_id"])
    await edit(cb, text, kb)
    await cb.answer()


@router.callback_query(Active(), ParaCB.filter())
async def att_pick_para(cb: CallbackQuery, callback_data: ParaCB, state: FSMContext, db, db_user):
    uid = db_user["tg_id"]
    await cleanup(state, db, uid)
    await state.set_state(Att.group)
    gid, para, d = callback_data.gid, callback_data.para, today()
    ex = await db.get_attendance(gid, d, para)
    if ex:
        names = await db.absent_names(ex["id"])
        text = attendance_card(ex, names)
        kb = InlineKeyboardBuilder()
        if ex["teacher_id"] == uid or is_admin(db_user):
            text = "ℹ️ Bu davomat allaqachon saqlangan.\n\n" + text
            kb.button(text="✏️ Tahrirlash", callback_data=ExistCB(a="edit", gid=gid, para=para).pack())
        else:
            text = (f"⚠️ Bu davomatni <b>{e(ex['teacher_name'])}</b> {fmt_time(ex['created_at'])} da olgan.\n"
                    "Uni faqat admin tasdig'i bilan o'zgartirish mumkin.\n\n" + text)
            kb.button(text="📨 O'zgartirish so'rovi", callback_data=ExistCB(a="req", gid=gid, para=para).pack())
        kb.button(text="⬅️ Ortga", callback_data=ExistCB(a="back", gid=gid, para=para).pack())
        kb.adjust(1)
        await edit(cb, text, kb.as_markup())
        await cb.answer()
        return
    holder = await db.acquire_lock(gid, d, para, uid)
    if holder:
        await cb.answer(f"⏳ {holder} hozir {para}-para davomatini olmoqda. Biroz kutib, qayta urinib ko'ring.",
                        show_alert=True)
        return
    await start_marking(cb, state, db, gid=gid, para=para, d=d, mode="new")


@router.callback_query(Active(), ExistCB.filter(F.a == "back"))
async def exist_back(cb: CallbackQuery, callback_data: ExistCB, state: FSMContext, db, db_user):
    await cleanup(state, db, db_user["tg_id"])
    await state.set_state(Att.group)
    text, kb = await para_screen(db, callback_data.gid, db_user["tg_id"])
    await edit(cb, text, kb)
    await cb.answer()


@router.callback_query(Active(), ExistCB.filter(F.a.in_({"edit", "req"})))
async def exist_action(cb: CallbackQuery, callback_data: ExistCB, state: FSMContext, db, db_user):
    uid = db_user["tg_id"]
    ex = await db.get_attendance(callback_data.gid, today(), callback_data.para)
    if not ex:
        await cb.answer("Davomat topilmadi (o'chirilgan bo'lishi mumkin).", show_alert=True)
        return
    if callback_data.a == "edit":
        if ex["teacher_id"] == uid and ex["att_date"] == today():
            mode = "own"
        elif is_admin(db_user):
            mode = "admin"
        else:
            await cb.answer("Bu davomatni tahrirlashga ruxsatingiz yo'q.", show_alert=True)
            return
    else:
        mode = "req"
    await start_marking(cb, state, db, gid=ex["group_id"], para=ex["para"], d=ex["att_date"], mode=mode,
                        aid=ex["id"], ver=ex["version"], absent=await db.absent_ids(ex["id"]))


# ------------------------------------------------------------------------- belgilash
def render_marking(data: dict):
    students = data["students"]
    absent = set(data["absent"])
    n = len(students)
    ab = sum(1 for sid, _ in students if sid in absent)
    page = data.get("page", 0)
    pages = max(1, -(-n // PER_PAGE))
    text = (f"<b>{e(data['gname'])}</b> · {data['para']}-para · {fmt_d(date.fromisoformat(data['date']))}\n"
            f"{MODE_TITLE[data['mode']]}\n"
            f"Jami: {n} · ✅ Keldi: {n - ab} · ❌ Kelmadi: {ab}\n\n"
            "Kelmagan o'quvchilarni bosing (✅ ↔ ❌):")
    kb = InlineKeyboardBuilder()
    for i, (sid, name) in enumerate(students[page * PER_PAGE:(page + 1) * PER_PAGE], page * PER_PAGE + 1):
        kb.button(text=f"{'❌' if sid in absent else '✅'} {i}. {short_name(name)}",
                  callback_data=MarkCB(a="t", sid=sid).pack())
    kb.adjust(1)
    nav_row(kb, page, pages, lambda p: MarkCB(a="pg", sid=p).pack())
    from aiogram.types import InlineKeyboardButton as B
    kb.row(B(text="✅ Hammasi keldi", callback_data=MarkCB(a="all").pack()),
           B(text="❌ Hammasi kelmadi", callback_data=MarkCB(a="none").pack()))
    save_text = "📨 So'rovni yuborish" if data["mode"] == "req" else "💾 Saqlash"
    kb.row(B(text=save_text, callback_data=MarkCB(a="save").pack()))
    kb.row(B(text="✖️ Bekor qilish", callback_data=MarkCB(a="cancel").pack()))
    return text, kb.as_markup()


async def start_marking(cb: CallbackQuery, state: FSMContext, db, *, gid: int, para: int, d: date, mode: str,
                        aid: int | None = None, ver: int | None = None, absent: list[int] | None = None,
                        origin: str = "att"):
    students = await db.students(gid)
    if not students:
        if mode == "new":
            await db.release_lock(gid, d, para, cb.from_user.id)
        await cb.answer("Bu guruhda faol o'quvchilar yo'q. Admin ro'yxatni yuklashi kerak.", show_alert=True)
        return
    g = await db.get_group(gid)
    data = {"gid": gid, "gname": g["name"], "para": para, "date": d.isoformat(), "mode": mode, "aid": aid,
            "ver": ver, "absent": list(absent or []), "students": [[s["id"], s["full_name"]] for s in students],
            "page": 0, "origin": origin}
    await state.set_state(Att.marking)
    await state.set_data(data)
    text, kb = render_marking(data)
    await edit(cb, text, kb)
    await cb.answer()


@router.callback_query(Active(), Att.marking, MarkCB.filter(F.a.in_({"t", "all", "none", "pg"})))
async def mark_change(cb: CallbackQuery, callback_data: MarkCB, state: FSMContext):
    data = await state.get_data()
    absent = set(data["absent"])
    if callback_data.a == "t":
        absent ^= {callback_data.sid}
    elif callback_data.a == "all":
        absent = set()
    elif callback_data.a == "none":
        absent = {sid for sid, _ in data["students"]}
    else:
        data["page"] = callback_data.sid
    data["absent"] = sorted(absent)
    await state.set_data(data)
    text, kb = render_marking(data)
    await edit(cb, text, kb)
    await cb.answer()


def _after_kb(data):
    kb = InlineKeyboardBuilder()
    if data.get("origin") == "adm" and data.get("aid"):
        kb.button(text="⬅️ Davomatga qaytish", callback_data=AdmAttCB(a="view", aid=data["aid"]).pack())
    else:
        kb.button(text="⬅️ Paralar", callback_data=GroupCB(ctx="att", a="pick", gid=data["gid"]).pack())
        kb.button(text="🏫 Boshqa guruh", callback_data=GroupCB(ctx="att", a="page", p=0).pack())
    kb.adjust(1)
    return kb.as_markup()


async def submit_request(cb: CallbackQuery, state: FSMContext, db, bot: Bot, uid: int, data: dict):
    rid = await db.create_edit_request(data["aid"], uid, data["absent"], data["ver"])
    await state.clear()
    await state.set_state(Att.group)
    await edit(cb, f"📨 O'zgartirish so'rovi #{rid} adminga yuborildi.\n"
                   "Tasdiqlangach sizga xabar beramiz.", _after_kb(data))
    req = await db.get_edit_request(rid)
    await notify_admins(bot, db, await edit_request_text(db, req), edit_request_kb(rid))


@router.callback_query(Active(), Att.marking, MarkCB.filter(F.a == "save"))
async def mark_save(cb: CallbackQuery, state: FSMContext, db, db_user, bot: Bot):
    data = await state.get_data()
    uid = db_user["tg_id"]
    d = date.fromisoformat(data["date"])
    mode = data["mode"]

    if mode == "new":
        ok, aid = await db.create_attendance(data["gid"], d, data["para"], uid, data["absent"])
        if ok:
            a = await db.get_attendance_by_id(aid)
            await state.clear()
            await state.set_state(Att.group)
            await edit(cb, "✅ <b>Davomat saqlandi!</b>\n\n" + attendance_card(a, await db.absent_names(aid)),
                       _after_kb(data))
            await cb.answer("Saqlandi")
            return
        # kimdir bizdan oldin saqlab ulgurdi — ma'lumotni yo'qotmaymiz, so'rovga aylantirishni taklif qilamiz
        ex = await db.get_attendance(data["gid"], d, data["para"])
        data.update(mode="req", aid=ex["id"], ver=ex["version"])
        await state.set_data(data)
        kb = InlineKeyboardBuilder()
        kb.button(text="📨 Belgilarimni so'rov sifatida yuborish",
                  callback_data=ExistCB(a="reqsaved", gid=data["gid"], para=data["para"]).pack())
        kb.button(text="⬅️ Ortga", callback_data=ExistCB(a="back", gid=data["gid"], para=data["para"]).pack())
        kb.adjust(1)
        await edit(cb, f"⚠️ Siz saqlashdan oldin <b>{e(ex['teacher_name'])}</b> bu davomatni saqlab qo'ydi "
                       f"({fmt_time(ex['created_at'])}).\n\n" + attendance_card(ex, await db.absent_names(ex["id"])),
                   kb.as_markup())
        await cb.answer()
        return

    if mode == "req":
        await submit_request(cb, state, db, bot, uid, data)
        await cb.answer("Yuborildi")
        return

    # own / admin — ruxsatni serverda qayta tekshiramiz
    a = await db.get_attendance_by_id(data["aid"])
    if not a:
        await state.clear()
        await edit(cb, "Davomat topilmadi (o'chirilgan).", _after_kb(data))
        return
    allowed = is_admin(db_user) if mode == "admin" else (a["teacher_id"] == uid and a["att_date"] == today())
    if not allowed:
        await cb.answer("Tahrirlashga ruxsat yo'q. O'zgartirish so'rovi yuboring.", show_alert=True)
        return
    res = await db.update_attendance(data["aid"], uid, data["absent"], data["ver"])
    if res == "conflict":
        await state.clear()
        await edit(cb, "⚠️ Siz tahrirlayotgan paytda davomat boshqa foydalanuvchi tomonidan o'zgartirildi.\n"
                       "Eng so'nggi holatni ko'rish uchun qaytadan oching.", _after_kb(data))
        await cb.answer()
        return
    a = await db.get_attendance_by_id(data["aid"])
    await state.clear()
    if data.get("origin") != "adm":
        await state.set_state(Att.group)
    await edit(cb, "✅ <b>O'zgarishlar saqlandi.</b>\n\n" + attendance_card(a, await db.absent_names(a["id"])),
               _after_kb(data))
    await cb.answer("Saqlandi")


@router.callback_query(Active(), ExistCB.filter(F.a == "reqsaved"))
async def exist_reqsaved(cb: CallbackQuery, state: FSMContext, db, db_user, bot: Bot):
    data = await state.get_data()
    if data.get("mode") != "req" or not data.get("aid"):
        await cb.answer("Ma'lumot eskirgan. Qaytadan boshlang.", show_alert=True)
        return
    await submit_request(cb, state, db, bot, db_user["tg_id"], data)
    await cb.answer("Yuborildi")


@router.callback_query(Active(), Att.marking, MarkCB.filter(F.a == "cancel"))
async def mark_cancel(cb: CallbackQuery, state: FSMContext, db, db_user):
    data = await state.get_data()
    await cleanup(state, db, db_user["tg_id"])
    if data.get("origin") == "adm" and data.get("aid"):
        await edit(cb, "Bekor qilindi.", _after_kb(data))
    else:
        await state.set_state(Att.group)
        text, kb = await para_screen(db, data["gid"], db_user["tg_id"])
        await edit(cb, text, kb)
    await cb.answer("Bekor qilindi")


@router.callback_query(Active(), MarkCB.filter())
async def mark_stale(cb: CallbackQuery):
    await cb.answer("Bu sessiya tugagan. «📝 Davomat olish» orqali qaytadan boshlang.", show_alert=True)


# ------------------------------------------------------------------------- mening davomatlarim
@router.message(Active(), F.text == BTN_MY)
async def my_attendance(m: Message, state: FSMContext, db, db_user):
    await cleanup(state, db, db_user["tg_id"])
    rows = await db.teacher_recent(db_user["tg_id"], 20)
    if not rows:
        await m.answer("Siz hali davomat olmagansiz.")
        return
    lines = ["📋 <b>Oxirgi davomatlaringiz</b>\n"]
    for r in rows:
        lines.append(f"{fmt_d(r['att_date'])} · <b>{e(r['group_name'])}</b> · {r['para']}-para · "
                     f"✅ {r['present_count']}/{r['total']} · ❌ {r['absent_count']}")
    await m.answer("\n".join(lines))
