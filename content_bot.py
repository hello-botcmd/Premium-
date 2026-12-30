"""Content selling bot (single owner).
pip install "aiogram>=3.25" "qrcode[pil]"
Env: BOT_TOKEN, OWNER_ID, OWNER_USERNAME (without @), LOG_CHAT_ID
"""
import asyncio, io, logging, os, re, sqlite3, time
from datetime import datetime, timedelta, timezone
from html import escape
from urllib.parse import quote

import qrcode
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.exceptions import TelegramAPIError, TelegramRetryAfter
from aiogram.filters import Command, CommandObject, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (BufferedInputFile, CallbackQuery, ChatJoinRequest,
                           InlineKeyboardButton, InlineKeyboardMarkup, Message)

TOKEN = os.environ["9094885093:AAH-Cbzahv5wXEnGYDu95e5I_fTmVa17Px8"]
OWNER = int(os.environ["8760574602"])
OWNER_USERNAME = os.environ["phtalic"].lstrip("@")
LOG = int(os.environ["-1006079372225"])
IST = timezone(timedelta(hours=5, minutes=30))

bot = Bot(TOKEN, default=DefaultBotProperties(parse_mode="HTML"))
dp = Dispatcher()
r = Router()
r.message.filter(F.chat.type == "private")

# ───────────── database ─────────────
DB_DIR = os.environ.get("RAILWAY_VOLUME_MOUNT_PATH", ".")
db = sqlite3.connect(os.path.join(DB_DIR, "content_bot.db"), isolation_level=None)
db.row_factory = sqlite3.Row
db.executescript("""
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, name TEXT, username TEXT,
  referrer INTEGER, refs INTEGER DEFAULT 0, balance INTEGER DEFAULT 0, banned INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS plans(id INTEGER PRIMARY KEY, chat_id INTEGER, name TEXT,
  price INTEGER, days INTEGER, active INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS orders(id INTEGER PRIMARY KEY, user_id INTEGER, chat_id INTEGER,
  content TEXT, amount INTEGER, discount INTEGER DEFAULT 0, days INTEGER, minutes INTEGER,
  kind TEXT, status TEXT, shot TEXT, utr TEXT, link TEXT, joined INTEGER DEFAULT 0,
  created INTEGER, expires INTEGER, log_msg INTEGER);
CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY, v TEXT);
""")

def q(sql, *a): return db.execute(sql, a)
def one(sql, *a): return q(sql, *a).fetchone()
def rows(sql, *a): return q(sql, *a).fetchall()
def get(k, d=""):
    x = one("SELECT v FROM settings WHERE k=?", k)
    return x["v"] if x else d
def put(k, v): q("INSERT OR REPLACE INTO settings VALUES(?,?)", k, str(v))
def now(): return int(time.time())
def when(ts): return datetime.fromtimestamp(ts, IST).strftime("%d %b %Y, %I:%M %p IST")

# ───────────── premium emojis & buttons ─────────────
EMOJI = {
    "wave": "👋", "crown": "👑", "gem": "💎", "cal": "📅", "money": "💰", "bank": "🏦",
    "card": "💳", "cam": "📸", "id": "🧾", "gift": "🎁", "party": "🎉", "users": "👥",
    "user": "👤", "help": "📖", "phone": "📞", "panel": "⚙️", "chart": "📊", "sales": "📈",
    "add": "➕", "remove": "➖", "ban": "🚫", "unban": "♻️", "mode": "🔁", "cast": "📢",
    "ok": "✅", "no": "❌", "wait": "⏳", "link": "🔗", "back": "🔙", "fire": "🔥",
}

def e(k):
    i = get("emo_" + k)
    return f'<tg-emoji emoji-id="{i}">{EMOJI[k]}</tg-emoji>' if i else EMOJI[k]

def B(text, emo, data=None, style="primary", url=None):
    icon = get("emo_" + emo) or None
    return InlineKeyboardButton(text=text if icon else f"{EMOJI[emo]} {text}",
        icon_custom_emoji_id=icon, style=style, callback_data=data, url=url)

def kb(btns, extra=()):
    grid = [btns[i:i + 2] for i in range(0, len(btns), 2)]
    return InlineKeyboardMarkup(inline_keyboard=grid + [[b] for b in extra])

def back(to="home"): return B("Back", "back", to, "danger")
LINE = "━━━━━━━━━━━━━━━━━━"

