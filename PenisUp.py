import asyncio
import os
import random
import sqlite3
import time

from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import (
    BotCommand,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

TOKEN = os.getenv("BOT_TOKEN") or os.getenv("TOKEN") or os.getenv("TELEGRAM_BOT_TOKEN")
ADMIN_IDS = {int(x) for x in os.getenv("ADMIN_IDS", "").replace(" ", "").split(",") if x.isdigit()}
START_BALANCE = 1000
DAILY_BONUS = 500
DATA_DIR = os.getenv("DATA_DIR", "/app/data")
try:
    os.makedirs(DATA_DIR, exist_ok=True)
except OSError:
    DATA_DIR = "."
DB_PATH = os.getenv("DB_PATH", os.path.join(DATA_DIR, "casino.db"))

db = sqlite3.connect(DB_PATH)
db.executescript(
    """
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY, name TEXT, balance INTEGER, last_daily INTEGER DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS promos (
        code TEXT PRIMARY KEY, amount INTEGER, max_uses INTEGER, used INTEGER DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS promo_uses (
        code TEXT, user_id INTEGER, PRIMARY KEY (code, user_id)
    );
    """
)
db.commit()


# ---------- helpers ----------
def get_user(uid, name):
    row = db.execute("SELECT balance, last_daily FROM users WHERE id=?", (uid,)).fetchone()
    if row is None:
        db.execute("INSERT INTO users (id, name, balance) VALUES (?, ?, ?)", (uid, name, START_BALANCE))
        db.commit()
        return START_BALANCE, 0
    db.execute("UPDATE users SET name=? WHERE id=?", (name, uid))
    db.commit()
    return row


def change_balance(uid, delta):
    db.execute("UPDATE users SET balance = balance + ? WHERE id=?", (delta, uid))
    db.commit()


def parse_bet(token, balance):
    if not token:
        return None, "Укажи ставку, например: /slots 100"
    token = token.lower()
    if token in ("all", "все", "всё"):
        bet = balance
    elif token.isdigit():
        bet = int(token)
    else:
        return None, "Ставка должна быть числом."
    if bet <= 0:
        return None, "Ставка должна быть больше нуля."
    if bet > balance:
        return None, f"Недостаточно звёзд. Баланс: {balance} ⭐"
    return bet, None


def args_of(command):
    return (command.args or "").split()


def fmt_mult(x):
    return f"x{x:g}"


bot = Bot(TOKEN)
dp = Dispatcher()

HELP = (
    "🎰 Режимы:\n"
    "/slots <ставка> — автомат (x12 / x25)\n"
    "/flip <ставка> <орел|решка> — x2\n"
    "/dice <ставка> <1-6> — угадай число (x5)\n"
    "/highlow <ставка> <больше|меньше> — кубик, x1.9\n"
    "/darts <ставка> — дартс 🎯 (до x4)\n"
    "/basket <ставка> — баскетбол 🏀 (до x2.5)\n"
    "/football <ставка> — футбол ⚽ (x1.5)\n"
    "/bowling <ставка> — боулинг 🎳 (до x4)\n"
    "/roulette <ставка> <красное|черное|чет|нечет|0-36>\n"
    "/wheel <ставка> — колесо фортуны (до x5)\n"
    "/crash <ставка> <множитель> — краш, например /crash 100 2.5\n"
    "/blackjack <ставка> — блэкджек\n\n"
    "🎁 NFT-подарки:\n"
    "/shop — магазин подарков\n"
    "/buygift <номер> — купить подарок\n"
    "/gifts — мои подарки\n"
    "/upgrade <id> — улучшить подарок до NFT\n"
    "/sellgift <id> — продать (70% цены)\n"
    "/sendgift <id> — подарить игроку (ответом на сообщение)\n\n"
    "💼 Прочее:\n"
    "/balance — баланс\n"
    "/daily — ежедневный бонус\n"
    "/promo <код> — активировать промокод\n"
    "/pay <сумма> — перевод (ответом на сообщение игрока)\n"
    "/top — топ игроков\n\n"
    "Ставку можно писать словом all."
)


# ---------- basic ----------
@dp.message(CommandStart())
async def start(m: Message):
    bal, _ = get_user(m.from_user.id, m.from_user.full_name)
    await m.answer(f"🎰 Добро пожаловать, {m.from_user.full_name}!\nБаланс: {bal} ⭐ (звёзды виртуальные, это не настоящие Telegram Stars)\n\n{HELP}")


@dp.message(Command("help"))
async def help_cmd(m: Message):
    await m.answer(HELP)


@dp.message(Command("balance"))
async def balance(m: Message):
    bal, _ = get_user(m.from_user.id, m.from_user.full_name)
    await m.answer(f"💰 Баланс: {bal} ⭐")


@dp.message(Command("daily"))
async def daily(m: Message):
    bal, last = get_user(m.from_user.id, m.from_user.full_name)
    now = int(time.time())
    left = 24 * 3600 - (now - last)
    if left > 0:
        await m.answer(f"⏳ Бонус будет доступен через {left // 3600} ч {(left % 3600) // 60} мин.")
        return
    change_balance(m.from_user.id, DAILY_BONUS)
    db.execute("UPDATE users SET last_daily=? WHERE id=?", (now, m.from_user.id))
    db.commit()
    await m.answer(f"🎁 +{DAILY_BONUS} ⭐! Баланс: {bal + DAILY_BONUS} ⭐")


@dp.message(Command("top"))
async def top(m: Message):
    rows = db.execute("SELECT name, balance FROM users ORDER BY balance DESC LIMIT 10").fetchall()
    lines = [f"{i}. {n} — {b} ⭐" for i, (n, b) in enumerate(rows, 1)]
    await m.answer("🏆 Топ игроков:\n" + "\n".join(lines))


@dp.message(Command("pay"))
async def pay(m: Message, command: CommandObject):
    uid = m.from_user.id
    bal, _ = get_user(uid, m.from_user.full_name)
    if not m.reply_to_message or not m.reply_to_message.from_user:
        await m.answer("Ответьте командой /pay <сумма> на сообщение игрока.")
        return
    to = m.reply_to_message.from_user
    if to.is_bot or to.id == uid:
        await m.answer("Этому пользователю перевести нельзя.")
        return
    amount, err = parse_bet((args_of(command) or [None])[0], bal)
    if err:
        await m.answer(err)
        return
    get_user(to.id, to.full_name)
    change_balance(uid, -amount)
    change_balance(to.id, amount)
    await m.answer(f"✅ Переведено {amount} ⭐ игроку {to.full_name}")


# ---------- promo codes ----------
@dp.message(Command("promo"))
async def promo(m: Message, command: CommandObject):
    uid = m.from_user.id
    get_user(uid, m.from_user.full_name)
    if not command.args:
        await m.answer("Использование: /promo КОД")
        return
    code = command.args.strip().upper()
    row = db.execute("SELECT amount, max_uses, used FROM promos WHERE code=?", (code,)).fetchone()
    if row is None:
        await m.answer("❌ Промокод не найден.")
        return
    amount, max_uses, used = row
    if used >= max_uses:
        await m.answer("😔 Промокод закончился.")
        return
    if db.execute("SELECT 1 FROM promo_uses WHERE code=? AND user_id=?", (code, uid)).fetchone():
        await m.answer("Вы уже активировали этот промокод.")
        return
    db.execute("INSERT INTO promo_uses (code, user_id) VALUES (?, ?)", (code, uid))
    db.execute("UPDATE promos SET used = used + 1 WHERE code=?", (code,))
    db.commit()
    change_balance(uid, amount)
    bal, _ = get_user(uid, m.from_user.full_name)
    await m.answer(f"🎉 Промокод активирован! +{amount} ⭐\n💰 Баланс: {bal} ⭐")


def is_admin(m: Message):
    return m.from_user.id in ADMIN_IDS


@dp.message(Command("addpromo"))
async def addpromo(m: Message, command: CommandObject):
    if not is_admin(m):
        return
    a = args_of(command)
    if len(a) != 3 or not a[1].isdigit() or not a[2].isdigit():
        await m.answer("Формат: /addpromo КОД СУММА КОЛИЧЕСТВО_АКТИВАЦИЙ")
        return
    code = a[0].upper()
    db.execute(
        "INSERT OR REPLACE INTO promos (code, amount, max_uses, used) VALUES (?, ?, ?, 0)",
        (code, int(a[1]), int(a[2])),
    )
    db.execute("DELETE FROM promo_uses WHERE code=?", (code,))
    db.commit()
    await m.answer(f"✅ Промокод {code}: {a[1]} ⭐, активаций: {a[2]}")


@dp.message(Command("delpromo"))
async def delpromo(m: Message, command: CommandObject):
    if not is_admin(m):
        return
    if not command.args:
        await m.answer("Формат: /delpromo КОД")
        return
    code = command.args.strip().upper()
    db.execute("DELETE FROM promos WHERE code=?", (code,))
    db.execute("DELETE FROM promo_uses WHERE code=?", (code,))
    db.commit()
    await m.answer(f"🗑 Промокод {code} удалён.")


@dp.message(Command("promos"))
async def promos(m: Message):
    if not is_admin(m):
        return
    rows = db.execute("SELECT code, amount, used, max_uses FROM promos").fetchall()
    if not rows:
        await m.answer("Промокодов нет.")
        return
    await m.answer("\n".join(f"{c} — {a} ⭐ ({u}/{mx})" for c, a, u, mx in rows))


@dp.message(Command("give"))
async def give(m: Message, command: CommandObject):
    if not is_admin(m):
        return
    a = args_of(command)
    if len(a) != 2 or not a[0].isdigit() or not a[1].lstrip("-").isdigit():
        await m.answer("Формат: /give ID_ИГРОКА СУММА")
        return
    uid = int(a[0])
    if not db.execute("SELECT 1 FROM users WHERE id=?", (uid,)).fetchone():
        await m.answer("Игрок не найден (он должен хотя бы раз написать боту).")
        return
    change_balance(uid, int(a[1]))
    await m.answer("✅ Готово.")


# ---------- dice-based games ----------
def slots_mult(v):
    return 25 if v == 64 else 12 if v in (1, 22, 43) else 0


def darts_mult(v):
    return 4 if v == 6 else 1.5 if v == 5 else 0


def basket_mult(v):
    return 2.5 if v == 5 else 1.5 if v == 4 else 0


def football_mult(v):
    return 1.5 if v >= 3 else 0


def bowling_mult(v):
    return 4 if v == 6 else 1.5 if v == 5 else 0


async def settle(m, uid, bet, mult):
    if mult:
        win = int(bet * mult)
        change_balance(uid, win)
        text = f"🎉 {fmt_mult(mult)}! Выигрыш: {win} ⭐"
    else:
        text = f"😔 Не повезло. Проигрыш: {bet} ⭐"
    bal, _ = get_user(uid, m.from_user.full_name)
    await m.answer(f"{text}\n💰 Баланс: {bal} ⭐")


async def dice_game(m: Message, command: CommandObject, emoji, mult_fn):
    uid = m.from_user.id
    bal, _ = get_user(uid, m.from_user.full_name)
    bet, err = parse_bet((args_of(command) or [None])[0], bal)
    if err:
        await m.answer(err)
        return
    change_balance(uid, -bet)
    msg = await m.answer_dice(emoji=emoji)
    await asyncio.sleep(3)
    await settle(m, uid, bet, mult_fn(msg.dice.value))


@dp.message(Command("slots"))
async def slots(m: Message, command: CommandObject):
    await dice_game(m, command, "🎰", slots_mult)


@dp.message(Command("darts"))
async def darts(m: Message, command: CommandObject):
    await dice_game(m, command, "🎯", darts_mult)


@dp.message(Command("basket"))
async def basket(m: Message, command: CommandObject):
    await dice_game(m, command, "🏀", basket_mult)


@dp.message(Command("football"))
async def football(m: Message, command: CommandObject):
    await dice_game(m, command, "⚽", football_mult)


@dp.message(Command("bowling"))
async def bowling(m: Message, command: CommandObject):
    await dice_game(m, command, "🎳", bowling_mult)


@dp.message(Command("dice"))
async def dice_guess(m: Message, command: CommandObject):
    uid = m.from_user.id
    bal, _ = get_user(uid, m.from_user.full_name)
    a = args_of(command)
    if len(a) < 2 or a[1] not in "123456" or len(a[1]) != 1:
        await m.answer("Пример: /dice 100 4 (число от 1 до 6)")
        return
    bet, err = parse_bet(a[0], bal)
    if err:
        await m.answer(err)
        return
    change_balance(uid, -bet)
    msg = await m.answer_dice(emoji="🎲")
    await asyncio.sleep(3)
    await settle(m, uid, bet, 5 if msg.dice.value == int(a[1]) else 0)


@dp.message(Command("highlow"))
async def highlow(m: Message, command: CommandObject):
    uid = m.from_user.id
    bal, _ = get_user(uid, m.from_user.full_name)
    a = args_of(command)
    if len(a) < 2 or a[1].lower() not in ("больше", "меньше", "high", "low"):
        await m.answer("Пример: /highlow 100 больше\nБольше = 4-6, меньше = 1-3")
        return
    bet, err = parse_bet(a[0], bal)
    if err:
        await m.answer(err)
        return
    high = a[1].lower() in ("больше", "high")
    change_balance(uid, -bet)
    msg = await m.answer_dice(emoji="🎲")
    await asyncio.sleep(3)
    v = msg.dice.value
    await settle(m, uid, bet, 1.9 if (v >= 4) == high else 0)


# ---------- flip ----------
@dp.message(Command("flip"))
async def flip(m: Message, command: CommandObject):
    uid = m.from_user.id
    bal, _ = get_user(uid, m.from_user.full_name)
    a = args_of(command)
    if len(a) < 2:
        await m.answer("Пример: /flip 100 орел")
        return
    bet, err = parse_bet(a[0], bal)
    if err:
        await m.answer(err)
        return
    side = a[1].lower()
    if side in ("орел", "орёл", "heads"):
        choice = "орёл"
    elif side in ("решка", "tails"):
        choice = "решка"
    else:
        await m.answer("Выбери: орел или решка.")
        return
    result = random.choice(["орёл", "решка"])
    change_balance(uid, -bet)
    if result == choice:
        change_balance(uid, bet * 2)
        text = f"⭐ Выпал {result}. Ты выиграл {bet} ⭐!"
    else:
        text = f"⭐ Выпал {result}. Ты проиграл {bet} ⭐."
    bal, _ = get_user(uid, m.from_user.full_name)
    await m.answer(f"{text}\n💰 Баланс: {bal} ⭐")


# ---------- roulette ----------
RED = {1, 3, 5, 7, 9, 12, 14, 16, 18, 19, 21, 23, 25, 27, 30, 32, 34, 36}


@dp.message(Command("roulette"))
async def roulette(m: Message, command: CommandObject):
    uid = m.from_user.id
    bal, _ = get_user(uid, m.from_user.full_name)
    a = args_of(command)
    if len(a) < 2:
        await m.answer("Пример: /roulette 100 красное\nВарианты: красное, черное, чет, нечет, число 0-36")
        return
    bet, err = parse_bet(a[0], bal)
    if err:
        await m.answer(err)
        return
    c = a[1].lower().replace("ё", "е")
    if c in ("красное", "красный", "red", "к"):
        kind, mult = "red", 2
    elif c in ("черное", "черный", "black", "ч"):
        kind, mult = "black", 2
    elif c in ("чет", "even"):
        kind, mult = "even", 2
    elif c in ("нечет", "odd"):
        kind, mult = "odd", 2
    elif c.isdigit() and 0 <= int(c) <= 36:
        kind, mult = int(c), 36
    else:
        await m.answer("Неизвестная ставка. Варианты: красное, черное, чет, нечет, число 0-36")
        return
    n = random.randint(0, 36)
    color = "🟢" if n == 0 else "🔴" if n in RED else "⚫"
    if kind == "red":
        won = n in RED
    elif kind == "black":
        won = n != 0 and n not in RED
    elif kind == "even":
        won = n != 0 and n % 2 == 0
    elif kind == "odd":
        won = n % 2 == 1
    else:
        won = n == kind
    change_balance(uid, -bet)
    await m.answer(f"🎡 Выпало: {color} {n}")
    await settle(m, uid, bet, mult if won else 0)


# ---------- wheel ----------
WHEEL = [(0, 35), (0.5, 25), (1, 15), (2, 15), (3, 7), (5, 3)]


@dp.message(Command("wheel"))
async def wheel(m: Message, command: CommandObject):
    uid = m.from_user.id
    bal, _ = get_user(uid, m.from_user.full_name)
    bet, err = parse_bet((args_of(command) or [None])[0], bal)
    if err:
        await m.answer(err)
        return
    change_balance(uid, -bet)
    mult = random.choices([w[0] for w in WHEEL], weights=[w[1] for w in WHEEL])[0]
    await m.answer("🎡 Колесо крутится...")
    await asyncio.sleep(2)
    await settle(m, uid, bet, mult)


# ---------- crash ----------
@dp.message(Command("crash"))
async def crash(m: Message, command: CommandObject):
    uid = m.from_user.id
    bal, _ = get_user(uid, m.from_user.full_name)
    a = args_of(command)
    if len(a) < 2:
        await m.answer("Пример: /crash 100 2.5\nРакета взлетает до случайного множителя. Если он не ниже твоего — выигрыш.")
        return
    bet, err = parse_bet(a[0], bal)
    if err:
        await m.answer(err)
        return
    try:
        target = float(a[1].replace(",", "."))
    except ValueError:
        await m.answer("Множитель должен быть числом, например 2.5")
        return
    if not 1.1 <= target <= 100:
        await m.answer("Множитель: от 1.1 до 100.")
        return
    point = max(1.0, round(0.95 / (1 - random.random()), 2))
    change_balance(uid, -bet)
    await m.answer(f"🚀 Ракета улетела на x{point:.2f}")
    await settle(m, uid, bet, target if point >= target else 0)


# ---------- blackjack ----------
games = {}
SUITS = "♠♥♦♣"
RANKS = ["2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K", "A"]


def draw():
    return random.choice(RANKS) + random.choice(SUITS)


def hand_value(hand):
    total, aces = 0, 0
    for c in hand:
        r = c[:-1]
        if r == "A":
            total += 11
            aces += 1
        elif r in ("J", "Q", "K"):
            total += 10
        else:
            total += int(r)
    while total > 21 and aces:
        total -= 10
        aces -= 1
    return total


def bj_kb():
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🃏 Ещё", callback_data="bj_hit"),
                InlineKeyboardButton(text="✋ Хватит", callback_data="bj_stand"),
            ]
        ]
    )


