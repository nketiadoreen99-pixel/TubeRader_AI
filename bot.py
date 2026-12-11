import logging
import re

from telegram import Update
from telegram.ext import (
    Application,
    ApplicationHandlerStop,
    CallbackQueryHandler,
    CommandHandler,
    MessageHandler,
    ContextTypes,
    TypeHandler,
    filters,
)

from config import settings
from database.research_repository import ResearchRepository
from handlers.history import history_command
from handlers.research import cancel_command, filter_callback, research_command, run_research
from handlers.start import help_command, start
from handlers.trending import trending_command
from services.research_service import ResearchService
from services.youtube_service import YouTubeService

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


async def _authorize(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    allowed = settings.telegram_allowed_user_ids
    user = update.effective_user
    if not allowed or (user and user.id in allowed):
        return
    if update.effective_message:
        await update.effective_message.reply_text("This personal research bot is not enabled for your account.")
    elif update.callback_query:
        await update.callback_query.answer("This bot is private.", show_alert=True)
    raise ApplicationHandlerStop


async def _plain_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    text = update.effective_message.text.strip()
    country_niche = context.user_data.pop("awaiting_country_for_niche", None)
    if country_niche:
        if not re.fullmatch(r"[A-Za-z]{2}", text):
            context.user_data["awaiting_country_for_niche"] = country_niche
            await update.effective_message.reply_text(
                "Please send a two-letter ISO country code, such as AU, DE, or NG."
            )
            return
        await run_research(update, context, country_niche, country=text.upper())
        return
    if context.user_data.pop("awaiting_niche", False) or text:
        await run_research(update, context, text)


async def _post_init(application: Application) -> None:
    youtube = YouTubeService()
    repository = ResearchRepository()
    await repository.initialize()
    application.bot_data["youtube"] = youtube
    application.bot_data["repository"] = repository
    application.bot_data["research_service"] = ResearchService(youtube, repository)
    if not settings.youtube_api_key:
        logger.warning("YOUTUBE_API_KEY is not configured; research requests will be unavailable.")
    if not settings.gemini_api_key:
        logger.warning("GEMINI_API_KEY is not configured; title-based topic fallback will be used.")
    logger.info("SQLite research history initialized at %s", repository.database_path)
    if not settings.telegram_allowed_user_ids:
        logger.warning("Telegram user allowlist is empty; anyone with the bot link can use it.")


async def _post_shutdown(application: Application) -> None:
    await application.bot_data["youtube"].close()


def main() -> None:
    if not settings.telegram_bot_token:
        raise RuntimeError("Set TELEGRAM_BOT_TOKEN in your environment before starting the bot.")
    application = (
        Application.builder()
        .token(settings.telegram_bot_token)
        .post_init(_post_init)
        .post_shutdown(_post_shutdown)
        .build()
    )
    application.add_handler(TypeHandler(Update, _authorize), group=-1)
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("help", help_command))
    application.add_handler(CommandHandler("research", research_command))
    application.add_handler(CommandHandler("trending", trending_command))
    application.add_handler(CommandHandler("history", history_command))
    application.add_handler(CommandHandler("cancel", cancel_command))
    application.add_handler(CallbackQueryHandler(filter_callback, pattern=r"^filter\|"))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, _plain_text))
    application.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