# ───────────── helpers ─────────────
class Buy(StatesGroup):
    pay = State(); shot = State(); utr = State()

class Owner(StatesGroup):
    wait = State()

def save_user(u):
    q("INSERT OR IGNORE INTO users(id) VALUES(?)", u.id)
    q("UPDATE users SET name=?, username=? WHERE id=?", u.full_name, u.username, u.id)

async def send(uid, text, markup=None):
    try:
        await bot.send_message(uid, text, reply_markup=markup)
        return True
    except TelegramRetryAfter as x:
        await asyncio.sleep(x.retry_after)
        return await send(uid, text, markup)
    except TelegramAPIError as x:
        logging.warning("send %s: %s", uid, x)
        return False

async def is_member(chat, uid):
    try:
        m = await bot.get_chat_member(chat, uid)
        return m.status in ("member", "administrator", "creator")
    except TelegramAPIError:
        return False

async def make_link(chat, uid, oid):
    link = (await bot.create_chat_invite_link(chat, name=f"u{uid}-o{oid}",
            creates_join_request=True)).invite_link
    q("UPDATE orders SET link=? WHERE id=?", link, oid)
    return link

async def revoke(o):
    if o["link"]:
        try: await bot.revoke_chat_invite_link(o["chat_id"], o["link"])
        except TelegramAPIError: pass

async def let_in(oid):
    """Approve a waiting join request (or the renewal of an existing member)."""
    o = one("SELECT * FROM orders WHERE id=?", oid)
    try:
        await bot.approve_chat_join_request(o["chat_id"], o["user_id"])
    except TelegramAPIError:
        if not await is_member(o["chat_id"], o["user_id"]):
            return False  # no request yet; join handler will approve it
    q("UPDATE orders SET joined=1 WHERE id=?", oid)
    if o["kind"] == "free":
        q("UPDATE orders SET expires=? WHERE id=?", now() + o["minutes"] * 60, oid)
    await revoke(o)
    until = one("SELECT expires FROM orders WHERE id=?", oid)["expires"]
    await send(o["user_id"], f"{e('party')} <b>Access activated!</b>\n{e('crown')} "
               f"{escape(o['content'])}\n{e('cal')} Valid till: <b>{when(until)}</b>")
    return True

# ───────────── start & menus ─────────────
def home_view(u):
    free = get("mode") == "free"
    text = (f"{e('wave')} Welcome, <a href='tg://user?id={u.id}'>{escape(u.first_name)}</a>!\n"
            f"{LINE}\n{e('gem')} <b>Premium Content Hub</b>\n\n"
            f"{e('crown')} Exclusive private channels\n{e('card')} Easy UPI payment\n"
            f"{e('gift')} Refer friends, earn discounts\n{e('ok')} Verified access\n{LINE}\n"
            + (f"{e('fire')} <b>FREE MODE is ON!</b>" if free else f"{e('fire')} Choose an option below"))
    btns = [B("Plans / Content", "gem", "plans", "success"), B("My Referral", "gift", "ref"),
            B("My Profile", "user", "profile"), B("Help", "help", "help")]
    extra = [B("Contact Owner", "phone", url=f"https://t.me/{OWNER_USERNAME}", style="success")]
    if u.id == OWNER:
        extra.append(B("Owner Panel", "panel", "panel", "danger"))
    return text, kb(btns, extra)

@r.message(CommandStart())
async def start(m: Message, command: CommandObject, state: FSMContext):
    await state.clear()
    u = m.from_user
    new = not one("SELECT 1 FROM users WHERE id=?", u.id)
    save_user(u)
    ref = command.args
    if new and ref and ref.isdigit() and int(ref) != u.id and one("SELECT 1 FROM users WHERE id=?", int(ref)):
        bonus = int(get("bonus", "0"))
        q("UPDATE users SET referrer=? WHERE id=?", int(ref), u.id)
        q("UPDATE users SET refs=refs+1, balance=balance+? WHERE id=?", bonus, int(ref))
        await send(int(ref), f"{e('party')} <b>Referral successful!</b>\n{escape(u.full_name)} joined "
                   f"using your link.\n{e('gift')} ₹{bonus} added to your discount.")
    text, markup = home_view(u)
    await m.answer(text, reply_markup=markup)

async def show(c: CallbackQuery, text, markup):
    try:
        await c.message.edit_text(text, reply_markup=markup)
    except TelegramAPIError:
        await c.message.answer(text, reply_markup=markup)

