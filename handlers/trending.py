from telegram import Update
from telegram.ext import ContextTypes

from handlers.research import run_research


async def trending_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    niche = " ".join(context.args).strip()
    if not niche:
        context.user_data["awaiting_niche"] = True
        await update.effective_message.reply_text("Which niche should I check for currently trending videos?")
        return
    await run_research(update, context, niche)
