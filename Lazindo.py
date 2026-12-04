import asyncio
import os
import random
import sqlite3
import time

from aiogram import Bot, Dispatcher, F
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import (
    BotCommand,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

# ---------- настройки ----------
TOKEN = os.getenv("BOT_TOKEN") or os.getenv("TOKEN") or os.getenv("TELEGRAM_BOT_TOKEN")
ADMIN_IDS = {int(x) for x in os.getenv("ADMIN_IDS", "").replace(" ", "").split(",") if x.isdigit()}
START_BALANCE = 1000
DAILY_BONUS = 500

# Джекпот в слотах: выплата x10000. Шанс "1 к N" за один спин.
# Можно менять без правки кода: переменная окружения JACKPOT_ONE_IN.
JACKPOT_X = 10000
try:
    JACKPOT_ONE_IN = max(1, int(os.getenv("JACKPOT_ONE_IN", "50000")))
except ValueError:
    JACKPOT_ONE_IN = 50000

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
    CREATE TABLE IF NOT EXISTS gifts (
        id INTEGER PRIMARY KEY AUTOINCREMENT, owner INTEGER, kind INTEGER, level INTEGER DEFAULT 0,
        serial INTEGER DEFAULT 0, backdrop TEXT DEFAULT '', pattern TEXT DEFAULT ''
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


def get_balance(uid):
    row = db.execute("SELECT balance FROM users WHERE id=?", (uid,)).fetchone()
    return row[0] if row else 0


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
    "🎰 Игры можно запускать кнопками: /menu\n\n"
    "Или командами:\n"
    "/slots <ставка> — слоты (💎 джекпот x10000)\n"
    "/flip <ставка> <орел|решка> — x2\n"
    "/dice <ставка> <1-6> — угадай число (x5)\n"
    "/highlow <ставка> <больше|меньше> — x1.9\n"
    "/darts, /basket, /football, /bowling <ставка>\n"
    "/roulette <ставка> <красное|черное|чет|нечет|0-36>\n"
    "/wheel <ставка> — колесо фортуны\n"
    "/crash <ставка> <множитель> — например /crash 100 2.5\n"
    "/blackjack <ставка> — блэкджек\n\n"
    "🎁 NFT-подарки:\n"
    "/shop, /buygift <номер>, /gifts, /upgrade <id>,\n"
    "/sellgift <id>, /sendgift <id> (ответом на сообщение)\n\n"
    "💼 Прочее:\n"
    "/balance, /daily, /top\n"
    "/promo <код> — промокод\n"
    "/pay <сумма> — перевод (ответом на сообщение игрока)\n\n"
    "Ставку можно писать словом all."
)


async def safe_edit(msg, text, kb=None):
    try:
        await msg.edit_text(text, reply_markup=kb)
    except TelegramBadRequest:
        pass  # например, "message is not modified"


# ---------- игровой движок ----------
RED = {1, 3, 5, 7, 9, 12, 14, 16, 18, 19, 21, 23, 25, 27, 30, 32, 34, 36}
WHEEL = [(0, 35), (0.5, 25), (1, 15), (2, 15), (3, 7), (5, 3)]

DICE_EMOJI = {
    "slots": "🎰",
    "darts": "🎯",
    "basket": "🏀",
    "football": "⚽",
    "bowling": "🎳",
    "dice": "🎲",
    "highlow": "🎲",
}


def slots_mult(v):
    return 20 if v == 64 else 9 if v in (1, 22, 43) else 0


def darts_mult(v):
    return 4 if v == 6 else 1.5 if v == 5 else 0


def basket_mult(v):
    return 2.5 if v == 5 else 1.5 if v == 4 else 0


def football_mult(v):
    return 1.5 if v >= 3 else 0


def bowling_mult(v):
    return 4 if v == 6 else 1.5 if v == 5 else 0


DICE_MULT = {
    "darts": darts_mult,
    "basket": basket_mult,
    "football": football_mult,
    "bowling": bowling_mult,
}


def settle(uid, name, bet, mult, prefix=""):
    if mult >= 1:
        win = int(bet * mult)
        change_balance(uid, win)
        text = f"🎉 {fmt_mult(mult)}! Выплата: {win} ⭐ (+{win - bet})"
    elif mult > 0:
        win = int(bet * mult)
        change_balance(uid, win)
        text = f"😐 {fmt_mult(mult)}: возврат {win} ⭐ (−{bet - win})"
    else:
        text = f"😔 Не повезло. Проигрыш: {bet} ⭐"
    bal, _ = get_user(uid, name)
    return f"{prefix}{text}\n💰 Баланс: {bal} ⭐"


def normalize_param(game, raw):
    """Возвращает (параметр, ошибка)."""
    if game in ("slots", "darts", "basket", "football", "bowling", "wheel"):
        return None, None
    raw = (raw or "").strip().lower().replace("ё", "е")
    if game == "flip":
        if raw in ("орел", "heads", "head", "о"):
            return "heads", None
        if raw in ("решка", "tails", "tail", "р"):
            return "tails", None
        return None, "Выберите: орел или решка. Пример: /flip 100 орел"
    if game == "dice":
        if raw in ("1", "2", "3", "4", "5", "6"):
            return int(raw), None
        return None, "Число от 1 до 6. Пример: /dice 100 4"
    if game == "highlow":
        if raw in ("больше", "high", "hi"):
            return "high", None
        if raw in ("меньше", "low", "lo"):
            return "low", None
        return None, "Выберите: больше или меньше. Пример: /highlow 100 больше"
    if game == "roulette":
        if raw in ("красное", "красный", "red", "к"):
            return "red", None
        if raw in ("черное", "черный", "black", "ч"):
            return "black", None
        if raw in ("чет", "even"):
            return "even", None
        if raw in ("нечет", "odd"):
            return "odd", None
        if raw == "zero":
            return 0, None
        if raw.isdigit() and 0 <= int(raw) <= 36:
            return int(raw), None
        return None, "Пример: /roulette 100 красное\nВарианты: красное, черное, чет, нечет, число 0-36"
    if game == "crash":
        try:
            x = float(raw.replace(",", "."))
        except ValueError:
            return None, "Пример: /crash 100 2.5 (множитель от 1.1 до 100)"
        if not 1.1 <= x <= 100:
            return None, "Множитель должен быть от 1.1 до 100."
        return round(x, 2), None
    return None, "Неизвестная игра."


async def run_game(target, uid, name, game, bet, raw=None, on_start=None):
    """Ставка списывается сразу. Возвращает (успех, текст)."""
    param, err = normalize_param(game, raw)
    if err:
        return False, err
    bal, _ = get_user(uid, name)
    if bet <= 0:
        return False, "Ставка должна быть больше нуля."
    if bet > bal:
        return False, f"Недостаточно звёзд. Баланс: {bal} ⭐"
    change_balance(uid, -bet)
    if on_start:
        await on_start()

    # игры с анимацией Telegram
    if game in DICE_EMOJI:
        try:
            msg = await target.answer_dice(emoji=DICE_EMOJI[game])
        except Exception:
            change_balance(uid, bet)
            return False, "Не удалось запустить игру, ставка возвращена."
        await asyncio.sleep(3)
        v = msg.dice.value
        prefix = ""
        if game == "slots":
            # джекпот выпадает только вместе с тройкой семёрок (64)
            if v == 64 and random.random() < min(1.0, 64 / JACKPOT_ONE_IN):
                win = bet * JACKPOT_X
                change_balance(uid, win)
                bal, _ = get_user(uid, name)
                return True, (
                    f"💎💎💎 ДЖЕКПОТ x{JACKPOT_X}! 💎💎💎\n"
                    f"Выплата: {win} ⭐\n💰 Баланс: {bal} ⭐"
                )
            mult = slots_mult(v)
        elif game == "dice":
            prefix = f"🎲 Выпало: {v}\n"
            mult = 5 if v == param else 0
        elif game == "highlow":
            prefix = f"🎲 Выпало: {v}\n"
            mult = 1.9 if (v >= 4) == (param == "high") else 0
        else:
            mult = DICE_MULT[game](v)
        return True, settle(uid, name, bet, mult, prefix)

    if game == "flip":
        result = random.choice(["heads", "tails"])
        label = {"heads": "орёл", "tails": "решка"}[result]
        return True, settle(uid, name, bet, 2 if result == param else 0, f"🪙 Выпал {label}\n")

    if game == "roulette":
        n = random.randint(0, 36)
        color = "🟢" if n == 0 else "🔴" if n in RED else "⚫"
        if param == "red":
            won, mult = n in RED, 2
        elif param == "black":
            won, mult = n != 0 and n not in RED, 2
        elif param == "even":
            won, mult = n != 0 and n % 2 == 0, 2
        elif param == "odd":
            won, mult = n % 2 == 1, 2
        else:
            won, mult = n == param, 36
        return True, settle(uid, name, bet, mult if won else 0, f"🎡 Выпало: {color} {n}\n")

    if game == "wheel":
        mult = random.choices([w[0] for w in WHEEL], weights=[w[1] for w in WHEEL])[0]
        return True, settle(uid, name, bet, mult, "🌀 Колесо остановилось\n")

    if game == "crash":
        point = max(1.0, round(0.95 / (1 - random.random()), 2))
        return True, settle(uid, name, bet, param if point >= param else 0, f"🚀 Ракета улетела на x{point:.2f}\n")

    change_balance(uid, bet)
    return False, "Неизвестная игра."


# ---------- блэкджек ----------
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
    return f"{bj_text(g, True)}\n\n{res}\n💰 Баланс: {get_balance(uid)} ⭐"


def bj_start(uid, name, bet):
    """Возвращает (успех, текст, партия_продолжается)."""
    bal, _ = get_user(uid, name)
    old = games.get(uid)
    if old is not None:
        if time.time() - old.get("t", 0) > 600:
            bj_finish(uid, old)  # забытая партия закрывается автоматически
        else:
            return False, "Сначала закончите текущую партию.", False
    if bet <= 0:
        return False, "Ставка должна быть больше нуля.", False
    if bet > bal:
        return False, f"Недостаточно звёзд. Баланс: {bal} ⭐", False
    change_balance(uid, -bet)
    g = {"bet": bet, "player": [draw(), draw()], "dealer": [draw(), draw()], "t": time.time()}
    games[uid] = g
    if hand_value(g["player"]) == 21:
        if hand_value(g["dealer"]) == 21:
            change_balance(uid, bet)
            res = "🤝 У дилера тоже блэкджек. Ничья."
        else:
            change_balance(uid, int(bet * 2.5))
            res = f"🎉 БЛЭКДЖЕК! Выигрыш: {int(bet * 1.5)} ⭐"
        games.pop(uid, None)
        return True, f"{bj_text(g, True)}\n\n{res}\n💰 Баланс: {get_balance(uid)} ⭐", False
    return True, bj_text(g, False), True


# ---------- кнопки: интерфейс ----------
TITLES = {
    "slots": "🎰 Слоты",
    "blackjack": "🃏 Блэкджек",
    "roulette": "🎡 Рулетка",
    "crash": "🚀 Краш",
    "wheel": "🌀 Колесо",
    "flip": "🪙 Орёл/решка",
    "dice": "🎲 Кубик",
    "highlow": "🎲 Больше/меньше",
    "darts": "🎯 Дартс",
    "basket": "🏀 Баскет",
    "football": "⚽ Футбол",
    "bowling": "🎳 Боулинг",
}
MENU_ORDER = ["slots", "blackjack", "roulette", "crash", "wheel", "flip", "dice", "highlow",
              "darts", "basket", "football", "bowling"]
ACTION_LABEL = {
    "slots": "🎰 Крутить",
    "wheel": "🌀 Крутить",
    "darts": "🎯 Бросить",
    "basket": "🏀 Бросить",
    "football": "⚽ Ударить",
    "bowling": "🎳 Бросить",
    "blackjack": "🃏 Раздать",
}
BET_AMOUNTS = [10, 50, 100, 500, 1000, 5000]
user_bet = {}


def get_bet(uid):
    return user_bet.get(uid, 100)


def hint(game):
    if game == "slots":
        return (
            "Три одинаковых — x9, три семёрки — x20.\n"
            f"💎 ДЖЕКПОТ x{JACKPOT_X} — шанс 1 к {JACKPOT_ONE_IN}"
        )
    return {
        "blackjack": "Набери 21 или ближе к нему, чем дилер. Блэкджек платит 3:2.",
        "roulette": "Цвет и чёт/нечёт — x2, ноль — x36. Ставка на число: /roulette ставка число",
        "crash": "Выбери множитель. Ракета взлетает до случайного: если не ниже твоего — выплата.",
        "wheel": "Множители от x0 до x5.",
        "flip": "Угадай сторону монеты — x2.",
        "dice": "Угадай число на кубике — x5.",
        "highlow": "Больше (4-6) или меньше (1-3) — x1.9.",
        "darts": "Яблочко — x4, кольцо рядом — x1.5.",
        "basket": "Чистый бросок — x2.5, попадание — x1.5.",
        "football": "Гол — x1.5.",
        "bowling": "Страйк — x4, почти страйк — x1.5.",
    }[game]


def btn(text, data):
    return InlineKeyboardButton(text=text, callback_data=data)


def kb(rows):
    return InlineKeyboardMarkup(inline_keyboard=rows)


def menu_text(uid):
    return f"🎰 Главное меню\n💰 Баланс: {get_balance(uid)} ⭐"


def menu_kb(uid):
    rows = []
    for i in range(0, len(MENU_ORDER), 2):
        rows.append([btn(TITLES[g], f"g:{uid}:{g}") for g in MENU_ORDER[i:i + 2]])
    rows.append([btn("🛒 Магазин NFT", f"s:{uid}:shop"), btn("🎒 Мои подарки", f"s:{uid}:mine")])
    rows.append([btn("💰 Баланс", f"i:{uid}:bal"), btn("🎁 Бонус", f"i:{uid}:daily"), btn("🏆 Топ", f"i:{uid}:top")])
    return kb(rows)


def back_kb(uid):
    return kb([[btn("⬅️ В меню", f"m:{uid}")]])


def action_rows(uid, game):
    def p(label, param):
        return btn(label, f"p:{uid}:{game}:{param}")

    if game == "flip":
        return [[p("🦅 Орёл", "heads"), p("🪙 Решка", "tails")]]
    if game == "dice":
        return [[p(str(n), str(n)) for n in (1, 2, 3)], [p(str(n), str(n)) for n in (4, 5, 6)]]
    if game == "highlow":
        return [[p("⬇️ Меньше (1-3)", "low"), p("⬆️ Больше (4-6)", "high")]]
    if game == "roulette":
        return [
            [p("🔴 Красное", "red"), p("⚫ Чёрное", "black")],
            [p("Чёт", "even"), p("Нечёт", "odd"), p("🟢 0", "zero")],
        ]
    if game == "crash":
        return [[p(f"x{m}", str(m)) for m in (1.5, 2, 3)], [p(f"x{m}", str(m)) for m in (5, 10, 25)]]
    return [[p(ACTION_LABEL[game], "go")]]


def panel_text(uid, game):
    return (
        f"{TITLES[game]}\n{hint(game)}\n\n"
        f"💰 Баланс: {get_balance(uid)} ⭐\n🎯 Ставка: {get_bet(uid)} ⭐\n\n"
        "Выберите ставку и действие 👇"
    )


def result_view(uid, game, text):
    return f"{TITLES[game]}\n\n{text}\n\n🎯 Ставка: {get_bet(uid)} ⭐"


def panel_kb(uid, game):
    cur = get_bet(uid)

    def bb(a):
        return btn(("✅ " if cur == a else "") + str(a), f"b:{uid}:{game}:{a}")

    rows = [
        [bb(a) for a in BET_AMOUNTS[:3]],
        [bb(a) for a in BET_AMOUNTS[3:]],
        [btn("½", f"b:{uid}:{game}:half"), btn("×2", f"b:{uid}:{game}:double"), btn("ALL IN", f"b:{uid}:{game}:all")],
    ]
    rows += action_rows(uid, game)
    rows.append([btn("⬅️ В меню", f"m:{uid}")])
    return kb(rows)


def bj_kb(uid):
    return kb([[btn("🃏 Ещё", f"bj_hit:{uid}"), btn("✋ Хватит", f"bj_stand:{uid}")]])


# ---------- бонус, топ ----------
def do_daily(uid, name):
    bal, last = get_user(uid, name)
    now = int(time.time())
    left = 24 * 3600 - (now - last)
    if left > 0:
        return f"⏳ Бонус будет доступен через {left // 3600} ч {(left % 3600) // 60} мин."
    change_balance(uid, DAILY_BONUS)
    db.execute("UPDATE users SET last_daily=? WHERE id=?", (now, uid))
    db.commit()
    return f"🎁 +{DAILY_BONUS} ⭐! Баланс: {bal + DAILY_BONUS} ⭐"


def top_text():
    rows = db.execute("SELECT name, balance FROM users ORDER BY balance DESC LIMIT 10").fetchall()
    return "🏆 Топ игроков:\n" + "\n".join(f"{i}. {n} — {b} ⭐" for i, (n, b) in enumerate(rows, 1))


# ---------- NFT-подарки ----------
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
CHANCE = [100, 70, 50, 35, 20]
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


def gift_rows(uid):
    return db.execute(
        "SELECT id, owner, kind, level, serial, backdrop, pattern FROM gifts WHERE owner=? ORDER BY id", (uid,)
    ).fetchall()


def get_gift(uid, token):
    if not token or not str(token).isdigit():
        return None
    return db.execute(
        "SELECT id, owner, kind, level, serial, backdrop, pattern FROM gifts WHERE id=? AND owner=?",
        (int(token), uid),
    ).fetchone()


def do_buy(uid, name, kind):
    bal, _ = get_user(uid, name)
    if not 0 <= kind < len(GIFTS):
        return "Такого подарка нет."
    price = GIFTS[kind][2]
    if bal < price:
        return f"Не хватает звёзд. Нужно {price} ⭐, у вас {bal} ⭐"
    change_balance(uid, -price)
    cur = db.execute("INSERT INTO gifts (owner, kind) VALUES (?, ?)", (uid, kind))
    db.commit()
    return f"✅ Куплено: {GIFTS[kind][0]} {GIFTS[kind][1]} (ID {cur.lastrowid})"


def do_upgrade(uid, name, gid):
    bal, _ = get_user(uid, name)
    g = get_gift(uid, gid)
    if g is None:
        return "Подарок не найден."
    _, _, kind, level, *_ = g
    if level >= MAX_LEVEL:
        return "Этот подарок уже максимального уровня 👑"
    cost = upgrade_cost(kind, level)
    if bal < cost:
        return f"Для улучшения нужно {cost} ⭐, у вас {bal} ⭐"
    change_balance(uid, -cost)
    if random.randint(1, 100) <= CHANCE[level]:
        if level == 0:
            serial = db.execute("SELECT COALESCE(MAX(serial), 0) + 1 FROM gifts").fetchone()[0]
            db.execute(
                "UPDATE gifts SET level=1, serial=?, backdrop=?, pattern=? WHERE id=?",
                (serial, random.choice(BACKDROPS), random.choice(PATTERNS), g[0]),
            )
        else:
            db.execute("UPDATE gifts SET level=level+1 WHERE id=?", (g[0],))
        db.commit()
        new = get_gift(uid, g[0])
        return f"✨ Улучшение удалось!\n{gift_title(new)}\nЦена: {gift_value(new[2], new[3])} ⭐"
    return f"💨 Улучшение не удалось. Потрачено {cost} ⭐, подарок остался у вас."


def do_sell(uid, name, gid):
    get_user(uid, name)
    g = get_gift(uid, gid)
    if g is None:
        return "Подарок не найден."
    price = int(gift_value(g[2], g[3]) * 0.7)
    db.execute("DELETE FROM gifts WHERE id=?", (g[0],))
    db.commit()
    change_balance(uid, price)
    return f"💰 Продано: {gift_title(g)}\nПолучено: {price} ⭐"


def shop_view(uid, note=""):
    head = (note + "\n\n") if note else ""
    lines = [f"{i}. {e} {n} — {p} ⭐" for i, (e, n, p) in enumerate(GIFTS, 1)]
    text = f"{head}🛒 Магазин подарков\n💰 Баланс: {get_balance(uid)} ⭐\n\n" + "\n".join(lines)
    rows = []
    items = [btn(f"{e} {n} · {p}⭐", f"s:{uid}:buy:{i}") for i, (e, n, p) in enumerate(GIFTS)]
    for i in range(0, len(items), 2):
        rows.append(items[i:i + 2])
    rows.append([btn("🎒 Мои подарки", f"s:{uid}:mine"), btn("⬅️ В меню", f"m:{uid}")])
    return text, kb(rows)


def gifts_view(uid, note=""):
    rows_db = gift_rows(uid)
    head = (note + "\n\n") if note else ""
    if not rows_db:
        text = head + "У вас пока нет подарков. Загляните в магазин 🛒"
    else:
        out = []
        for r in rows_db[:12]:
            line = f"{gift_title(r)}\n   Цена: {gift_value(r[2], r[3])} ⭐"
            if r[3] < MAX_LEVEL:
                line += f" · улучшение: {upgrade_cost(r[2], r[3])} ⭐, шанс {CHANCE[r[3]]}%"
            else:
                line += " · макс. уровень"
            out.append(line)
        extra = f"\n\n…и ещё {len(rows_db) - 12} (команда /gifts)" if len(rows_db) > 12 else ""
        text = head + "🎒 Ваши подарки:\n\n" + "\n\n".join(out) + extra
    rows = []
    for r in rows_db[:12]:
        row = []
        if r[3] < MAX_LEVEL:
            row.append(btn(f"⬆️ {GIFTS[r[2]][0]} #{r[0]}", f"s:{uid}:up:{r[0]}"))
        row.append(btn(f"💰 {GIFTS[r[2]][0]} #{r[0]}", f"s:{uid}:sell:{r[0]}"))
        rows.append(row)
    rows.append([btn("🛒 Магазин", f"s:{uid}:shop"), btn("⬅️ В меню", f"m:{uid}")])
    return text, kb(rows)


def sell_confirm_view(uid, gid):
    g = get_gift(uid, gid)
    if g is None:
        return gifts_view(uid, "Подарок не найден.")
    price = int(gift_value(g[2], g[3]) * 0.7)
    text = f"Продать {gift_title(g)} за {price} ⭐?"
    return text, kb([[btn("✅ Да, продать", f"s:{uid}:sellok:{g[0]}"), btn("❌ Отмена", f"s:{uid}:mine")]])


# ---------- обработчики кнопок ----------
@dp.callback_query(F.data.startswith("bj_"))
async def bj_action(cb: CallbackQuery):
    try:
        action, owner = cb.data.split(":")
        owner = int(owner)
    except ValueError:
        await cb.answer()
        return
    uid = cb.from_user.id
    if uid != owner:
        await cb.answer("Это чужая партия. Откройте свою: /menu", show_alert=True)
        return
    g = games.get(uid)
    if g is None or not isinstance(cb.message, Message):
        await cb.answer("Партия уже закончена.", show_alert=True)
        return
    if action == "bj_hit":
        g["player"].append(draw())
        if hand_value(g["player"]) < 21:
            await safe_edit(cb.message, bj_text(g, False), bj_kb(uid))
            await cb.answer()
            return
    text = bj_finish(uid, g)
    await safe_edit(cb.message, f"{text}\n\n🎯 Следующая ставка: {get_bet(uid)} ⭐", panel_kb(uid, "blackjack"))
    await cb.answer()


@dp.callback_query(F.data.regexp(r"^[mgbpis]:\d+"))
async def on_button(cb: CallbackQuery):
    parts = cb.data.split(":")
    try:
        owner = int(parts[1])
    except (IndexError, ValueError):
        await cb.answer()
        return
    uid = cb.from_user.id
    name = cb.from_user.full_name
    if uid != owner:
        await cb.answer("Это чужая панель. Откройте свою: /menu", show_alert=True)
        return
    msg = cb.message
    if not isinstance(msg, Message):
        await cb.answer()
        return
    get_user(uid, name)
    kind = parts[0]

    if kind == "m":
        await safe_edit(msg, menu_text(uid), menu_kb(uid))
        await cb.answer()
        return

    if kind == "g":
        game = parts[2] if len(parts) > 2 else ""
        if game in TITLES:
            await safe_edit(msg, panel_text(uid, game), panel_kb(uid, game))
        await cb.answer()
        return

    if kind == "b":
        game, v = parts[2], parts[3]
        if game not in TITLES:
            await cb.answer()
            return
        bal, cur = get_balance(uid), get_bet(uid)
        if v == "half":
            new = max(1, cur // 2)
        elif v == "double":
            new = cur * 2
        elif v == "all":
            new = bal
        else:
            new = int(v)
        user_bet[uid] = max(1, min(new, max(bal, 1)))
        await safe_edit(msg, panel_text(uid, game), panel_kb(uid, game))
        await cb.answer()
        return

    if kind == "p":
        game = parts[2]
        raw = parts[3] if len(parts) > 3 else None
        if game not in TITLES:
            await cb.answer()
            return
        bet = get_bet(uid)
        if game == "blackjack":
            ok, text, active = bj_start(uid, name, bet)
            if not ok:
                await cb.answer(text, show_alert=True)
                return
            await cb.answer()
            if active:
                await safe_edit(msg, text, bj_kb(uid))
            else:
                await safe_edit(msg, result_view(uid, game, text), panel_kb(uid, game))
            return
        is_dice = game in DICE_EMOJI
        answered = False

        async def on_start():
            nonlocal answered
            answered = True
            try:
                await cb.answer()
                if is_dice:
                    await msg.edit_reply_markup(reply_markup=None)  # защита от повторных нажатий
            except TelegramBadRequest:
                pass

        ok, text = await run_game(msg, uid, name, game, bet, None if raw == "go" else raw, on_start)
        if not ok:
            await cb.answer(text, show_alert=True)
            return
        if not answered:
            await cb.answer()
        if is_dice:
            await msg.answer(result_view(uid, game, text), reply_markup=panel_kb(uid, game))
        else:
            await safe_edit(msg, result_view(uid, game, text), panel_kb(uid, game))
        return

    if kind == "i":
        what = parts[2]
        if what == "bal":
            text = f"💰 Баланс: {get_balance(uid)} ⭐"
        elif what == "daily":
            text = do_daily(uid, name)
        else:
            text = top_text()
        await safe_edit(msg, text, back_kb(uid))
        await cb.answer()
        return

    if kind == "s":
        what = parts[2]
        arg = parts[3] if len(parts) > 3 else ""
        if what == "shop":
            view = shop_view(uid)
        elif what == "mine":
            view = gifts_view(uid)
        elif what == "buy":
            view = shop_view(uid, do_buy(uid, name, int(arg) if arg.isdigit() else -1))
        elif what == "up":
            view = gifts_view(uid, do_upgrade(uid, name, arg))
        elif what == "sell":
            view = sell_confirm_view(uid, arg)
        elif what == "sellok":
            view = gifts_view(uid, do_sell(uid, name, arg))
        else:
            view = gifts_view(uid)
        await safe_edit(msg, view[0], view[1])
        await cb.answer()
        return

    await cb.answer()


# ---------- команды ----------
@dp.message(CommandStart())
async def start(m: Message):
    uid = m.from_user.id
    bal, _ = get_user(uid, m.from_user.full_name)
    await m.answer(
        f"🎰 Добро пожаловать, {m.from_user.full_name}!\n"
        f"💰 Баланс: {bal} ⭐ (звёзды виртуальные, это не настоящие Telegram Stars)\n\n"
        "Выбирайте игру кнопками 👇\nВсе команды: /help",
        reply_markup=menu_kb(uid),
    )


@dp.message(Command("menu"))
async def menu(m: Message):
    uid = m.from_user.id
    get_user(uid, m.from_user.full_name)
    await m.answer(menu_text(uid), reply_markup=menu_kb(uid))


@dp.message(Command("help"))
async def help_cmd(m: Message):
    await m.answer(HELP)


@dp.message(Command("balance"))
async def balance(m: Message):
    bal, _ = get_user(m.from_user.id, m.from_user.full_name)
    await m.answer(f"💰 Баланс: {bal} ⭐")


@dp.message(Command("daily"))
async def daily(m: Message):
    await m.answer(do_daily(m.from_user.id, m.from_user.full_name))


@dp.message(Command("top"))
async def top(m: Message):
    await m.answer(top_text())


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


# игры командами (то же самое, что и кнопки)
@dp.message(Command("slots", "darts", "basket", "football", "bowling", "wheel",
                    "dice", "highlow", "flip", "roulette", "crash"))
async def text_game(m: Message, command: CommandObject):
    game = command.command.lower()
    uid = m.from_user.id
    name = m.from_user.full_name
    bal, _ = get_user(uid, name)
    a = args_of(command)
    bet, err = parse_bet(a[0] if a else None, bal)
    if err:
        await m.answer(f"{err}\nИли откройте кнопки: /menu")
        return
    ok, text = await run_game(m, uid, name, game, bet, a[1] if len(a) > 1 else None)
    await m.answer(text)


@dp.message(Command("blackjack"))
async def blackjack(m: Message, command: CommandObject):
    uid = m.from_user.id
    name = m.from_user.full_name
    bal, _ = get_user(uid, name)
    bet, err = parse_bet((args_of(command) or [None])[0], bal)
    if err:
        await m.answer(f"{err}\nИли откройте кнопки: /menu")
        return
    ok, text, active = bj_start(uid, name, bet)
    await m.answer(text, reply_markup=bj_kb(uid) if active else None)


# ---------- промокоды ----------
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
    await m.answer(f"🎉 Промокод активирован! +{amount} ⭐\n💰 Баланс: {get_balance(uid)} ⭐")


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


# ---------- команды подарков ----------
@dp.message(Command("shop"))
async def shop(m: Message):
    uid = m.from_user.id
    get_user(uid, m.from_user.full_name)
    text, markup = shop_view(uid)
    await m.answer(text, reply_markup=markup)


@dp.message(Command("buygift"))
async def buygift(m: Message, command: CommandObject):
    a = args_of(command)
    if not a or not a[0].isdigit() or not 1 <= int(a[0]) <= len(GIFTS):
        await m.answer("Пример: /buygift 1 (номер из /shop)")
        return
    await m.answer(do_buy(m.from_user.id, m.from_user.full_name, int(a[0]) - 1))


@dp.message(Command("gifts"))
async def my_gifts(m: Message):
    uid = m.from_user.id
    get_user(uid, m.from_user.full_name)
    text, markup = gifts_view(uid)
    await m.answer(text, reply_markup=markup)


@dp.message(Command("upgrade"))
async def upgrade(m: Message, command: CommandObject):
    a = args_of(command)
    if not a:
        await m.answer("Пример: /upgrade 5 (ID смотрите в /gifts)")
        return
    await m.answer(do_upgrade(m.from_user.id, m.from_user.full_name, a[0]))


@dp.message(Command("sellgift"))
async def sellgift(m: Message, command: CommandObject):
    a = args_of(command)
    if not a:
        await m.answer("Пример: /sellgift 5")
        return
    await m.answer(do_sell(m.from_user.id, m.from_user.full_name, a[0]))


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
    await m.answer(f"✅ Зачислено {amount} ⭐\n💰 Баланс: {get_balance(m.from_user.id)} ⭐")


# ---------- запуск ----------
async def main():
    await bot.set_my_commands(
        [
            BotCommand(command="menu", description="Игры кнопками"),
            BotCommand(command="help", description="Список команд"),
            BotCommand(command="balance", description="Баланс"),
            BotCommand(command="daily", description="Ежедневный бонус"),
            BotCommand(command="shop", description="Магазин NFT-подарков"),
            BotCommand(command="gifts", description="Мои подарки"),
            BotCommand(command="promo", description="Промокод"),
            BotCommand(command="top", description="Топ игроков"),
        ]
    )
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
