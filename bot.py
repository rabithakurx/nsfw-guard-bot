import os
import re
import sqlite3
import asyncio
import threading
from http.server import HTTPServer, BaseHTTPRequestHandler
from datetime import datetime
from telegram import Update
from telegram.ext import Application, MessageHandler, CommandHandler, filters, ContextTypes
from nudenet import NudeDetector

# ================= RENDER HEALTH-CHECK SERVER =================
class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"Anti-NSFW Guard Bot is alive!")

    def log_message(self, format, *args):
        pass

def run_health_server():
    port = int(os.environ.get("PORT", 10000))
    server = HTTPServer(("0.0.0.0", port), HealthHandler)
    server.serve_forever()

# ================= CONFIGURATION =================
BOT_TOKEN = os.getenv("BOT_TOKEN", "")
OWNER_ID = int(os.getenv("OWNER_ID", os.getenv("ADMIN_ID", "0")))
DEFAULT_THRESHOLD = 0.60
# =================================================

detector = NudeDetector()

EXPLICIT_CLASSES = {
    "FEMALE_GENITALIA_EXPOSED",
    "MALE_GENITALIA_EXPOSED",
    "FEMALE_BREAST_EXPOSED",
    "BUTTOCKS_EXPOSED",
    "ANUS_EXPOSED"
}

EXPLICIT_KEYWORDS = re.compile(
    r"(join for sex|18\+ group|nude video|sex video|porn|xxx|onlyfans|desi sex|call girl|hot video|licking|blowjob|pussy|dick|boobs)",
    re.IGNORECASE
)

# ================= SQLITE DATABASE =================
conn = sqlite3.connect("moderation_logs.db", check_same_thread=False)
cursor = conn.cursor()

cursor.execute("""
CREATE TABLE IF NOT EXISTS warnings (
    chat_id INTEGER,
    user_id INTEGER,
    count INTEGER,
    PRIMARY KEY (chat_id, user_id)
)
""")

cursor.execute("""
CREATE TABLE IF NOT EXISTS logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_name TEXT,
    user_id INTEGER,
    action TEXT,
    reason TEXT,
    timestamp TEXT
)
""")

cursor.execute("""
CREATE TABLE IF NOT EXISTS auth_users (
    user_id INTEGER PRIMARY KEY,
    user_name TEXT
)
""")

cursor.execute("""
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT
)
""")
conn.commit()

# ================= HELPER FUNCTIONS =================
def get_threshold() -> float:
    cursor.execute("SELECT value FROM settings WHERE key='threshold'")
    row = cursor.fetchone()
    return float(row[0]) if row else DEFAULT_THRESHOLD

def set_threshold(val: float):
    cursor.execute("REPLACE INTO settings (key, value) VALUES ('threshold', ?)", (str(val),))
    conn.commit()

def is_authorized(user_id: int) -> bool:
    if user_id == OWNER_ID:
        return True
    cursor.execute("SELECT 1 FROM auth_users WHERE user_id=?", (user_id,))
    return cursor.fetchone() is not None

def get_warnings(chat_id: int, user_id: int) -> int:
    cursor.execute("SELECT count FROM warnings WHERE chat_id=? AND user_id=?", (chat_id, user_id))
    row = cursor.fetchone()
    return row[0] if row else 0

def update_warnings(chat_id: int, user_id: int, count: int):
    cursor.execute("REPLACE INTO warnings (chat_id, user_id, count) VALUES (?, ?, ?)", (chat_id, user_id, count))
    conn.commit()

def add_log(user_name: str, user_id: int, action: str, reason: str):
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    cursor.execute(
        "INSERT INTO logs (user_name, user_id, action, reason, timestamp) VALUES (?, ?, ?, ?, ?)",
        (user_name, user_id, action, reason, now)
    )
    conn.commit()

async def delete_after_delay(bot, chat_id: int, message_id: int, delay: int = 10):
    await asyncio.sleep(delay)
    try:
        await bot.delete_message(chat_id=chat_id, message_id=message_id)
    except Exception:
        pass