@r.callback_query(F.data.in_({"home", "plans", "ref", "profile", "help"}))
async def menus(c: CallbackQuery, state: FSMContext):
    await c.answer()
    await state.clear()
    u = c.from_user
    save_user(u)
    markup = kb([], [back()])
    if c.data == "home":
        text, markup = home_view(u)
    elif c.data == "plans":
        free = get("mode") == "free"
        plans = rows("SELECT * FROM plans WHERE active=1")
        btns = [B(f"{p['name']} • " + ("FREE" if free else f"{p['days']}d • ₹{p['price']}"),
                  "crown", f"buy:{p['id']}", "success" if i % 4 in (0, 3) else "primary")
                for i, p in enumerate(plans)]
        text = f"{e('gem')} <b>Choose your content</b>" if plans else "No content added yet."
        markup = kb(btns, [back()])
    elif c.data == "ref":
        x = one("SELECT * FROM users WHERE id=?", u.id)
        me = await bot.me()
        text = (f"{e('party')} <b>Refer Friends & Earn Discounts!</b>\n\nInvite your friends using your "
                f"personal referral link.\nEvery valid referral gives you <b>₹{get('bonus','0')}</b> off "
                f"your next purchase.\n\n{e('link')} Share this link:\n"
                f"<code>https://t.me/{me.username}?start={u.id}</code>\n\n"
                f"{e('users')} Total Referrals: <b>{x['refs']}</b>\n{e('gift')} Current Discount: <b>₹{x['balance']}</b>")
    elif c.data == "profile":
        s = one("SELECT COUNT(*) n, COALESCE(SUM(amount),0) t, COALESCE(SUM(discount),0) d FROM orders "
                "WHERE user_id=? AND kind='paid' AND status IN ('approved','expired','kickfail')", u.id)
        x = one("SELECT * FROM users WHERE id=?", u.id)
        subs = rows("SELECT * FROM orders WHERE user_id=? AND status='approved' AND expires>? ", u.id, now())
        active = "\n".join(f"{e('ok')} {escape(o['content'])}: till {when(o['expires'])}" for o in subs) or "None"
        text = (f"{e('user')} <b>My Profile</b>\n{LINE}\nName: {escape(u.full_name)}\nID: <code>{u.id}</code>\n\n"
                f"{e('id')} Purchases: <b>{s['n']}</b>\n{e('money')} Total spent: <b>₹{s['t']}</b>\n"
                f"{e('gift')} Total saved: <b>₹{s['d']}</b>\n{e('users')} Referrals: <b>{x['refs']}</b>\n\n"
                f"<b>Active access</b>\n{active}")
    else:
        steps = ["Select your desired plan", "Scan the payment QR code", "Complete the payment in your UPI app",
                 "Upload the payment screenshot", "Submit your UTR / Transaction ID",
                 "Wait for admin verification", f"Get activated, your access link arrives {e('ok')}"]
        text = f"{e('help')} <b>How It Works</b>\n{LINE}\n\n" + "\n".join(f"{n}️⃣ {s}" for n, s in enumerate(steps, 1))
    await show(c, text, markup)

