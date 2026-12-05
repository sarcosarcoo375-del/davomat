# FIKMT Smart Attendance

Farg'ona ilg'or kasbiy mahorat texnikumining **barcha guruhlari va barcha o'qituvchilari** uchun yagona davomat boti.
Stack: Python 3.12 · aiogram 3 · PostgreSQL (asyncpg) · openpyxl · python-docx · LibreOffice (.doc uchun).

## Imkoniyatlar

**O'qituvchi**
- `/start` → familiya-ism → so'rov adminga boradi → tasdiqlangach ishlaydi.
- Texnikumdagi **istalgan guruhni** tanlaydi (ro'yxatdan yoki `7-25` deb yozib qidiradi).
- Paralar holatini ko'radi: ✅ olingan (kim, soat, nechta keldi), ⬜️ olinmagan, ⏳ hozir boshqa o'qituvchi olmoqda.
- Kelmaganlarni belgilab saqlaydi; o'zi olgan bugungi davomatni tahrirlay oladi.
- Boshqa o'qituvchi olgan davomatni faqat **o'zgartirish so'rovi** orqali (admin tasdig'i bilan) o'zgartiradi.
- Boshqa o'qituvchilarning faqat ismini ko'radi (Telegram ID/username ko'rinmaydi).

**Admin** (`ADMIN_IDS`)
- 👨‍🏫 O'qituvchilar: ro'yxat, holat, statistika, faoliyat, bloklash/faollashtirish.
- ⏳ So'rovlar: ro'yxatdan o'tish va davomatni o'zgartirish so'rovlari (o'zgarishlar farqi bilan).
- 📊 Bugungi holat: har para bo'yicha olingan/olinmagan guruhlar, umuman olinmaganlar, Excel jadval (guruh × para).
- 🏫 Guruhlar: o'quvchilar, xato o'quvchini chiqarish/qaytarish, davomat tarixi, davomatni tahrirlash/o'chirish, arxivlash.
- 📥 Import: fayl yuborsangiz guruh va o'quvchilarni o'zi qo'shadi.
- 📈 Hisobot (Excel): xulosa, barcha davomatlar, kelmaganlar, o'qituvchilar faoliyati, davomat olinmagan kunlar.
- 📜 Audit jurnali: har bir o'zgarish (kim, qachon, nima) + Excel eksport.
- 🔔 Har kuni `DAILY_REPORT_TIME` da davomat olinmagan guruhlar haqida avtomatik xabar.

## Import (guruhlarni yuklash)
Admin botga fayl yuboradi: `.xlsx`, `.xls`, `.csv`, `.docx`, `.doc` yoki bir nechta faylni `.zip` qilib.
Bot quyidagilarni o'zi aniqlaydi:

| Tuzilma | Misol |
|---|---|
| Guruh ustuni bor bitta jadval | `№ \| Guruh \| F.I.Sh. \| Tug'ilgan yili` |
| Har bir varaq — bitta guruh | varaq nomi `7-25` |
| Bitta varaqda bo'limlar | `7-25-guruh` sarlavhasi → ro'yxat → `7-26-guruh` → ... |
| Guruh jurnali (Word) | `7-25-GURUHNING` + `F.I.SH.` jadvali (texnikum jurnali shabloni) |

Saqlashdan oldin natija ko'rsatiladi. Qayta yuklashda takrorlar qo'shilmaydi, faqat yangi o'quvchilar qo'shiladi;
qisqa ism ("Karimov Ali") va to'liq ism ("Karimov Ali Valiyevich") bitta o'quvchi deb hisoblanadi.
Eng qulay yo'l: barcha guruh jurnallarini bitta `.zip` qilib yuborish.

## Parallel yozishdan himoya
1. Para tanlanganda `LOCK_MINUTES` daqiqalik band qilish — boshqa o'qituvchi shu paytda boshlay olmaydi.
2. Bazada `UNIQUE(group_id, att_date, para)` + `ON CONFLICT DO NOTHING` — bitta para uchun faqat bitta yozuv.
   Agar kimdir oldinroq saqlab ulgursa, keyingi o'qituvchining belgilari yo'qolmaydi — so'rov sifatida yuborish taklif qilinadi.
3. Tahrirlashda versiya tekshiruvi: ikki kishi bir vaqtda tahrirlasa, ikkinchisi ogohlantiriladi.

## Railway'ga joylash
1. Loyihani GitHub'ga yuklang → Railway'da **New Project → Deploy from GitHub**.
2. **+ New → Database → PostgreSQL** qo'shing.
3. Bot servisining **Variables** bo'limiga:
   - `BOT_TOKEN` = BotFather tokeni
   - `DATABASE_URL` = `${{Postgres.DATABASE_URL}}`
   - `ADMIN_IDS` = `6204807978` (bir nechta bo'lsa vergul bilan)
   - ixtiyoriy: `PARA_COUNT`, `DAILY_REPORT_TIME`, `WORK_DAYS`, `LOCK_MINUTES` (`.env.example` ga qarang)
4. Railway `Dockerfile` ni o'zi topadi (ichida `.doc` uchun LibreOffice bor). Jadvallar birinchi ishga tushishda avtomatik yaratiladi.

**Muhim:** bot bitta nusxada (1 replica) ishlashi kerak — polling rejimi va FSM xotirada saqlanadi.

## Lokal ishga tushirish
```bash
pip install -r requirements.txt
cp .env.example .env   # qiymatlarni to'ldiring
python main.py
```

## Tuzilma
```
main.py                 ishga tushirish
app/config.py           sozlamalar (.env)
app/db.py               PostgreSQL sxema va barcha so'rovlar, audit
app/importer.py         Excel/Word/ZIP dan guruh va o'quvchilarni ajratish
app/ui.py               tugmalar, callback'lar, filtrlar, middleware
app/notify.py           umumiy matnlar va xabarnomalar
app/reports.py          Excel hisobotlar
app/scheduler.py        kunlik nazorat xabari
app/handlers/common.py      /start, ro'yxatdan o'tish, yordam
app/handlers/attendance.py  davomat olish oqimi
app/handlers/admin.py       admin paneli
```


## Mini App (+ / − bilan davomat)

Bot bilan bir jarayonda kichik veb-server ishlaydi (`app/webapp.py`, sahifa: `app/web/index.html`).
O'qituvchi guruhni tanlaydi, para tanlaydi va butun ro'yxatda ism-familiya yonidagi **+** (keldi) / **−** (kelmadi)
ni bosadi. Saqlash botdagi bilan bir xil qoidalar bo'yicha ishlaydi (band qilish, takror saqlashdan himoya, audit).

Sozlash (Railway):
1. `davomat` servisi → Settings → Networking → **Generate Domain** (agar yo'q bo'lsa).
2. Variables: `WEBAPP_URL=https://<domen>.up.railway.app` (oxirida `/` siz).
3. Deploy. Botda `/app` yozing yoki chap pastdagi **📱 Davomat** tugmasini bosing.

Xavfsizlik: har bir so'rovda Telegram `initData` imzosi BOT_TOKEN bilan tekshiriladi va foydalanuvchi bazada
`active` bo'lishi shart. Mini App'da faqat yangi davomat olinadi; saqlangan davomatni o'zgartirish botda qoladi.
