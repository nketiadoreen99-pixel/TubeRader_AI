import json
import logging
import re
from typing import Any

import httpx

from config import settings

logger = logging.getLogger(__name__)


class GeminiService:
    async def discover_topics(
        self,
        niche: str,
        trend_data: dict[str, Any],
        max_topics: int = 15,
    ) -> list[str]:
        """
        Ask Gemini to generate search-topic candidates for a niche using only the
        Google Trends signals provided.  Returns a list of plain-English topic strings.
        Gemini must NOT invent statistics — it only names candidate topics derived from
        the supplied related/rising queries and topics.
        """
        if not settings.gemini_api_key:
            return _fallback_topics_from_trends(trend_data, niche, max_topics)

        evidence = _trends_prompt_evidence(trend_data)
        prompt = (
            f"You are a YouTube niche research assistant. The user wants to find the most "
            f"searched and trending topics inside the '{niche}' niche.\n\n"
            f"Below is live Google Trends data for '{niche}':\n"
            f"{json.dumps(evidence, ensure_ascii=True)}\n\n"
            f"Using ONLY the related queries, rising queries, related topics, and rising topics "
            f"shown above, generate up to {max_topics} specific search topic phrases that people "
            f"are actively looking for within the '{niche}' niche.\n\n"
            f"Rules:\n"
            f"- Each topic must be a natural search phrase (e.g. 'how to invest money', "
            f"  'passive income ideas 2024').\n"
            f"- Only suggest topics directly relevant to '{niche}'.\n"
            f"- Do NOT invent statistics, search volumes, or trends scores.\n"
            f"- Do NOT use topics unrelated to '{niche}'.\n"
            f"- Prioritize rising queries and topics over stable ones.\n"
            f"- Avoid duplicate or near-duplicate topics.\n\n"
            f"Return JSON only: {{\"topics\": [\"topic 1\", \"topic 2\", ...]}}"
        )
        result = await self._call(prompt, temperature=0.3)
        raw = result.get("topics", [])
        if isinstance(raw, list):
            candidates = [
                t.strip() for t in raw
                if isinstance(t, str) and t.strip() and len(t.strip()) >= 4
            ][:max_topics]
            if candidates:
                return candidates
        return _fallback_topics_from_trends(trend_data, niche, max_topics)

    async def classify_relevance(
        self, niche: str, topics: list[str]
    ) -> list[str]:
        """
        Ask Gemini to filter a list of topic strings, keeping only those genuinely
        relevant to the given niche.  Returns the filtered list.
        """
        if not settings.gemini_api_key or not topics:
            return topics

        prompt = (
            f"You are a relevance filter. The niche is: '{niche}'.\n\n"
            f"Below is a list of candidate topics:\n"
            f"{json.dumps(topics, ensure_ascii=True)}\n\n"
            f"Return only the topics that are DIRECTLY relevant to '{niche}'. "
            f"Remove any topic that is off-topic, tangential, or unrelated.\n"
            f"Return JSON only: {{\"relevant\": [\"topic 1\", \"topic 2\", ...]}}"
        )
        result = await self._call(prompt, temperature=0.1)
        raw = result.get("relevant", [])
        if isinstance(raw, list) and raw:
            return [t for t in raw if isinstance(t, str) and t.strip()]
        return topics  # If Gemini fails, keep all rather than losing everything

    async def summarize_best_topic(
        self,
        niche: str,
        top_topic: dict[str, Any],
    ) -> str:
        """
        Ask Gemini to write a brief 'why this topic is worth creating content about'
        paragraph using only the supplied measured signals.
        """
        if not settings.gemini_api_key:
            return _default_why(top_topic)

        evidence = {
            "topic": top_topic.get("topic", ""),
            "keyword": top_topic.get("keyword", ""),
            "search_interest_90d": top_topic.get("google_trends_interest"),
            "trend_direction": top_topic.get("google_trends_direction", "unavailable"),
            "trend_change_percent": top_topic.get("trend_change"),
            "opportunity_score": top_topic.get("opportunity_score"),
            "competition": top_topic.get("competition", {}).get("level"),
            "videos_found": len(top_topic.get("videos", [])),
        }
        prompt = (
            f"Based only on this measured research data, write 2–3 sentences explaining why "
            f"'{top_topic.get('topic', '')}' is a strong YouTube content opportunity in the "
            f"'{niche}' niche. Do not invent statistics. Use only the data provided.\n\n"
            f"Data: {json.dumps(evidence, ensure_ascii=True)}\n\n"
            f"Return JSON only: {{\"why\": \"your explanation here\"}}"
        )
        result = await self._call(prompt, temperature=0.3)
        why = result.get("why", "")
        return why.strip() if isinstance(why, str) and why.strip() else _default_why(top_topic)

    async def analyze(
        self,
        niche: str,
        seed_videos: list[dict[str, Any]],
        max_topics: int,
        trend_data: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Legacy path: derive topics from YouTube title evidence (kept as fallback)."""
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
        return await self._call(prompt, temperature=0.2)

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
        return await self._call(prompt, temperature=0.2)

    async def _call(self, prompt: str, temperature: float = 0.2) -> dict[str, Any]:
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
                        "generationConfig": {
                            "responseMimeType": "application/json",
                            "temperature": temperature,
                        },
                    },
                )
                response.raise_for_status()
                body = response.json()
            text = body["candidates"][0]["content"]["parts"][0]["text"]
            return _parse_json(text)
        except (httpx.HTTPError, KeyError, IndexError, ValueError):
            logger.warning("Gemini call failed", exc_info=True)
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


def _fallback_topics_from_trends(
    trend_data: dict[str, Any], niche: str, limit: int
) -> list[str]:
    """
    When Gemini is unavailable, extract candidate topic strings directly from
    Google Trends related/rising query and topic data.
    """
    seen: set[str] = set()
    out: list[str] = []
    for collection in (
        trend_data.get("rising_queries", []),
        trend_data.get("rising_topics", []),
        trend_data.get("related_queries", []),
        trend_data.get("related_topics", []),
        trend_data.get("trending_searches", []),
    ):
        for item in collection:
            if not isinstance(item, dict):
                continue
            value = (
                item.get("query")
                or item.get("topic_title")
                or item.get("title")
            )
            if not isinstance(value, str):
                continue
            topic = value.strip()
            if not topic or topic.casefold() in seen:
                continue
            seen.add(topic.casefold())
            out.append(topic)
            if len(out) >= limit:
                return out
    return out


def _default_why(topic: dict[str, Any]) -> str:
    interest = topic.get("google_trends_interest")
    direction = topic.get("google_trends_direction", "")
    score = topic.get("opportunity_score", 0)
    parts = []
    if interest is not None:
        parts.append(f"search interest of {interest}/100")
    if direction and direction != "unavailable":
        parts.append(f"{direction} search trend")
    if score:
        parts.append(f"opportunity score of {score}/100")
    n_videos = len(topic.get("videos", []))
    if n_videos:
        parts.append(f"{n_videos} relevant YouTube video{'s' if n_videos != 1 else ''} to study for content ideas")
    if parts:
        return "Strong " + " and ".join(parts[:2]) + ". " + (
            "There are " + parts[-1] + "." if len(parts) > 2 else ""
        )
    return "Selected based on current research signals."
