import os
from datetime import date, datetime
from zoneinfo import ZoneInfo

try:  # lokal ishga tushirishda .env fayldan o'qish
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass


def _ids(raw: str) -> set[int]:
    return {int(x) for x in raw.replace(" ", "").split(",") if x.strip().lstrip("-").isdigit()}


BOT_TOKEN = os.getenv("BOT_TOKEN", "")
DATABASE_URL = os.getenv("DATABASE_URL", "")
ADMIN_IDS = _ids(os.getenv("ADMIN_IDS", "6204807978"))
PARA_COUNT = int(os.getenv("PARA_COUNT", "6"))
TZ = ZoneInfo(os.getenv("TZ_NAME", "Asia/Tashkent"))
DAILY_REPORT_TIME = os.getenv("DAILY_REPORT_TIME", "17:00")  # "" — o'chirilgan
WORK_DAYS = {int(x) for x in os.getenv("WORK_DAYS", "1,2,3,4,5,6").split(",") if x.strip()}  # 1=Dushanba
LOCK_MINUTES = int(os.getenv("LOCK_MINUTES", "10"))
_wu = os.getenv("WEBAPP_URL", "").strip().rstrip("/")
if _wu and not _wu.startswith(("http://", "https://")):
    _wu = "https://" + _wu  # https:// yozilmagan bo'lsa o'zi qo'shadi
WEBAPP_URL = _wu
COLLEGE_NAME = os.getenv("COLLEGE_NAME", "Farg'ona ilg'or kasbiy mahorat texnikumi")


def now() -> datetime:
    return datetime.now(TZ)


def today() -> date:
    return now().date()


def fmt_dt(dt: datetime | None) -> str:
    return dt.astimezone(TZ).strftime("%d.%m.%Y %H:%M") if dt else "—"


def fmt_time(dt: datetime | None) -> str:
    return dt.astimezone(TZ).strftime("%H:%M") if dt else "—"


def fmt_d(d: date) -> str:
    return d.strftime("%d.%m.%Y")
