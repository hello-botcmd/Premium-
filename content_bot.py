"""Content selling bot (single owner).
pip install "aiogram>=3.25" "qrcode[pil]" "pymongo[srv]>=4.13"
"""
import asyncio, io, logging, os, re, time
from datetime import datetime, timedelta, timezone
from html import escape
from urllib.parse import quote

import qrcode
from aiohttp import web, ClientSession, ClientTimeout
from pymongo import AsyncMongoClient, ReturnDocument
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.exceptions import TelegramAPIError, TelegramRetryAfter
from aiogram.filters import Command, CommandObject, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.base import BaseStorage
from aiogram.fsm.storage.memory import SimpleEventIsolation
from aiogram.types import (BufferedInputFile, CallbackQuery, ChatJoinRequest, CopyTextButton, InputMediaPhoto,
                           InlineKeyboardButton, InlineKeyboardMarkup, Message)

# testing values
TOKEN = "9133077708:AAFU0u9nhZgo0HzWEILyfCAqMa8SUl2tixw"
OWNERS = {8760574602, 774989153}
OWNER_USERNAME = "Jerry_op007"
LOG = -1005657679230
MONGO_URI = "mongodb+srv://anonymoussss2332_db_user:RLBeE6nDtlbuv9HK@cluster0.21wdkzs.mongodb.net/"
IST = timezone(timedelta(hours=5, minutes=30))

bot = Bot(TOKEN, default=DefaultBotProperties(parse_mode="HTML"))
r = Router()
r.message.filter(F.chat.type == "private")

# ───────────── database (MongoDB, async) ─────────────
mongo = AsyncMongoClient(MONGO_URI, serverSelectionTimeoutMS=10000)
db = mongo["content_bot"]
users, plans, orders, pays = db.users, db.plans, db.orders, db.pays
utr_lock = asyncio.Lock()  # stops two people submitting the same UTR at once

SETTINGS = {}  # cached: read on every button

async def init_db():
    await mongo.admin.command("ping")  # stop at startup if the database is unreachable
    await orders.create_index("link")
    await orders.create_index([("user_id", 1), ("status", 1)])
    await orders.create_index([("status", 1), ("expires", 1)])
    async for x in db.settings.find():
        SETTINGS[x["_id"]] = x["v"]

def get(k, d=""): return SETTINGS.get(k, d)
async def put(k, v):
    SETTINGS[k] = str(v)
    await db.settings.update_one({"_id": k}, {"$set": {"v": str(v)}}, upsert=True)

async def insert(col, **doc):
    c = await db.counters.find_one_and_update({"_id": col.name}, {"$inc": {"n": 1}}, upsert=True,
                                              return_document=ReturnDocument.AFTER)
    n = c["n"]
    await col.insert_one({"_id": n, "id": n, **doc})
    return n

async def new_order(**doc):
    base = dict(amount=0, discount=0, days=0, minutes=0, utr=None, shot=None, link=None,
                joined=0, expires=None, promo=False, created=int(time.time()))
    return await insert(orders, **{**base, **doc})

async def user(uid): return await users.find_one({"_id": uid})
async def set_user(uid, **f):
    await users.update_one({"_id": uid}, {"$set": f,
        "$setOnInsert": {k: v for k, v in dict(id=uid, refs=0, balance=0, banned=0).items() if k not in f}},
        upsert=True)
async def banned(uid): return (await user(uid) or {}).get("banned")
async def drop_pay(uid): await pays.delete_one({"_id": uid})
async def live_pay(uid, **extra):
    return await pays.find_one({"_id": uid, "expires": {"$gt": int(time.time())}, **extra})

class MongoStorage(BaseStorage):
    """Keeps conversation steps (screenshot, UTR, owner input) across restarts."""
    @staticmethod
    def _id(k): return f"{k.bot_id}:{k.chat_id}:{k.user_id}"
    async def set_state(self, key, state=None):
        value = state.state if isinstance(state, State) else state
        await db.fsm.update_one({"_id": self._id(key)}, {"$set": {"state": value}}, upsert=True)
    async def get_state(self, key):
        return (await db.fsm.find_one({"_id": self._id(key)}) or {}).get("state")
    async def set_data(self, key, data):
        await db.fsm.update_one({"_id": self._id(key)}, {"$set": {"data": dict(data)}}, upsert=True)
    async def get_data(self, key):
        return (await db.fsm.find_one({"_id": self._id(key)}) or {}).get("data", {})
    async def close(self):
        await mongo.close()

# events_isolation: handle one update at a time per user (no double orders)
dp = Dispatcher(storage=MongoStorage(), events_isolation=SimpleEventIsolation())

def now(): return int(time.time())
def when(ts): return datetime.fromtimestamp(ts, IST).strftime("%d %b %Y, %I:%M %p IST")

