import asyncio
import logging
import os
from pathlib import Path
import re
import sqlite3
import time

from aiogram import Bot, Dispatcher, F, types
from aiogram.filters import Command
from aiogram.types import KeyboardButton, ReplyKeyboardMarkup

# konfig
API_TOKEN = os.getenv("TOKEN")
MANAGERS = [1218705191]
DB_PATH = Path(__file__).resolve().with_name("crm_final.db")

logging.basicConfig(level=logging.INFO)

bot = Bot(token=API_TOKEN)
dp = Dispatcher()

# db
conn = sqlite3.connect(DB_PATH)
cursor = conn.cursor()

cursor.execute(
    """
    CREATE TABLE IF NOT EXISTS leads (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER,
        username TEXT,
        name TEXT,
        phone TEXT,
        service TEXT,
        status TEXT DEFAULT 'NEW',
        manager_id INTEGER,
        created_at REAL
    )
    """
)
conn.commit()

cursor.execute(
    """
    CREATE TABLE IF NOT EXISTS blacklist (
        user_id INTEGER PRIMARY KEY,
        username TEXT,
        name TEXT,
        phone TEXT,
        blocked_by INTEGER,
        created_at REAL
    )
    """
)
conn.commit()


def ensure_column(column_name: str, definition: str) -> None:
    cursor.execute("PRAGMA table_info(leads)")
    columns = [row[1] for row in cursor.fetchall()]
    if column_name not in columns:
        cursor.execute(f"ALTER TABLE leads ADD COLUMN {column_name} {definition}")
        conn.commit()


ensure_column("status", "TEXT DEFAULT 'NEW'")
ensure_column("manager_id", "INTEGER")
ensure_column("created_at", "REAL")

cursor.execute("UPDATE leads SET status = 'VIEWED' WHERE status = 'DONE'")
conn.commit()

# state
state = {}
panel = {}
waiting_managers = set()
waiting_counts = {}
manager_state = {}

SERVICES = {
    "Допуск СРО": "Допуск СРО (строительство, проектирование, изыскание). Поможем подобрать формат и список документов.",
    "Проверки СРО": "Поможем подготовиться к проверкам СРО и закрыть замечания без лишней суеты.",
    "НРС / документы": "Подготовим и проверим документы для включения специалистов в НРС.",
    "Специалисты НОСТРОЙ / НОПРИЗ": "Подскажем по специалистам НОСТРОЙ и НОПРИЗ: аренда или постоянная основа.",
    "Обучение / повышение квалификации": "Подберем обучение и повышение квалификации для сотрудников и руководителей.",
    "Лицензии МЧС / Минкульт": "Проконсультируем по лицензиям МЧС и Минкульт и по этапам оформления.",
    "Сертификаты ИСО": "Поможем с сертификатами ИСО, СОУТ и СУОТ под вашу задачу.",
    "Охрана труда": "Подскажем по охране труда, работам на высоте и пожарно-техническому минимуму.",
}

STATUS_LABELS = {
    "NEW": "Новая",
    "ACCEPTED": "Принята",
    "VIEWED": "Просмотренно",
    "BLACKLISTED": "Черный список",
}

#              MENUS
user_menu = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="Допуск СРО"), KeyboardButton(text="Проверки СРО")],
        [KeyboardButton(text="НРС / документы"), KeyboardButton(text="Специалисты НОСТРОЙ / НОПРИЗ")],
        [KeyboardButton(text="Обучение / повышение квалификации"), KeyboardButton(text="Лицензии МЧС / Минкульт")],
        [KeyboardButton(text="Сертификаты ИСО"), KeyboardButton(text="Охрана труда")],
    ],
    resize_keyboard=True,
)

admin_menu = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="📥 Заявки"), KeyboardButton(text="📊 Статистика")],
        [KeyboardButton(text="🚫 Черный список")],
    ],
    resize_keyboard=True,
)

name_menu = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="⬅️ Назад")],
    ],
    resize_keyboard=True,
)

phone_menu = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="⬅️ Назад")],
        [KeyboardButton(text="❌ Отмена")],
    ],
    resize_keyboard=True,
)