# ───────────── buying ─────────────
@r.callback_query(F.data.startswith("buy:"))
async def buy(c: CallbackQuery, state: FSMContext):
    await c.answer()
    save_user(c.from_user)
    uid = c.from_user.id
    p = one("SELECT * FROM plans WHERE id=? AND active=1", int(c.data[4:]))
    if not p:
        return await c.message.answer("This content is no longer available.")

    if get("mode") == "free":
        if one("SELECT 1 FROM orders WHERE user_id=? AND chat_id=? AND kind='free' AND (joined=1 OR status!='approved')",
               uid, p["chat_id"]):
            return await c.message.answer("You have already used your free access for this content.")
        if await is_member(p["chat_id"], uid):
            return await c.message.answer("You already have access to this channel.")
        mins = int(get("free_min", "10"))
        q("DELETE FROM orders WHERE user_id=? AND chat_id=? AND kind='free' AND joined=0", uid, p["chat_id"])
        oid = q("INSERT INTO orders(user_id,chat_id,content,amount,days,minutes,kind,status,created) "
                "VALUES(?,?,?,0,0,?,'free','approved',?)", uid, p["chat_id"], p["name"], mins, now()).lastrowid
        link = await make_link(p["chat_id"], uid, oid)
        return await c.message.answer(f"{e('party')} Free access for <b>{mins} minutes</b>.\nSend a join request:",
                                      reply_markup=kb([], [B("Join Channel", "link", url=link, style="success")]))

    upi = get("upi")
    if not upi:
        return await c.message.answer("Payments are not set up yet. Please contact the owner.")
    bal = one("SELECT balance FROM users WHERE id=?", uid)["balance"]
    disc = max(0, min(bal, p["price"] - 1))
    amt = p["price"] - disc
    uri = f"upi://pay?pa={quote(upi, safe='@')}&pn={quote(OWNER_USERNAME)}&am={amt}&cu=INR&tn={quote(p['name'][:30])}"
    buf = io.BytesIO()
    qrcode.make(uri).save(buf, format="PNG")
    await state.set_state(Buy.pay)
    await state.set_data({"plan": p["id"], "amt": amt, "disc": disc})
    price = f"<s>₹{p['price']}</s> ₹{amt} (referral discount ₹{disc})" if disc else f"₹{amt}"
    await c.message.answer_photo(BufferedInputFile(buf.getvalue(), "upi.png"), caption=(
        f"{e('card')} <b>Payment Instructions</b>\n{LINE}\n\n{e('crown')} Content: {escape(p['name'])}\n"
        f"{e('cal')} Duration: {p['days']} days\n{e('money')} Amount: {price}\n"
        f"{e('bank')} UPI ID: <code>{escape(upi)}</code>\n\n1️⃣ Scan this QR with any UPI app\n"
        f"2️⃣ Pay exactly ₹{amt}\n3️⃣ Send the payment screenshot here {e('cam')}\n"
        f"4️⃣ Then send your UTR / Transaction ID"),
        reply_markup=kb([B("Payment Done", "ok", "paid", "success"),
                         B("Cancel Transaction", "no", "cancel", "danger")]))

@r.callback_query(F.data == "cancel")
async def cancel(c: CallbackQuery, state: FSMContext):
    await c.answer("Cancelled")
    await state.clear()
    await c.message.delete()
    text, markup = home_view(c.from_user)
    await c.message.answer(text, reply_markup=markup)

@r.callback_query(F.data == "paid")
async def paid(c: CallbackQuery, state: FSMContext):
    st = await state.get_state()
    if st == Buy.utr.state:
        return await c.answer("Screenshot received. Now send your UTR.", show_alert=True)
    if st not in (Buy.pay.state, Buy.shot.state):
        return await c.answer("Session expired. Select the plan again.", show_alert=True)
    await c.answer()
    await state.set_state(Buy.shot)
    await c.message.answer(f"{e('cam')} Send your payment screenshot.")

# ───────────── owner panel ─────────────
def panel_view():
    free = get("mode") == "free"
    btns = [B("Total Sales", "sales", "o:sales", "success"), B("Statistics", "chart", "o:stats"),
            B("Add Content", "add", "o:add", "success"), B("Remove Content", "remove", "o:remove", "danger"),
            B("Change UPI", "bank", "o:upi"), B(f"Mode: {'FREE' if free else 'PAID'}", "mode", "o:mode"),
            B("Ban User", "ban", "o:ban", "danger"), B("Unban User", "unban", "o:unban", "success"),
            B("Referral Bonus", "gift", "o:bonus"), B("Broadcast", "cast", "o:cast")]
    text = (f"{e('panel')} <b>Owner Panel</b>\n{LINE}\nUPI: <code>{escape(get('upi', 'not set'))}</code>\n"
            f"Referral bonus: ₹{get('bonus', '0')}\n\nPremium emojis: /setemoji")
    return text, kb(btns, [back()])

PROMPTS = {
    "add": "Make the bot admin in the channel first, then send:\n<code>channel_id | name | price | days</code>",
    "remove": "Send the content to remove:\n<code>channel_id | name | price | days</code>",
    "upi": "Send your UPI ID (example: name@bank).",
    "ban": "Send the user ID to ban.",
    "unban": "Send the user ID to unban.",
    "bonus": "How many ₹ per referral?",
    "free": "Free access time in minutes (e.g. 10)?",
    "cast": "Send the message to broadcast (premium emojis and media are kept).",
}