# ───────────── premium emojis & buttons ─────────────
QR_MINUTES = 30
# key: (normal emoji, premium custom emoji id)
_E = """wave 👋 6041921818896372382
crown 👑 5805553606635559688
gem 💎 5776023601941582822
cal 📅 5890937706803894250
money 💰 5778421276024509124
bank 🏧 5879814368572478751
card 💳 5447453226498552490
cam 📸 5881806211195605908
id 📝 5778299625370817409
gift 🎁 5773677501825945508
party 🎉 6041731551845159060
users 👥 6032609071373226027
user 👤 6032994772321309200
help 📖 6037286673010660132
phone 📞 6039605143601680423
panel ⚙️ 5904258298764334001
chart 📊 5936143551854285132
sales 📈 5938539885907415367
add ➕ 6032924188828767321
remove 🗑 6039522349517115015
ban 🚫 5938215362473496448
unban 🔓 6037496202990194718
mode 🔁 6030657343744644592
cast 📢 6021418126061605425
ok ✅ 5774022692642492953
no ❌ 5774077015388852135
wait ⏰ 5850317551090800862
link 🔗 6028171274939797252
back ⬅️ 6039539366177541657
fire ⚡️ 5920515922505765329
star ⭐️ 6028338546736107668
shield 🛡 6030537007350944596
lock 🔒 6037249452824072506
spark ✨ 5890925363067886150
copy 📋 5445260044398524944
retry 🔄 5769248574499983619
n1 1️⃣ 5794164805065514131
n2 2️⃣ 5794085322400733645
n3 3️⃣ 5794280000383358988
n4 4️⃣ 5794241397217304511
n5 5️⃣ 5793985348446984682
n6 6️⃣ 5794324702402976226
n7 7️⃣ 5793942849745591465"""
EMOJI, PREMIUM = {}, {}
for _line in _E.splitlines():
    _k, _c, _i = _line.split()
    EMOJI[_k], PREMIUM[_k] = _c, _i

def emoji_id(k):
    if get("emo_off") == "1":
        return None
    return get("emo_" + k) or PREMIUM[k]

def e(k):
    i = emoji_id(k)
    return f'<tg-emoji emoji-id="{i}">{EMOJI[k]}</tg-emoji>' if i else EMOJI[k]

def B(text, emo, data=None, style="primary", url=None, copy=None):
    icon = emoji_id(emo)
    return InlineKeyboardButton(text=text if icon else f"{EMOJI[emo]} {text}",
        icon_custom_emoji_id=icon, style=style, callback_data=data, url=url,
        copy_text=CopyTextButton(text=copy) if copy else None)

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

async def save_user(u):
    await set_user(u.id, name=u.full_name, username=u.username)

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

async def menu_id(uid):
    return (await user(uid) or {}).get("menu")

async def delete(chat, msg_id):
    if msg_id:
        try: await bot.delete_message(chat, msg_id)
        except TelegramAPIError: pass

async def clean(m):
    await delete(m.chat.id, m.message_id)

async def screen(uid, text, markup=None, photo=None, fresh=False):
    """The single menu message: edit it, or replace it when it can't be edited."""
    old = await menu_id(uid)
    if old and not fresh:
        try:
            if photo:
                await bot.edit_message_media(chat_id=uid, message_id=old, reply_markup=markup,
                                             media=InputMediaPhoto(media=photo, caption=text))
            else:
                await bot.edit_message_text(text=text, chat_id=uid, message_id=old, reply_markup=markup)
            return old
        except TelegramAPIError as x:
            if "not modified" in str(x):
                return old
    try:
        if photo:
            sent = await bot.send_photo(uid, photo, caption=text, reply_markup=markup)
        else:
            sent = await bot.send_message(uid, text, reply_markup=markup)
    except TelegramAPIError as x:
        logging.warning("screen %s: %s", uid, x)
        return None
    await delete(uid, old)
    await users.update_one({"_id": uid}, {"$set": {"menu": sent.message_id}})
    return sent.message_id

async def adopt(c):
    """Treat the message whose button was tapped as the menu."""
    old = await menu_id(c.from_user.id)
    if old != c.message.message_id:
        await delete(c.from_user.id, old)
        await users.update_one({"_id": c.from_user.id}, {"$set": {"menu": c.message.message_id}})

async def notify(uid, text, btns=()):
    state = dp.fsm.get_context(bot, chat_id=uid, user_id=uid)
    busy = await state.get_state() or await pays.find_one({"_id": uid})
    if busy:  # don't overwrite a payment or input in progress
        return await send(uid, text, kb([], list(btns) + [B("OK", "ok", "dismiss", "success")]))
    await screen(uid, text, kb([], list(btns) + [B("Main Menu", "back", "home")]), fresh=True)

async def notify_owners(text):
    for owner in OWNERS:
        await send(owner, text, kb([], [B("OK", "ok", "dismiss", "success")]))

async def post_card(photo, caption, markup):
    """Log group first; if Telegram refuses it, send the card to every owner."""
    try:
        return await bot.send_photo(LOG, photo, caption=caption, reply_markup=markup)
    except TelegramAPIError as err:
        logging.error("log group: %s", err)
        reason = str(err)
    sent = None
    for owner in OWNERS:
        try:
            sent = await bot.send_photo(owner, photo, caption=caption, reply_markup=markup)
        except TelegramAPIError as err:
            logging.warning("owner %s: %s", owner, err)
    if sent:
        await notify_owners(f"Log group failed: {escape(reason)}. Payment sent to owners here instead.")
    return sent

async def is_member(chat, uid):
    try:
        m = await bot.get_chat_member(chat, uid)
        return m.status in ("member", "administrator", "creator")
    except TelegramAPIError:
        return False

