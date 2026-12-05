"""Admin paneli: o'qituvchilar, so'rovlar, bugungi holat, guruhlar, import, hisobot, audit."""
import asyncio
import re
from datetime import date, timedelta

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import BufferedInputFile, CallbackQuery, InlineKeyboardButton as B, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from aiogram.filters import StateFilter

from ..config import ADMIN_IDS, PARA_COUNT, fmt_d, fmt_dt, fmt_time, now, today
from ..importer import ImportErrorUser, ParsedGroup, parse_file
from ..notify import attendance_card, edit_request_kb, edit_request_text, safe_send
from ..reports import build_audit, build_day_matrix, build_report
from ..ui import (ALL_MENU, BTN_AUDIT, BTN_GROUPS, BTN_IMPORT, BTN_REPORT, BTN_REQUESTS, BTN_TEACHERS, BTN_TODAY,
                  GROUPS_PER_PAGE, STATUS_ICON, STATUS_TEXT, AdmAttCB, AdmGroupCB, AdmGroups, Admin, Att, AuditCB,
                  GroupCB, ImportCB, Imp, RegCB, Rep, ReportCB, ReqCB, TeacherCB, TodayCB, chunks, e, edit, groups_kb,
                  main_menu, nav_row, short_name)
from .attendance import cleanup, start_marking

router = Router(name="admin")
router.message.filter(Admin())
router.callback_query.filter(Admin())

TEACHERS_PER_PAGE = 15
STUDENTS_PER_PAGE = 30

ACTION_LABEL = {
    "user.register": "Ro'yxatdan o'tish so'rovi", "user.activate": "O'qituvchi faollashtirildi",
    "user.reject": "So'rov rad etildi", "user.block": "O'qituvchi bloklandi",
    "user.admin_bootstrap": "Admin qo'shildi (ADMIN_IDS)", "attendance.create": "Davomat saqlandi",
    "attendance.update": "Davomat tahrirlandi", "attendance.delete": "Davomat o'chirildi",
    "edit_request.create": "O'zgartirish so'rovi", "edit_request.approve": "So'rov tasdiqlandi (qo'llandi)",
    "edit_request.reject": "So'rov rad etildi", "import": "Import", "student.deactivate": "O'quvchi chiqarildi",
    "student.activate": "O'quvchi qaytarildi", "group.archive": "Guruh arxivlandi",
    "group.activate": "Guruh faollashtirildi",
}


# =============================================================================== ro'yxatdan o'tish
@router.callback_query(RegCB.filter())
async def reg_decide(cb: CallbackQuery, callback_data: RegCB, db, db_user, bot: Bot):
    status = "active" if callback_data.a == "ok" else "rejected"
    row, cur = await db.decide_user(callback_data.uid, status, db_user["tg_id"], only_from=("pending",))
    if row is None:
        st = STATUS_TEXT.get(cur["status"], "—") if cur else "topilmadi"
        await cb.answer(f"Bu so'rov allaqachon ko'rib chiqilgan (holat: {st}).", show_alert=True)
        await cb.message.edit_reply_markup(reply_markup=None)
        return
    mark = "✅ Tasdiqlandi" if status == "active" else "❌ Rad etildi"
    await edit(cb, f"{cb.message.html_text}\n\n<b>{mark}</b> — {e(db_user['full_name'])}")
    if status == "active":
        await safe_send(bot, row["tg_id"], "🎉 Ro'yxatdan o'tishingiz tasdiqlandi! Endi davomat olishingiz mumkin.",
                        main_menu(row))
    else:
        await safe_send(bot, row["tg_id"], "Ro'yxatdan o'tish so'rovingiz rad etildi. "
                                           "Xato bo'lsa, /start orqali qayta yuborishingiz mumkin.")
    await cb.answer(mark)