def bj_text(g, reveal):
    d = " ".join(g["dealer"]) if reveal else f"{g['dealer'][0]} 🂠"
    dv = f" ({hand_value(g['dealer'])})" if reveal else ""
    return (
        f"🃏 Блэкджек, ставка {g['bet']} ⭐\n\n"
        f"Дилер: {d}{dv}\n"
        f"Вы: {' '.join(g['player'])} ({hand_value(g['player'])})"
    )


def bj_finish(uid, g):
    pv = hand_value(g["player"])
    if pv <= 21:
        while hand_value(g["dealer"]) < 17:
            g["dealer"].append(draw())
    dv = hand_value(g["dealer"])
    bet = g["bet"]
    if pv > 21:
        res = f"💥 Перебор! Проигрыш: {bet} ⭐"
    elif dv > 21 or pv > dv:
        change_balance(uid, bet * 2)
        res = f"🎉 Победа! Выигрыш: {bet} ⭐"
    elif pv == dv:
        change_balance(uid, bet)
        res = "🤝 Ничья, ставка возвращена."
    else:
        res = f"😔 Дилер выиграл. Проигрыш: {bet} ⭐"
    games.pop(uid, None)
    row = db.execute("SELECT balance FROM users WHERE id=?", (uid,)).fetchone()
    return f"{bj_text(g, True)}\n\n{res}\n💰 Баланс: {row[0]} ⭐"


