import asyncio
import hashlib
import hmac
import json
import os
import sqlite3
from urllib.parse import parse_qsl

from aiogram import Bot, Dispatcher, F, types
from aiogram.filters import CommandStart
from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
    WebAppInfo,
)
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
import uvicorn

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
BARISTA_CHAT_ID = int(os.getenv("BARISTA_CHAT_ID", "0"))
WEBAPP_URL = "https://" + "filonukyura-create.github.io/coffecode/?v=32"

MENU = {
    1: {"name": "Капучино (350 мл)", "price": 6.00},
    2: {"name": "Флэт Уайт (250 мл)", "price": 6.50},
    3: {"name": "Круассан + Капучино", "price": 9.50},
    4: {"name": "Сырники + Американо", "price": 11.00},
    5: {"name": "Айс Латте Карамель", "price": 7.00},
    6: {"name": "Эспрессо-тоник", "price": 7.50},
    7: {"name": "Сэндвич с индейкой", "price": 8.50},
    8: {"name": "Чизкейк Нью-Йорк", "price": 7.50},
}

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()
app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


def init_db():
    with sqlite3.connect("coffee.db") as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                name TEXT,
                phone TEXT,
                balance INTEGER DEFAULT 100
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                items TEXT,
                total REAL,
                spent INTEGER,
                status TEXT DEFAULT 'new'
            )
        """)


def ensure_user(user_id: int, name: str = "Гость", phone: str = ""):
    with sqlite3.connect("coffee.db") as conn:
        conn.execute(
            "INSERT OR IGNORE INTO users (user_id, name, phone, balance) VALUES (?, ?, ?, 100)",
            (user_id, name, phone)
        )
        if phone:
            conn.execute("UPDATE users SET name = ?, phone = ? WHERE user_id = ?", (name, phone, user_id))


def verify_telegram_data(init_data: str) -> dict:
    parsed = dict(parse_qsl(init_data))
    received_hash = parsed.pop("hash", None)
    if not received_hash:
        raise HTTPException(status_code=401, detail="No hash")

    data_check = "\n".join(f"{k}={v}" for k, v in sorted(parsed.items()))
    secret_key = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
    calculated_hash = hmac.new(secret_key, data_check.encode(), hashlib.sha256).hexdigest()

    if calculated_hash != received_hash:
        raise HTTPException(status_code=403, detail="Invalid signature")
    return json.loads(parsed["user"])


def main_menu_kb():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="☕ Открыть меню кофейни", web_app=WebAppInfo(url=WEBAPP_URL))]
    ])


@dp.message(CommandStart())
async def cmd_start(message: types.Message):
    with sqlite3.connect("coffee.db") as conn:
        row = conn.execute("SELECT phone, balance FROM users WHERE user_id = ?", (message.from_user.id,)).fetchone()

    if row and row[0]:
        await message.answer(
            f"С возвращением, {message.from_user.first_name}! ☕\nВаш баланс: *{row[1]} баллов*.",
            parse_mode="Markdown",
            reply_markup=main_menu_kb()
        )
    else:
        kb = ReplyKeyboardMarkup(
            keyboard=[[KeyboardButton(text="📱 Поделиться номером телефона", request_contact=True)]],
            resize_keyboard=True,
            one_time_keyboard=True
        )
        await message.answer(
            "Добро пожаловать в *Кофейню «Зерно»*! ☕\n\nПоделитесь номером телефона, чтобы активировать карту лояльности и получить *100 приветственных баллов*:",
            parse_mode="Markdown",
            reply_markup=kb
        )


@dp.message(F.contact)
async def handle_contact(message: types.Message):
    if message.contact.user_id != message.from_user.id:
        return
    ensure_user(message.from_user.id, message.from_user.full_name, message.contact.phone_number)
    with sqlite3.connect("coffee.db") as conn:
        bal = conn.execute("SELECT balance FROM users WHERE user_id = ?", (message.from_user.id,)).fetchone()[0]
    await message.answer(f"🎉 Карта активирована! На вашем счету *{bal} баллов*.", parse_mode="Markdown", reply_markup=ReplyKeyboardRemove())
    await message.answer("Нажмите кнопку ниже, чтобы открыть меню кофейни 👇", reply_markup=main_menu_kb())


@app.get("/api/balance/{user_id}")
async def get_balance(user_id: int):
    ensure_user(user_id)
    with sqlite3.connect("coffee.db") as conn:
        row = conn.execute("SELECT balance FROM users WHERE user_id = ?", (user_id,)).fetchone()
    return {"balance": row[0] if row else 100}


@app.post("/api/order")
async def create_order(request: Request):
    data = await request.json()
    user = verify_telegram_data(data.get("initData", ""))
    user_id = user["id"]
    ensure_user(user_id, user.get("first_name", "Гость"))

    cart = data.get("cart", {})
    use_bonus = bool(data.get("useBonus", False))

    items_list = []
    raw_total = 0.0
    for pid_str, qty in cart.items():
        pid = int(pid_str)
        qty = int(qty)
        if pid in MENU and qty > 0:
            item = MENU[pid]
            items_list.append(f"{item['name']} x{qty}")
            raw_total += item["price"] * qty

    if not items_list:
        raise HTTPException(status_code=400, detail="Empty cart")

    with sqlite3.connect("coffee.db") as conn:
        row = conn.execute("SELECT balance FROM users WHERE user_id = ?", (user_id,)).fetchone()
        balance = row[0] if row else 0
        discount = min(raw_total, round(balance / 100, 2)) if (use_bonus and balance > 0) else 0.0
        final_total = round(max(0.0, raw_total - discount), 2)
        spent = int(round(discount * 100)) if use_bonus else 0
        items_str = ", ".join(items_list)

        cur = conn.execute(
            "INSERT INTO orders (user_id, items, total, spent) VALUES (?, ?, ?, ?)",
            (user_id, items_str, final_total, spent)
        )
        order_id = cur.lastrowid

    pay_kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"💳 Картой онлайн • {final_total:.2f} BYN", callback_data=f"pay_card:{order_id}")],
        [InlineKeyboardButton(text=f"📱 Через ЕРИП • {final_total:.2f} BYN", callback_data=f"pay_erip:{order_id}")],
        [InlineKeyboardButton(text="❌ Отменить заказ", callback_data=f"cancel:{order_id}")]
    ])

    await bot.send_message(
        chat_id=user_id,
        text=(
            f"🧾 *Предзаказ №{order_id} сформирован:*\n\n"
            f"• Состав: {items_str}\n"
            f"• Списано баллов: {spent}\n"
            f"• Итого к оплате: *{final_total:.2f} BYN*\n\n"
            f"Выберите способ оплаты 👇"
        ),
        parse_mode="Markdown",
        reply_markup=pay_kb
    )
    return {"ok": True, "order_id": order_id}


async def finalize_order(order_id: int, pay_method: str):
    with sqlite3.connect("coffee.db") as conn:
        order = conn.execute("SELECT user_id, items, total, spent, status FROM orders WHERE id = ?", (order_id,)).fetchone()
        if not order or order[4] == "paid":
            return
        user_id, items, total, spent, _ = order
        conn.execute("UPDATE orders SET status = 'paid' WHERE id = ?", (order_id,))
        conn.execute("UPDATE users SET balance = MAX(0, balance - ?) + 10 WHERE user_id = ?", (spent, user_id))
        u_row = conn.execute("SELECT name, phone, balance FROM users WHERE user_id = ?", (user_id,)).fetchone()

    name, phone, new_balance = u_row if u_row else ("Гость", "не указан", 10)

    await bot.send_message(
        chat_id=user_id,
        text=(
            f"🎉 *Заказ №{order_id} оплачен и принят в работу!*\n\n"
            f"• Состав: {items}\n"
            f"• Оплата: {pay_method}\n"
            f"• Ваш новый баланс: *{new_balance} баллов* (+10 за заказ)\n"
            f"• Адрес выдачи: г. Минск, ул. Ломоносова, 6 ☕"
        ),
        parse_mode="Markdown",
        reply_markup=main_menu_kb()
    )

    if BARISTA_CHAT_ID != 0:
        await bot.send_message(
            chat_id=BARISTA_CHAT_ID,
            text=f"☕ *НОВЫЙ ЗАКАЗ №{order_id} ({pay_method})*\n\n• {items}\n• Сумма: {total:.2f} BYN\n• Клиент: {name} ({phone})",
            parse_mode="Markdown"
        )


@dp.callback_query(F.data.startswith("pay_card:"))
async def cb_pay_card(call: types.CallbackQuery):
    order_id = int(call.data.split(":")[1])
    await call.message.edit_text(f"💳 Оплата картой по заказу №{order_id} прошла успешно (Демо).")
    await finalize_order(order_id, "Картой онлайн")


@dp.callback_query(F.data.startswith("pay_erip:"))
async def cb_pay_erip(call: types.CallbackQuery):
    order_id = int(call.data.split(":")[1])
    with sqlite3.connect("coffee.db") as conn:
        order = conn.execute("SELECT user_id, items, total FROM orders WHERE id = ?", (order_id,)).fetchone()
    if not order:
        return
    _, items, total = order

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Я перевёл по ЕРИП", callback_data=f"erip_sent:{order_id}")],
        [InlineKeyboardButton(text="❌ Отменить", callback_data=f"cancel:{order_id}")]
    ])
    await call.message.edit_text(
        f"📱 *Оплата через ЕРИП (Заказ №{order_id})*\n\n"
        f"1. ЕРИП ➔ E-POS ➔ Код услуги: `12345-1-1`\n"
        f"2. Сумма к переводу: *{total:.2f} BYN*\n\n"
        f"После перевода нажмите кнопку ниже 👇",
        parse_mode="Markdown",
        reply_markup=kb
    )


@dp.callback_query(F.data.startswith("erip_sent:"))
@dp.callback_query(F.data.startswith("erip_sent:"))
async def cb_erip_sent(call: types.CallbackQuery):
    order_id = int(call.data.split(":")[1])
    with sqlite3.connect("coffee.db") as conn:
        order = conn.execute("SELECT user_id, items, total FROM orders WHERE id = ?", (order_id,)).fetchone()
        u_row = conn.execute("SELECT name, phone FROM users WHERE user_id = ?", (order[0],)).fetchone() if order else None
    if not order:
        return
    user_id, items, total = order
    name, phone = u_row if u_row else ("Гость", "—")

    await call.message.edit_text(
        f"⏳ *Оплата по заказу №{order_id} отправлена на проверку...*\n"
        f"Бариста проверит поступление *{total:.2f} BYN* по ЕРИП и сразу подтвердит ваш заказ!",
        parse_mode="Markdown"
    )

    if BARISTA_CHAT_ID != 0:
        admin_kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="✅ Подтвердить оплату ЕРИП", callback_data=f"admin_ok:{order_id}")],
            [InlineKeyboardButton(text="❌ Оплата не найдена", callback_data=f"admin_no:{order_id}")]
        ])
        await bot.send_message(
            chat_id=BARISTA_CHAT_ID,
            text=f"🔔 *ПРОВЕРЬТЕ ОПЛАТУ ЕРИП (Заказ №{order_id})*\n\n• Клиент: {name} ({phone})\n• Заказ: {items}\n• Сумма: *{total:.2f} BYN*",
            parse_mode="Markdown",
            reply_markup=admin_kb
        )

)
@dp.callback_query(F.data.startswith("admin_ok:"))
async def cb_admin_ok(call: types.CallbackQuery):
order_id = int(call.data.split(":")[1])
await call.message.edit_text(call.message.text + "\n\n✅ ОПЛАТА ПОДТВЕРЖДЕНА БАРИСТА")
await finalize_order(order_id, "ЕРИП (подтверждено)")
@dp.callback_query(F.data.startswith("admin_no:"))
async def cb_admin_no(call: types.CallbackQuery):
order_id = int(call.data.split(":")[1])
with sqlite3.connect("coffee.db") as conn:
order = conn.execute("SELECT user_id FROM orders WHERE id = ?", (order_id,)).fetchone()
await call.message.edit_text(call.message.text + "\n\n❌ ОПЛАТА ОТКЛОНЕНА")
if order:
await bot.send_message(
chat_id=order[0],
text=f"❌ Оплата по заказу №{order_id} не поступила. Проверьте перевод или оформите заказ заново."
)
@dp.callback_query(F.data.startswith("cancel:"))
async def cb_cancel(call: types.CallbackQuery):
await call.message.edit_text("❌ Заказ отменён.", reply_markup=main_menu_kb())
@app.on_event("startup")
async def on_startup():
init_db()
await bot.delete_webhook(drop_pending_updates=True)
asyncio.create_task(dp.start_polling(bot))
if name == "main":
uvicorn.run(app, host="0.0.0.0", port=int(os.getenv("PORT", 8000)))
