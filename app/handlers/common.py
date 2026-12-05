"""/start, o'qituvchi ro'yxatdan o'tishi, yordam, va ruxsatsiz foydalanuvchilar uchun javob."""
import re

from aiogram import Bot, F, Router
from aiogram.filters import CommandStart, Command
from aiogram.fsm.context import FSMContext
from aiogram.types import Message, ReplyKeyboardRemove
from aiogram.utils.keyboard import InlineKeyboardBuilder

from ..config import COLLEGE_NAME, PARA_COUNT
from ..ui import BTN_HELP, Active, Reg, RegCB, e, is_admin, main_menu

router = Router(name="common")
fallback = Router(name="fallback")

NAME_RE = re.compile(r"^[A-Za-zА-Яа-яЁёЎўҚқҒғҲҳʻʼ'‘’`\- .]{5,80}$")


@router.message(CommandStart())
async def start(m: Message, state: FSMContext, db_user):
    await state.clear()
    if db_user is None or db_user["status"] == "rejected":
        extra = "\n\nOldingi so'rovingiz rad etilgan edi. Qayta so'rov yuborishingiz mumkin." if db_user else ""
        await m.answer(
            f"Assalomu alaykum! Bu — <b>{e(COLLEGE_NAME)}</b> yagona davomat tizimi.{extra}\n\n"
            "O'qituvchi sifatida ro'yxatdan o'tish uchun <b>familiya va ismingizni</b> yozing.\n"
            "Masalan: <i>Karimov Anvar</i>",
            reply_markup=ReplyKeyboardRemove())
        await state.set_state(Reg.full_name)
        return
    if db_user["status"] == "pending":
        await m.answer("⏳ Ro'yxatdan o'tish so'rovingiz admin tomonidan ko'rib chiqilmoqda. Tasdiqlangach xabar beramiz.")
        return
    if db_user["status"] == "blocked":
        await m.answer("🚫 Sizning hisobingiz bloklangan. Ma'muriyatga murojaat qiling.")
        return
    role = "Administrator" if is_admin(db_user) else "O'qituvchi"
    await m.answer(f"Xush kelibsiz, <b>{e(db_user['full_name'])}</b>! ({role})\nKerakli bo'limni tanlang:",
                   reply_markup=main_menu(db_user))


@router.message(Reg.full_name, F.text)
async def reg_name(m: Message, state: FSMContext, db, bot: Bot):
    name = " ".join(m.text.split())
    if not NAME_RE.match(name) or len(name.split()) < 2:
        await m.answer("Iltimos, familiya va ismingizni harflar bilan to'liq yozing (kamida 2 so'z).\n"
                       "Masalan: <i>Karimov Anvar</i>")
        return
    row = await db.register(m.from_user.id, name, m.from_user.username)
    await state.clear()
    if row is None:
        await m.answer("Siz allaqachon ro'yxatdan o'tgansiz. /start bosing.")
        return
    await m.answer(f"✅ So'rovingiz yuborildi.\n\nIsm: <b>{e(name)}</b>\n"
                   "Admin tasdiqlagandan so'ng botdan to'liq foydalana olasiz.")
    kb = InlineKeyboardBuilder()
    kb.button(text="✅ Tasdiqlash", callback_data=RegCB(a="ok", uid=m.from_user.id).pack())
    kb.button(text="❌ Rad etish", callback_data=RegCB(a="no", uid=m.from_user.id).pack())
    uname = f"\nUsername: @{e(m.from_user.username)}" if m.from_user.username else ""
    for aid in await db.active_admin_ids():
        try:
            await bot.send_message(
                aid, f"🆕 <b>Yangi o'qituvchi so'rovi</b>\n\nIsm: <b>{e(name)}</b>\n"
                     f"Telegram ID: <code>{m.from_user.id}</code>{uname}", reply_markup=kb.as_markup())
        except Exception:  # noqa: BLE001  (admin botni bloklagan bo'lishi mumkin)
            pass


@router.message(Reg.full_name)
async def reg_name_bad(m: Message):
    await m.answer("Familiya va ismingizni matn ko'rinishida yozing.")


HELP = (
    "<b>Qanday ishlaydi?</b>\n\n"
    "1. <b>📝 Davomat olish</b> → guruhni tanlang (ro'yxatdan yoki guruh nomini yozib qidiring, masalan <code>7-25</code>).\n"
    f"2. Parani tanlang (1–{PARA_COUNT}). Har bir para yonida holati ko'rinadi: ✅ olingan, ⬜️ olinmagan, ⏳ hozir olinmoqda.\n"
    "3. Kelmagan o'quvchilarni bosib ❌ qiling (boshida hammasi ✅ keldi) va <b>💾 Saqlash</b>ni bosing.\n\n"
    "• Bir guruh, sana va para uchun faqat <b>bitta</b> davomat bo'ladi.\n"
    "• O'zingiz olgan bugungi davomatni o'zingiz tahrirlay olasiz.\n"
    "• Boshqa o'qituvchi olgan davomatni o'zgartirish uchun so'rov yuborasiz — admin tasdiqlaydi.\n"
    "• Barcha o'zgarishlar audit jurnalida saqlanadi."
)


@router.message(Active(), F.text == BTN_HELP)
@router.message(Active(), Command("help"))
async def help_(m: Message):
    await m.answer(HELP)


@fallback.message()
async def fallback_msg(m: Message, db_user):
    if db_user is None:
        await m.answer("Botdan foydalanish uchun /start bosib ro'yxatdan o'ting.")
    elif db_user["status"] == "pending":
        await m.answer("⏳ So'rovingiz hali tasdiqlanmagan. Iltimos, kuting.")
    elif db_user["status"] == "blocked":
        await m.answer("🚫 Hisobingiz bloklangan.")
    elif db_user["status"] == "rejected":
        await m.answer("So'rovingiz rad etilgan. Qayta yuborish uchun /start bosing.")
    else:
        await m.answer("Menyudan kerakli bo'limni tanlang.", reply_markup=main_menu(db_user))


@fallback.callback_query()
async def fallback_cb(cb, db_user):
    if not db_user or db_user["status"] != "active":
        await cb.answer("Sizda bu amal uchun ruxsat yo'q.", show_alert=True)
    else:
        await cb.answer("Bu tugma eskirgan yoki sizga ruxsat yo'q.", show_alert=True)
