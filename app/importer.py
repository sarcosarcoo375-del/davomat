"""Fayldan guruhlar va o'quvchilarni avtomatik ajratib olish.

Qo'llab-quvvatlanadigan formatlar: .xlsx, .xlsm, .xls, .csv, .docx, .doc, .zip
(.zip ichida yuqoridagi formatdagi bir nechta fayl bo'lishi mumkin).

Qo'llab-quvvatlanadigan tuzilmalar:
  1) Jadvalda "Guruh" ustuni bor:            Guruh | F.I.Sh. | ...
  2) Har bir varaq (sheet) — bitta guruh:     varaq nomi "7-25" yoki ichida "7-25-guruh" matni
  3) Bitta varaqda bir nechta bo'lim:        "7-25-GURUH" sarlavhasi, keyin ro'yxat, keyin "7-26-GURUH" ...
  4) Texnikum jurnali (.doc/.docx):          "7-25-GURUHNING" + "F.I.SH." jadvali
Guruh nomi fayldan topilmasa, fayl nomidan olinadi (masalan, "7-25-2-kurs_jurnal.doc").
"""
from __future__ import annotations

import csv
import io
import os
import re
import shutil
import subprocess
import tempfile
import zipfile
from dataclasses import dataclass, field

APOS = str.maketrans({"ʻ": "'", "ʼ": "'", "‘": "'", "’": "'", "`": "'", "´": "'", "‛": "'", "′": "'"})
DASH = r"[-–—‐]"

GROUP_IN_TEXT_RE = re.compile(rf"(\d{{1,3}}\s*{DASH}\s*\d{{1,3}})\s*{DASH}?\s*guruh", re.I)
GROUP_CODE_RE = re.compile(rf"\b(\d{{1,3}})\s*{DASH}\s*(\d{{1,3}})\b")
COURSE_RE = re.compile(rf"(\d)\s*{DASH}?\s*kurs", re.I)

NAME_HDR_RE = re.compile(
    r"(f\.?\s*i\.?\s*(sh|o)\b\.?|\bfish\b|\bfio\b|familiya|\bismi?\b|o'quvchi|talaba|ф\.?\s*и\.?\s*о|фио|фамилия)",
    re.I,
)
GROUP_HDR_RE = re.compile(r"^(guruh|guruhi|guruh nomi|group|группа)$", re.I)
BIRTH_HDR_RE = re.compile(r"tug'il|туғил|рожд|birth", re.I)
ADDR_HDR_RE = re.compile(r"manzil|адрес|address", re.I)
STOP_WORDS = re.compile(
    r"\b(guruh\w*|texnikum\w*|kollej\w*|fanning|fan nomi|mashg'ulot\w*|o'qituvchi\w*|rahbari?|sardori|jami|"
    r"soni|nafar|tasdiqlayman|direktori?|mavzu\w*|baholash|davomat\w*|sana|imzo\w*|o'quv yili|familiya\w*|"
    r"manzili?|tug'ilgan)\b|f\.i\.sh",
    re.I,
)

SUPPORTED_EXT = {".xlsx", ".xlsm", ".xls", ".csv", ".docx", ".doc", ".zip"}


class ImportErrorUser(Exception):
    """Foydalanuvchiga ko'rsatiladigan xato."""