@dp.message(Command("blackjack"))
async def blackjack(m: Message, command: CommandObject):
    uid = m.from_user.id
    bal, _ = get_user(uid, m.from_user.full_name)
    if uid in games:
        await m.answer("Сначала закончите текущую партию.")
        return
    bet, err = parse_bet((args_of(command) or [None])[0], bal)
    if err:
        await m.answer(err)
        return
    change_balance(uid, -bet)
    g = {"bet": bet, "player": [draw(), draw()], "dealer": [draw(), draw()]}
    games[uid] = g
    if hand_value(g["player"]) == 21:
        # блэкджек с раздачи: выплата 3:2
        if hand_value(g["dealer"]) == 21:
            change_balance(uid, bet)
            res = "🤝 У дилера тоже блэкджек. Ничья."
        else:
            change_balance(uid, int(bet * 2.5))
            res = f"🎉 БЛЭКДЖЕК! Выигрыш: {int(bet * 1.5)} ⭐"
        games.pop(uid, None)
        row = db.execute("SELECT balance FROM users WHERE id=?", (uid,)).fetchone()
        await m.answer(f"{bj_text(g, True)}\n\n{res}\n💰 Баланс: {row[0]} ⭐")
        return
    await m.answer(bj_text(g, False), reply_markup=bj_kb())


