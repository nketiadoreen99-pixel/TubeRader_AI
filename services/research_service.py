import asyncio
import logging
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from config import settings
from database.research_repository import ResearchRepository, ResearchRepositoryError
from services.competition_service import analyze_competition
from services.gemini_service import GeminiService
from services.google_trends_service import GoogleTrendsService, normalize_country
from services.keyword_service import KeywordService
from services.opportunity_service import score_opportunity
from services.youtube_service import YouTubeService, parse_search_results

logger = logging.getLogger(__name__)

STOPWORDS = {
    "the", "and", "for", "with", "from", "this", "that", "your", "how", "what", "why",
    "when", "where", "into", "about", "after", "before", "you", "are", "was", "will",
    "has", "have", "his", "her", "their", "our", "they", "she", "him", "but", "not",
    "new", "2024", "2025", "2026", "2027", "official", "video", "full", "episode",
}


class ResearchService:
    def __init__(self, youtube: YouTubeService, repository: ResearchRepository) -> None:
        self.youtube = youtube
        self.repository = repository
        self.gemini = GeminiService()
        self.trends = GoogleTrendsService(repository)
        self.keywords = KeywordService()
        self._cache: dict[tuple[str, str, str], tuple[datetime, dict[str, Any]]] = {}
        self._locks: dict[tuple[str, str, str], asyncio.Lock] = {}

    async def research(
        self,
        niche: str,
        user_id: int,
        country: str = "Worldwide",
        video_format: str = "All videos",
        progress: Any = None,
    ) -> dict[str, Any]:
        niche = validate_niche(niche)
        normalize_country(country)
        cache_key = (niche.casefold(), country, video_format)
        cached = self._cache.get(cache_key)
        if cached and datetime.now(timezone.utc) - cached[0] < timedelta(hours=settings.research_cache_hours):
            result = {**cached[1], "id": str(uuid.uuid4()), "created_at": datetime.now(timezone.utc).isoformat()}
            result["warnings"] = list(cached[1].get("warnings", []))
            if not await self._save(result, user_id, country, video_format):
                result["warnings"].append("Local storage could not save this cached report; it may not appear in history.")
            return result

        lock = self._locks.setdefault(cache_key, asyncio.Lock())
        async with lock:
            cached = self._cache.get(cache_key)
            if cached and datetime.now(timezone.utc) - cached[0] < timedelta(hours=settings.research_cache_hours):
                result = {**cached[1], "id": str(uuid.uuid4()), "created_at": datetime.now(timezone.utc).isoformat()}
                result["warnings"] = list(cached[1].get("warnings", []))
                if not await self._save(result, user_id, country, video_format):
                    result["warnings"].append("Local storage could not save this cached report; it may not appear in history.")
                return result

            warnings: list[str] = []

            # ------------------------------------------------------------------ #
            # STEP 1 — Google Trends: discover what people actually search for    #
            # ------------------------------------------------------------------ #
            if progress:
                await progress("Collecting Google Trends data — related & rising search queries…")
            trend_research = await self.trends.research_keyword(niche, country)
            if trend_research.get("errors"):
                warnings.append(
                    "Some Google Trends data could not be retrieved; YouTube research continued. "
                    + "; ".join(trend_research["errors"][:2])
                )

            # ------------------------------------------------------------------ #
            # STEP 2 — Gemini: derive topic candidates from Trends data           #
            # ------------------------------------------------------------------ #
            if progress:
                await progress("Identifying the most searched topics within this niche…")
            topic_candidates = await self.gemini.discover_topics(
                niche, trend_research, max_topics=settings.max_topics
            )

            # Relevance filter — remove off-topic suggestions
            if topic_candidates:
                topic_candidates = await self.gemini.classify_relevance(niche, topic_candidates)

            # Fallback: if Trends returned nothing useful, seed with the niche itself
            if not topic_candidates:
                topic_candidates = [niche]
                warnings.append(
                    "Google Trends returned insufficient data to discover sub-topics; "
                    "YouTube research is using the niche keyword directly."
                )

            # Deduplicate, preserve order
            seen_candidates: set[str] = set()
            unique_candidates: list[str] = []
            for t in topic_candidates:
                if t.casefold() not in seen_candidates:
                    seen_candidates.add(t.casefold())
                    unique_candidates.append(t)
            topic_candidates = unique_candidates[:settings.max_topics]

            # ------------------------------------------------------------------ #
            # STEP 3 — Google Trends: score each candidate across timeframes      #
            # ------------------------------------------------------------------ #
            if progress:
                await progress(f"Measuring search interest for {len(topic_candidates)} topics…")
            topic_interest_map = await self.trends.research_topics_interest(
                topic_candidates, country
            )

            # ------------------------------------------------------------------ #
            # STEP 4 — YouTube: search each topic and collect video evidence      #
            # ------------------------------------------------------------------ #
            if progress:
                await progress(f"Checking YouTube performance for {len(topic_candidates)} topics…")
            search_results = await asyncio.gather(
                *(self._search_topic({"keyword": t}, country, video_format) for t in topic_candidates),
                return_exceptions=True,
            )

            raw_topics: list[dict[str, Any]] = []
            all_videos: list[dict[str, Any]] = []
            for topic_name, result in zip(topic_candidates, search_results):
                if isinstance(result, asyncio.CancelledError):
                    raise result
                if isinstance(result, Exception):
                    if "quota" in str(result).casefold():
                        warnings.append("YouTube quota was exhausted; some topics have incomplete video data.")
                    else:
                        logger.warning("Topic YouTube search failed for %s: %s", topic_name, result)
                    raw_topics.append({
                        "topic": topic_name,
                        "keyword": topic_name,
                        "related_keywords": [],
                        "why_trending": "",
                        "evidence_video_ids": [],
                        "videos": [],
                        "total_results": None,
                    })
                else:
                    topic_videos = result["videos"]
                    raw_topics.append({
                        "topic": topic_name,
                        "keyword": topic_name,
                        "related_keywords": [],
                        "why_trending": "",
                        "evidence_video_ids": [v["video_id"] for v in topic_videos[:5]],
                        "videos": topic_videos,
                        "total_results": result.get("total_results"),
                    })
                    all_videos.extend(topic_videos)

            # Enrich videos with views, subscribers, duration, etc.
            if progress:
                await progress("Enriching YouTube video data…")
            unique_videos = list({v["video_id"]: v for v in all_videos}.values())
            unique_videos = await self.youtube.enrich(unique_videos)
            videos_by_id = {v["video_id"]: v for v in unique_videos}

            # Apply format filter (Shorts vs Long-form)
            completed: list[dict[str, Any]] = []
            for topic in raw_topics:
                if video_format.startswith("YouTube Shorts"):
                    videos = [
                        videos_by_id[v["video_id"]]
                        for v in topic["videos"]
                        if v["video_id"] in videos_by_id
                        and videos_by_id[v["video_id"]].get("duration_seconds") is not None
                        and videos_by_id[v["video_id"]]["duration_seconds"] <= 60
                    ]
                else:
                    videos = [
                        videos_by_id[v["video_id"]]
                        for v in topic["videos"]
                        if v["video_id"] in videos_by_id
                    ]
                completed.append({**topic, "videos": videos})

            # ------------------------------------------------------------------ #
            # STEP 5 — Score each topic using Trends + YouTube signals            #
            # ------------------------------------------------------------------ #
            if progress:
                await progress("Calculating opportunity scores and assembling report…")
            google_volumes = await self.keywords.google_search_volumes(
                [item["keyword"] for item in completed], country
            )
            for item in completed:
                interest_data = topic_interest_map.get(item["keyword"], {})
                trend_change = interest_data.get("change_percent")
                volume_data = google_volumes.get(item["keyword"].casefold(), {})
                volume = volume_data.get("volume")

                item["trend_change"] = trend_change
                item["google_trends_interest"] = interest_data.get("latest_interest")
                item["google_trends_direction"] = interest_data.get("direction", "unavailable")
                item["google_trends_timeframe"] = "today 3-m"
                item["google_trends_comparison_keywords"] = [item["keyword"]]
                item["google_trends_30d"] = interest_data.get("30d", {})
                item["google_trends_90d"] = interest_data.get("90d", {})
                item["google_trends_12m"] = interest_data.get("12m", {})
                item["google_volume"] = volume
                item["google_volume_source"] = volume_data.get("source")
                item["competition"] = analyze_competition(item["videos"], item["total_results"])
                score = score_opportunity(item["videos"], trend_change, item["competition"])
                item["opportunity_score"] = score["score"]
                item["score_components"] = score["components"]
                item["score_reason"] = score["reason"]
                item["viral_opportunity"] = score["viral_opportunity"]
                item["viral_video_ids"] = score["viral_video_ids"]

                # Boost score when Google Trends interest is strong and direction is rising
                g_interest = item["google_trends_interest"] or 0
                if g_interest >= 70 and item["google_trends_direction"] == "rising":
                    item["opportunity_score"] = min(100, item["opportunity_score"] + 8)
                elif g_interest >= 50 and item["google_trends_direction"] == "rising":
                    item["opportunity_score"] = min(100, item["opportunity_score"] + 4)

            completed.sort(key=lambda item: item["opportunity_score"], reverse=True)

            # ------------------------------------------------------------------ #
            # STEP 6 — Gemini: best-topic explanation for the #1 topic            #
            # ------------------------------------------------------------------ #
            best_topic_why = ""
            if completed:
                best_topic_why = await self.gemini.summarize_best_topic(niche, completed[0])
                completed[0]["why_trending"] = best_topic_why

            # ------------------------------------------------------------------ #
            # STEP 7 — Final analysis (keyword groups, emerging trends)           #
            # ------------------------------------------------------------------ #
            final_analysis = await self.gemini.analyze_results(niche, completed)
            recommendations = _recommendations(final_analysis.get("recommendations", []), completed)
            if settings.gemini_api_key and not final_analysis:
                warnings.append("Gemini analysis was unavailable; recommendations use calculated research scores.")

            if len(completed) < 5:
                warnings.append(
                    f"Only {len(completed)} relevant topics were found for this niche from Google Trends."
                )

            report = {
                "id": str(uuid.uuid4()),
                "niche": niche,
                "country": country,
                "video_format": video_format,
                "created_at": datetime.now(timezone.utc).isoformat(),
                "topics": completed,
                "google_trends": trend_research,
                "related_searches": _combine_trend_items(
                    trend_research.get("rising_queries", []),
                    trend_research.get("related_queries", []),
                    max_items=12,
                ),
                "related_topics": _combine_trend_items(
                    trend_research.get("rising_topics", []),
                    trend_research.get("related_topics", []),
                    max_items=8,
                ),
                "recommendations": recommendations,
                "emerging_trends": _strings(
                    final_analysis.get("emerging_trends", []), 6
                ),
                "keyword_groups": _keyword_groups(final_analysis.get("keyword_groups", []), completed),
                "warnings": warnings,
            }
            if not await self._save(report, user_id, country, video_format):
                report["warnings"].append("Local storage could not save this report; it may not appear in history.")
            self._cache[cache_key] = (datetime.now(timezone.utc), report)
            return report

    async def _search_topic(self, topic: dict[str, Any], country: str, video_format: str) -> dict[str, Any]:
        payload = await self.youtube.search(topic["keyword"], country, video_format, limit=10)
        videos = parse_search_results(payload)
        return {"videos": videos, "total_results": payload.get("pageInfo", {}).get("totalResults")}

    async def _save(self, report: dict[str, Any], user_id: int, country: str, video_format: str) -> bool:
        try:
            return await self.repository.save({
                "id": report["id"],
                "telegram_user_id": user_id,
                "niche": report["niche"],
                "country": country,
                "video_format": video_format,
                "created_at": report["created_at"],
                "report": report,
            })
        except ResearchRepositoryError:
            logger.exception("Could not save report in local research history")
            return False


