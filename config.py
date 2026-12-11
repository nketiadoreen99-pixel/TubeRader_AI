import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()


@dataclass(frozen=True)
class Settings:
    telegram_bot_token: str = os.getenv("TELEGRAM_BOT_TOKEN", "")
    telegram_allowed_user_ids: tuple[int, ...] = tuple(
        int(item.strip())
        for item in os.getenv("TELEGRAM_ALLOWED_USER_IDS", "").split(",")
        if item.strip()
    )
    youtube_api_key: str = os.getenv("YOUTUBE_API_KEY", "")
    gemini_api_key: str = os.getenv("GEMINI_API_KEY", "")
    gemini_model: str = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
    keyword_provider_api_key: str = os.getenv("KEYWORD_PROVIDER_API_KEY", "")
    sqlite_db_path: Path = Path(
        os.getenv("SQLITE_DB_PATH")
        or Path(__file__).resolve().parent / "youtube_research.db"
    )
    research_cache_hours: int = int(os.getenv("RESEARCH_CACHE_HOURS", "24"))
    max_topics: int = min(30, max(20, int(os.getenv("MAX_TOPICS", "20"))))


settings = Settings()