@dp.callback_query(F.data.in_({"bj_hit", "bj_stand"}))
async def bj_action(cb: CallbackQuery):
    uid = cb.from_user.id
    g = games.get(uid)
    if g is None:
        await cb.answer("Это не ваша партия или она уже закончена.", show_alert=True)
        return
    if cb.data == "bj_hit":
        g["player"].append(draw())
        if hand_value(g["player"]) < 21:
            await cb.message.edit_text(bj_text(g, False), reply_markup=bj_kb())
            await cb.answer()
            return
    await cb.message.edit_text(bj_finish(uid, g))
    await cb.answer()


# ---------- NFT gifts ----------
db.execute(
    "CREATE TABLE IF NOT EXISTS gifts ("
    "id INTEGER PRIMARY KEY AUTOINCREMENT, owner INTEGER, kind INTEGER, level INTEGER DEFAULT 0, "
    "serial INTEGER DEFAULT 0, backdrop TEXT DEFAULT '', pattern TEXT DEFAULT '')"
)
db.commit()

GIFTS = [
    ("🧸", "Мишка", 100),
    ("🌹", "Роза", 100),
    ("🎂", "Торт", 250),
    ("🚀", "Ракета", 250),
    ("🏆", "Кубок", 500),
    ("💍", "Кольцо", 500),
    ("💎", "Алмаз", 1000),
]
MULT = [1, 2, 4, 8, 16, 40]
LEVELS = ["Обычный подарок", "Редкий NFT", "Эпический NFT", "Легендарный NFT", "Мифический NFT", "Уникальный NFT"]
CHANCE = [100, 70, 50, 35, 20]  # шанс успеха улучшения с уровня 0..4
BACKDROPS = ["Чёрный", "Изумруд", "Сапфир", "Рубин", "Золото", "Космос"]
PATTERNS = ["Звёзды", "Снежинки", "Сердца", "Молнии", "Короны"]
MAX_LEVEL = len(MULT) - 1


