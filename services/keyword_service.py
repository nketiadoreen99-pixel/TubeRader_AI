import base64
import logging
from typing import Any

import httpx

from config import settings

logger = logging.getLogger(__name__)
DATAFORSEO_URL = "https://api.dataforseo.com/v3/keywords_data/google_ads/search_volume/live"


class KeywordService:
    """Optional DataForSEO Google Ads volume adapter; not YouTube search volume."""

    async def google_search_volumes(self, keywords: list[str], country: str) -> dict[str, dict[str, Any]]:
        credentials = settings.keyword_provider_api_key
        if not credentials or ":" not in credentials or not keywords:
            return {}
        location_codes = {
            "United States": 2840,
            "United Kingdom": 2826,
            "Canada": 2124,
            "Ghana": 2398,
        }
        location_code = location_codes.get(country)
        if country != "Worldwide" and location_code is None:
            return {}

        encoded = base64.b64encode(credentials.encode()).decode()
        try:
            async with httpx.AsyncClient(timeout=30) as client:
                response = await client.post(
                    DATAFORSEO_URL,
                    headers={"Authorization": f"Basic {encoded}", "Content-Type": "application/json"},
                    json=[{
                        "keywords": keywords[:1000],
                        "language_code": "en",
                        **({"location_code": location_code} if location_code is not None else {}),
                    }],
                )
                response.raise_for_status()
                body = response.json()
            tasks = body.get("tasks", [])
            if not tasks or tasks[0].get("status_code") != 20000:
                logger.warning("DataForSEO returned an unsuccessful task response")
                return {}
            rows = tasks[0].get("result") or []
            return {
                row["keyword"].casefold(): {
                    "volume": row.get("search_volume"),
                    "source": "DataForSEO / Google Ads",
                }
                for row in rows
                if row.get("keyword")
            }
        except (httpx.HTTPError, ValueError, KeyError):
            logger.warning("Optional Google Ads keyword-volume lookup failed", exc_info=True)
            return {}