lead_menu = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="◀️ Предыдущая"), KeyboardButton(text="▶️ Следующая")],
        [KeyboardButton(text="✅ Принять"), KeyboardButton(text="👁 Просмотренно")],
        [KeyboardButton(text="🚫 В черный список"), KeyboardButton(text="⏳ Режим ожидания")],
        [KeyboardButton(text="🏠 Меню менеджера")],
    ],
    resize_keyboard=True,
)


#          HELPERS 
def is_manager(uid: int) -> bool:
    return uid in MANAGERS


def reset_user(uid: int) -> None:
    state.pop(uid, None)


def reset_manager_state(uid: int) -> None:
    manager_state.pop(uid, None)


def format_status(status: str) -> str:
    return STATUS_LABELS.get(status, status)


def set_waiting_state(uid: int, enabled: bool) -> None:
    if enabled:
        waiting_managers.add(uid)
        waiting_counts[uid] = len(get_manager_rows(uid))
        return

    waiting_managers.discard(uid)
    waiting_counts.pop(uid, None)


def normalize_phone(phone_text: str):
    if re.search(r"[A-Za-zА-Яа-я]", phone_text):
        return None

    digits = "".join(ch for ch in phone_text if ch.isdigit())
    if len(digits) < 10 or len(digits) > 15:
        return None

    return digits


def is_blacklisted(uid: int) -> bool:
    cursor.execute("SELECT 1 FROM blacklist WHERE user_id = ?", (uid,))
    return cursor.fetchone() is not None


def has_duplicate_service_request(uid: int, service: str) -> bool:
    cursor.execute(
        """
        SELECT 1
        FROM leads
        WHERE user_id = ?
          AND service = ?
          AND status IN ('NEW', 'ACCEPTED')
        LIMIT 1
        """,
        (uid, service),
    )
    return cursor.fetchone() is not None


def get_manager_rows(uid: int):
    cursor.execute(
        """
        SELECT *
        FROM leads
        WHERE manager_id = ?
          AND status NOT IN ('VIEWED', 'ACCEPTED', 'BLACKLISTED')
        ORDER BY id DESC
        """,
        (uid,),
    )
    return cursor.fetchall()


def get_blacklist_rows():
    cursor.execute(
        """
        SELECT user_id, username, name, phone, created_at
        FROM blacklist
        ORDER BY created_at DESC, user_id DESC
        """
    )
    return cursor.fetchall()


def format_blacklist_user(row) -> str:
    username = row[1]
    name = row[2]

    if username and username != "нет username":
        return username

    if name:
        return name

    return f"ID {row[0]}"


def get_current_lead(uid: int):
    manager_panel = panel.get(uid)
    if not manager_panel:
        return None

    rows = manager_panel.get("rows", [])
    index = manager_panel.get("i", 0)

    if not rows or index < 0 or index >= len(rows):
        return None

    return rows[index]


def refresh_panel(uid: int) -> None:
    rows = get_manager_rows(uid)
    current_index = panel.get(uid, {}).get("i", 0)

    if rows:
        current_index = min(current_index, len(rows) - 1)
    else:
        current_index = 0

    panel[uid] = {"rows": rows, "i": current_index}


def set_latest_lead(uid: int) -> None:
    rows = get_manager_rows(uid)
    panel[uid] = {"rows": rows, "i": 0}


def get_watch_button_text(uid: int) -> str:
    new_count = len(get_manager_rows(uid))
    if new_count > 1:
        return "Посмотреть заявки"
    return "Посмотреть заявку"


def get_waiting_alert_menu(uid: int) -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=get_watch_button_text(uid))],
            [KeyboardButton(text="🏠 Меню менеджера")],
        ],
        resize_keyboard=True,
    )


async def send_no_leads(message: types.Message) -> None:
    set_waiting_state(message.from_user.id, True)
    await message.answer(
        "К сожалению, нету новых заявок(",
        reply_markup=admin_menu,
    )