def gift_value(kind, level):
    return GIFTS[kind][2] * MULT[level]


def upgrade_cost(kind, level):
    return int(gift_value(kind, level) * 0.6)


def gift_title(row):
    gid, _, kind, level, serial, backdrop, pattern = row
    emoji, name, _ = GIFTS[kind]
    if level == 0:
        return f"{emoji} {name} (ID {gid})"
    return f"{emoji} {name} #{serial} · {LEVELS[level]} · {backdrop}/{pattern} (ID {gid})"


def get_gift(uid, token):
    if not token or not token.isdigit():
        return None
    return db.execute(
        "SELECT id, owner, kind, level, serial, backdrop, pattern FROM gifts WHERE id=? AND owner=?",
        (int(token), uid),
    ).fetchone()


@dp.message(Command("shop"))
async def shop(m: Message):
    lines = [f"{i}. {e} {n} — {p} ⭐" for i, (e, n, p) in enumerate(GIFTS, 1)]
    await m.answer("🎁 Магазин подарков:\n" + "\n".join(lines) + "\n\nКупить: /buygift <номер>")


@dp.message(Command("buygift"))
async def buygift(m: Message, command: CommandObject):
    uid = m.from_user.id
    bal, _ = get_user(uid, m.from_user.full_name)
    a = args_of(command)
    if not a or not a[0].isdigit() or not 1 <= int(a[0]) <= len(GIFTS):
        await m.answer("Пример: /buygift 1 (номер из /shop)")
        return
    kind = int(a[0]) - 1
    price = GIFTS[kind][2]
    if bal < price:
        await m.answer(f"Не хватает звёзд. Нужно {price} ⭐, у вас {bal} ⭐")
        return
    change_balance(uid, -price)
    cur = db.execute("INSERT INTO gifts (owner, kind) VALUES (?, ?)", (uid, kind))
    db.commit()
    await m.answer(f"✅ Куплено: {GIFTS[kind][0]} {GIFTS[kind][1]} (ID {cur.lastrowid})\nУлучшить: /upgrade {cur.lastrowid}")


