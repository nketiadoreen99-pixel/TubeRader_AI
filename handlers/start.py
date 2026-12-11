from telegram import Update
from telegram.ext import ContextTypes


WELCOME = (
    "Hi! I research YouTube niches using current video results, performance data, and trend signals.\n\n"
    "Just send a niche such as Finance, AI, or African Stories to begin. "
    "Use /help to see commands."
)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text(WELCOME)


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text(
        "Send any niche as a message to start research.\n\n"
        "/research <niche> — research a niche\n"
        "/trending <niche> — research current video trends in a niche\n"
        "/history — list your recent saved reports\n"
        "/history <id> — retrieve a saved report\n"
        "/history search <query> — search saved niches, topics, or keywords\n"
        "/cancel — cancel active research\n\n"
        "After a report, use its buttons to change region or video format."
    )
