"""Bir nechta modul ishlatadigan matnlar va xabarnomalar."""
from aiogram import Bot
from aiogram.utils.keyboard import InlineKeyboardBuilder

from .config import fmt_d, fmt_dt, fmt_time
from .ui import ReqCB, e


def attendance_card(a, absent_names: list[str], show_ids: bool = False) -> str:
    lines = [f"📌 <b>{e(a['group_name'])}</b> · {a['para']}-para · {fmt_d(a['att_date'])}",
             f"Olgan: <b>{e(a['teacher_name'])}</b> ({fmt_time(a['created_at'])})"]
    if a["updated_at"]:
        lines.append(f"Tahrirlangan: {e(a['updated_by_name'] or '—')} ({fmt_dt(a['updated_at'])}), versiya {a['version']}")
    lines.append(f"Jami: {a['total']} · ✅ Keldi: {a['present_count']} · ❌ Kelmadi: {a['absent_count']}")
    if absent_names:
        lines.append("\n<b>Kelmaganlar:</b>")
        lines += [f"{i}. {e(n)}" for i, n in enumerate(absent_names, 1)]
    else:
        lines.append("\nBarcha o'quvchilar kelgan.")
    return "\n".join(lines)


async def edit_request_text(db, req) -> str:
    a = await db.get_attendance_by_id(req["attendance_id"])
    if not a:
        return "Davomat o'chirilgan."
    cur = set(await db.absent_ids(a["id"]))
    new = set(req["absent_ids"])
    names = await db.names_by_ids(cur | new)
    to_absent = sorted(names.get(i, f"#{i}") for i in new - cur)
    to_present = sorted(names.get(i, f"#{i}") for i in cur - new)
    lines = [f"✏️ <b>O'zgartirish so'rovi #{req['id']}</b>",
             f"Guruh: <b>{e(a['group_name'])}</b> · {a['para']}-para · {fmt_d(a['att_date'])}",
             f"Davomatni olgan: {e(a['teacher_name'])}",
             f"So'rov yuborgan: <b>{e(req['requester_name'])}</b> ({fmt_dt(req['created_at'])})"]
    if a["version"] != req["base_version"]:
        lines.append("⚠️ So'rov yuborilgandan keyin davomat yana o'zgargan.")
    lines.append(f"\nHozir: ✅ {a['present_count']} · ❌ {a['absent_count']}  →  "
                 f"So'rov bo'yicha: ✅ {a['total'] - len(new)} · ❌ {len(new)}")
    if to_absent:
        lines.append("\n<b>Kelmadi deb belgilanadi:</b>\n" + "\n".join(f"• {e(n)}" for n in to_absent))
    if to_present:
        lines.append("\n<b>Keldi deb belgilanadi:</b>\n" + "\n".join(f"• {e(n)}" for n in to_present))
    if not to_absent and not to_present:
        lines.append("\nO'zgarish yo'q (hozirgi holat bilan bir xil).")
    return "\n".join(lines)


def edit_request_kb(rid: int):
    kb = InlineKeyboardBuilder()
    kb.button(text="✅ Tasdiqlash", callback_data=ReqCB(a="ok", rid=rid).pack())
    kb.button(text="❌ Rad etish", callback_data=ReqCB(a="no", rid=rid).pack())
    return kb.as_markup()


async def notify_admins(bot: Bot, db, text: str, kb=None, exclude: int | None = None):
    for aid in await db.active_admin_ids():
        if aid == exclude:
            continue
        try:
            await bot.send_message(aid, text, reply_markup=kb)
        except Exception:  # noqa: BLE001
            pass


async def safe_send(bot: Bot, uid: int, text: str, kb=None):
    try:
        await bot.send_message(uid, text, reply_markup=kb)
    except Exception:  # noqa: BLE001
        pass