@r.callback_query(F.data == "panel", F.from_user.id == OWNER)
@r.callback_query(F.data.startswith("o:"), F.from_user.id == OWNER)
async def panel(c: CallbackQuery, state: FSMContext):
    await c.answer()
    await state.clear()
    a = c.data.removeprefix("o:")
    done = "status IN ('approved','expired','kickfail') AND kind='paid'"
    if a == "panel":
        return await show(c, *panel_view())
    if a == "sales":
        s = one(f"SELECT COUNT(*) n, COALESCE(SUM(amount),0) t FROM orders WHERE {done}")
        return await show(c, f"{e('sales')} Total sales: <b>{s['n']}</b>\n{e('money')} Revenue: <b>₹{s['t']}</b>",
                          kb([], [back("panel")]))
    if a == "stats":
        total = one("SELECT COUNT(*) n FROM users")["n"]
        buyers = one(f"SELECT COUNT(DISTINCT user_id) n FROM orders WHERE {done}")["n"]
        top = rows(f"SELECT content, COUNT(*) n, SUM(amount) t FROM orders WHERE {done} "
                   "GROUP BY content ORDER BY n DESC LIMIT 5")
        best = "\n".join(f"{i}. {escape(x['content'])}: {x['n']} sales, ₹{x['t']}" for i, x in enumerate(top, 1))
        return await show(c, f"{e('chart')} <b>Statistics</b>\n{LINE}\n{e('users')} Bot users: <b>{total}</b>\n"
                          f"{e('crown')} Paid users: <b>{buyers}</b>\n\n{e('fire')} <b>Top content</b>\n{best or 'No sales yet'}",
                          kb([], [back("panel")]))
    if a == "mode":
        if get("mode") == "free":
            put("mode", "paid")
            return await show(c, *panel_view())
        a = "free"
    await state.set_state(Owner.wait)
    await state.set_data({"a": a})
    await show(c, PROMPTS[a], kb([], [back("panel")]))

@r.message(Command("broadcast"), F.from_user.id == OWNER)
async def broadcast_cmd(m: Message, command: CommandObject):
    if m.reply_to_message:
        return await broadcast(m, m.reply_to_message.message_id)
    if not command.args:
        return await m.answer("Use /broadcast your message, or reply to a message with /broadcast")
    body = m.html_text.split(maxsplit=1)[1]
    n = 0
    for u in rows("SELECT id FROM users WHERE banned=0"):
        n += await send(u["id"], body)
        await asyncio.sleep(0.05)
    await m.answer(f"{e('ok')} Sent to {n} users.")

async def broadcast(m, msg_id):
    n = 0
    for u in rows("SELECT id FROM users WHERE banned=0"):
        try:
            await bot.copy_message(u["id"], m.chat.id, msg_id)
            n += 1
        except TelegramRetryAfter as x:
            await asyncio.sleep(x.retry_after)
        except TelegramAPIError:
            pass
        await asyncio.sleep(0.05)
    await m.answer(f"{e('ok')} Sent to {n} users.")

@r.message(Command("setemoji"), F.from_user.id == OWNER)
async def set_emoji(m: Message):
    raw, saved = m.text.encode("utf-16-le"), []
    for x in m.entities or []:
        if x.type != "custom_emoji":
            continue
        words = raw[:x.offset * 2].decode("utf-16-le").split()
        key = next((w for w in reversed(words) if w in EMOJI), None)
        if key:
            put("emo_" + key, x.custom_emoji_id)
            saved.append(key)
    if saved:
        return await m.answer("Saved: " + ", ".join(f"{e(k)} {k}" for k in saved))
    await m.answer("Send one line per emoji:\n<code>/setemoji\ncrown [premium emoji]\ngem [premium emoji]</code>\n\n"
                   "Keys:\n" + "  ".join(f"{v} <code>{k}</code>" for k, v in EMOJI.items()))

@r.message(Command("resetemoji"), F.from_user.id == OWNER)
async def reset_emoji(m: Message):
    q("DELETE FROM settings WHERE k LIKE 'emo_%'")
    await m.answer("Premium emojis removed. Normal emojis are back.")