@dp.message(Command("gifts"))
async def my_gifts(m: Message):
    uid = m.from_user.id
    get_user(uid, m.from_user.full_name)
    rows = db.execute(
        "SELECT id, owner, kind, level, serial, backdrop, pattern FROM gifts WHERE owner=? ORDER BY id", (uid,)
    ).fetchall()
    if not rows:
        await m.answer("У вас пока нет подарков. Загляните в /shop")
        return
    out = []
    for r in rows[:30]:
        line = f"{gift_title(r)}\n   Цена: {gift_value(r[2], r[3])} ⭐"
        if r[3] < MAX_LEVEL:
            line += f" · улучшение: {upgrade_cost(r[2], r[3])} ⭐, шанс {CHANCE[r[3]]}%"
        else:
            line += " · максимальный уровень"
        out.append(line)
    await m.answer("🎒 Ваши подарки:\n\n" + "\n\n".join(out))


@dp.message(Command("upgrade"))
async def upgrade(m: Message, command: CommandObject):
    uid = m.from_user.id
    bal, _ = get_user(uid, m.from_user.full_name)
    g = get_gift(uid, (args_of(command) or [None])[0])
    if g is None:
        await m.answer("Подарок не найден. Пример: /upgrade 5 (ID смотрите в /gifts)")
        return
    gid, _, kind, level, *_ = g
    if level >= MAX_LEVEL:
        await m.answer("Этот подарок уже максимального уровня 👑")
        return
    cost = upgrade_cost(kind, level)
    if bal < cost:
        await m.answer(f"Для улучшения нужно {cost} ⭐, у вас {bal} ⭐")
        return
    change_balance(uid, -cost)
    if random.randint(1, 100) <= CHANCE[level]:
        if level == 0:
            serial = db.execute("SELECT COALESCE(MAX(serial), 0) + 1 FROM gifts").fetchone()[0]
            db.execute(
                "UPDATE gifts SET level=1, serial=?, backdrop=?, pattern=? WHERE id=?",
                (serial, random.choice(BACKDROPS), random.choice(PATTERNS), gid),
            )
        else:
            db.execute("UPDATE gifts SET level=level+1 WHERE id=?", (gid,))
        db.commit()
        new = get_gift(uid, str(gid))
        await m.answer(f"✨ Улучшение удалось!\n{gift_title(new)}\nЦена: {gift_value(new[2], new[3])} ⭐")
    else:
        await m.answer(f"💨 Улучшение не удалось. Потрачено {cost} ⭐, подарок остался у вас.")