async def send_waiting_mode(message: types.Message) -> None:
    reset_manager_state(message.from_user.id)
    set_waiting_state(message.from_user.id, True)
    await message.answer(
        "⏳ Режим ожидания заявок\nПодождем пока кто-нибудь пришлет заявку.",
        reply_markup=admin_menu,
    )


async def send_manager_panel(message: types.Message) -> None:
    reset_manager_state(message.from_user.id)
    set_waiting_state(message.from_user.id, True)
    memo_text = (
        "👨‍💼 CRM PANEL\n\n"
        "Памятка для HR:\n"
        "📥 Заявки - открыть очередь новых и непросмотренных заявок.\n"
        "📊 Статистика - посмотреть общую статистику по заявкам.\n"
        "🚫 Черный список - открыть список заблокированных пользователей и разблокировать по номеру.\n"
        "✅ Принять - отметить заявку как принятую, отправить уведомление клиенту и убрать ее из очереди.\n"
        "👁 Просмотренно - убрать просмотренную заявку из очереди.\n"
        "🚫 В черный список - заблокировать пользователя за спам и убрать его заявки из очереди.\n"
        "⏳ Режим ожидания - это статус ожидания заявок, когда HR ждет новые обращения.\n"
        "◀️ Предыдущая / ▶️ Следующая - переключение между новыми заявками.\n"
        "🏠 Меню менеджера - вернуться в главное меню HR.\n\n"
        "Приятной работы!"
    )
    await message.answer(memo_text, reply_markup=admin_menu)


async def send_blacklist_panel(message: types.Message) -> None:
    uid = message.from_user.id
    reset_manager_state(uid)
    rows = get_blacklist_rows()

    if not rows:
        await message.answer("Черный список пока пуст.", reply_markup=admin_menu)
        return

    manager_state[uid] = {
        "mode": "blacklist_unban",
        "items": rows,
    }

    text = "🚫 Черный список:\n\n"
    for index, row in enumerate(rows, start=1):
        text += f"{index}: {format_blacklist_user(row)}\n"

    text += "\nКого вы хотите разблокировать? Выберите число которого хотите разблокировать."
    await message.answer(text, reply_markup=admin_menu)


async def notify_waiting_manager(uid: int) -> None:
    new_count = len(get_manager_rows(uid))
    previous_count = waiting_counts.get(uid, 0)

    if uid not in waiting_managers or new_count <= previous_count:
        return

    added_count = new_count - previous_count
    waiting_counts[uid] = new_count

    if added_count == 1:
        text = "📥 Вам пришла 1 заявка, нажмите на «📥 Заявки», чтобы посмотреть."
    else:
        text = f"📥 Вам пришло {added_count} заявок, нажмите на «📥 Заявки», чтобы посмотреть."

    await bot.send_message(
        uid,
        text,
        reply_markup=admin_menu,
    )


async def show_lead(message: types.Message) -> None:
    uid = message.from_user.id
    reset_manager_state(uid)
    refresh_panel(uid)
    lead = get_current_lead(uid)

    if not lead:
        await send_no_leads(message)
        return

    total = len(panel[uid]["rows"])
    current = panel[uid]["i"] + 1

    await message.answer(
        f"📥 Заявка {current}/{total}\n"
        f"🆔 ID: #{lead[0]}\n"
        f"👤 Имя: {lead[3]}\n"
        f"📞 Телефон: {lead[4]}\n"
        f"📌 Услуга: {lead[5]}\n"
        f"📊 Статус: {format_status(lead[6])}\n"
        f"💬 Username: {lead[2]}",
        reply_markup=lead_menu,
    )


async def change_status(message: types.Message, new_status: str, notify_client: bool = False) -> None:
    uid = message.from_user.id
    lead = get_current_lead(uid)

    if not lead:
        await send_no_leads(message)
        return

    lead_id = lead[0]
    client_id = lead[1]
    service_name = lead[5]

    cursor.execute(
        "UPDATE leads SET status = ? WHERE id = ?",
        (new_status, lead_id),
    )
    conn.commit()

    await message.answer(
        f"Статус заявки #{lead_id}: {format_status(new_status)}",
        reply_markup=lead_menu,
    )

    if notify_client:
        await bot.send_message(
            client_id,
            (
                f"✅ Ваша заявка #{lead_id} принята.\n"
                f"📌 Услуга: {service_name}\n"
                "Менеджер скоро свяжется с вами."
            ),
            reply_markup=user_menu,
        )

    refresh_panel(uid)
    if panel.get(uid, {}).get("rows"):
        await show_lead(message)
        return

    await send_waiting_mode(message)


