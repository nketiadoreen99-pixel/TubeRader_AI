from telegram import Update
from telegram.ext import ContextTypes

from database.research_repository import ResearchRepositoryError
from utils.format_report import format_report


async def history_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    repository = context.application.bot_data["repository"]
    if context.args and context.args[0].casefold() == "search":
        query = " ".join(context.args[1:]).strip()
        if not query:
            await update.effective_message.reply_text("Usage: /history search <niche, topic, or keyword>")
            return
        try:
            rows = await repository.search(update.effective_user.id, query)
        except ResearchRepositoryError:
            await update.effective_message.reply_text("Local history is unavailable. Please try again later.")
            return
        if not rows:
            await update.effective_message.reply_text(f"No saved reports matched “{query}”.")
            return
        await update.effective_message.reply_text(_format_history_rows(rows))
        return
    if context.args:
        try:
            result = await repository.get(update.effective_user.id, context.args[0])
        except ResearchRepositoryError:
            await update.effective_message.reply_text("Local history is unavailable. Please try again later.")
            return
        if not result:
            await update.effective_message.reply_text("Report not found. Check the ID or run /history.")
            return
        for chunk in format_report(result["report"]):
            await update.effective_chat.send_message(chunk, disable_web_page_preview=True)
        return
    try:
        rows = await repository.recent(update.effective_user.id)
    except ResearchRepositoryError:
        await update.effective_message.reply_text("Local history is unavailable. Please try again later.")
        return
    if not rows:
        await update.effective_message.reply_text("No saved reports yet. Send a niche to start research.")
        return
    await update.effective_message.reply_text(_format_history_rows(rows))


def _format_history_rows(rows: list[dict]) -> str:
    lines = ["Research history:"]
    for row in rows:
        lines.append(
            f"• {row['niche']} — {row['created_at'][:10]} — {row['country']}, {row['video_format']}\n"
            f"  /history {row['id']}"
        )
    return "\n".join(lines)