async def make_link(chat, uid, oid):
    link = (await bot.create_chat_invite_link(chat, name=f"u{uid}-o{oid}",
            creates_join_request=True)).invite_link
    await orders.update_one({"_id": oid}, {"$set": {"link": link}})
    return link

async def revoke(o):
    if o["link"]:
        try: await bot.revoke_chat_invite_link(o["chat_id"], o["link"])
        except TelegramAPIError: pass

async def let_in(oid):
    """Approve a waiting join request (or the renewal of an existing member)."""
    o = await orders.find_one({"_id": oid})
    try:
        await bot.approve_chat_join_request(o["chat_id"], o["user_id"])
    except TelegramAPIError:
        if not await is_member(o["chat_id"], o["user_id"]):
            return False  # no request yet; join handler will approve it
    await orders.update_one({"_id": oid}, {"$set": {"joined": 1}})
    if o["kind"] == "free":
        await orders.update_one({"_id": oid}, {"$set": {"expires": now() + o["minutes"] * 60}})
    await revoke(o)
    until = (await orders.find_one({"_id": oid}))["expires"]
    await notify(o["user_id"], f"{e('party')} <b>Access activated!</b>\n{e('crown')} "
                 f"{escape(o['content'])}\n{e('cal')} Valid till: <b>{when(until)}</b>")
    return True

# ───────────── start & menus ─────────────
async def home_view(u):
    x = await user(u.id)
    refs, bal = (x["refs"], x["balance"]) if x else (0, 0)
    free = get("mode") == "free"
    status = (f"{e('fire')} <b>FREE ACCESS MODE IS LIVE!</b>" if free
              else f"{e('fire')} <b>Premium plans are open</b>")
    text = (
        f"{e('crown')} <b>PREMIUM CONTENT HUB</b> {e('crown')}\n{LINE}\n\n"
        f"{e('wave')} Welcome, <a href='tg://user?id={u.id}'><b>{escape(u.first_name)}</b></a>!\n"
        f"Your gateway to exclusive private channels.\n\n"
        f"{e('spark')} <b>WHY CHOOSE US</b>\n<blockquote>"
        f"{e('gem')} Exclusive premium content\n{e('card')} Easy payment with any UPI app\n"
        f"{e('shield')} Every payment manually verified\n{e('lock')} Your own private join link\n"
        f"{e('gift')} Refer friends and save money</blockquote>\n"
        f"{e('user')} <b>YOUR ACCOUNT</b>\n<blockquote>"
        f"{e('users')} Referrals: <b>{refs}</b>\n{e('money')} Discount wallet: <b>₹{bal}</b></blockquote>\n"
        f"{status}\n{LINE}\n{e('star')} <i>Choose an option below</i>")
    btns = [B("Premium Plans", "gem", "plans"), B("My Referral", "gift", "ref", "success"),
            B("My Profile", "user", "profile", "success"), B("How It Works", "help", "help")]
    extra = [B("Contact Owner", "phone", url=f"https://t.me/{OWNER_USERNAME}", style="danger")]
    if u.id in OWNERS:
        extra.append(B("Owner Panel", "panel", "panel"))
    return text, kb(btns, extra)

@r.message(CommandStart())
async def start(m: Message, command: CommandObject, state: FSMContext):
    await state.clear()
    u = m.from_user
    new = not await user(u.id)
    await save_user(u)
    ref = command.args
    if new and ref and ref.isdigit() and int(ref) != u.id and await user(int(ref)):
        bonus = int(get("bonus", "0"))
        await users.update_one({"_id": u.id}, {"$set": {"referrer": int(ref)}})
        await users.update_one({"_id": int(ref)}, {"$inc": {"refs": 1, "balance": bonus}})
        await notify(int(ref), f"{e('party')} <b>Referral successful!</b>\n{escape(u.full_name)} joined "
                   f"using your link.\n{e('gift')} ₹{bonus} added to your discount.")
    await drop_pay(u.id)
    await screen(u.id, *await home_view(u), fresh=True)
    await clean(m)

async def show(c: CallbackQuery, text, markup):
    await adopt(c)
    await screen(c.from_user.id, text, markup)

@r.callback_query(F.data == "dismiss")
async def dismiss(c: CallbackQuery):
    await c.answer()
    await delete(c.from_user.id, c.message.message_id)