# START
@dp.message(Command("start"))
async def start(message: types.Message):
    if is_manager(message.from_user.id):
        await send_manager_panel(message)
    else:
        await message.answer("Здравствуйте 👋\nВыберите услугу:", reply_markup=user_menu)


# SERVICE
@dp.message(F.text.in_(list(SERVICES.keys())))
async def service(message: types.Message):
    uid = message.from_user.id

    if is_blacklisted(uid):
        await message.answer(
            "Ваш профиль находится в черном списке. Подача новых заявок недоступна.",
            reply_markup=user_menu,
        )
        return

    if has_duplicate_service_request(uid, message.text):
        await message.answer(
            "Вы уже отправили заявку на эту услугу, подождите пожалуйста когда с вами свяжется менеджер.",
            reply_markup=user_menu,
        )
        return

    state[message.from_user.id] = {
        "step": "name",
        "service": message.text,
    }

    await message.answer(
        f"📌 Вы выбрали: {message.text}\n\n"
        f"{SERVICES[message.text]}\n\n"
        "Введите ваше имя:",
        reply_markup=name_menu,
    )


# Cancel(XZ KAK RABOTAET)
@dp.message(F.text == "❌ Отмена")
async def cancel(message: types.Message):
    if is_manager(message.from_user.id):
        reset_manager_state(message.from_user.id)
        await message.answer("Действие отменено", reply_markup=admin_menu)
        return

    reset_user(message.from_user.id)
    await message.answer("Отменено. Выберите услугу:", reply_markup=user_menu)


# ---------------- BACK ----------------
@dp.message(F.text == "⬅️ Назад")
async def back(message: types.Message):
    uid = message.from_user.id

    if is_manager(uid):
        reset_manager_state(uid)
        await message.answer("Меню менеджера", reply_markup=admin_menu)
        return

    if uid not in state:
        await message.answer("Выберите услугу:", reply_markup=user_menu)
        return

    if state[uid]["step"] == "phone":
        state[uid]["step"] = "name"
        await message.answer("Введите ваше имя:", reply_markup=name_menu)
        return

    reset_user(uid)
    await message.answer("Выберите услугу:", reply_markup=user_menu)


# Admin Leads
@dp.message(F.text == "📥 Заявки")
async def leads(message: types.Message):
    if not is_manager(message.from_user.id):
        return

    reset_manager_state(message.from_user.id)
    refresh_panel(message.from_user.id)

    if not panel[message.from_user.id]["rows"]:
        await send_no_leads(message)
        return

    set_waiting_state(message.from_user.id, False)
    await show_lead(message)


@dp.message(F.text.in_(["Посмотреть заявку", "Посмотреть заявки"]))
async def watch_waiting_leads(message: types.Message):
    if not is_manager(message.from_user.id):
        return

    reset_manager_state(message.from_user.id)
    refresh_panel(message.from_user.id)

    if not panel.get(message.from_user.id, {}).get("rows"):
        await send_no_leads(message)
        return

    set_waiting_state(message.from_user.id, False)
    await show_lead(message)