@r.message(StateFilter(Owner.wait), F.from_user.id == OWNER)
async def owner_input(m: Message, state: FSMContext):
    a = (await state.get_data())["a"]
    t = (m.text or "").strip()
    if a == "cast":
        await state.clear()
        return await broadcast(m, m.message_id)
    if a in ("add", "remove"):
        try:
            chat, name, price, days = [x.strip() for x in t.split("|")]
            chat, price, days = int(chat), int(price), int(days)
            assert name and price > 0 and days > 0
        except (ValueError, AssertionError):
            return await m.answer("Wrong format. Example:\n<code>-1001234567890 | VIP | 99 | 30</code>")
        if a == "add":
            try:
                me = await bot.get_chat_member(chat, bot.id)
                assert me.status == "administrator" and me.can_invite_users and me.can_restrict_members
            except (TelegramAPIError, AssertionError):
                return await m.answer("Bot must be admin there with invite and ban rights.")
            q("INSERT INTO plans(chat_id,name,price,days) VALUES(?,?,?,?)", chat, name, price, days)
        elif not q("UPDATE plans SET active=0 WHERE chat_id=? AND name=? AND price=? AND days=? AND active=1",
                   chat, name, price, days).rowcount:
            return await m.answer("No matching content found.")
    elif a == "upi":
        if not re.fullmatch(r"[\w.\-]{2,}@[A-Za-z][\w.\-]+", t):
            return await m.answer("That doesn't look like a UPI ID.")
        put("upi", t)
    else:
        if not t.isdigit() or (a == "free" and int(t) < 1):
            return await m.answer("Send a valid number.")
        if a in ("ban", "unban"):
            if int(t) == OWNER:
                return await m.answer("You can't ban yourself.")
            q("INSERT OR IGNORE INTO users(id) VALUES(?)", int(t))
            q("UPDATE users SET banned=? WHERE id=?", int(a == "ban"), int(t))
        elif a == "bonus":
            put("bonus", int(t))
        else:
            put("free_min", int(t))
            put("mode", "free")
    await state.clear()
    await m.answer(f"{e('ok')} Done.")
    text, markup = panel_view()
    await m.answer(text, reply_markup=markup)

# ───────────── screenshot & UTR ─────────────
@r.message(StateFilter(Buy.pay, Buy.shot), F.photo)
async def screenshot(m: Message, state: FSMContext):
    sent = await bot.send_photo(LOG, m.photo[-1].file_id, caption=(
        f"{e('cam')} Screenshot from <a href='tg://user?id={m.from_user.id}'>{escape(m.from_user.full_name)}</a>"
        f" (<code>{m.from_user.id}</code>)"))
    await state.update_data(shot=m.photo[-1].file_id, shot_msg=sent.message_id)
    await state.set_state(Buy.utr)
    await m.answer(f"{e('id')} Now send your UTR / Transaction ID.")

@r.message(StateFilter(Buy.shot))
async def need_photo(m: Message):
    await m.answer(f"{e('cam')} Please send the screenshot as a photo.")

@r.message(StateFilter(Buy.utr), F.text)
async def utr(m: Message, state: FSMContext):
    code = m.text.strip()
    if not re.fullmatch(r"[A-Za-z0-9]{10,30}", code):
        return await m.answer("Invalid UTR. Send the transaction ID only (usually 12 digits).")
    if one("SELECT 1 FROM orders WHERE utr=? AND status!='rejected'", code):
        return await m.answer("This UTR was already submitted.")
    d, uid = await state.get_data(), m.from_user.id
    p = one("SELECT * FROM plans WHERE id=?", d["plan"])
    if d["disc"] and not q("UPDATE users SET balance=balance-? WHERE id=? AND balance>=?",
                           d["disc"], uid, d["disc"]).rowcount:
        await state.clear()
        return await m.answer("Your discount changed. Contact the owner with your UTR.")
    t = now()
    oid = q("INSERT INTO orders(user_id,chat_id,content,amount,discount,days,kind,status,shot,utr,created) "
            "VALUES(?,?,?,?,?,?,'paid','pending',?,?,?)", uid, p["chat_id"], p["name"], d["amt"], d["disc"],
            p["days"], d["shot"], code, t).lastrowid
    await state.clear()
    log = await bot.send_message(LOG, (
        f"{e('card')} <b>Payment No: #{oid}</b>\n{LINE}\n"
        f"{e('user')} <a href='tg://user?id={uid}'>{escape(m.from_user.full_name)}</a> (<code>{uid}</code>)\n"
        f"{e('crown')} Content: {escape(p['name'])}\n{e('money')} Amt: ₹{d['amt']} (discount ₹{d['disc']})\n"
        f"{e('cal')} Days: {p['days']}\n{e('id')} UTR: <code>{code}</code>\n{e('wait')} Time: {when(t)}"),
        reply_to_message_id=d["shot_msg"],
        reply_markup=kb([B("Accept", "ok", f"ok:{oid}", "success"), B("Reject", "no", f"no:{oid}", "danger")]))
    q("UPDATE orders SET log_msg=? WHERE id=?", log.message_id, oid)
    try:
        link = await make_link(p["chat_id"], uid, oid)
    except TelegramAPIError as x:
        await send(OWNER, f"Could not create link for order #{oid}: {escape(str(x))}")
        return await m.answer(f"{e('wait')} Submitted. The owner will send your access shortly.")
    await m.answer(f"{e('wait')} <b>Submitted!</b> Send a request on this link and wait for admin approval.",
                   reply_markup=kb([], [B("Send Join Request", "link", url=link, style="success")]))