@r.callback_query(F.data.in_({"home", "plans", "ref", "profile", "help"}))
async def menus(c: CallbackQuery, state: FSMContext):
    await c.answer()
    await state.clear()
    u = c.from_user
    await save_user(u)
    await drop_pay(u.id)
    markup = kb([], [back()])
    if c.data == "home":
        text, markup = await home_view(u)
    elif c.data == "plans":
        free = get("mode") == "free"
        items = await plans.find({"active": 1}).sort("_id", 1).to_list()
        btns = [B(f"{p['name']} • " + (f"{p['days']} Days • " + ("FREE" if free or p['price'] == 0 else f"₹{p['price']}")),
                  "crown", f"buy:{p['id']}") for p in items]
        listing = "\n\n".join(
            f"{e('crown')} <b>{escape(p['name'])}</b>\n{e('cal')} {p['days']} days   "
            f"{e('money')} " + ("<b>FREE</b>" if free or p['price'] == 0 else f"<b>₹{p['price']}</b>") for p in items)
        text = (f"{e('gem')} <b>UNLOCK PREMIUM ACCESS</b> {e('gem')}\n{LINE}\n\n"
                f"{e('spark')} Handpicked private content, delivered straight to your Telegram.\n\n"
                f"<blockquote>{listing}</blockquote>\n"
                f"{e('shield')} Verified payments  {e('lock')} Personal join link\n\n"
                f"{e('fire')} <b>Tap a plan below to get started</b>") if items else (
                f"{e('wait')} <b>New content is coming soon.</b> Please check back later.")
        markup = kb([], btns + [back()])
    elif c.data == "ref":
        x = await user(u.id)
        me = await bot.me()
        ref_link = f"https://t.me/{me.username}?start={u.id}"
        markup = kb([], [B("Copy My Link", "copy", copy=ref_link), back()])
        text = (f"{e('party')} <b>Refer Friends & Earn Discounts!</b>\n\nInvite your friends using your "
                f"personal referral link.\nEvery valid referral gives you <b>₹{get('bonus','0')}</b> off "
                f"your next purchase.\n\n{e('link')} Share this link:\n"
                f"<code>{ref_link}</code>\n\n"
                f"{e('users')} Total Referrals: <b>{x['refs']}</b>\n{e('gift')} Current Discount: <b>₹{x['balance']}</b>")
    elif c.data == "profile":
        paid_docs = await orders.find({"user_id": u.id, "kind": "paid",
                                       "status": {"$in": ["approved", "expired", "kickfail"]}}).to_list()
        s = {"n": len(paid_docs), "t": sum(o["amount"] for o in paid_docs),
             "d": sum(o["discount"] for o in paid_docs)}
        x = await user(u.id)
        subs = await orders.find({"user_id": u.id, "status": "approved", "expires": {"$gt": now()}}).to_list()
        active = "\n".join(f"{e('ok')} {escape(o['content'])}: till {when(o['expires'])}" for o in subs) or "None"
        text = (f"{e('user')} <b>My Profile</b>\n{LINE}\nName: {escape(u.full_name)}\nID: <code>{u.id}</code>\n\n"
                f"{e('id')} Purchases: <b>{s['n']}</b>\n{e('money')} Total spent: <b>₹{s['t']}</b>\n"
                f"{e('gift')} Total saved: <b>₹{s['d']}</b>\n{e('users')} Referrals: <b>{x['refs']}</b>\n\n"
                f"<b>Active access</b>\n{active}")
        waiting = await orders.find({"user_id": u.id, "joined": 0, "link": {"$ne": None},
                                     "status": {"$in": ["pending", "approved"]}}).to_list()
        markup = kb([], [B(f"Join {o['content']}", "link", url=o["link"], style="success")
                         for o in waiting] + [back()])
    else:
        steps = ["Select your desired plan", "Scan the payment QR code", "Complete the payment in your UPI app",
                 "Upload the payment screenshot", "Submit your UTR / Transaction ID",
                 "Wait for admin verification", f"Get activated after approval {e('ok')}"]
        text = f"{e('help')} <b>How It Works</b>\n{LINE}\n\n" + "\n\n".join(f"{e('n' + str(n))} {s}" for n, s in enumerate(steps, 1))
    await show(c, text, markup)