def clean(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    s = str(v).translate(APOS)
    return re.sub(r"\s+", " ", s).strip()


def name_key(s: str) -> str:
    return clean(s).lower().rstrip(".")


def norm_group(s: str) -> str | None:
    """'7-25-GURUHNING' -> '7-25';  '7 – 25' -> '7-25';  'Dizayn-1 guruh' -> 'Dizayn-1'."""
    s = clean(s)
    if not s:
        return None
    m = GROUP_CODE_RE.search(s)
    if m:
        return f"{int(m.group(1))}-{m.group(2)}"
    s = re.sub(r"\b(guruhi|guruhning|guruh)\b", "", s, flags=re.I).strip(" -–—.,")
    return s or None


def group_key(name: str) -> str:
    return re.sub(r"\s+", "", name.lower())


def looks_like_name(s: str) -> bool:
    s = clean(s)
    if not (5 <= len(s) <= 120):
        return False
    words = s.split(" ")
    if len(words) < 2:
        return False
    letters = sum(ch.isalpha() for ch in s)
    if letters < len(s.replace(" ", "")) * 0.85:
        return False
    if any(ch.isdigit() for ch in s):
        return False
    if s.isupper() and len(words) > 1 and len(s) > 12:
        # "O'TILGAN MASHG'ULOTLAR MAVZUSI" kabi sarlavhalar
        return False
    if STOP_WORDS.search(s):
        return False
    return True


def is_index(v) -> bool:
    s = clean(v).rstrip(".")
    return s.isdigit() and 0 < int(s) < 1000


@dataclass
class ParsedGroup:
    name: str
    course: int | None = None
    students: list[dict] = field(default_factory=list)
    sources: set = field(default_factory=set)

    @property
    def key(self) -> str:
        return group_key(self.name)


@dataclass
class ParseResult:
    groups: dict[str, ParsedGroup] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    files: int = 0

    def add(self, group_name: str | None, student: dict, source: str, course: int | None):
        if not group_name:
            self.warnings.append(f"{source}: guruhi aniqlanmagan o'quvchi o'tkazib yuborildi — {student['full_name']}")
            return
        k = group_key(group_name)
        g = self.groups.get(k)
        if g is None:
            g = self.groups[k] = ParsedGroup(name=group_name, course=course)
        if course and not g.course:
            g.course = course
        g.sources.add(source)
        g.students.append(student)

    def finalize(self):
        """Takrorlarni olib tashlash. Qisqa ism ("Karimov Ali") to'liq ism
        ("Karimov Ali Valiyevich") bilan bir xil o'quvchi deb hisoblanadi."""
        for g in self.groups.values():
            by_len = sorted(g.students, key=lambda s: -len(name_key(s["full_name"])))
            kept: list[dict] = []
            keys: list[str] = []
            for s in by_len:
                k = name_key(s["full_name"])
                if any(k == e or e.startswith(k + " ") for e in keys):
                    continue
                kept.append(s)
                keys.append(k)
            order = {name_key(s["full_name"]): i for i, s in enumerate(g.students)}
            kept.sort(key=lambda s: order[name_key(s["full_name"])])
            g.students = kept
        self.groups = {k: g for k, g in self.groups.items() if g.students}

    @property
    def total_students(self) -> int:
        return sum(len(g.students) for g in self.groups.values())


# ----------------------------------------------------------------------------------------------
# Jadval (qatorlar ro'yxati) tahlili
# ----------------------------------------------------------------------------------------------

def _find_header(rows):
    for i, row in enumerate(rows[:40]):
        cells = [clean(c) for c in row]
        if _group_from_text(" ".join(cells)):
            continue  # "9-25-guruh o'quvchilari" — bu sarlavha emas, bo'lim nomi
        name_col = None
        for j, c in enumerate(cells):
            if c and len(c) < 80 and NAME_HDR_RE.search(c):
                name_col = j
                break
        if name_col is None:
            continue
        gcol = next((j for j, c in enumerate(cells) if c and GROUP_HDR_RE.match(c.strip(" .:"))), None)
        bcol = next((j for j, c in enumerate(cells) if c and BIRTH_HDR_RE.search(c)), None)
        acol = next((j for j, c in enumerate(cells) if c and ADDR_HDR_RE.search(c)), None)
        return i, name_col, gcol, bcol, acol
    return None


def _group_from_text(text: str) -> str | None:
    m = GROUP_IN_TEXT_RE.search(clean(text))
    return norm_group(m.group(1)) if m else None


def parse_rows(rows, res: ParseResult, source: str, default_group: str | None, course: int | None,
               strict: bool = False) -> str | None:
    """rows — qatorlar (har biri katakchalar ro'yxati). Oxirgi aniqlangan guruhni qaytaradi."""
    rows = [list(r) for r in rows if r is not None]
    current = default_group
    hdr = _find_header(rows)
    start = 0
    name_col = gcol = bcol = acol = None
    if hdr:
        hi, name_col, gcol, bcol, acol = hdr
        # sarlavhadan oldingi qatorlarda guruh nomi bo'lishi mumkin
        for row in rows[:hi + 1]:
            g = _group_from_text(" ".join(clean(c) for c in row))
            if g:
                current = g
        start = hi + 1

    for row in rows[start:]:
        cells = [clean(c) for c in row]
        if not any(cells):
            continue
        joined = " ".join(c for c in cells if c)
        # qator ichidagi bo'lim sarlavhasi: "7-26-GURUH"
        g_in_row = _group_from_text(joined)

        name = None
        if name_col is not None and name_col < len(cells) and looks_like_name(cells[name_col]):
            name = cells[name_col]
        elif name_col is None or not strict:
            # sarlavhasiz jadval: "raqam | F.I.Sh." ko'rinishidagi qatorlar
            for j, c in enumerate(cells[:-1] if len(cells) > 1 else []):
                if is_index(c):
                    nxt = next((x for x in cells[j + 1:] if x), "")
                    if looks_like_name(nxt):
                        name = nxt
                    break
        if name is None:
            if g_in_row:
                current = g_in_row
            continue

        grp = current
        if gcol is not None and gcol < len(cells) and cells[gcol]:
            grp = norm_group(cells[gcol]) or grp
        st = {"full_name": name, "birth_year": None, "address": None}
        if bcol is not None and bcol < len(cells) and cells[bcol]:
            st["birth_year"] = cells[bcol][:20]
        if acol is not None and acol < len(cells) and cells[acol]:
            st["address"] = cells[acol][:300]
        res.add(grp, st, source, course)
    return current


# ----------------------------------------------------------------------------------------------
# Formatlar
# ----------------------------------------------------------------------------------------------

def _hints_from_filename(filename: str):
    base = os.path.splitext(os.path.basename(filename))[0]
    m = GROUP_CODE_RE.search(base)
    grp = f"{int(m.group(1))}-{m.group(2)}" if m else None
    c = COURSE_RE.search(base)
    return grp, (int(c.group(1)) if c else None)


def _is_default_sheet_name(n: str) -> bool:
    return bool(re.match(r"^(sheet|лист|varaq|list)\s*\d*$", clean(n), re.I)) or not clean(n)


def _sheet_group(sheet_name: str) -> str | None:
    if _is_default_sheet_name(sheet_name):
        return None
    if GROUP_CODE_RE.search(sheet_name) or re.search(r"guruh", sheet_name, re.I):
        return norm_group(sheet_name)
    return None


def _parse_sheets(sheets, res: ParseResult, filename: str):
    fgroup, fcourse = _hints_from_filename(filename)
    for sname, rows in sheets:
        default = _sheet_group(sname) or (fgroup if len(sheets) == 1 or not _sheet_group(sname) else None)
        # varaq yuqorisidagi "7-25-GURUH" matni varaq/fayl nomidan ustun
        for row in rows[:15]:
            g = _group_from_text(" ".join(clean(c) for c in row))
            if g:
                default = g
                break
        parse_rows(rows, res, f"{os.path.basename(filename)} / {sname}", default, fcourse)


def parse_xlsx(data: bytes, filename: str, res: ParseResult):
    import openpyxl
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as e:  # noqa: BLE001
        raise ImportErrorUser(f"{filename}: Excel faylni ochib bo'lmadi ({e.__class__.__name__}).")
    sheets = []
    for ws in wb.worksheets:
        sheets.append((ws.title, [list(r) for r in ws.iter_rows(values_only=True)]))
    wb.close()
    _parse_sheets(sheets, res, filename)


def parse_xls(data: bytes, filename: str, res: ParseResult):
    import xlrd
    try:
        wb = xlrd.open_workbook(file_contents=data)
    except Exception as e:  # noqa: BLE001
        raise ImportErrorUser(f"{filename}: .xls faylni ochib bo'lmadi ({e.__class__.__name__}).")
    sheets = []
    for sh in wb.sheets():
        sheets.append((sh.name, [sh.row_values(i) for i in range(sh.nrows)]))
    _parse_sheets(sheets, res, filename)


def parse_csv(data: bytes, filename: str, res: ParseResult):
    for enc in ("utf-8-sig", "cp1251", "latin-1"):
        try:
            text = data.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t") if text.strip() else csv.excel
    rows = list(csv.reader(io.StringIO(text), dialect))
    _parse_sheets([("csv", rows)], res, filename)


def parse_docx(data: bytes, filename: str, res: ParseResult):
    import docx
    from docx.table import Table
    from docx.text.paragraph import Paragraph
    try:
        d = docx.Document(io.BytesIO(data))
    except Exception as e:  # noqa: BLE001
        raise ImportErrorUser(f"{filename}: Word faylni ochib bo'lmadi ({e.__class__.__name__}).")
    current, course = _hints_from_filename(filename)
    src = os.path.basename(filename)
    for child in d.element.body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            text = Paragraph(child, d).text
            g = _group_from_text(text)
            if g:
                current = g
            c = COURSE_RE.search(clean(text))
            if c and not course:
                course = int(c.group(1))
        elif tag == "tbl":
            t = Table(child, d)
            rows = []
            for r in t.rows:
                try:
                    rows.append([c.text for c in r.cells])
                except Exception:  # noqa: BLE001  (buzilgan birlashtirilgan katakchalar)
                    continue
            current = parse_rows(rows, res, src, current, course, strict=True) or current


def _doc_to_docx(data: bytes, filename: str) -> bytes:
    exe = shutil.which("soffice") or shutil.which("libreoffice")
    if not exe:
        raise ImportErrorUser(
            f"{filename}: eski .doc formatini o'qish uchun serverda LibreOffice yo'q. "
            "Faylni Word'da .docx qilib saqlab yuboring (yoki Dockerfile orqali deploy qiling)."
        )
    with tempfile.TemporaryDirectory() as tmp:
        src = os.path.join(tmp, "input.doc")
        with open(src, "wb") as f:
            f.write(data)
        try:
            subprocess.run(
                [exe, "--headless", f"-env:UserInstallation=file://{tmp}/lo", "--convert-to", "docx",
                 "--outdir", tmp, src],
                check=True, timeout=120, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        except Exception as e:  # noqa: BLE001
            raise ImportErrorUser(f"{filename}: .doc faylni o'zgartirib bo'lmadi ({e.__class__.__name__}).")
        out = os.path.join(tmp, "input.docx")
        if not os.path.exists(out):
            raise ImportErrorUser(f"{filename}: .doc faylni o'qib bo'lmadi.")
        with open(out, "rb") as f:
            return f.read()


def _parse_one(data: bytes, filename: str, res: ParseResult, depth: int = 0):
    ext = os.path.splitext(filename.lower())[1]
    res.files += 1
    if ext in (".xlsx", ".xlsm"):
        parse_xlsx(data, filename, res)
    elif ext == ".xls":
        parse_xls(data, filename, res)
    elif ext == ".csv":
        parse_csv(data, filename, res)
    elif ext == ".docx":
        parse_docx(data, filename, res)
    elif ext == ".doc":
        parse_docx(_doc_to_docx(data, filename), filename, res)
    elif ext == ".zip" and depth == 0:
        res.files -= 1
        try:
            zf = zipfile.ZipFile(io.BytesIO(data))
        except zipfile.BadZipFile:
            raise ImportErrorUser(f"{filename}: ZIP arxiv buzilgan.")
        total = 0
        for info in zf.infolist():
            if info.is_dir():
                continue
            name = info.filename
            try:  # Windows arxivlaridagi kirill/o'zbek nomlar
                name = name.encode("cp437").decode("cp866") if not (info.flag_bits & 0x800) else name
            except (UnicodeEncodeError, UnicodeDecodeError):
                pass
            base = os.path.basename(name)
            if base.startswith(("~$", ".")) or os.path.splitext(base.lower())[1] not in SUPPORTED_EXT - {".zip"}:
                continue
            total += info.file_size
            if total > 200 * 1024 * 1024:
                raise ImportErrorUser("ZIP ichidagi fayllar juda katta (200 MB dan ortiq).")
            try:
                _parse_one(zf.read(info), base, res, depth + 1)
            except ImportErrorUser as e:
                res.warnings.append(str(e))
    else:
        raise ImportErrorUser(
            f"{filename}: bu format qo'llab-quvvatlanmaydi. Ruxsat etilgan: .xlsx, .xls, .csv, .docx, .doc, .zip"
        )


def parse_file(data: bytes, filename: str) -> ParseResult:
    res = ParseResult()
    _parse_one(data, filename, res)
    res.finalize()
    return res
