# reds_rsvp_bot.py
# python-telegram-bot 21.x

import os, json, io, csv, re
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo
from typing import Dict, List, Optional, Tuple
from dotenv import load_dotenv
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, InputFile
from telegram.ext import (
    Application, CommandHandler, CallbackQueryHandler,
    ContextTypes, MessageHandler, filters
)

# === базовые настройки ===
load_dotenv()
TOKEN = os.getenv("BOT_TOKEN")
if not TOKEN:
    raise SystemExit("BOT_TOKEN не задан в .env")

DATA_FILE = "rsvp_data.json"
TZ = ZoneInfo("Europe/Berlin")  # локаль для дедлайна
DEFAULT_PHOTO_URL = os.getenv("DEFAULT_PHOTO_URL", None)

# posts["chat_id:message_id"] = {
#   "base": str,
#   "deadline_iso": str,   # UTC
#   "users": [{"name": str, "ts_iso": str}],
#   "has_media": bool
# }
posts: Dict[str, dict] = {}

# === утилиты ===
def k(chat_id: int, message_id: int) -> str:
    return f"{chat_id}:{message_id}"

def save():
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(posts, f, ensure_ascii=False, indent=2)

def load():
    global posts
    if os.path.exists(DATA_FILE):
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            posts = json.load(f)

def kb():
    return InlineKeyboardMarkup([[InlineKeyboardButton("иду", callback_data="rsvp_yes")]])

def render(base: str, names: List[str], closed: bool) -> str:
    head = base.strip()
    if closed:
        tail = "регистрация закрыта"
    else:
        tail = "идут: " + (", ".join(names[:12]) + (f" + ещё {len(names)-12}" if len(names) > 12 else "")
                           if names else "пока тишина")
    return f"{head}\n{tail}"

def shorten(s: str, limit: int = 1024) -> str:
    return s if len(s) <= limit else s[:limit-1] + "…"

def parse_deadline_local(s: str) -> datetime:
    # "YYYY-MM-DD HH:MM" в Europe/Berlin -> UTC
    dt_local = datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=TZ)
    return dt_local.astimezone(ZoneInfo("UTC"))

def default_deadline_utc() -> datetime:
    now = datetime.now(TZ)
    cutoff = now.replace(hour=23, minute=30, second=0, microsecond=0)
    day = now.date() if now < cutoff else (now + timedelta(days=1)).date()
    dt_local = datetime.combine(day, time(23, 59), tzinfo=TZ)
    return dt_local.astimezone(ZoneInfo("UTC"))

def is_closed(deadline_iso: str) -> bool:
    if not deadline_iso:
        return False
    return datetime.now(ZoneInfo("UTC")) >= datetime.fromisoformat(deadline_iso)

def names_list(p: dict) -> List[str]:
    return [u["name"] for u in p.get("users", [])]

def parse_deadline_from_caption(caption: Optional[str]) -> Tuple[datetime, str]:
    """
    чистим ведущую команду (/post, /postpic и т.п.), ищем первую дату YYYY-MM-DD HH:MM,
    возвращаем (deadline_utc, base_text). если даты нет — default_deadline_utc().
    """
    if not caption:
        return default_deadline_utc(), "вечеринка в reds: жми «иду», чтобы отметиться"

    cap = caption.strip()
    cap = re.sub(r'(?im)^\s*/\w+\b', '', cap).strip()  # сносим /post в начале

    m = re.search(r'(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2})', cap)
    if m:
        try:
            deadline_utc = parse_deadline_local(m.group(1))
        except Exception:
            deadline_utc = default_deadline_utc()
        base = (cap[:m.start()] + cap[m.end():]).strip()
        base = base or "вечеринка в reds: жми «иду», чтобы отметиться"
        return deadline_utc, base

    return default_deadline_utc(), (cap or "вечеринка в reds: жми «иду», чтобы отметиться")

# === команды ===
async def cmd_start(update: Update, _: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "я rsvp-бот reds.\n"
        "текстовый пост: /post YYYY-MM-DD HH:MM текст…\n"
        "пост с картинкой: /postpic YYYY-MM-DD HH:MM | <url> | текст…\n"
        "быстро: просто пришли фото — я сделаю пост с кнопкой (дату возьму из подписи / поставлю 23:59)\n"
        "экспорт: ответь на пост /export или /export <chat_id> <message_id>"
    )

async def cmd_post(update: Update, _: ContextTypes.DEFAULT_TYPE):
    raw = update.message.text.removeprefix("/post").strip()
    if len(raw) < 16:
        await update.message.reply_text("укажи дедлайн: /post 2025-09-20 23:59 текст…")
        return
    deadline_str = raw[:16]
    base = raw[16:].strip() or "вечеринка в reds: жми «иду», чтобы отметиться"
    try:
        deadline_utc = parse_deadline_local(deadline_str)
    except Exception:
        await update.message.reply_text("не могу разобрать дату. формат: YYYY-MM-DD HH:MM")
        return

    sent = await update.message.reply_text(
        render(base, [], closed=False),
        reply_markup=kb(),
        disable_web_page_preview=True
    )
    posts[k(sent.chat_id, sent.message_id)] = {
        "base": base, "deadline_iso": deadline_utc.isoformat(),
        "users": [], "has_media": False
    }
    save()