def validate_niche(value: str) -> str:
    niche = " ".join(value.strip().split())
    if not niche or len(niche) > 100 or not any(character.isalnum() for character in niche):
        raise ValueError('Please send a niche between 1 and 100 characters, such as "Finance" or "AI in healthcare".')
    if niche.startswith("/"):
        raise ValueError("Send a niche name, not a command.")
    return niche


def _recommendations(raw: Any, topics: list[dict[str, Any]]) -> list[dict[str, str]]:
    recommendations = []
    if isinstance(raw, list):
        for item in raw:
            if not isinstance(item, dict):
                continue
            name = _clean(item.get("topic"), 100)
            rationale = _clean(item.get("rationale"), 300)
            matched = next((
                topic for topic in topics
                if topic["topic"].casefold() == name.casefold()
                or topic["keyword"].casefold() in name.casefold()
            ), None)
            if name and rationale and matched:
                recommendations.append({"topic": matched["topic"], "rationale": rationale})
    for topic in topics:
        if len(recommendations) >= 10:
            break
        if not any(item["topic"] == topic["topic"] for item in recommendations):
            recommendations.append({
                "topic": topic["topic"],
                "rationale": f"Opportunity score {topic['opportunity_score']}/100 from current YouTube and Trends signals.",
            })
    score_by_topic = {topic["topic"]: topic["opportunity_score"] for topic in topics}
    recommendations.sort(key=lambda item: score_by_topic.get(item["topic"], 0), reverse=True)
    return recommendations[:10]