# ================= MODERATION ACTION (1st WARN -> 2nd KICK) =================
async def take_moderation_action(update: Update, context: ContextTypes.DEFAULT_TYPE, reason: str):
    message = update.effective_message
    user = update.effective_user
    chat = update.effective_chat

    try:
        await message.delete()
    except Exception as e:
        print(f"Delete error: {e}")

    current_warns = get_warnings(chat.id, user.id) + 1
    user_mention = f"<a href='tg://user?id={user.id}'>{user.first_name}</a>"

    if current_warns == 1:
        update_warnings(chat.id, user.id, 1)
        add_log(user.first_name, user.id, "Warning (1/2)", reason)

        warn_msg = await context.bot.send_message(
            chat_id=chat.id,
            text=f"⚠️ {user_mention}, Inappropriate content detected! This is your first warning (1/2). Next violation will result in a kick.",
            parse_mode="HTML"
        )
        asyncio.create_task(delete_after_delay(context.bot, chat.id, warn_msg.message_id, 10))

    else:
        update_warnings(chat.id, user.id, 0)
        add_log(user.first_name, user.id, "Kicked from Group", reason)

        try:
            await context.bot.ban_chat_member(chat_id=chat.id, user_id=user.id)
            await context.bot.unban_chat_member(chat_id=chat.id, user_id=user.id)

            kick_msg = await context.bot.send_message(
                chat_id=chat.id,
                text=f"🚫 {user_mention} has been kicked from the group for repeatedly sending inappropriate 18+ content.",
                parse_mode="HTML"
            )
            asyncio.create_task(delete_after_delay(context.bot, chat.id, kick_msg.message_id, 10))
        except Exception as e:
            print(f"Kick error: {e}")

# ================= MEDIA SCANNER =================
def scan_image_file(file_path: str):
    threshold = get_threshold()
    detections = detector.detect(file_path)
    for item in detections:
        label = item.get("class", "")
        score = item.get("score", 0.0)
        if label in EXPLICIT_CLASSES and score >= threshold:
            return True, f"{label} ({round(score * 100)}%)"
    return False, None

# ================= OWNER & AUTH COMMANDS =================
async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not is_authorized(user.id):
        await update.message.reply_text("🛡️ Anti-NSFW Guard Bot is active.")
        return

    await update.message.reply_text(
        "🛡️ <b>Anti-NSFW Guard Control Panel</b>\n\n"
        "<b>Owner Commands:</b>\n"
        "• <code>/auth</code> (reply to user or pass User ID) — Authorize helper\n"
        "• <code>/unauth</code> (reply or pass User ID) — Remove helper\n"
        "• <code>/authlist</code> — View authorized users\n\n"
        "<b>Owner & Authorized Commands:</b>\n"
        "• <code>/logs</code> — View recent violations & kicks\n"
        "• <code>/stats</code> — View total warnings, kicks & sensitivity\n"
        "• <code>/setthreshold 0.60</code> — Set detection strictness (0.40 to 0.90)\n"
        "• <code>/resetwarn</code> (reply to user in group) — Clear user's warning",
        parse_mode="HTML"
    )

async def auth_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        return

    target_user = None
    if update.message.reply_to_message:
        target_user = update.message.reply_to_message.from_user
        target_id = target_user.id
        target_name = target_user.first_name
    elif context.args and context.args[0].isdigit():
        target_id = int(context.args[0])
        target_name = f"User_{target_id}"
    else:
        await update.message.reply_text("⚠️ Reply to a user's message with /auth or send `/auth <user_id>`.")
        return

    cursor.execute("REPLACE INTO auth_users (user_id, user_name) VALUES (?, ?)", (target_id, target_name))
    conn.commit()
    await update.message.reply_text(f"✅ <b>{target_name}</b> (<code>{target_id}</code>) is now authorized to manage bot settings and view logs.", parse_mode="HTML")

async def unauth_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        return

    if update.message.reply_to_message:
        target_id = update.message.reply_to_message.from_user.id
    elif context.args and context.args[0].isdigit():
        target_id = int(context.args[0])
    else:
        await update.message.reply_text("⚠️ Reply to a user with /unauth or send `/unauth <user_id>`.")
        return

    cursor.execute("DELETE FROM auth_users WHERE user_id=?", (target_id,))
    conn.commit()
    await update.message.reply_text(f"🗑️ Removed <code>{target_id}</code> from authorized users.", parse_mode="HTML")