@dp.message(Command("sellgift"))
async def sellgift(m: Message, command: CommandObject):
    uid = m.from_user.id
    get_user(uid, m.from_user.full_name)
    g = get_gift(uid, (args_of(command) or [None])[0])
    if g is None:
        await m.answer("Подарок не найден. Пример: /sellgift 5")
        return
    price = int(gift_value(g[2], g[3]) * 0.7)
    db.execute("DELETE FROM gifts WHERE id=?", (g[0],))
    db.commit()
    change_balance(uid, price)
    await m.answer(f"💰 Продано: {gift_title(g)}\nПолучено: {price} ⭐")


@dp.message(Command("sendgift"))
async def sendgift(m: Message, command: CommandObject):
    uid = m.from_user.id
    get_user(uid, m.from_user.full_name)
    if not m.reply_to_message or not m.reply_to_message.from_user:
        await m.answer("Ответьте командой /sendgift <id> на сообщение игрока.")
        return
    to = m.reply_to_message.from_user
    if to.is_bot or to.id == uid:
        await m.answer("Этому пользователю отправить нельзя.")
        return
    g = get_gift(uid, (args_of(command) or [None])[0])
    if g is None:
        await m.answer("Подарок не найден. Пример: /sendgift 5")
        return
    get_user(to.id, to.full_name)
    db.execute("UPDATE gifts SET owner=? WHERE id=?", (to.id, g[0]))
    db.commit()
    await m.answer(f"🎁 {gift_title(g)} отправлен игроку {to.full_name}")