def _keyword_groups(raw: Any, topics: list[dict[str, Any]]) -> list[dict[str, Any]]:
    allowed = {
        keyword.casefold()
        for topic in topics
        for keyword in [topic["keyword"], *topic.get("related_keywords", [])]
    }
    if not isinstance(raw, list):
        return []
    groups = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        name = _clean(item.get("group"), 80)
        keywords = [
            keyword for keyword in _strings(item.get("keywords", []), 10)
            if keyword.casefold() in allowed
        ]
        if name and len(keywords) > 1:
            groups.append({"group": name, "keywords": keywords})
    return groups[:8]


def _clean(value: Any, maximum: int) -> str:
    return " ".join(value.split())[:maximum] if isinstance(value, str) else ""


def _strings(value: Any, limit: int) -> list[str]:
    if not isinstance(value, list):
        return []
    return [_clean(item, 250) for item in value if _clean(item, 250)][:limit]


def _combine_trend_items(
    rising: Any, related: Any, max_items: int
) -> list[dict[str, Any]]:
    combined: list[dict[str, Any]] = []
    seen: set[str] = set()
    for kind, collection in (("rising", rising), ("related", related)):
        if not isinstance(collection, list):
            continue
        for item in collection:
            if not isinstance(item, dict):
                continue
            query = _clean(
                item.get("query") or item.get("topic_title") or item.get("title"), 150
            )
            if not query or query.casefold() in seen:
                continue
            seen.add(query.casefold())
            combined.append({
                "query": query,
                "kind": kind,
                "interest": item.get("value"),
                "formatted_value": item.get("formattedValue"),
            })
            if len(combined) >= max_items:
                return combined
    return combined
