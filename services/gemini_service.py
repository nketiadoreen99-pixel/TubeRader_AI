import json
import logging
import re
from typing import Any

import httpx

from config import settings

logger = logging.getLogger(__name__)


class GeminiService:
    async def analyze(
        self,
        niche: str,
        seed_videos: list[dict[str, Any]],
        max_topics: int,
        trend_data: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not settings.gemini_api_key:
            return {}
        evidence = [
            {"id": video["video_id"], "title": video["title"], "channel": video["channel_name"]}
            for video in seed_videos[:50]
        ]
        prompt = (
            "Analyze this current YouTube search evidence for a niche. Only suggest topics and related "
            "keywords grounded in the supplied video titles; do not invent facts, volume, or trends. "
            "Return JSON only with keys: topics (array of objects with topic, keyword, evidence_video_ids, "
            "related_keywords, why_trending), emerging_trends (array of strings), recommendations "
            "(array of objects with topic, rationale). Include up to "
            f"{max_topics} distinct topics and 10 recommendations. Use rising Google Trends searches "
            "and topics to identify demand, but require matching YouTube video title evidence for each "
            "suggestion. Trends interest is relative (0–100), never monthly search volume. Niche: "
            f"{niche}. YouTube evidence: {json.dumps(evidence, ensure_ascii=True)}. "
            f"Google Trends evidence: {json.dumps(_trends_prompt_evidence(trend_data or {}), ensure_ascii=True)}"
        )
        url = (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"{settings.gemini_model}:generateContent"
        )
        try:
            async with httpx.AsyncClient(timeout=45) as client:
                response = await client.post(
                    url,
                    params={"key": settings.gemini_api_key},
                    json={
                        "contents": [{"parts": [{"text": prompt}]}],
                        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2},
                    },
                )
                response.raise_for_status()
                body = response.json()
            text = body["candidates"][0]["content"]["parts"][0]["text"]
            return _parse_json(text)
        except (httpx.HTTPError, KeyError, IndexError, ValueError):
            logger.warning("Gemini analysis failed; using video-derived topic fallback", exc_info=True)
            return {}

    async def analyze_results(self, niche: str, topics: list[dict[str, Any]]) -> dict[str, Any]:
        if not settings.gemini_api_key:
            return {}
        evidence = []
        for topic in topics:
            evidence.append({
                "topic": topic["topic"],
                "keyword": topic["keyword"],
                "related_keywords": topic.get("related_keywords", []),
                "google_trends_change_percent": topic.get("trend_change"),
                "google_trends_interest_90d": topic.get("google_trends_interest"),
                "google_trends_direction": topic.get("google_trends_direction"),
                "google_search_volume": topic.get("google_volume"),
                "competition": topic["competition"]["level"],
                "opportunity_score": topic["opportunity_score"],
                "videos": [
                    {
                        "title": video["title"],
                        "views": video.get("views"),
                        "views_per_day": video.get("views_per_day"),
                        "subscribers": video.get("subscribers"),
                        "view_subscriber_ratio": video.get("view_subscriber_ratio"),
                        "age_days": video.get("age_days"),
                    }
                    for video in topic.get("videos", [])[:5]
                ],
            })
        prompt = (
            "Based only on this measured research data, return JSON with recommendations "
            "(up to 10 objects: topic must exactly match a supplied topic, rationale should cite "
            "the supplied signals without inventing facts), emerging_trends (up to 6 evidence-based "
            "observations), and keyword_groups (up to 8 objects with group and keywords). Only use "
            "keywords already present in the input, including related_keywords. Rank recommendations "
            "by opportunity score and observed performance; compare the 90-day relative Google Trends "
            "interest and direction with observed YouTube views/day and views/subscribers. Google Trends is Google Search interest, "
            "and google_search_volume is Google Ads data, not YouTube volume. Niche: "
            f"{niche}. Data: {json.dumps(evidence, ensure_ascii=True)}"
        )
        url = (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"{settings.gemini_model}:generateContent"
        )
        try:
            async with httpx.AsyncClient(timeout=45) as client:
                response = await client.post(
                    url,
                    params={"key": settings.gemini_api_key},
                    json={
                        "contents": [{"parts": [{"text": prompt}]}],
                        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2},
                    },
                )
                response.raise_for_status()
                body = response.json()
            return _parse_json(body["candidates"][0]["content"]["parts"][0]["text"])
        except (httpx.HTTPError, KeyError, IndexError, ValueError):
            logger.warning("Gemini performance analysis failed", exc_info=True)
            return {}


def _parse_json(text: str) -> dict[str, Any]:
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    parsed = json.loads(cleaned)
    return parsed if isinstance(parsed, dict) else {}


def _trends_prompt_evidence(data: dict[str, Any]) -> dict[str, Any]:
    return {
        "interest_periods": {
            period: {
                key: value.get(key)
                for key in ("latest_interest", "average_interest", "change_percent", "direction")
            }
            for period, value in data.get("interest_periods", {}).items()
        },
        "related_queries": data.get("related_queries", [])[:10],
        "rising_queries": data.get("rising_queries", [])[:10],
        "related_topics": data.get("related_topics", [])[:8],
        "rising_topics": data.get("rising_topics", [])[:8],
        "trending_searches": data.get("trending_searches", [])[:10],
    }
