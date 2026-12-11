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

            if progress:
                await progress("Searching current YouTube videos…")
            seed_payload = await self.youtube.search(niche, country, video_format, limit=50)
            seed_videos = parse_search_results(seed_payload)
            if not seed_videos:
                raise ValueError(f"No YouTube videos were found for “{niche}”. Try a more specific niche.")

            if progress:
                await progress("Collecting Google Trends interest, related queries, and rising topics…")
            trend_research = await self.trends.research_keyword(niche, country)
            warnings: list[str] = []
            if trend_research.get("errors"):
                warnings.append(
                    "Some Google Trends data could not be retrieved; YouTube research continued. "
                    + "; ".join(trend_research["errors"][:2])
                )

            trend_terms = _trend_candidate_terms(trend_research, limit=5)
            trend_video_results = await asyncio.gather(
                *(self._search_topic({"keyword": term}, country, video_format) for term in trend_terms),
                return_exceptions=True,
            )
            trend_videos = []
            for term, result in zip(trend_terms, trend_video_results):
                if isinstance(result, asyncio.CancelledError):
                    raise result
                if isinstance(result, Exception):
                    logger.warning("YouTube validation search failed for Trends query %s: %s", term, result)
                    if "quota" in str(result).casefold():
                        warnings.append("YouTube quota was exhausted while checking Google Trends queries.")
                    continue
                trend_videos.extend(result["videos"])
            seed_videos = _prioritize_trend_evidence(seed_videos, trend_videos)
            seed_videos = await self.youtube.enrich(seed_videos)

            if progress:
                await progress("Finding evidence-backed topics and analyzing trends…")
            analysis = await self.gemini.analyze(
                niche, seed_videos, settings.max_topics, trend_data=trend_research
            )
            topics = _grounded_topics(analysis.get("topics", []), seed_videos, settings.max_topics)
            if not topics:
                topics = _fallback_topics(seed_videos, settings.max_topics)
            if not topics:
                raise ValueError("The search results did not provide enough distinct topic evidence.")

            if not settings.gemini_api_key:
                warnings.append("Gemini is not configured; topics are extracted from retrieved video titles.")
            if len(topics) < 20:
                warnings.append(f"Only {len(topics)} evidence-backed topics were found; no topics were invented to fill the list.")
            if len(topics) > 10:
                warnings.append("YouTube API quota use can be significant: each topic requires a search request.")

            if progress:
                await progress(f"Checking YouTube performance for {len(topics)} topics…")
            results = await asyncio.gather(
                *(self._search_topic(topic, country, video_format) for topic in topics),
                return_exceptions=True,
            )
            raw_topics = []
            all_videos: list[dict[str, Any]] = []
            for topic, result in zip(topics, results):
                if isinstance(result, asyncio.CancelledError):
                    raise result
                if isinstance(result, Exception):
                    if "quota" in str(result).casefold():
                        warnings.append("YouTube quota was exhausted; some topics have incomplete video data.")
                    else:
                        logger.warning("Topic lookup failed for %s: %s", topic["keyword"], result)
                    raw_topics.append({**topic, "videos": [], "total_results": None})
                else:
                    topic_videos = result["videos"]
                    raw_topics.append({**topic, **result})
                    all_videos.extend(topic_videos)
            unique_videos = list({video["video_id"]: video for video in all_videos}.values())
            unique_videos = await self.youtube.enrich(unique_videos)
            videos_by_id = {video["video_id"]: video for video in unique_videos}
            completed = []
            for topic in raw_topics:
                if video_format.startswith("YouTube Shorts"):
                    videos = [
                        videos_by_id[video["video_id"]]
                        for video in topic["videos"]
                        if video["video_id"] in videos_by_id
                        and videos_by_id[video["video_id"]].get("duration_seconds") is not None
                        and videos_by_id[video["video_id"]]["duration_seconds"] <= 60
                    ]
                else:
                    videos = [
                        videos_by_id[video["video_id"]]
                        for video in topic["videos"]
                        if video["video_id"] in videos_by_id
                    ]
                completed.append({**topic, "videos": videos})

            if progress:
                await progress("Calculating opportunities and assembling your report…")
            trend_metrics = await self.trends.get_interest_over_time_batch(
                [item["keyword"] for item in completed], country
            )
            trend_errors = list(dict.fromkeys(
                metric["error"] for metric in trend_metrics.values() if metric.get("error")
            ))
            if trend_errors:
                warnings.append(
                    "Some topic-level Google Trends interest was unavailable; YouTube data was retained. "
                    + "; ".join(trend_errors[:2])
                )
            google_volumes = await self.keywords.google_search_volumes(
                [item["keyword"] for item in completed], country
            )
            for item in completed:
                trend_metric = trend_metrics.get(item["keyword"], {})
                trend = trend_metric.get("change_percent")
                volume_data = google_volumes.get(item["keyword"].casefold(), {})
                volume = volume_data.get("volume")
                item["trend_change"] = trend
                item["google_trends_interest"] = trend_metric.get("latest_interest")
                item["google_trends_direction"] = trend_metric.get("direction", "unavailable")
                item["google_trends_timeframe"] = trend_metric.get("timeframe", "today 3-m")
                item["google_trends_comparison_keywords"] = trend_metric.get("comparison_keywords", [])
                item["google_volume"] = volume
                item["google_volume_source"] = volume_data.get("source")
                item["competition"] = analyze_competition(item["videos"], item["total_results"])
                score = score_opportunity(item["videos"], trend, item["competition"])
                item["opportunity_score"] = score["score"]
                item["score_components"] = score["components"]
                item["score_reason"] = score["reason"]
                item["viral_opportunity"] = score["viral_opportunity"]
                item["viral_video_ids"] = score["viral_video_ids"]
                item["related_keywords"] = item.get("related_keywords", [])
            completed.sort(key=lambda item: item["opportunity_score"], reverse=True)

            final_analysis = await self.gemini.analyze_results(niche, completed)
            recommendations = _recommendations(final_analysis.get("recommendations", []), completed)
            if settings.gemini_api_key and not final_analysis:
                warnings.append("Gemini analysis was unavailable; recommendations use calculated research scores.")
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
                    final_analysis.get("emerging_trends") or analysis.get("emerging_trends", []), 6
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
        raise ValueError("Please send a niche between 1 and 100 characters, such as “Finance” or “AI in healthcare”.")
    if niche.startswith("/"):
        raise ValueError("Send a niche name, not a command.")
    return niche