async def authlist_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update.effective_user.id):
        return

    cursor.execute("SELECT user_id, user_name FROM auth_users")
    rows = cursor.fetchall()
    text = f"👑 <b>Owner ID:</b> <code>{OWNER_ID}</code>\n\n🔑 <b>Authorized Users:</b>\n"
    if not rows:
        text += "None added yet."
    else:
        for uid, uname in rows:
            text += f"• {uname} (<code>{uid}</code>)\n"
    await update.message.reply_text(text, parse_mode="HTML")

async def set_threshold_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update.effective_user.id):
        return

    if not context.args:
        await update.message.reply_text(f"🎚️ Current sensitivity threshold: <b>{get_threshold()}</b>\nUsage: <code>/setthreshold 0.60</code> (lower = stricter, higher = more lenient)", parse_mode="HTML")
        return

    try:
        val = float(context.args[0])
        if 0.30 <= val <= 0.95:
            set_threshold(val)
            await update.message.reply_text(f"✅ Detection threshold updated to <b>{val}</b>.", parse_mode="HTML")
        else:
            await update.message.reply_text("⚠️ Please choose a value between 0.30 and 0.95.")
    except ValueError:
        await update.message.reply_text("⚠️ Invalid number. Example: `/setthreshold 0.60`")

async def reset_warn_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update.effective_user.id):
        return

    if not update.message.reply_to_message:
        await update.message.reply_text("⚠️ Reply to a user's message in the group with /resetwarn.")
        return

    target = update.message.reply_to_message.from_user
    update_warnings(update.effective_chat.id, target.id, 0)
    msg = await update.message.reply_text(f"✅ Warnings cleared for <b>{target.first_name}</b>.", parse_mode="HTML")
    asyncio.create_task(delete_after_delay(context.bot, update.effective_chat.id, msg.message_id, 10))

async def stats_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update.effective_user.id):
        return

    cursor.execute("SELECT COUNT(*) FROM logs WHERE action LIKE 'Warning%'")
    total_warns = cursor.fetchone()[0]
    cursor.execute("SELECT COUNT(*) FROM logs WHERE action LIKE 'Kicked%'")
    total_kicks = cursor.fetchone()[0]
    cursor.execute("SELECT COUNT(*) FROM auth_users")
    total_auth = cursor.fetchone()[0]

    await update.message.reply_text(
        "📊 <b>Bot Moderation Statistics</b>\n\n"
        f"⚠️ <b>Total Warnings Issued:</b> {total_warns}\n"
        f"🚫 <b>Total Users Kicked:</b> {total_kicks}\n"
        f"🔑 <b>Authorized Helpers:</b> {total_auth}\n"
        f"🎚️ <b>Current Threshold:</b> {get_threshold()}",
        parse_mode="HTML"
    )

async def view_logs_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update.effective_user.id):
        return

    cursor.execute("SELECT user_name, user_id, action, reason, timestamp FROM logs ORDER BY id DESC LIMIT 15")
    rows = cursor.fetchall()

    if not rows:
        await update.message.reply_text("📋 No moderation violations logged yet.")
        return

    log_text = "📋 <b>Recent Moderation Logs (Last 15):</b>\n\n"
    for r in rows:
        log_text += (
            f"👤 <b>User:</b> {r[0]} (<code>{r[1]}</code>)\n"
            f"⚡ <b>Action:</b> {r[2]}\n"
            f"🔍 <b>Reason:</b> {r[3]}\n"
            f"🕒 <b>Time:</b> {r[4]}\n"
            + ("-" * 25) + "\n"
        )

    await update.message.reply_text(log_text, parse_mode="HTML")