# ───────────── buying ─────────────
@r.callback_query(F.data.startswith("buy:"))
async def buy(c: CallbackQuery, state: FSMContext):
    await c.answer()
    await save_user(c.from_user)
    uid = c.from_user.id
    await adopt(c)
    await drop_pay(uid)
    await state.clear()
    home = kb([], [back("plans")])
    p = await plans.find_one({"_id": int(c.data[4:]), "active": 1})
    if not p:
        return await screen(uid, "This content is no longer available.", home)

    free_item = p["price"] == 0
    if free_item or get("mode") == "free":
        if not free_item and await orders.find_one({"user_id": uid, "chat_id": p["chat_id"], "promo": True, "joined": 1}):
            return await screen(uid, "You have already used your free access for this content.", home)
        if await is_member(p["chat_id"], uid):
            return await screen(uid, "You already have access to this channel.", home)
        mins = p["days"] * 1440 if free_item else int(get("free_min", "10"))
        span = f"{p['days']} days" if free_item else f"{mins} minutes"
        unused = {"user_id": uid, "chat_id": p["chat_id"], "kind": "free", "joined": 0}
        async for old in orders.find(unused):
            await revoke(old)
        await orders.delete_many(unused)
        oid = await new_order(user_id=uid, chat_id=p["chat_id"], content=p["name"], minutes=mins,
                              kind="free", status="approved", promo=not free_item)
        try:
            link = await make_link(p["chat_id"], uid, oid)
        except TelegramAPIError as err:
            await notify_owners(f"Could not create a free link: {escape(str(err))}")
            return await screen(uid, "Could not create your link. Please contact the owner.", home)
        return await screen(uid, f"{e('party')} Free access for <b>{span}</b>.\nSend a join request:",
                            kb([], [B("Join Channel", "link", url=link, style="success"), back()]))

    upi = get("upi")
    if not upi:
        return await screen(uid, "Payments are not set up yet. Please contact the owner.", home)
    bal = (await user(uid))["balance"]
    disc = max(0, min(bal, p["price"] - 1))
    amt = p["price"] - disc
    uri = f"upi://pay?pa={quote(upi, safe='@')}&pn={quote(OWNER_USERNAME)}&am={amt}&cu=INR&tn={quote(p['name'][:30])}"
    buf = io.BytesIO()
    qrcode.make(uri).save(buf, format="PNG")
    expires = now() + QR_MINUTES * 60
    await state.set_state(Buy.pay)
    await state.set_data({"plan": p["id"], "amt": amt, "disc": disc})
    price = f"<s>₹{p['price']}</s> <b>₹{amt}</b> (saved ₹{disc})" if disc else f"<b>₹{amt}</b>"
    msg_id = await screen(uid, (
        f"{e('card')} <b>Payment Instructions</b>\n{LINE}\n\n"
        f"<blockquote>{e('crown')} Content: <b>{escape(p['name'])}</b>\n"
        f"{e('cal')} Duration: {p['days']} days\n{e('money')} Amount: {price}\n"
        f"{e('bank')} UPI ID: <code>{escape(upi)}</code></blockquote>\n"
        f"{e('n1')} Scan this QR with any UPI app\n{e('n2')} Pay exactly ₹{amt}, then tap <b>Payment Done</b>\n"
        f"{e('n3')} Send the payment screenshot here {e('cam')}\n"
        f"{e('n4')} Then send your UTR / Transaction ID\n\n"
        f"{e('wait')} <b>QR valid for {QR_MINUTES} minutes</b> (till {when(expires)})"),
        kb([], [B("Payment Done", "ok", "paid", "success"),
                B("Close Transaction", "no", "cancel", "danger")]),
        photo=BufferedInputFile(buf.getvalue(), "upi.png"))
    if msg_id:
        await pays.replace_one({"_id": uid}, {"_id": uid, "user_id": uid, "plan": p["id"], "amt": amt,
                                              "disc": disc, "msg_id": msg_id, "expires": expires}, upsert=True)

@r.callback_query(F.data == "cancel")
async def cancel(c: CallbackQuery, state: FSMContext):
    await c.answer("Transaction closed")
    await drop_pay(c.from_user.id)
    await state.clear()
    await show(c, *await home_view(c.from_user))

@r.callback_query(F.data == "paid")
async def paid(c: CallbackQuery, state: FSMContext):
    if await state.get_state() == Buy.utr.state:
        return await c.answer("Screenshot received. Now send your UTR.", show_alert=True)
    x = await live_pay(c.from_user.id, msg_id=c.message.message_id)
    if not x:
        return await c.answer("This QR has expired. Select the plan again.", show_alert=True)
    await c.answer()
    await state.set_state(Buy.shot)
    await state.set_data({"plan": x["plan"], "amt": x["amt"], "disc": x["disc"]})
    if "screenshot now" not in (c.message.caption or ""):
        try:
            await c.message.edit_caption(
                caption=c.message.html_text + f"\n\n{e('cam')} <b>Send your payment screenshot now.</b>",
                reply_markup=kb([], [B("Close Transaction", "no", "cancel", "danger")]))
        except TelegramAPIError as err:
            logging.warning("caption: %s", err)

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

@r.callback_query(F.data == "panel", F.from_user.id.in_(OWNERS))
@r.callback_query(F.data.startswith("o:"), F.from_user.id.in_(OWNERS))
async def panel(c: CallbackQuery, state: FSMContext):
    await c.answer()
    await state.clear()
    await drop_pay(c.from_user.id)
    a = c.data.removeprefix("o:")
    done = {"status": {"$in": ["approved", "expired", "kickfail"]}, "kind": "paid"}
    if a == "panel":
        return await show(c, *panel_view())
    if a == "sales":
        docs = await orders.find(done).to_list()
        s = {"n": len(docs), "t": sum(o["amount"] for o in docs)}
        return await show(c, f"{e('sales')} Total sales: <b>{s['n']}</b>\n{e('money')} Revenue: <b>₹{s['t']}</b>",
                          kb([], [back("panel")]))
    if a == "stats":
        total = await users.count_documents({})
        buyers = len(await orders.distinct("user_id", done))
        cursor = await orders.aggregate([
            {"$match": done}, {"$group": {"_id": "$content", "n": {"$sum": 1}, "t": {"$sum": "$amount"}}},
            {"$sort": {"n": -1}}, {"$limit": 5}])
        top = [{"content": x["_id"], "n": x["n"], "t": x["t"]} for x in await cursor.to_list()]
        best = "\n".join(f"{i}. {escape(x['content'])}: {x['n']} sales, ₹{x['t']}" for i, x in enumerate(top, 1))
        return await show(c, f"{e('chart')} <b>Statistics</b>\n{LINE}\n{e('users')} Bot users: <b>{total}</b>\n"
                          f"{e('crown')} Paid users: <b>{buyers}</b>\n\n{e('fire')} <b>Top content</b>\n{best or 'No sales yet'}",
                          kb([], [back("panel")]))
    if a == "mode":
        if get("mode") == "free":
            await put("mode", "paid")
            return await show(c, *panel_view())
        a = "free"
    await state.set_state(Owner.wait)
    await state.set_data({"a": a})
    await show(c, PROMPTS[a], kb([], [back("panel")]))