@dp.callback_query(F.data.regexp(r"^(ok|no):\d+$"))
async def review(c: CallbackQuery):
    if c.from_user.id != OWNER:
        return await c.answer("Owner only", show_alert=True)
    act, oid = c.data.split(":")
    status = "approved" if act == "ok" else "rejected"
    if not q("UPDATE orders SET status=? WHERE id=? AND status='pending'", status, int(oid)).rowcount:
        return await c.answer("Already processed")
    await c.answer(status.title())
    o = one("SELECT * FROM orders WHERE id=?", int(oid))
    if act == "ok":
        last = one("SELECT MAX(expires) x FROM orders WHERE user_id=? AND chat_id=? AND status='approved' AND id!=?",
                   o["user_id"], o["chat_id"], o["id"])["x"] or 0
        q("UPDATE orders SET expires=? WHERE id=?", max(last, now()) + o["days"] * 86400, o["id"])
        if not await let_in(o["id"]):
            await send(o["user_id"], f"{e('ok')} Payment approved! Open your join link now to enter.")
    else:
        q("UPDATE users SET balance=balance+? WHERE id=?", o["discount"], o["user_id"])
        try: await bot.decline_chat_join_request(o["chat_id"], o["user_id"])
        except TelegramAPIError: pass
        await revoke(o)
        await send(o["user_id"], f"{e('no')} Payment #{oid} was rejected. Contact the owner if this is a mistake.")
    await c.message.edit_text(c.message.html_text + f"\n\n{e('ok' if act == 'ok' else 'no')} <b>{status.upper()}</b>")

@dp.chat_join_request()
async def join(req: ChatJoinRequest):
    if not req.invite_link:
        return
    o = one("SELECT * FROM orders WHERE link=?", req.invite_link.invite_link)
    if not o:
        return  # not one of our links, leave it alone
    u = one("SELECT banned FROM users WHERE id=?", req.from_user.id)
    if req.from_user.id != o["user_id"] or o["status"] not in ("pending", "approved") or (u and u["banned"]):
        return await req.decline()
    if o["status"] == "approved":
        await let_in(o["id"])

@dp.message(Command("chatid"), F.from_user.id == OWNER)
async def chatid(m: Message):
    await m.answer(f"<code>{m.chat.id}</code>")

async def ban_guard(handler, update, data):
    user = data.get("event_from_user")
    if user and update.chat_join_request is None:
        x = one("SELECT banned FROM users WHERE id=?", user.id)
        if x and x["banned"]:
            return
    return await handler(update, data)

async def expiry_loop():
    while True:
        for o in rows("SELECT * FROM orders WHERE status='approved' AND expires<=?", now()):
            try:
                keep = one("SELECT 1 FROM orders WHERE user_id=? AND chat_id=? AND status='approved' AND expires>?",
                           o["user_id"], o["chat_id"], now())
                if not keep and o["user_id"] != OWNER:
                    await bot.ban_chat_member(o["chat_id"], o["user_id"])
                    await bot.unban_chat_member(o["chat_id"], o["user_id"], only_if_banned=True)
                    await revoke(o)
                    await send(o["user_id"], f"{e('wait')} Your access to <b>{escape(o['content'])}</b> has ended.")
                q("UPDATE orders SET status='expired' WHERE id=?", o["id"])
            except TelegramAPIError as x:
                q("UPDATE orders SET status='kickfail' WHERE id=?", o["id"])
                await send(OWNER, f"{e('no')} Couldn't remove <code>{o['user_id']}</code>: {escape(str(x))}")
        await asyncio.sleep(30)

async def main():
    logging.basicConfig(level=logging.INFO)
    dp.update.outer_middleware(ban_guard)
    dp.include_router(r)
    task = asyncio.create_task(expiry_loop())
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