# ADMINKA
@dp.message(F.text == "📊 Статистика")
async def stats(message: types.Message):
    if not is_manager(message.from_user.id):
        return

    reset_manager_state(message.from_user.id)
    cursor.execute(
        "SELECT COUNT(*) FROM leads WHERE manager_id = ?",
        (message.from_user.id,),
    )
    total = cursor.fetchone()[0]

    if total == 0:
        await message.answer(
            "К сожалению, заявок пока нет(",
            reply_markup=admin_menu,
        )
        return

    cursor.execute(
        """
        SELECT status, COUNT(*)
        FROM leads
        WHERE manager_id = ?
        GROUP BY status
        """,
        (message.from_user.id,),
    )
    status_data = cursor.fetchall()

    cursor.execute(
        """
        SELECT service, COUNT(*)
        FROM leads
        WHERE manager_id = ?
        GROUP BY service
        ORDER BY COUNT(*) DESC
        """,
        (message.from_user.id,),
    )
    service_data = cursor.fetchall()

    text = f"📊 Всего заявок: {total}\n\n"
    text += "По статусам:\n"
    for status, count in status_data:
        text += f"{format_status(status)}: {count}\n"

    text += "\nПо услугам:\n"
    for service_name, count in service_data:
        text += f"{service_name}: {count}\n"

    await message.answer(text, reply_markup=admin_menu)


@dp.message(F.text == "🚫 Черный список")
async def blacklist_panel(message: types.Message):
    if not is_manager(message.from_user.id):
        return

    set_waiting_state(message.from_user.id, False)
    await send_blacklist_panel(message)


# Manager
@dp.message(F.text == "▶️ Следующая")
async def next_lead(message: types.Message):
    if not is_manager(message.from_user.id):
        return

    reset_manager_state(message.from_user.id)
    set_waiting_state(message.from_user.id, False)
    refresh_panel(message.from_user.id)
    if not panel.get(message.from_user.id, {}).get("rows"):
        await send_no_leads(message)
        return

    panel[message.from_user.id]["i"] = min(
        panel[message.from_user.id]["i"] + 1,
        len(panel[message.from_user.id]["rows"]) - 1,
    )
    await show_lead(message)


@dp.message(F.text == "◀️ Предыдущая")
async def prev_lead(message: types.Message):
    if not is_manager(message.from_user.id):
        return

    reset_manager_state(message.from_user.id)
    set_waiting_state(message.from_user.id, False)
    refresh_panel(message.from_user.id)
    if not panel.get(message.from_user.id, {}).get("rows"):
        await send_no_leads(message)
        return

    panel[message.from_user.id]["i"] = max(
        panel[message.from_user.id]["i"] - 1,
        0,
    )
    await show_lead(message)


@dp.message(F.text == "✅ Принять")
async def accept_lead(message: types.Message):
    if not is_manager(message.from_user.id):
        return

    reset_manager_state(message.from_user.id)
    set_waiting_state(message.from_user.id, False)
    await change_status(message, "ACCEPTED", notify_client=True)


@dp.message(F.text == "👁 Просмотренно")
async def finish_lead(message: types.Message):
    if not is_manager(message.from_user.id):
        return

    reset_manager_state(message.from_user.id)
    set_waiting_state(message.from_user.id, False)
    await change_status(message, "VIEWED")


