"""Excel hisobotlar (faqat bazadagi haqiqiy ma'lumotlardan)."""
import io
import json
from datetime import date, timedelta

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .config import COLLEGE_NAME, PARA_COUNT, TZ, WORK_DAYS, fmt_d, today

HDR_FILL = PatternFill("solid", fgColor="DDE7F3")
MISS_FILL = PatternFill("solid", fgColor="FBE3E3")


def _sheet(wb, title, headers, rows, widths=None):
    ws = wb.create_sheet(title)
    ws.append(headers)
    for c in ws[1]:
        c.font = Font(bold=True)
        c.fill = HDR_FILL
        c.alignment = Alignment(vertical="center", wrap_text=True)
    for r in rows:
        ws.append(list(r))
    ws.freeze_panes = "A2"
    if rows:
        ws.auto_filter.ref = ws.dimensions
    for i, h in enumerate(headers, 1):
        w = (widths or {}).get(i)
        if w is None:
            sample = [len(str(h))] + [len(str(r[i - 1])) for r in rows[:300] if i - 1 < len(r) and r[i - 1] is not None]
            w = min(max(sample) + 2, 50)
        ws.column_dimensions[get_column_letter(i)].width = w
    return ws


def _local(dt):
    return dt.astimezone(TZ).replace(tzinfo=None) if dt else None


def _work_days(d1: date, d2: date):
    d = d1
    last = min(d2, today())
    while d <= last:
        if d.isoweekday() in WORK_DAYS:
            yield d
        d += timedelta(days=1)


def _fmt_marks(marks):
    """[(sana, para), ...] -> '05.12.2026 — 1, 2-para; 06.12.2026 — 3-para'."""
    by = {}
    for d, p in sorted(marks):
        by.setdefault(d, []).append(p)
    return "; ".join(f"{fmt_d(d)} — {', '.join(map(str, ps))}-para" for d, ps in by.items())


def _absent_by_group(absent, groups):
    """Kelmaganlarni guruh -> o'quvchi bo'yicha guruhlaydi (guruhlar tartibi saqlanadi)."""
    order = {g["name"]: i for i, g in enumerate(groups)}
    data = {}
    for r in absent:
        data.setdefault(r["group_name"], {}).setdefault(r["full_name"], []).append((r["att_date"], r["para"]))
    names = sorted(data, key=lambda n: (order.get(n, len(order)), n))
    return [(n, sorted(data[n].items(), key=lambda kv: kv[0].lower())) for n in names]