def _grounded_topics(raw: Any, seed: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    evidence_ids = {video["video_id"] for video in seed}
    out, seen = [], set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        topic = _clean(item.get("topic"), 100)
        keyword = _clean(item.get("keyword"), 80)
        ids = item.get("evidence_video_ids", [])
        matching_ids = [
            video_id for video_id in ids
            if isinstance(video_id, str)
            and video_id in evidence_ids
            and _has_title_evidence(topic, keyword, video_id, seed)
        ] if isinstance(ids, list) else []
        if not topic or not keyword or not matching_ids:
            continue
        if keyword.casefold() in seen:
            continue
        seen.add(keyword.casefold())
        out.append({
            "topic": topic,
            "keyword": keyword,
            "related_keywords": _strings(item.get("related_keywords", []), 4),
            "why_trending": _clean(item.get("why_trending"), 300),
            "evidence_video_ids": matching_ids[:5],
        })
        if len(out) >= limit:
            break
    return out


def _has_title_evidence(topic: str, keyword: str, video_id: str, seed: list[dict[str, Any]]) -> bool:
    video = next((item for item in seed if item["video_id"] == video_id), None)
    if not video:
        return False
    title_words = {
        word.casefold() for word in _words(video.get("title", ""))
        if word.casefold() not in STOPWORDS
    }
    candidate_words = {
        word.casefold() for word in _words(f"{topic} {keyword}")
        if word.casefold() not in STOPWORDS
    }
    return bool(title_words.intersection(candidate_words))


def _words(value: str) -> list[str]:
    return re.findall(r"[^\W\d_][\w'-]{2,}", value, flags=re.UNICODE)


def _fallback_topics(seed: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    seen, topics = set(), []
    for video in seed:
        words = _words(video.get("title", ""))
        keyword = " ".join(word for word in words if word.casefold() not in STOPWORDS)[:80].strip()
        if len(keyword) < 4 or keyword.casefold() in seen:
            continue
        seen.add(keyword.casefold())
        topics.append({
            "topic": video["title"][:100],
            "keyword": keyword,
            "related_keywords": [],
            "why_trending": "Derived from a currently retrieved YouTube video title.",
            "evidence_video_ids": [video["video_id"]],
        })
        if len(topics) >= limit:
            break
    return topics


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
                "rationale": f"Observed opportunity score {topic['opportunity_score']}/100 from current YouTube and trend signals.",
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


def _trend_candidate_terms(trend_data: dict[str, Any], limit: int) -> list[str]:
    candidates: list[str] = []
    for collection in (
        trend_data.get("rising_queries", []),
        trend_data.get("rising_topics", []),
        trend_data.get("related_queries", []),
        trend_data.get("related_topics", []),
    ):
        for item in collection:
            if not isinstance(item, dict):
                continue
            value = (
                item.get("query")
                or item.get("topic_title")
                or item.get("title")
            )
            term = _clean(value, 80)
            if term and term.casefold() not in {candidate.casefold() for candidate in candidates}:
                candidates.append(term)
                if len(candidates) >= limit:
                    return candidates
    return candidates


def _prioritize_trend_evidence(
    seed_videos: list[dict[str, Any]], trend_videos: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    trend_unique = list({video["video_id"]: video for video in trend_videos}.values())
    seed_unique = list({video["video_id"]: video for video in seed_videos}.values())
    trend_ids = {video["video_id"] for video in trend_unique[:15]}
    return trend_unique[:15] + [
        video for video in seed_unique if video["video_id"] not in trend_ids
    ][:35]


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