# ---------- скрытая админ-команда (нет в /help и в меню) ----------
@dp.message(Command("deposit"))
async def deposit(m: Message, command: CommandObject):
    if not is_admin(m):
        return  # для остальных команда как будто не существует
    a = args_of(command)
    if len(a) != 1 or not a[0].isdigit() or not 0 <= int(a[0]) <= 1_000_000:
        await m.answer("Формат: /deposit <сумма от 0 до 1000000>")
        return
    amount = int(a[0])
    get_user(m.from_user.id, m.from_user.full_name)
    change_balance(m.from_user.id, amount)
    bal, _ = get_user(m.from_user.id, m.from_user.full_name)
    await m.answer(f"✅ Зачислено {amount} ⭐\n💰 Баланс: {bal} ⭐")


# ---------- run ----------
async def main():
    await bot.set_my_commands(
        [
            BotCommand(command="help", description="Список режимов"),
            BotCommand(command="slots", description="Слоты"),
            BotCommand(command="blackjack", description="Блэкджек"),
            BotCommand(command="roulette", description="Рулетка"),
            BotCommand(command="crash", description="Краш"),
            BotCommand(command="wheel", description="Колесо фортуны"),
            BotCommand(command="flip", description="Орёл или решка"),
            BotCommand(command="promo", description="Промокод"),
            BotCommand(command="daily", description="Ежедневный бонус"),
            BotCommand(command="balance", description="Баланс"),
            BotCommand(command="top", description="Топ игроков"),
            BotCommand(command="shop", description="Магазин NFT-подарков"),
            BotCommand(command="gifts", description="Мои подарки"),
        ]
    )
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