# ================= GROUP MESSAGE & @MENTION HANDLER =================
async def check_group_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.effective_message
    user = update.effective_user
    chat = update.effective_chat

    if not message or not user:
        return

    text_content = message.text or message.caption or ""
    bot_username = context.bot.username

    # If Owner or Authorized user tags @BotUsername in a group
    if bot_username and f"@{bot_username.lower()}" in text_content.lower() and is_authorized(user.id):
        # Quick auth via tagging: "@BotUsername auth" while replying to someone
        if "auth" in text_content.lower() and "unauth" not in text_content.lower() and message.reply_to_message and user.id == OWNER_ID:
            target = message.reply_to_message.from_user
            cursor.execute("REPLACE INTO auth_users (user_id, user_name) VALUES (?, ?)", (target.id, target.first_name))
            conn.commit()
            reply = await message.reply_text(f"✅ <b>{target.first_name}</b> is now authorized.", parse_mode="HTML")
            asyncio.create_task(delete_after_delay(context.bot, chat.id, reply.message_id, 10))
            return
        elif "unauth" in text_content.lower() and message.reply_to_message and user.id == OWNER_ID:
            target = message.reply_to_message.from_user
            cursor.execute("DELETE FROM auth_users WHERE user_id=?", (target.id,))
            conn.commit()
            reply = await message.reply_text(f"🗑️ <b>{target.first_name}</b> removed from authorized list.", parse_mode="HTML")
            asyncio.create_task(delete_after_delay(context.bot, chat.id, reply.message_id, 10))
            return
        else:
            reply = await message.reply_text(
                f"🛡️ <b>Guard Active</b> | Threshold: <code>{get_threshold()}</code>\n"
                "Reply to a user with <code>@BotUsername auth</code> to authorize, or DM me <code>/logs</code> & <code>/stats</code>.",
                parse_mode="HTML"
            )
            asyncio.create_task(delete_after_delay(context.bot, chat.id, reply.message_id, 10))
            return

    if chat.type not in ["group", "supergroup"]:
        return

    # Skip Owner and Authorized helpers from scanning
    if is_authorized(user.id):
        return

    # 1. Check text/caption for 18+ spam/keywords
    if text_content and EXPLICIT_KEYWORDS.search(text_content):
        await take_moderation_action(update, context, f"18+ Text/Promo: '{text_content[:35]}...'")
        return

    # 2. Scan photo, sticker, or video/GIF thumbnail
    file_to_download = None
    if message.photo:
        file_to_download = message.photo[-1]
    elif message.sticker and not message.sticker.is_animated and not message.sticker.is_video:
        file_to_download = message.sticker
    elif message.sticker and message.sticker.thumbnail:
        file_to_download = message.sticker.thumbnail
    elif message.video and message.video.thumbnail:
        file_to_download = message.video.thumbnail
    elif message.animation and message.animation.thumbnail:
        file_to_download = message.animation.thumbnail

    if file_to_download:
        temp_path = f"temp_{message.message_id}.jpg"
        try:
            tg_file = await file_to_download.get_file()
            await tg_file.download_to_drive(temp_path)

            is_nsfw, detected_reason = scan_image_file(temp_path)
            if is_nsfw:
                await take_moderation_action(update, context, f"NSFW Media: {detected_reason}")
        except Exception as e:
            print(f"Scan error: {e}")
        finally:
            if os.path.exists(temp_path):
                os.remove(temp_path)

def main():
    threading.Thread(target=run_health_server, daemon=True).start()

    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start_command))
    app.add_handler(CommandHandler("help", start_command))
    app.add_handler(CommandHandler("auth", auth_command))
    app.add_handler(CommandHandler("unauth", unauth_command))
    app.add_handler(CommandHandler("authlist", authlist_command))
    app.add_handler(CommandHandler("setthreshold", set_threshold_command))
    app.add_handler(CommandHandler("resetwarn", reset_warn_command))
    app.add_handler(CommandHandler("stats", stats_command))
    app.add_handler(CommandHandler("logs", view_logs_command))
    app.add_handler(MessageHandler(filters.ALL & ~filters.COMMAND, check_group_message))

    print("🚀 Anti-NSFW Guard Bot with Owner & Auth Controls is live...")
    app.run_polling(drop_pending_updates=True)

if __name__ == "__main__":
    main()