async def panel_note(uid, note, back_only=False):
    if back_only:
        return await screen(uid, note, kb([], [back("panel")]))
    text, markup = panel_view()
    await screen(uid, f"{note}\n\n{text}", markup)

@r.message(Command("broadcast"), F.from_user.id.in_(OWNERS))
async def broadcast_cmd(m: Message, command: CommandObject):
    if m.reply_to_message:
        await broadcast(m, m.reply_to_message.message_id)
    elif command.args:
        body = m.html_text.split(maxsplit=1)[1]
        n = 0
        for u in await users.find({"banned": 0}).to_list():
            n += await send(u["id"], body)
            await asyncio.sleep(0.05)
        await panel_note(m.from_user.id, f"{e('ok')} Sent to {n} users.")
    else:
        await panel_note(m.from_user.id, "Use /broadcast your message, or reply to a message with /broadcast")
    await clean(m)

async def broadcast(m, msg_id):
    n = 0
    for u in await users.find({"banned": 0}).to_list():
        try:
            await bot.copy_message(u["id"], m.chat.id, msg_id)
            n += 1
        except TelegramRetryAfter as x:
            await asyncio.sleep(x.retry_after)
        except TelegramAPIError:
            pass
        await asyncio.sleep(0.05)
    await panel_note(m.from_user.id, f"{e('ok')} Sent to {n} users.")

@r.message(Command("setemoji"), F.from_user.id.in_(OWNERS))
async def set_emoji(m: Message):
    raw, saved = m.text.encode("utf-16-le"), []
    for x in m.entities or []:
        if x.type != "custom_emoji":
            continue
        words = raw[:x.offset * 2].decode("utf-16-le").split()
        key = next((w for w in reversed(words) if w in EMOJI), None)
        if key:
            await put("emo_" + key, x.custom_emoji_id)
            saved.append(key)
    if saved:
        await clean(m)
        return await panel_note(m.from_user.id, "Saved: " + ", ".join(f"{e(k)} {k}" for k in saved))
    await clean(m)
    await panel_note(m.from_user.id, "Send one line per emoji:\n<code>/setemoji\ncrown [premium emoji]\ngem [premium emoji]</code>\n\n"
                   "Keys:\n" + "  ".join(f"{v} <code>{k}</code>" for k, v in EMOJI.items()), True)

@r.message(Command("resetemoji"), F.from_user.id.in_(OWNERS))
async def reset_emoji(m: Message):
    await db.settings.delete_many({"_id": {"$regex": "^emo_[a-z0-9]+$", "$ne": "emo_off"}})
    for k in [k for k in SETTINGS if k.startswith("emo_") and k != "emo_off"]:
        del SETTINGS[k]
    await clean(m)
    await panel_note(m.from_user.id, f"{e('ok')} Default premium emojis restored.")

@r.message(Command("emoji"), F.from_user.id.in_(OWNERS))
async def toggle_emoji(m: Message, command: CommandObject):
    if command.args not in ("on", "off"):
        await clean(m)
        return await panel_note(m.from_user.id, "Use /emoji on or /emoji off")
    await put("emo_off", int(command.args == "off"))
    await clean(m)
    await panel_note(m.from_user.id, f"Premium emojis turned {command.args}.")

@r.message(StateFilter(Owner.wait), F.from_user.id.in_(OWNERS))
async def owner_input(m: Message, state: FSMContext):
    a = (await state.get_data())["a"]
    t = (m.text or "").strip()
    if a == "cast":
        await state.clear()
        await broadcast(m, m.message_id)
        return await clean(m)
    await clean(m)
    if a in ("add", "remove"):
        try:
            chat, name, price, days = [x.strip() for x in t.split("|")]
            chat, price, days = int(chat), int(price), int(days)
            assert name and price >= 0 and days > 0
        except (ValueError, AssertionError):
            return await panel_note(m.from_user.id, "Wrong format. Example:\n<code>-1001234567890 | VIP | 99 | 30</code>", True)
        if a == "add":
            try:
                me = await bot.get_chat_member(chat, bot.id)
                assert me.status == "administrator" and me.can_invite_users and me.can_restrict_members
            except (TelegramAPIError, AssertionError):
                return await panel_note(m.from_user.id, "Bot must be admin there with invite and ban rights.", True)
            await insert(plans, chat_id=chat, name=name, price=price, days=days, active=1)
        else:
            res = await plans.update_one({"chat_id": chat, "name": name, "price": price, "days": days, "active": 1},
                                         {"$set": {"active": 0}})
            if not res.modified_count:
                return await panel_note(m.from_user.id, "No matching content found.", True)
    elif a == "upi":
        if not re.fullmatch(r"[\w.\-]{2,}@[A-Za-z][\w.\-]+", t):
            return await panel_note(m.from_user.id, "That doesn't look like a UPI ID.", True)
        await put("upi", t)
    else:
        if not t.isdigit() or (a == "free" and int(t) < 1):
            return await panel_note(m.from_user.id, "Send a valid number.", True)
        if a in ("ban", "unban"):
            if int(t) in OWNERS:
                return await panel_note(m.from_user.id, "Owners can't be banned.", True)
            await set_user(int(t), banned=int(a == "ban"))
        elif a == "bonus":
            await put("bonus", int(t))
        else:
            await put("free_min", int(t))
            await put("mode", "free")
    await state.clear()
    await panel_note(m.from_user.id, f"{e('ok')} Done.")