async def cmd_postpic(update: Update, _: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.removeprefix("/postpic").strip()
    parts = [p.strip() for p in text.split("|")]
    if not parts or len(parts[0]) < 16:
        await update.message.reply_text("используй: /postpic 2025-09-20 23:59 | https://...jpg | текст…\nили ответь этой командой на фото.")
        return

    deadline_str = parts[0][:16]
    photo_url = None
    caption = ""
    if len(parts) == 1:
        pass
    elif len(parts) == 2:
        if parts[1].lower().startswith("http"):
            photo_url = parts[1]
        else:
            caption = parts[1]
    else:
        if parts[1]:
            photo_url = parts[1]
        caption = parts[2] if len(parts) > 2 else ""

    try:
        deadline_utc = parse_deadline_local(deadline_str)
    except Exception:
        await update.message.reply_text("не могу разобрать дату. формат: YYYY-MM-DD HH:MM")
        return

    # фото из reply или URL/дефолт
    if update.message.reply_to_message and update.message.reply_to_message.photo:
        photo_to_send = update.message.reply_to_message.photo[-1].file_id
    elif photo_url:
        photo_to_send = photo_url
    elif DEFAULT_PHOTO_URL:
        photo_to_send = DEFAULT_PHOTO_URL
    else:
        await update.message.reply_text("не нашёл картинку. пришли /postpic как ответ на фото ИЛИ укажи URL после `|`.")
        return

    base = caption or "вечеринка в reds: жми «иду», чтобы отметиться"
    sent = await update.message.reply_photo(
        photo=photo_to_send,
        caption=shorten(render(base, [], closed=False), 1024),
        reply_markup=kb()
    )
    posts[k(sent.chat_id, sent.message_id)] = {
        "base": base, "deadline_iso": deadline_utc.isoformat(),
        "users": [], "has_media": True
    }
    save()

# === просто прислали фото — бот сам делает RSVP-пост ===
async def on_photo(update: Update, _: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    file_id = msg.photo[-1].file_id
    deadline_utc, base = parse_deadline_from_caption(msg.caption)

    sent = await msg.reply_photo(
        photo=file_id,
        caption=shorten(render(base, [], closed=False), 1024),
        reply_markup=kb()
    )
    posts[k(sent.chat_id, sent.message_id)] = {
        "base": base, "deadline_iso": deadline_utc.isoformat(),
        "users": [], "has_media": True
    }
    save()

# === кнопка "иду" ===
async def on_click(update: Update, _: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    key = k(q.message.chat_id, q.message.message_id)
    post = posts.get(key)

    if not post:
        base_line = (q.message.caption or q.message.text or "").split("\n")[0] or "вечеринка в reds"
        post = posts.setdefault(key, {
            "base": base_line, "deadline_iso": "", "users": [], "has_media": bool(q.message.caption)
        })

    closed = is_closed(post.get("deadline_iso", ""))
    name = f"@{q.from_user.username}" if q.from_user.username else q.from_user.full_name

    if closed:
        txt = render(post["base"], names_list(post), closed=True)
        try:
            if post["has_media"]:
                await q.message.edit_caption(shorten(txt, 1024), reply_markup=None)
            else:
                await q.message.edit_text(txt, reply_markup=None, disable_web_page_preview=True)
        except Exception:
            pass
        return

    if name not in names_list(post):
        post["users"].append({"name": name, "ts_iso": datetime.now(ZoneInfo("UTC")).isoformat()})
        save()

    txt = render(post["base"], names_list(post), closed=False)
    try:
        if post["has_media"]:
            await q.message.edit_caption(shorten(txt, 1024), reply_markup=kb())
        else:
            await q.message.edit_text(txt, reply_markup=kb(), disable_web_page_preview=True)
    except Exception:
        pass

# === экспорт ===
async def cmd_export(update: Update, _: ContextTypes.DEFAULT_TYPE):
    chat_id = message_id = None
    if update.message.reply_to_message:
        chat_id = update.message.reply_to_message.chat_id
        message_id = update.message.reply_to_message.message_id
    else:
        parts = update.message.text.strip().split()
        if len(parts) == 3:
            try:
                chat_id = int(parts[1]); message_id = int(parts[2])
            except Exception:
                pass
    if chat_id is None or message_id is None:
        await update.message.reply_text("ответь на пост /export или /export <chat_id> <message_id>")
        return

    key = k(chat_id, message_id)
    post = posts.get(key)
    if not post:
        await update.message.reply_text("не нашёл данные для этого сообщения.")
        return

    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["#", "name", "joined_utc"])
    for i, u in enumerate(post.get("users", []), start=1):
        w.writerow([i, u["name"], u["ts_iso"]])
    buf.seek(0)

    await update.message.reply_document(
        document=InputFile(io.BytesIO(buf.read().encode("utf-8")), "rsvp_export.csv"),
        caption="экспорт rsvp"
    )

# === запуск ===
def main():
    load()
    app = Application.builder().token(TOKEN).build()
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("post", cmd_post))
    app.add_handler(CommandHandler("postpic", cmd_postpic))
    app.add_handler(CommandHandler("export", cmd_export))
    app.add_handler(CallbackQueryHandler(on_click))
    app.add_handler(MessageHandler(filters.PHOTO, on_photo))
    app.add_handler(MessageHandler(filters.COMMAND, lambda *_: None))
    app.run_polling(close_loop=False)

if __name__ == "__main__":
    main()