async def build_report(db, d1: date, d2: date) -> bytes:
    att = await db.report_attendance(d1, d2)
    absent = await db.report_absent(d1, d2)
    teachers = await db.report_teachers(d1, d2)
    groups = await db.active_groups()
    taken = await db.taken_pairs(d1, d2)

    wb = Workbook()
    ws = wb.active
    ws.title = "Xulosa"
    total_marks = sum(a["total"] for a in att)
    total_abs = sum(a["absent_count"] for a in att)
    missing = [(d, g["name"]) for d in _work_days(d1, d2) for g in groups if (d, g["id"]) not in taken]
    summary = [
        (COLLEGE_NAME,), ("Davomat hisoboti",), (),
        ("Davr", f"{fmt_d(d1)} — {fmt_d(d2)}"),
        ("Faol guruhlar", len(groups)),
        ("Saqlangan davomatlar (para)", len(att)),
        ("Jami belgilar (o'quvchi × para)", total_marks),
        ("Keldi", total_marks - total_abs),
        ("Kelmadi", total_abs),
        ("Davomat foizi", f"{(total_marks - total_abs) / total_marks * 100:.1f}%" if total_marks else "—"),
        ("Davomat olgan o'qituvchilar", len({a["teacher_id"] for a in att})),
        ("Davomat umuman olinmagan (ish kuni × guruh)", len(missing)),
    ]
    for r in summary:
        ws.append(list(r))
    ws["A1"].font = Font(bold=True, size=13)
    ws["A2"].font = Font(bold=True)
    ws.column_dimensions["A"].width = 46
    ws.column_dimensions["B"].width = 28
    ws.column_dimensions["C"].width = 70

    # Kelmagan o'quvchilar — guruh bo'yicha, ism-familiya bilan
    ws.append([])
    ws.append([])
    ws.append(["Kelmagan o'quvchilar (guruh bo'yicha)"])
    ws.cell(row=ws.max_row, column=1).font = Font(bold=True, size=12)
    by_group = _absent_by_group(absent, groups)
    if not by_group:
        ws.append(["Bu davrda kelmagan o'quvchi yo'q"])
    for gname, studs in by_group:
        ws.append([f"{gname} — {len(studs)} ta o'quvchi"])
        for c in ws[ws.max_row][:3]:
            c.font = Font(bold=True)
            c.fill = HDR_FILL
        for i, (name, marks) in enumerate(studs, 1):
            ws.append([f"   {i}. {name}", f"{len(marks)} para", _fmt_marks(marks)])
            ws.cell(row=ws.max_row, column=3).alignment = Alignment(wrap_text=True, vertical="top")

    _sheet(wb, "Davomatlar",
           ["Sana", "Guruh", "Para", "O'qituvchi", "Jami", "Keldi", "Kelmadi", "Foiz", "Saqlangan",
            "Tahrirlagan", "Tahrir vaqti", "Versiya"],
           [(a["att_date"], a["group_name"], a["para"], a["teacher_name"], a["total"], a["present_count"],
             a["absent_count"], round(a["present_count"] / a["total"] * 100, 1) if a["total"] else None,
             _local(a["created_at"]), a["updated_by_name"], _local(a["updated_at"]), a["version"]) for a in att])
    _sheet(wb, "Kelmaganlar", ["Sana", "Guruh", "O'quvchi (ism-familiya)", "Para", "Davomatni olgan"],
           [(r["att_date"], r["group_name"], r["full_name"], r["para"], r["teacher_name"]) for r in absent])
    _sheet(wb, "O'qituvchilar", ["F.I.Sh.", "Holat", "Davomatlar soni", "Guruhlar soni", "Faol kunlar", "Oxirgi davomat"],
           [(t["full_name"], t["status"], t["cnt"], t["groups"], t["days"], _local(t["last_att"])) for t in teachers])
    ws_m = _sheet(wb, "Olinmagan kunlar", ["Sana", "Guruh"], missing)
    for row in ws_m.iter_rows(min_row=2):
        for c in row:
            c.fill = MISS_FILL
    for name in ("Davomatlar", "Kelmaganlar", "Olinmagan kunlar"):
        for c in wb[name]["A"][1:]:
            c.number_format = "DD.MM.YYYY"
    for c in wb["Davomatlar"]["I"][1:] + wb["Davomatlar"]["K"][1:]:
        c.number_format = "DD.MM.YYYY HH:MM"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


async def build_day_matrix(db, d: date) -> bytes:
    groups = await db.day_overview(d)
    att = await db.report_attendance(d, d)
    by = {(a["group_name"], a["para"]): a for a in att}
    wb = Workbook()
    wb.remove(wb.active)
    headers = ["Guruh", "O'quvchilar"] + [f"{p}-para" for p in range(1, PARA_COUNT + 1)] + [
        "Olingan paralar", "Keldi (jami)", "Kelmadi (jami)"]
    rows = []
    for g in groups:
        cells = []
        for p in range(1, PARA_COUNT + 1):
            a = by.get((g["name"], p))
            cells.append(f"{a['teacher_name']} — {a['present_count']}/{a['total']}" if a else "olinmagan")
        rows.append([g["name"], g["n"], *cells, len(g["paras"]), g["present"], g["absent"]])
    ws = _sheet(wb, fmt_d(d), headers, rows)
    for row in ws.iter_rows(min_row=2, min_col=3, max_col=2 + PARA_COUNT):
        for c in row:
            if c.value == "olinmagan":
                c.fill = MISS_FILL
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


async def build_audit(db, d1: date, d2: date) -> bytes:
    rows = await db.audit_range(d1, d2)
    wb = Workbook()
    wb.remove(wb.active)
    _sheet(wb, "Audit", ["#", "Vaqt", "Kim", "Telegram ID", "Amal", "Obyekt", "Obyekt ID", "Tafsilotlar"],
           [(r["id"], _local(r["created_at"]), r["actor_name"], r["actor_id"], r["action"], r["entity"],
             r["entity_id"], json.dumps(r["details"], ensure_ascii=False, default=str) if r["details"] else "")
            for r in rows], widths={8: 80})
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