# ───────────── screenshot & UTR ─────────────
def close_kb():
    return kb([], [B("Close Transaction", "no", "cancel", "danger")])

@r.message(StateFilter(Buy.shot), F.photo)
async def screenshot(m: Message, state: FSMContext):
    uid = m.from_user.id
    x = await live_pay(uid)
    if not x:
        await state.clear()
        await screen(uid, f"{e('wait')} No active payment. Already paid? Contact the owner.", kb([], [back()]))
        return await clean(m)
    await state.set_data({"plan": x["plan"], "amt": x["amt"], "disc": x["disc"], "shot": m.photo[-1].file_id})
    await drop_pay(uid)
    await state.set_state(Buy.utr)
    # QR and instructions are replaced here
    await screen(uid, f"{e('id')} <b>Screenshot received.</b>\nNow send your UTR / Transaction ID.", close_kb())
    await clean(m)

@r.message(StateFilter(None, Buy.pay), F.photo)
async def early_photo(m: Message):
    x = await live_pay(m.from_user.id)
    await clean(m)
    if x:
        return await send(m.from_user.id, f"{e('ok')} Tap <b>Payment Done</b> first, then send the screenshot.",
                          kb([], [B("OK", "ok", "dismiss", "success")]))
    await screen(m.from_user.id, f"{e('wait')} No active payment. Select a plan first.", kb([], [back()]))

@r.message(StateFilter(Buy.utr), F.text)
async def utr(m: Message, state: FSMContext):
    code, uid = m.text.strip(), m.from_user.id
    await clean(m)
    if not re.fullmatch(r"[A-Za-z0-9]{10,30}", code):
        return await screen(uid, "Invalid UTR. Send the transaction ID only (usually 12 digits).", close_kb())
    d = await state.get_data()
    p = await plans.find_one({"_id": d["plan"]})
    home = kb([], [back()])
    t = now()
    async with utr_lock:
        used = await orders.find_one({"utr": code, "status": {"$ne": "rejected"}})
        paid_ok = not used and (not d["disc"] or (await users.update_one(
            {"_id": uid, "balance": {"$gte": d["disc"]}},
            {"$inc": {"balance": -d["disc"]}})).modified_count)
        if paid_ok:
            oid = await new_order(user_id=uid, chat_id=p["chat_id"], content=p["name"], amount=d["amt"],
                                  discount=d["disc"], days=p["days"], kind="paid", status="pending",
                                  shot=d["shot"], utr=code, created=t)
    if used:
        return await screen(uid, "This UTR was already submitted. Check it and send again.", close_kb())
    if not paid_ok:
        await state.clear()
        return await screen(uid, "Your discount changed. Contact the owner with your UTR.", home)
    await state.clear()
    log = await post_card(d["shot"], (
        f"{e('card')} <b>Payment No: #{oid}</b>\n{LINE}\n"
        f"{e('user')} <a href='tg://user?id={uid}'>{escape(m.from_user.full_name)}</a> (<code>{uid}</code>)\n"
        f"{e('crown')} Content: {escape(p['name'])}\n{e('money')} Amt: ₹{d['amt']} (discount ₹{d['disc']})\n"
        f"{e('cal')} Days: {p['days']}\n{e('id')} UTR: <code>{code}</code>\n{e('wait')} Time: {when(t)}"),
        kb([B("Accept", "ok", f"ok:{oid}", "success"), B("Reject", "no", f"no:{oid}", "danger")]))
    if not log:
        await orders.delete_one({"_id": oid})
        await users.update_one({"_id": uid}, {"$inc": {"balance": d["disc"]}})
        return await screen(uid, "Could not submit. Please contact the owner with your UTR.", home)
    await orders.update_one({"_id": oid}, {"$set": {"log_msg": log.message_id}})
    try:
        link = await make_link(p["chat_id"], uid, oid)
    except TelegramAPIError as x:
        await notify_owners(f"Could not create link for order #{oid}: {escape(str(x))}")
        return await screen(uid, f"{e('wait')} Submitted. The owner will send your access shortly.", home)
    await screen(uid, f"{e('wait')} <b>Submitted!</b> Send a request on this link and wait for admin approval.",
                 kb([], [B("Send Join Request", "link", url=link, style="success"), back()]))

@r.message(StateFilter(Buy.shot))
async def need_photo(m: Message):
    await clean(m)
    await send(m.from_user.id, f"{e('cam')} Please send the screenshot as a photo.",
               kb([], [B("OK", "ok", "dismiss", "success")]))

@r.message()
async def stray(m: Message):
    await clean(m)