# =============================================================================== o'qituvchilar
async def teachers_view(db, page: int):
    rows, total = await db.list_users(page * TEACHERS_PER_PAGE, TEACHERS_PER_PAGE)
    counts = await db.user_counts()
    text = (f"👨‍🏫 <b>O'qituvchilar</b>\n"
            f"🟢 Faol: {counts.get('active', 0)} · 🟡 Kutilmoqda: {counts.get('pending', 0)} · "
            f"🔴 Bloklangan: {counts.get('blocked', 0)} · ⚪️ Rad etilgan: {counts.get('rejected', 0)}\n\n"
            "Batafsil ko'rish uchun tanlang:")
    kb = InlineKeyboardBuilder()
    for u in rows:
        admin = " 👑" if u["role"] == "admin" else ""
        kb.button(text=f"{STATUS_ICON.get(u['status'], '')} {u['full_name']}{admin} · {u['att_count']}",
                  callback_data=TeacherCB(a="view", uid=u["tg_id"], p=page).pack())
    kb.adjust(1)
    nav_row(kb, page, max(1, -(-total // TEACHERS_PER_PAGE)), lambda p: TeacherCB(a="list", p=p).pack())
    return text, kb.as_markup()


@router.message(F.text == BTN_TEACHERS)
async def teachers(m: Message, state: FSMContext, db, db_user):
    await cleanup(state, db, db_user["tg_id"])
    text, kb = await teachers_view(db, 0)
    await m.answer(text, reply_markup=kb)


@router.callback_query(TeacherCB.filter(F.a == "list"))
async def teachers_page(cb: CallbackQuery, callback_data: TeacherCB, db):
    text, kb = await teachers_view(db, callback_data.p)
    await edit(cb, text, kb)
    await cb.answer()


async def teacher_card(db, uid: int, page: int):
    u = await db.get_user(uid)
    if not u:
        return "Foydalanuvchi topilmadi.", None
    s = await db.user_stats(uid, today())
    uname = f"@{e(u['tg_username'])}" if u["tg_username"] else "—"
    text = (f"👤 <b>{e(u['full_name'])}</b>\n"
            f"Holat: {STATUS_ICON.get(u['status'], '')} {STATUS_TEXT.get(u['status'], u['status'])}\n"
            f"Rol: {'Administrator' if u['role'] == 'admin' else 'O‘qituvchi'}\n"
            f"Telegram ID: <code>{u['tg_id']}</code> · {uname}\n"
            f"Ro'yxatdan o'tgan: {fmt_dt(u['created_at'])}\n"
            f"Oxirgi faollik: {fmt_dt(u['last_seen'])}\n\n"
            f"📊 Davomatlar: jami <b>{s['total']}</b> · bugun {s['today']} · 7 kunda {s['week']}\n"
            f"Oxirgi davomat: {fmt_dt(s['last_att'])}")
    kb = InlineKeyboardBuilder()
    protected = u["tg_id"] in ADMIN_IDS
    if u["status"] == "pending":
        kb.button(text="✅ Tasdiqlash", callback_data=RegCB(a="ok", uid=uid).pack())
        kb.button(text="❌ Rad etish", callback_data=RegCB(a="no", uid=uid).pack())
    elif u["status"] == "active" and not protected:
        kb.button(text="🚫 Bloklash", callback_data=TeacherCB(a="block", uid=uid, p=page).pack())
    elif u["status"] in ("blocked", "rejected"):
        kb.button(text="✅ Faollashtirish", callback_data=TeacherCB(a="act", uid=uid, p=page).pack())
    kb.button(text="📜 Faoliyati", callback_data=TeacherCB(a="acts", uid=uid, p=page).pack())
    kb.button(text="⬅️ Ro'yxat", callback_data=TeacherCB(a="list", p=page).pack())
    kb.adjust(2, 1, 1)
    return text, kb.as_markup()


@router.callback_query(TeacherCB.filter(F.a == "view"))
async def teacher_view(cb: CallbackQuery, callback_data: TeacherCB, db):
    text, kb = await teacher_card(db, callback_data.uid, callback_data.p)
    await edit(cb, text, kb)
    await cb.answer()


@router.callback_query(TeacherCB.filter(F.a.in_({"block", "act"})))
async def teacher_status(cb: CallbackQuery, callback_data: TeacherCB, db, db_user, bot: Bot):
    if callback_data.uid in ADMIN_IDS or callback_data.uid == db_user["tg_id"]:
        await cb.answer("Bu foydalanuvchini bloklab bo'lmaydi.", show_alert=True)
        return
    if callback_data.a == "block":
        row, _ = await db.decide_user(callback_data.uid, "blocked", db_user["tg_id"], only_from=("active",))
        msg = "🚫 Hisobingiz administrator tomonidan bloklandi."
    else:
        row, _ = await db.decide_user(callback_data.uid, "active", db_user["tg_id"],
                                      only_from=("blocked", "rejected", "pending"))
        msg = "✅ Hisobingiz faollashtirildi. /start bosing."
    if row:
        await safe_send(bot, row["tg_id"], msg, main_menu(row) if row["status"] == "active" else None)
    text, kb = await teacher_card(db, callback_data.uid, callback_data.p)
    await edit(cb, text, kb)
    await cb.answer("Bajarildi" if row else "Holat allaqachon o'zgargan")


@router.callback_query(TeacherCB.filter(F.a == "acts"))
async def teacher_acts(cb: CallbackQuery, callback_data: TeacherCB, db):
    u = await db.get_user(callback_data.uid)
    atts = await db.teacher_recent(callback_data.uid, 15)
    logs = await db.user_audit(callback_data.uid, 10)
    lines = [f"📜 <b>{e(u['full_name'])}</b> faoliyati\n", "<b>Oxirgi davomatlar:</b>"]
    lines += [f"{fmt_d(a['att_date'])} · {e(a['group_name'])} · {a['para']}-para · "
              f"✅{a['present_count']}/{a['total']} ❌{a['absent_count']}" for a in atts] or ["—"]
    lines.append("\n<b>Oxirgi amallar:</b>")
    lines += [f"{fmt_dt(l['created_at'])} · {ACTION_LABEL.get(l['action'], l['action'])}" for l in logs] or ["—"]
    kb = InlineKeyboardBuilder()
    kb.button(text="⬅️ Ortga", callback_data=TeacherCB(a="view", uid=callback_data.uid, p=callback_data.p).pack())
    await edit(cb, "\n".join(lines)[:4000], kb.as_markup())
    await cb.answer()


# =============================================================================== so'rovlar
@router.message(F.text == BTN_REQUESTS)
async def requests(m: Message, state: FSMContext, db, db_user):
    await cleanup(state, db, db_user["tg_id"])
    users = await db.pending_users()
    reqs = await db.pending_edit_requests()
    if not users and not reqs:
        await m.answer("✅ Kutilayotgan so'rovlar yo'q.")
        return
    await m.answer(f"⏳ Ro'yxatdan o'tish so'rovlari: <b>{len(users)}</b>\n"
                   f"✏️ Davomatni o'zgartirish so'rovlari: <b>{len(reqs)}</b>")
    for u in users[:20]:
        kb = InlineKeyboardBuilder()
        kb.button(text="✅ Tasdiqlash", callback_data=RegCB(a="ok", uid=u["tg_id"]).pack())
        kb.button(text="❌ Rad etish", callback_data=RegCB(a="no", uid=u["tg_id"]).pack())
        uname = f" · @{e(u['tg_username'])}" if u["tg_username"] else ""
        await m.answer(f"🆕 <b>{e(u['full_name'])}</b>\nID: <code>{u['tg_id']}</code>{uname}\n"
                       f"Yuborilgan: {fmt_dt(u['created_at'])}", reply_markup=kb.as_markup())
    for r in reqs[:20]:
        full = await db.get_edit_request(r["id"])
        await m.answer(await edit_request_text(db, full), reply_markup=edit_request_kb(r["id"]))
    if len(users) > 20 or len(reqs) > 20:
        await m.answer("Qolganlarini ko'rish uchun yuqoridagilarni ko'rib chiqib, tugmani qayta bosing.")


@router.callback_query(ReqCB.filter(F.a.in_({"ok", "no"})))
async def request_decide(cb: CallbackQuery, callback_data: ReqCB, db, db_user, bot: Bot):
    approve = callback_data.a == "ok"
    res, req, changed = await db.decide_edit_request(callback_data.rid, db_user["tg_id"], approve)
    if res == "notfound":
        await cb.answer("So'rov topilmadi.", show_alert=True)
        return
    if res == "decided":
        await cb.answer("Bu so'rov allaqachon ko'rib chiqilgan.", show_alert=True)
        await cb.message.edit_reply_markup(reply_markup=None)
        return
    a = await db.get_attendance_by_id(req["attendance_id"])
    if approve and res != "ok":
        await edit(cb, f"{cb.message.html_text}\n\n⚠️ Qo'llab bo'lmadi: davomat o'chirilgan.")
        await cb.answer()
        return
    mark = "✅ Tasdiqlandi va qo'llandi" if approve else "❌ Rad etildi"
    note = "\n(Diqqat: so'rovdan keyin davomat o'zgargan edi — so'rovdagi holat qo'llandi.)" if changed else ""
    await edit(cb, f"{cb.message.html_text}\n\n<b>{mark}</b> — {e(db_user['full_name'])}{note}")
    if a:
        where = f"{e(a['group_name'])} · {a['para']}-para · {fmt_d(a['att_date'])}"
        if approve:
            card = attendance_card(a, await db.absent_names(a["id"]))
            await safe_send(bot, req["requester_id"], f"✅ O'zgartirish so'rovingiz tasdiqlandi ({where}).\n\n{card}")
            if a["teacher_id"] != req["requester_id"]:
                await safe_send(bot, a["teacher_id"],
                                f"ℹ️ Siz olgan davomat admin tasdig'i bilan o'zgartirildi ({where}).\n\n{card}")
        else:
            await safe_send(bot, req["requester_id"], f"❌ O'zgartirish so'rovingiz rad etildi ({where}).")
    await cb.answer(mark)


# =============================================================================== bugungi holat
async def today_view(db):
    d = today()
    rows = await db.day_overview(d)
    if not rows:
        return "Hali guruhlar yuklanmagan.", None
    total = len(rows)
    none_ = [r for r in rows if not r["paras"]]
    per_para = {p: sum(1 for r in rows if p in r["paras"]) for p in range(1, PARA_COUNT + 1)}
    present = sum(r["present"] for r in rows)
    absent = sum(r["absent"] for r in rows)
    teachers = len({a["teacher_id"] for a in await db.report_attendance(d, d)})
    lines = [f"📊 <b>Bugungi holat</b> · {fmt_d(d)} · {now().strftime('%H:%M')}",
             f"Faol guruhlar: <b>{total}</b>",
             f"Kamida 1 para davomati olingan: <b>{total - len(none_)}</b>",
             f"❗ Umuman olinmagan: <b>{len(none_)}</b>",
             f"Davomat olgan o'qituvchilar: <b>{teachers}</b>",
             f"Belgilar: ✅ keldi {present} · ❌ kelmadi {absent}\n",
             "<b>Paralar bo'yicha (olingan / jami guruh):</b>"]
    lines += [f"{p}-para: {per_para[p]}/{total}" for p in per_para]
    kb = InlineKeyboardBuilder()
    kb.button(text=f"❗ Umuman olinmagan guruhlar ({len(none_)})", callback_data=TodayCB(a="miss", para=0).pack())
    for p in per_para:
        kb.button(text=f"{p}-para: olinmagan {total - per_para[p]}", callback_data=TodayCB(a="miss", para=p).pack())
    kb.button(text="📄 Batafsil jadval (Excel)", callback_data=TodayCB(a="xlsx").pack())
    kb.button(text="🔄 Yangilash", callback_data=TodayCB(a="refresh").pack())
    kb.adjust(1, *([2] * ((PARA_COUNT + 1) // 2)), 1, 1)
    return "\n".join(lines), kb.as_markup()


@router.message(F.text == BTN_TODAY)
async def today_msg(m: Message, state: FSMContext, db, db_user):
    await cleanup(state, db, db_user["tg_id"])
    text, kb = await today_view(db)
    await m.answer(text, reply_markup=kb)


@router.callback_query(TodayCB.filter(F.a == "refresh"))
async def today_refresh(cb: CallbackQuery, db):
    text, kb = await today_view(db)
    await edit(cb, text, kb)
    await cb.answer("Yangilandi")


@router.callback_query(TodayCB.filter(F.a == "miss"))
async def today_missing(cb: CallbackQuery, callback_data: TodayCB, db):
    rows = await db.day_overview(today())
    p = callback_data.para
    miss = [r for r in rows if (not r["paras"] if p == 0 else p not in r["paras"])]
    title = "umuman davomat olinmagan" if p == 0 else f"{p}-para davomati olinmagan"
    if not miss:
        await cb.answer(f"Hamma guruhlarda {'kamida 1 para' if p == 0 else f'{p}-para'} davomati olingan ✅",
                        show_alert=True)
        return
    lines = [f"❗ <b>Bugun {title} guruhlar ({len(miss)}):</b>\n"]
    lines += [f"• {e(r['name'])} ({r['n']} o'quvchi)" + ("" if p == 0 or not r["paras"] else
              f" — olingan: {', '.join(map(str, r['paras']))}") for r in miss]
    for part in chunks(lines):
        await cb.message.answer(part)
    await cb.answer()


@router.callback_query(TodayCB.filter(F.a == "xlsx"))
async def today_xlsx(cb: CallbackQuery, db):
    await cb.answer("Tayyorlanmoqda…")
    d = today()
    data = await build_day_matrix(db, d)
    await cb.message.answer_document(BufferedInputFile(data, f"davomat_{d.isoformat()}.xlsx"),
                                     caption=f"{fmt_d(d)} — guruhlar × paralar jadvali")


# =============================================================================== guruhlar
async def adm_groups_view(db, page: int):
    rows, total = await db.groups_page(page * GROUPS_PER_PAGE, GROUPS_PER_PAGE, active_only=False)
    if total == 0:
        return "Hali guruhlar yo'q. «📥 Import» orqali Excel/Word fayl yuboring.", None
    active = await db.group_count()
    text = (f"🏫 <b>Guruhlar</b>: {total} ta (faol {active}, 🗄 arxiv {total - active})\n"
            "Tanlang yoki nomini yozib qidiring:")
    return text, groups_kb(rows, "adm", page, total)


@router.message(F.text == BTN_GROUPS)
async def adm_groups(m: Message, state: FSMContext, db, db_user):
    await cleanup(state, db, db_user["tg_id"])
    await state.set_state(AdmGroups.browsing)
    text, kb = await adm_groups_view(db, 0)
    await m.answer(text, reply_markup=kb)


@router.callback_query(GroupCB.filter((F.ctx == "adm") & (F.a == "page")))
async def adm_groups_page(cb: CallbackQuery, callback_data: GroupCB, state: FSMContext, db):
    await state.set_state(AdmGroups.browsing)
    text, kb = await adm_groups_view(db, callback_data.p)
    await edit(cb, text, kb)
    await cb.answer()


@router.message(AdmGroups.browsing, F.text, ~F.text.in_(ALL_MENU), ~F.text.startswith("/"))
async def adm_groups_search(m: Message, db):
    rows = await db.search_groups(m.text, active_only=False)
    if not rows:
        await m.answer("Guruh topilmadi.")
        return
    await m.answer(f"🔎 Topildi: {len(rows)}", reply_markup=groups_kb(rows, "adm"))


async def adm_group_card(db, gid: int):
    g = await db.get_group(gid)
    if not g:
        return "Guruh topilmadi.", None
    d = today()
    st = await db.para_status(gid, d)
    lines = [f"🏫 <b>{e(g['name'])}</b>" + (f" · {g['course']}-kurs" if g["course"] else ""),
             f"Holat: {'faol' if g['is_active'] else '🗄 arxivlangan'}",
             f"Faol o'quvchilar: {g['n']}\n",
             f"<b>Bugun ({fmt_d(d)}):</b>"]
    for p in range(1, PARA_COUNT + 1):
        r = st.get(p)
        lines.append(f"✅ {p}-para — {e(r['teacher_name'])} ({fmt_time(r['created_at'])}) · "
                     f"keldi {r['present_count']}/{r['total']}, kelmadi {r['absent_count']}"
                     if r else f"⬜️ {p}-para — olinmagan")
    kb = InlineKeyboardBuilder()
    kb.button(text="👥 O'quvchilar", callback_data=AdmGroupCB(a="st", gid=gid).pack())
    kb.button(text="📅 Davomatlar tarixi", callback_data=AdmGroupCB(a="hist", gid=gid).pack())
    kb.button(text="📝 Davomat olish", callback_data=GroupCB(ctx="att", a="pick", gid=gid).pack())
    kb.button(text="🗄 Arxivlash" if g["is_active"] else "♻️ Faollashtirish",
              callback_data=AdmGroupCB(a="arch" if g["is_active"] else "unarch", gid=gid).pack())
    kb.button(text="⬅️ Guruhlar", callback_data=GroupCB(ctx="adm", a="page", p=0).pack())
    kb.adjust(2, 2, 1)
    return "\n".join(lines), kb.as_markup()


@router.callback_query(GroupCB.filter((F.ctx == "adm") & (F.a == "pick")))
async def adm_group_pick(cb: CallbackQuery, callback_data: GroupCB, db):
    text, kb = await adm_group_card(db, callback_data.gid)
    await edit(cb, text, kb)
    await cb.answer()


@router.callback_query(AdmGroupCB.filter(F.a == "view"))
async def adm_group_view(cb: CallbackQuery, callback_data: AdmGroupCB, db):
    text, kb = await adm_group_card(db, callback_data.gid)
    await edit(cb, text, kb)
    await cb.answer()


@router.callback_query(AdmGroupCB.filter(F.a.in_({"arch", "unarch"})))
async def adm_group_arch(cb: CallbackQuery, callback_data: AdmGroupCB, db, db_user):
    await db.set_group_active(callback_data.gid, callback_data.a == "unarch", db_user["tg_id"])
    text, kb = await adm_group_card(db, callback_data.gid)
    await edit(cb, text, kb)
    await cb.answer("Bajarildi")


async def adm_students_view(db, gid: int, page: int):
    g = await db.get_group(gid)
    studs = await db.students(gid, active_only=False)
    pages = max(1, -(-len(studs) // STUDENTS_PER_PAGE))
    page = min(page, pages - 1)
    text = (f"👥 <b>{e(g['name'])}</b> o'quvchilari: {len(studs)} (faol {g['n']})\n\n"
            "Xato qo'shilgan o'quvchini bosib davomatdan <b>chiqarishingiz</b> (✖️) yoki "
            "qaytarishingiz (♻️) mumkin. Har bir amal audit jurnaliga yoziladi.")
    kb = InlineKeyboardBuilder()
    for i, s in enumerate(studs[page * STUDENTS_PER_PAGE:(page + 1) * STUDENTS_PER_PAGE],
                          page * STUDENTS_PER_PAGE + 1):
        icon = "✖️" if s["is_active"] else "♻️ (chiqarilgan)"
        kb.button(text=f"{i}. {short_name(s['full_name'])} {icon}",
                  callback_data=AdmGroupCB(a="sttog", gid=gid, sid=s["id"], p=page).pack())
    kb.adjust(1)
    nav_row(kb, page, pages, lambda p: AdmGroupCB(a="st", gid=gid, p=p).pack())
    kb.row(B(text="⬅️ Guruh", callback_data=AdmGroupCB(a="view", gid=gid).pack()))
    return text, kb.as_markup()


@router.callback_query(AdmGroupCB.filter(F.a == "st"))
async def adm_students(cb: CallbackQuery, callback_data: AdmGroupCB, db):
    text, kb = await adm_students_view(db, callback_data.gid, callback_data.p)
    await edit(cb, text, kb)
    await cb.answer()


@router.callback_query(AdmGroupCB.filter(F.a == "sttog"))
async def adm_student_toggle(cb: CallbackQuery, callback_data: AdmGroupCB, db, db_user):
    studs = {s["id"]: s for s in await db.students(callback_data.gid, active_only=False)}
    s = studs.get(callback_data.sid)
    if not s:
        await cb.answer("O'quvchi topilmadi.", show_alert=True)
        return
    await db.set_student_active(s["id"], not s["is_active"], db_user["tg_id"])
    text, kb = await adm_students_view(db, callback_data.gid, callback_data.p)
    await edit(cb, text, kb)
    await cb.answer(("Qaytarildi: " if not s["is_active"] else "Chiqarildi: ") + s["full_name"])


@router.callback_query(AdmGroupCB.filter(F.a == "hist"))
async def adm_group_hist(cb: CallbackQuery, callback_data: AdmGroupCB, db):
    rows = await db.group_history(callback_data.gid, 30)
    g = await db.get_group(callback_data.gid)
    kb = InlineKeyboardBuilder()
    for a in rows:
        kb.button(text=f"{fmt_d(a['att_date'])} · {a['para']}-para · ✅{a['present_count']}/{a['total']} · "
                       f"{short_name(a['teacher_name'])}",
                  callback_data=AdmAttCB(a="view", aid=a["id"]).pack())
    kb.adjust(1)
    kb.row(B(text="⬅️ Guruh", callback_data=AdmGroupCB(a="view", gid=callback_data.gid).pack()))
    text = (f"📅 <b>{e(g['name'])}</b> — oxirgi davomatlar ({len(rows)})\nKo'rish/tahrirlash uchun tanlang:"
            if rows else f"📅 <b>{e(g['name'])}</b> — hali davomat olinmagan.")
    await edit(cb, text, kb.as_markup())
    await cb.answer()


# =============================================================================== davomatni ko'rish / tuzatish
@router.callback_query(AdmAttCB.filter(F.a == "view"))
async def adm_att_view(cb: CallbackQuery, callback_data: AdmAttCB, state: FSMContext, db, db_user):
    await cleanup(state, db, db_user["tg_id"])
    a = await db.get_attendance_by_id(callback_data.aid)
    if not a:
        await edit(cb, "Davomat topilmadi (o'chirilgan).")
        await cb.answer()
        return
    text = attendance_card(a, await db.absent_names(a["id"])) + f"\nO'qituvchi ID: <code>{a['teacher_id']}</code>"
    kb = InlineKeyboardBuilder()
    kb.button(text="✏️ Tahrirlash", callback_data=AdmAttCB(a="edit", aid=a["id"]).pack())
    kb.button(text="🗑 O'chirish", callback_data=AdmAttCB(a="del", aid=a["id"]).pack())
    kb.button(text="⬅️ Tarix", callback_data=AdmGroupCB(a="hist", gid=a["group_id"]).pack())
    kb.adjust(2, 1)
    await edit(cb, text, kb.as_markup())
    await cb.answer()


@router.callback_query(AdmAttCB.filter(F.a == "edit"))
async def adm_att_edit(cb: CallbackQuery, callback_data: AdmAttCB, state: FSMContext, db):
    a = await db.get_attendance_by_id(callback_data.aid)
    if not a:
        await cb.answer("Davomat topilmadi.", show_alert=True)
        return
    await start_marking(cb, state, db, gid=a["group_id"], para=a["para"], d=a["att_date"], mode="admin",
                        aid=a["id"], ver=a["version"], absent=await db.absent_ids(a["id"]), origin="adm")


@router.callback_query(AdmAttCB.filter(F.a == "del"))
async def adm_att_del(cb: CallbackQuery, callback_data: AdmAttCB, db):
    a = await db.get_attendance_by_id(callback_data.aid)
    if not a:
        await cb.answer("Davomat topilmadi.", show_alert=True)
        return
    kb = InlineKeyboardBuilder()
    kb.button(text="🗑 Ha, o'chirish", callback_data=AdmAttCB(a="delok", aid=a["id"]).pack())
    kb.button(text="⬅️ Yo'q", callback_data=AdmAttCB(a="view", aid=a["id"]).pack())
    await edit(cb, f"⚠️ <b>{e(a['group_name'])}</b> · {a['para']}-para · {fmt_d(a['att_date'])} davomati "
                   f"({e(a['teacher_name'])}) o'chirilsinmi?\nBu amal audit jurnaliga yoziladi.", kb.as_markup())
    await cb.answer()


@router.callback_query(AdmAttCB.filter(F.a == "delok"))
async def adm_att_delok(cb: CallbackQuery, callback_data: AdmAttCB, db, db_user, bot: Bot):
    a = await db.get_attendance_by_id(callback_data.aid)
    cur = await db.delete_attendance(callback_data.aid, db_user["tg_id"])
    if not cur:
        await cb.answer("Allaqachon o'chirilgan.", show_alert=True)
        return
    kb = InlineKeyboardBuilder()
    kb.button(text="⬅️ Guruh", callback_data=AdmGroupCB(a="view", gid=cur["group_id"]).pack())
    await edit(cb, "🗑 Davomat o'chirildi.", kb.as_markup())
    if a and a["teacher_id"] != db_user["tg_id"]:
        await safe_send(bot, a["teacher_id"], f"ℹ️ Siz olgan davomat admin tomonidan o'chirildi: "
                                              f"{e(a['group_name'])} · {a['para']}-para · {fmt_d(a['att_date'])}.")
    await cb.answer("O'chirildi")


# =============================================================================== import
IMPORT_HELP = (
    "📥 <b>Guruhlar va o'quvchilarni yuklash</b>\n\n"
    "Faylni shu chatga yuboring. Qabul qilinadi: <b>.xlsx, .xls, .csv, .docx, .doc</b> yoki bir nechta faylni "
    "<b>.zip</b> qilib.\n\n"
    "Bot o'zi aniqlaydi:\n"
    "• <b>Guruh ustuni bor jadval</b>: <code>Guruh | F.I.Sh.</code> — bitta faylda barcha guruhlar;\n"
    "• <b>Har bir varaq — bitta guruh</b> (varaq nomi <code>7-25</code>);\n"
    "• <b>Bitta varaqda bo'limlar</b>: <code>7-25-guruh</code> sarlavhasi, ostida ro'yxat;\n"
    "• <b>Guruh jurnali</b> (.doc/.docx) — «7-25-GURUHNING» va F.I.SH. jadvali.\n\n"
    "Saqlashdan oldin natijani ko'rsatadi. Mavjud guruhlarga faqat yangi o'quvchilar qo'shiladi, "
    "takrorlar qo'shilmaydi, eski davomatlar o'zgarmaydi."
)


@router.message(F.text == BTN_IMPORT)
async def import_help(m: Message, state: FSMContext, db, db_user):
    await cleanup(state, db, db_user["tg_id"])
    await m.answer(IMPORT_HELP)


@router.message(F.document, ~StateFilter(Att.marking))
async def import_file(m: Message, state: FSMContext, db, db_user, bot: Bot):
    doc = m.document
    fname = doc.file_name or "fayl"
    if doc.file_size and doc.file_size > 20 * 1024 * 1024:
        await m.answer("Fayl juda katta (Telegram bot 20 MB gacha yuklay oladi). Bo'lib yuboring.")
        return
    await cleanup(state, db, db_user["tg_id"])
    wait = await m.answer("⏳ Fayl o'qilmoqda…")
    try:
        buf = await bot.download(doc)
        res = await asyncio.to_thread(parse_file, buf.read(), fname)
    except ImportErrorUser as ex:
        await wait.edit_text(f"❌ {e(str(ex))}")
        return
    except Exception as ex:  # noqa: BLE001
        await wait.edit_text(f"❌ Faylni o'qishda xato: {e(ex.__class__.__name__)}. Fayl to'g'ri formatdami?")
        return
    groups = list(res.groups.values())
    if not groups:
        warn = ("\n\n" + "\n".join(e(w) for w in res.warnings[:5])) if res.warnings else ""
        await wait.edit_text("⚠️ Fayldan guruh va o'quvchilar topilmadi.\n\n" + IMPORT_HELP + warn)
        return
    preview = await db.preview_import(groups)
    new_groups = sum(1 for p in preview if not p["exists"])
    new_students = sum(p["new"] for p in preview)
    lines = [f"📄 <b>{e(fname)}</b>" + (f" ({res.files} ta fayl)" if res.files > 1 else ""),
             f"Topildi: <b>{len(groups)}</b> guruh, <b>{res.total_students}</b> o'quvchi",
             f"Qo'shiladi: <b>{new_groups}</b> yangi guruh, <b>{new_students}</b> yangi o'quvchi\n"]
    for p in sorted(preview, key=lambda x: x["name"])[:60]:
        tag = "🆕 yangi guruh" if not p["exists"] else (f"mavjud, +{p['new']} yangi" if p["new"] else "mavjud, o'zgarishsiz")
        lines.append(f"• <b>{e(p['name'])}</b> — {p['total']} o'quvchi ({tag})")
    if len(preview) > 60:
        lines.append(f"… va yana {len(preview) - 60} ta guruh")
    if res.warnings:
        lines.append(f"\n⚠️ Ogohlantirishlar ({len(res.warnings)}):")
        lines += [f"– {e(w)}" for w in res.warnings[:5]]
    lines.append("\nSaqlaymizmi?")
    await state.set_state(Imp.confirm)
    await state.set_data({"fname": fname, "groups": [
        {"name": g.name, "course": g.course, "students": g.students} for g in groups]})
    kb = InlineKeyboardBuilder()
    kb.button(text="✅ Saqlash", callback_data=ImportCB(a="ok").pack())
    kb.button(text="❌ Bekor qilish", callback_data=ImportCB(a="no").pack())
    await wait.edit_text("\n".join(lines)[:4000], reply_markup=kb.as_markup())


@router.callback_query(Imp.confirm, ImportCB.filter())
async def import_confirm(cb: CallbackQuery, callback_data: ImportCB, state: FSMContext, db, db_user):
    data = await state.get_data()
    await state.clear()
    if callback_data.a == "no":
        await edit(cb, "Import bekor qilindi.")
        await cb.answer()
        return
    groups = [ParsedGroup(name=g["name"], course=g["course"], students=g["students"]) for g in data["groups"]]
    st = await db.import_groups(groups, db_user["tg_id"], data["fname"])
    await edit(cb, "✅ <b>Import yakunlandi</b>\n\n"
                   f"Yangi guruhlar: {st['groups_new']}\nMavjud guruhlar: {st['groups_existing']}\n"
                   f"Yangi o'quvchilar: {st['students_new']}\n"
                   f"Ismi to'liqroq qilib yangilangan: {st['students_updated']}\n"
                   f"Avvaldan bor (o'zgarishsiz): {st['students_same']}\n\n"
                   f"Jami faol guruhlar: {await db.group_count()}")
    await cb.answer("Saqlandi")


@router.callback_query(ImportCB.filter())
async def import_stale(cb: CallbackQuery):
    await cb.answer("Bu import eskirgan. Faylni qaytadan yuboring.", show_alert=True)


# =============================================================================== hisobot
def period_range(p: str):
    d = today()
    if p == "today":
        return d, d
    if p == "yday":
        return d - timedelta(days=1), d - timedelta(days=1)
    if p == "week":
        return d - timedelta(days=d.weekday()), d
    if p == "month":
        return d.replace(day=1), d
    if p == "pmonth":
        last = d.replace(day=1) - timedelta(days=1)
        return last.replace(day=1), last
    return None


@router.message(F.text == BTN_REPORT)
async def report_menu(m: Message, state: FSMContext, db, db_user):
    await cleanup(state, db, db_user["tg_id"])
    kb = InlineKeyboardBuilder()
    for p, t in (("today", "Bugun"), ("yday", "Kecha"), ("week", "Shu hafta"), ("month", "Shu oy"),
                 ("pmonth", "O'tgan oy"), ("custom", "📅 Boshqa davr")):
        kb.button(text=t, callback_data=ReportCB(period=p).pack())
    kb.adjust(2)
    await m.answer("📈 <b>Umumiy hisobot (Excel)</b>\nDavrni tanlang:\n\n"
                   "Ichida: xulosa, barcha davomatlar, kelmagan o'quvchilar, o'qituvchilar faoliyati, "
                   "davomat olinmagan kunlar.", reply_markup=kb.as_markup())


async def send_report(message: Message, db, d1: date, d2: date):
    data = await build_report(db, d1, d2)
    name = f"davomat_{d1.isoformat()}" + (f"_{d2.isoformat()}" if d2 != d1 else "") + ".xlsx"
    await message.answer_document(BufferedInputFile(data, name),
                                  caption=f"📈 Hisobot: {fmt_d(d1)}" + (f" — {fmt_d(d2)}" if d2 != d1 else ""))


@router.callback_query(ReportCB.filter())
async def report_pick(cb: CallbackQuery, callback_data: ReportCB, state: FSMContext, db):
    if callback_data.period == "custom":
        await state.set_state(Rep.custom)
        await cb.message.answer("Davrni yozing: <code>01.12.2026-05.12.2026</code> yoki bitta sana "
                                "<code>05.12.2026</code>")
        await cb.answer()
        return
    d1, d2 = period_range(callback_data.period)
    await cb.answer("Tayyorlanmoqda…")
    await send_report(cb.message, db, d1, d2)


DATE_RE = re.compile(r"(\d{1,2})[./](\d{1,2})[./](\d{4})")


@router.message(Rep.custom, F.text, ~F.text.in_(ALL_MENU))
async def report_custom(m: Message, state: FSMContext, db):
    found = DATE_RE.findall(m.text)
    try:
        ds = [date(int(y), int(mo), int(dd)) for dd, mo, y in found]
    except ValueError:
        ds = []
    if not ds:
        await m.answer("Sanani tushunmadim. Masalan: <code>01.12.2026-05.12.2026</code>")
        return
    d1, d2 = min(ds), max(ds)
    if (d2 - d1).days > 366:
        await m.answer("Davr 1 yildan oshmasligi kerak.")
        return
    await state.clear()
    await send_report(m, db, d1, d2)


# =============================================================================== audit
@router.message(F.text == BTN_AUDIT)
async def audit_view(m: Message, state: FSMContext, db, db_user):
    await cleanup(state, db, db_user["tg_id"])
    rows = await db.recent_audit(25)
    lines = ["📜 <b>Audit jurnali</b> (oxirgi 25 ta amal)\n"]
    for r in rows:
        ent = f" · {r['entity']} #{r['entity_id']}" if r["entity_id"] else ""
        lines.append(f"{fmt_dt(r['created_at'])} · {e(r['actor_name'] or str(r['actor_id']))} · "
                     f"{ACTION_LABEL.get(r['action'], r['action'])}{ent}")
    if not rows:
        lines.append("Hozircha yozuv yo'q.")
    kb = InlineKeyboardBuilder()
    kb.button(text="📄 To'liq jurnal — 30 kun (Excel)", callback_data=AuditCB(a="xlsx").pack())
    parts = list(chunks(lines))
    for i, part in enumerate(parts):
        await m.answer(part, reply_markup=kb.as_markup() if i == len(parts) - 1 else None)


@router.callback_query(AuditCB.filter())
async def audit_xlsx(cb: CallbackQuery, db):
    await cb.answer("Tayyorlanmoqda…")
    d2 = today()
    d1 = d2 - timedelta(days=30)
    data = await build_audit(db, d1, d2)
    await cb.message.answer_document(BufferedInputFile(data, f"audit_{d1.isoformat()}_{d2.isoformat()}.xlsx"),
                                     caption="📜 Audit jurnali (30 kun)")
