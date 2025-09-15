# reds_rsvp_bot.py
# python-telegram-bot 21.x
import os, json, io, csv
from datetime import datetime
from zoneinfo import ZoneInfo
from typing import Dict, List
from dotenv import load_dotenv
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, InputFile
from telegram.ext import (
    Application, CommandHandler, CallbackQueryHandler,
    ContextTypes, MessageHandler, filters
)

# === настройки ===
load_dotenv()
TOKEN = os.getenv("BOT_TOKEN")
if not TOKEN:
    raise SystemExit("BOT_TOKEN не задан в .env")

DATA_FILE = "rsvp_data.json"
TZ = ZoneInfo("Europe/Berlin")  # локаль для дедлайна

# posts["chat_id:message_id"] = {
#   "base": str,
#   "deadline_iso": str,        # дедлайн в UTC ISO
#   "users": [{"name": str, "ts_iso": str}, ...]
# }
posts: Dict[str, dict] = {}

# === утилиты ===
def key(chat_id: int, message_id: int) -> str:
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

def parse_deadline(s: str) -> datetime:
    # ожидаем "YYYY-MM-DD HH:MM" в Europe/Berlin
    dt_local = datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=TZ)
    return dt_local.astimezone(ZoneInfo("UTC"))

def is_closed(deadline_iso: str) -> bool:
    if not deadline_iso:
        return False
    now_utc = datetime.now(ZoneInfo("UTC"))
    return now_utc >= datetime.fromisoformat(deadline_iso)

def names_list(p: dict) -> List[str]:
    return [u["name"] for u in p.get("users", [])]

# === команды ===
async def cmd_start(update: Update, _: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "я бот rsvp для reds.\n"
        "создать пост: /post YYYY-MM-DD HH:MM текст… (время по Европе/Берлину)\n"
        "экспорт списка: ответь на пост /export или /export <chat_id> <message_id>"
    )

async def cmd_post(update: Update, _: ContextTypes.DEFAULT_TYPE):
    # формат: /post <YYYY-MM-DD HH:MM> <текст>
    raw = update.message.text.removeprefix("/post").strip()
    if len(raw) < 16:
        await update.message.reply_text("укажи дедлайн: /post 2025-09-06 22:30 текст…")
        return
    deadline_str = raw[:16]
    base = raw[16:].strip() or "вечеринка в reds: жми «иду», чтобы отметиться"
    try:
        deadline_utc = parse_deadline(deadline_str)
    except Exception:
        await update.message.reply_text("не могу разобрать дату. формат: YYYY-MM-DD HH:MM (пример: 2025-09-06 22:30)")
        return

    sent = await update.message.reply_text(
        render(base, [], closed=False),
        reply_markup=kb(),
        disable_web_page_preview=True
    )
    posts[key(sent.chat_id, sent.message_id)] = {
        "base": base,
        "deadline_iso": deadline_utc.isoformat(),
        "users": []
    }
    save()

async def on_click(update: Update, _: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    k = key(q.message.chat_id, q.message.message_id)
    post = posts.get(k)
    if not post:
        post = posts.setdefault(k, {"base": q.message.text.split("\n")[0], "deadline_iso": "", "users": []})

    closed = is_closed(post.get("deadline_iso", ""))
    if closed:
        try:
            await q.message.edit_text(render(post["base"], names_list(post), closed=True), reply_markup=None)
        except Exception:
            pass
        await q.answer("регистрация закрыта")
        return

    user = q.from_user
    name = f"@{user.username}" if user.username else user.full_name
    if name not in names_list(post):
        post["users"].append({"name": name, "ts_iso": datetime.now(ZoneInfo("UTC")).isoformat()})
        save()

    try:
        await q.message.edit_text(
            render(post["base"], names_list(post), closed=False),
            reply_markup=kb(),
            disable_web_page_preview=True
        )
    except Exception:
        pass
    await q.answer("отметил(а) тебя!")

async def cmd_export(update: Update, _: ContextTypes.DEFAULT_TYPE):
    # reply на пост или /export <chat_id> <message_id>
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
        await update.message.reply_text("используй: ответь на пост /export\nили /export <chat_id> <message_id>")
        return

    k = key(chat_id, message_id)
    post = posts.get(k)
    if not post:
        await update.message.reply_text("не нашёл данные для этого сообщения.")
        return

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["#", "name", "joined_utc"])
    for i, u in enumerate(post.get("users", []), start=1):
        writer.writerow([i, u["name"], u["ts_iso"]])
    buf.seek(0)

    await update.message.reply_document(
        document=InputFile(io.BytesIO(buf.read().encode("utf-8")), "rsvp_export.csv"),
        caption="экспорт rsvp"
    )

# === запуск (без asyncio.run, чтобы не было ошибок event loop) ===
def main():
    load()
    app = Application.builder().token(TOKEN).build()
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("post", cmd_post))
    app.add_handler(CallbackQueryHandler(on_click))
    app.add_handler(CommandHandler("export", cmd_export))
    app.add_handler(MessageHandler(filters.COMMAND, lambda *_: None))
    app.run_polling(close_loop=False)

if __name__ == "__main__":
    main()