@dp.callback_query(F.data.regexp(r"^(ok|no):\d+$"))
async def review(c: CallbackQuery):
    if c.from_user.id not in OWNERS:
        return await c.answer("Owner only", show_alert=True)
    act, oid = c.data.split(":")
    status = "approved" if act == "ok" else "rejected"
    res = await orders.update_one({"_id": int(oid), "status": "pending"}, {"$set": {"status": status}})
    if not res.modified_count:
        return await c.answer("Already processed")
    await c.answer(status.title())
    o = await orders.find_one({"_id": int(oid)})
    if act == "ok":
        others = await orders.find({"user_id": o["user_id"], "chat_id": o["chat_id"], "status": "approved",
                                    "_id": {"$ne": o["id"]}, "expires": {"$ne": None}}).to_list()
        last = max((x["expires"] for x in others), default=0)
        await orders.update_one({"_id": o["id"]}, {"$set": {"expires": max(last, now()) + o["days"] * 86400}})
        if not await let_in(o["id"]):
            await notify(o["user_id"], f"{e('ok')} Payment approved! Send your join request to enter.",
                         [B("Send Join Request", "link", url=o["link"], style="success")] if o["link"] else [])
    else:
        await users.update_one({"_id": o["user_id"]}, {"$inc": {"balance": o["discount"]}})
        try: await bot.decline_chat_join_request(o["chat_id"], o["user_id"])
        except TelegramAPIError: pass
        await revoke(o)
        await notify(o["user_id"], f"{e('no')} Payment #{oid} was rejected. Contact the owner if this is a mistake.")
    edit = c.message.edit_caption if c.message.photo else c.message.edit_text
    await edit(**{"caption" if c.message.photo else "text": c.message.html_text + f"\n\n{e('ok' if act == 'ok' else 'no')} <b>{status.upper()}</b> by {escape(c.from_user.full_name)}"})

@dp.chat_join_request()
async def join(req: ChatJoinRequest):
    if not req.invite_link:
        return
    o = await orders.find_one({"link": req.invite_link.invite_link})
    if not o:
        return  # not one of our links, leave it alone
    if req.from_user.id != o["user_id"] or o["status"] not in ("pending", "approved") or await banned(req.from_user.id):
        return await req.decline()
    if o["status"] == "approved":
        await let_in(o["id"])

@dp.message(Command("chatid"), F.from_user.id.in_(OWNERS))
async def chatid(m: Message):
    await m.answer(f"<code>{m.chat.id}</code>")

async def ban_guard(handler, update, data):
    who = data.get("event_from_user")
    if who and update.chat_join_request is None:
        if await banned(who.id):
            return
    return await handler(update, data)

async def expire_qr():
    for x in await pays.find({"expires": {"$lte": now()}}).to_list():
        uid = x["user_id"]
        await drop_pay(uid)
        state = dp.fsm.get_context(bot, chat_id=uid, user_id=uid)
        if await state.get_state() in (Buy.pay.state, Buy.shot.state):
            await state.clear()
        await screen(uid, f"{e('wait')} <b>QR Expired</b>\n{LINE}\n\nThis payment session has closed. "
                          "Please do not pay on the old QR.\nAlready paid? Contact the owner.",
                     kb([], [B("Retry Again", "retry", f"buy:{x['plan']}", "success"),
                             B("Contact Owner", "phone", url=f"https://t.me/{OWNER_USERNAME}", style="danger"),
                             back()]), fresh=True)

async def expire_access():
    for o in await orders.find({"status": "approved", "expires": {"$lte": now()}}).to_list():
        try:
            keep = await orders.find_one({"user_id": o["user_id"], "chat_id": o["chat_id"],
                                          "status": "approved", "expires": {"$gt": now()}})
            if not keep and o["user_id"] not in OWNERS:
                await bot.ban_chat_member(o["chat_id"], o["user_id"])
                await bot.unban_chat_member(o["chat_id"], o["user_id"], only_if_banned=True)
                await revoke(o)
                await notify(o["user_id"], f"{e('wait')} Your access to <b>{escape(o['content'])}</b> has ended.")
            await orders.update_one({"_id": o["id"]}, {"$set": {"status": "expired"}})
        except TelegramAPIError as x:
            await orders.update_one({"_id": o["id"]}, {"$set": {"status": "kickfail"}})
            await notify_owners(f"{e('no')} Couldn't remove <code>{o['user_id']}</code>: {escape(str(x))}")

async def expiry_loop():
    while True:
        try:
            await expire_qr()
            await expire_access()
        except Exception:
            logging.exception("expiry loop")  # retry on the next round
        await asyncio.sleep(15)

# ───────────── web server & uptimer ─────────────
async def web_server():
    """Gives Render's free Web Service an open port to check."""
    app = web.Application()
    async def alive(request):
        return web.Response(text="Bot is running")
    app.router.add_get("/", alive)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", int(os.environ.get("PORT", 10000))).start()

async def keep_alive():
    """Pings the public URL every 5 minutes so Render doesn't put the bot to sleep."""
    url = os.environ.get("RENDER_EXTERNAL_URL")  # set by Render
    if not url:
        return
    async with ClientSession(timeout=ClientTimeout(total=30)) as s:
        while True:
            await asyncio.sleep(300)
            try:
                async with s.get(url) as resp:
                    logging.info("ping %s", resp.status)
            except Exception as x:
                logging.warning("ping failed: %s", x)

async def main():
    logging.basicConfig(level=logging.INFO)
    await web_server()
    await init_db()
    dp.update.outer_middleware(ban_guard)
    dp.include_router(r)
    tasks = [asyncio.create_task(expiry_loop()), asyncio.create_task(keep_alive())]
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
