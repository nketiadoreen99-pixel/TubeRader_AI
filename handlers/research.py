import asyncio
import logging
import re
import uuid
from typing import Any

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import TelegramError
from telegram.ext import ContextTypes

from services.research_service import ResearchService
from services.youtube_service import YouTubeError
from utils.format_report import format_report

logger = logging.getLogger(__name__)
COUNTRIES = ["Worldwide", "United States", "United Kingdom", "Canada", "Ghana"]
FORMATS = ["All videos", "YouTube Shorts (≤60 s proxy)", "Long-form"]
OTHER_COUNTRY = "Other country (ISO-2)"


async def research_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    text = " ".join(context.args).strip()
    if not text:
        context.user_data["awaiting_niche"] = True
        await update.effective_message.reply_text("Send the niche you want researched, for example: Finance")
        return
    await run_research(update, context, text)


async def run_research(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    niche: str,
    country: str | None = None,
    video_format: str | None = None,
) -> None:
    service: ResearchService = context.application.bot_data["research_service"]
    active = context.user_data.get("active_research")
    if active and not active.done():
        await update.effective_message.reply_text("A research request is already running. Use /cancel to stop it.")
        return
    country = country or context.user_data.get("country", "Worldwide")
    video_format = video_format or context.user_data.get("video_format", "All videos")
    context.user_data["country"] = country
    context.user_data["video_format"] = video_format
    progress_message = await update.effective_message.reply_text("Starting your YouTube research…")
    last_progress = 0.0

    async def progress(text: str) -> None:
        nonlocal last_progress
        now = asyncio.get_running_loop().time()
        if now - last_progress >= 1:
            last_progress = now
            try:
                await progress_message.edit_text(text)
            except TelegramError:
                logger.warning("Could not update the Telegram research progress message", exc_info=True)

    async def job() -> None:
        try:
            report = await service.research(
                niche, update.effective_user.id, country, video_format, progress=progress
            )
            for chunk in format_report(report):
                await update.effective_chat.send_message(chunk, disable_web_page_preview=True)
            await update.effective_chat.send_message(
                "Adjust research region or format:",
                reply_markup=_filter_keyboard(report["niche"], context.user_data),
            )
        except asyncio.CancelledError:
            raise
        except (ValueError, YouTubeError) as exc:
            await update.effective_chat.send_message(str(exc))
        except Exception:
            logger.exception("Unexpected research failure")
            await update.effective_chat.send_message(
                "Research failed unexpectedly. Please try again later; check API configuration and logs."
            )
        finally:
            if context.user_data.get("active_research") is asyncio.current_task():
                context.user_data.pop("active_research", None)
            try:
                await progress_message.delete()
            except Exception:
                logger.debug("Could not remove progress message", exc_info=True)

    task = asyncio.create_task(job())
    context.user_data["active_research"] = task


async def cancel_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    task = context.user_data.get("active_research")
    if task and not task.done():
        task.cancel()
        await update.effective_message.reply_text("Research cancelled.")
    else:
        await update.effective_message.reply_text("There is no active research request.")


async def filter_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    try:
        _, field, value, token = query.data.split("|", 3)
        niche = context.user_data.get("filter_niches", {}).get(token)
    except (AttributeError, ValueError):
        await query.edit_message_text("That filter selection is no longer valid. Send the niche again to restart.")
        return
    allowed = COUNTRIES if field == "country" else FORMATS if field == "format" else []
    if field == "country":
        allowed = [*COUNTRIES, OTHER_COUNTRY]
    if value not in allowed or not niche:
        await query.edit_message_text("That filter selection is invalid.")
        return
    if field == "country" and value == OTHER_COUNTRY:
        context.user_data["awaiting_country_for_niche"] = niche
        await query.edit_message_text("Send the country's two-letter ISO code, for example AU, DE, or NG.")
        return
    selected_country = value if field == "country" else context.user_data.get("country", "Worldwide")
    selected_format = value if field == "format" else context.user_data.get("video_format", "All videos")
    await query.edit_message_text(f"Updating research for {niche}…")
    await run_research(update, context, niche, selected_country, selected_format)


def _filter_keyboard(niche: str, user_data: dict[str, Any]) -> InlineKeyboardMarkup:
    token = uuid.uuid4().hex[:8]
    filter_niches = user_data.setdefault("filter_niches", {})
    filter_niches[token] = niche
    while len(filter_niches) > 10:
        filter_niches.pop(next(iter(filter_niches)))
    rows = []
    for country in COUNTRIES:
        rows.append([InlineKeyboardButton(country, callback_data=f"filter|country|{country}|{token}")])
    rows.append([InlineKeyboardButton(OTHER_COUNTRY, callback_data=f"filter|country|{OTHER_COUNTRY}|{token}")])
    for video_format in FORMATS:
        value = video_format
        rows.append([InlineKeyboardButton(video_format, callback_data=f"filter|format|{value}|{token}")])
    return InlineKeyboardMarkup(rows)