@dp.message(F.text == "🚫 В черный список")
async def blacklist_current_lead(message: types.Message):
    if not is_manager(message.from_user.id):
        return

    reset_manager_state(message.from_user.id)
    set_waiting_state(message.from_user.id, False)
    lead = get_current_lead(message.from_user.id)

    if not lead:
        await send_no_leads(message)
        return

    cursor.execute(
        """
        INSERT OR REPLACE INTO blacklist (
            user_id, username, name, phone, blocked_by, created_at
        )
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (lead[1], lead[2], lead[3], lead[4], message.from_user.id, time.time()),
    )
    cursor.execute(
        """
        UPDATE leads
        SET status = 'BLACKLISTED'
        WHERE user_id = ?
          AND status NOT IN ('VIEWED', 'ACCEPTED', 'BLACKLISTED')
        """,
        (lead[1],),
    )
    conn.commit()

    await message.answer(
        f"Пользователь {format_blacklist_user((lead[1], lead[2], lead[3], lead[4], None))} добавлен в черный список.",
        reply_markup=lead_menu,
    )

    refresh_panel(message.from_user.id)
    if panel.get(message.from_user.id, {}).get("rows"):
        await show_lead(message)
        return

    await send_waiting_mode(message)


@dp.message(F.text == "⏳ Режим ожидания")
async def waiting_mode(message: types.Message):
    if not is_manager(message.from_user.id):
        return

    await send_waiting_mode(message)


@dp.message(F.text == "🏠 Меню менеджера")
async def manager_home(message: types.Message):
    if not is_manager(message.from_user.id):
        return

    set_waiting_state(message.from_user.id, False)
    await send_manager_panel(message)


#  FORM FLOW
@dp.message()
async def form(message: types.Message):
    uid = message.from_user.id

    if is_manager(uid):
        current_manager_state = manager_state.get(uid)
        if not current_manager_state or current_manager_state.get("mode") != "blacklist_unban":
            return

        if not message.text or not message.text.strip().isdigit():
            await message.answer(
                "Введите число из списка, чтобы разблокировать пользователя.",
                reply_markup=admin_menu,
            )
            return

        index = int(message.text.strip()) - 1
        items = current_manager_state["items"]

        if index < 0 or index >= len(items):
            await message.answer(
                "Такого номера нет в списке. Введите корректное число.",
                reply_markup=admin_menu,
            )
            return

        selected_user = items[index]
        cursor.execute("DELETE FROM blacklist WHERE user_id = ?", (selected_user[0],))
        conn.commit()

        await message.answer(
            f"Пользователь {format_blacklist_user(selected_user)} разблокирован.",
            reply_markup=admin_menu,
        )
        await send_blacklist_panel(message)
        return

    if uid not in state:
        return

    user_state = state[uid]

    if user_state["step"] == "name":
        user_state["name"] = message.text.strip()
        user_state["step"] = "phone"
        await message.answer("📞 Введите телефон:", reply_markup=phone_menu)
        return

    if user_state["step"] == "phone":
        if is_blacklisted(uid):
            reset_user(uid)
            await message.answer(
                "Ваш профиль находится в черном списке. Подача новых заявок недоступна.",
                reply_markup=user_menu,
            )
            return

        if has_duplicate_service_request(uid, user_state["service"]):
            reset_user(uid)
            await message.answer(
                "Вы уже отправили заявку на эту услугу, подождите пожалуйста когда с вами свяжется менеджер.",
                reply_markup=user_menu,
            )
            return

        raw_phone = message.text.strip()
        normalized_phone = normalize_phone(raw_phone)

        if not normalized_phone:
            await message.answer(
                "Пожалуйста, введите номер телефона цифрами. Без букв. Пример: 79991234567",
                reply_markup=phone_menu,
            )
            return

        user_state["phone"] = normalized_phone

        username = f"@{message.from_user.username}" if message.from_user.username else "нет username"
        manager_id = MANAGERS[0]
        created_at = time.time()

        cursor.execute(
            """
            INSERT INTO leads (
                user_id, username, name, phone, service,
                status, manager_id, created_at
            )
            VALUES (?, ?, ?, ?, ?, 'NEW', ?, ?)
            """,
            (
                uid,
                username,
                user_state["name"],
                user_state["phone"],
                user_state["service"],
                manager_id,
                created_at,
            ),
        )
        conn.commit()

        lead_id = cursor.lastrowid
        set_latest_lead(manager_id)

        await bot.send_message(
            uid,
            (
                f"✅ Заявка принята!\n"
                f"🆔 ID: #{lead_id}\n"
                f"📌 Услуга: {user_state['service']}\n\n"
                f"{SERVICES[user_state['service']]}\n"
                "Мы свяжемся с вами в ближайшее время."
            ),
            reply_markup=user_menu,
        )

        if manager_id in waiting_managers:
            await notify_waiting_manager(manager_id)
        else:
            await bot.send_message(
                manager_id,
                (
                    f"📥 Новая заявка #{lead_id}\n"
                    f"👤 {user_state['name']}\n"
                    f"📞 {user_state['phone']}\n"
                    f"📌 {user_state['service']}\n"
                    f"💬 {username}\n"
                    "Статус: Новая"
                ),
                reply_markup=lead_menu,
            )

        reset_user(uid)


#  RUN
async def main():
    logging.info("CRM BOT STARTED")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
