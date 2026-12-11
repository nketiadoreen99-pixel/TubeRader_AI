import asyncio
import copy
import hashlib
import json
import logging
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable

from pytrends.request import TrendReq

from database.research_repository import ResearchRepository, ResearchRepositoryError

logger = logging.getLogger(__name__)

TIMEFRAMES = {
    "7d": "now 7-d",
    "30d": "today 1-m",
    "90d": "today 3-m",
    "12m": "today 12-m",
}
COUNTRY_CODES = {
    "united states": "US",
    "united kingdom": "GB",
    "canada": "CA",
    "ghana": "GH",
}
TRENDING_SEARCH_COUNTRIES = {
    "US": "united_states",
    "GB": "united_kingdom",
    "CA": "canada",
    "GH": "ghana",
}
ISO_COUNTRY_CODES = frozenset(
    "AD AE AF AG AI AL AM AO AQ AR AS AT AU AW AX AZ BA BB BD BE BF BG BH BI BJ BL BM BN BO BQ BR BS BT BV BW BY BZ "
    "CA CC CD CF CG CH CI CK CL CM CN CO CR CU CV CW CX CY CZ DE DJ DK DM DO DZ EC EE EG EH ER ES ET FI FJ FK FM FO FR "
    "GA GB GD GE GF GG GH GI GL GM GN GP GQ GR GS GT GU GW GY HK HM HN HR HT HU ID IE IL IM IN IO IQ IR IS IT JE JM JO "
    "JP KE KG KH KI KM KN KP KR KW KY KZ LA LB LC LI LK LR LS LT LU LV LY MA MC MD ME MF MG MH MK ML MM MN MO MP MQ MR "
    "MS MT MU MV MW MX MY MZ NA NC NE NF NG NI NL NO NP NR NU NZ OM PA PE PF PG PH PK PL PM PN PR PS PT PW PY QA RE RO "
    "RS RU RW SA SB SC SD SE SG SH SI SJ SK SL SM SN SO SR SS ST SV SX SY SZ TC TD TF TG TH TJ TK TL TM TN TO TR TT TV "
    "TW TZ UA UG UM US UY UZ VA VC VE VG VI VN VU WF WS XK YE YT ZA ZM ZW".split()
)
CACHE_TTL_SECONDS = 60 * 60
ERROR_CACHE_TTL_SECONDS = 5 * 60
MIN_REQUEST_INTERVAL_SECONDS = 1.2


class InvalidCountryCodeError(ValueError):
    pass


def normalize_country(country: str | None) -> str:
    if country is None or not country.strip() or country.strip().casefold() in {
        "worldwide", "world", "global",
    }:
        return ""
    value = country.strip()
    code = COUNTRY_CODES.get(value.casefold(), value.upper())
    if code not in ISO_COUNTRY_CODES:
        raise InvalidCountryCodeError(
            f"Unsupported country “{country}”. Use Worldwide or a valid two-letter ISO country code."
        )
    return code


class GoogleTrendsService:
    """Best-effort Google Trends access with throttling and SQLite-backed caching."""

    def __init__(
        self,
        repository: ResearchRepository | None = None,
        minimum_request_interval: float = MIN_REQUEST_INTERVAL_SECONDS,
    ) -> None:
        self.repository = repository
        self.minimum_request_interval = minimum_request_interval
        self._memory_cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self._key_locks: dict[str, asyncio.Lock] = {}
        self._key_locks_guard = threading.Lock()
        self._request_gate = threading.Lock()
        self._last_request_at = 0.0

    async def get_interest_over_time(self, keyword: str, country: str = "Worldwide") -> dict[str, Any]:
        geo = normalize_country(country)
        timeframe = TIMEFRAMES["90d"]
        result = await self._interest_request([keyword], geo, timeframe)
        metric = result.get(keyword, _empty_interest(keyword, timeframe, country))
        if result.get("error"):
            metric = {**metric, "error": result["error"]}
        return metric

    async def get_interest_over_time_batch(
        self, keywords: list[str], country: str = "Worldwide"
    ) -> dict[str, dict[str, Any]]:
        geo = normalize_country(country)
        output: dict[str, dict[str, Any]] = {}
        for start in range(0, len(keywords), 5):
            batch = list(dict.fromkeys(keyword.strip() for keyword in keywords[start:start + 5] if keyword.strip()))
            if batch:
                result = await self._interest_request(batch, geo, TIMEFRAMES["90d"])
                error = result.get("error")
                for keyword in batch:
                    metric = result.get(keyword) or _empty_interest(keyword, TIMEFRAMES["90d"], country)
                    if error:
                        metric["error"] = error
                    output[keyword] = metric
        return output

    async def get_keyword_interest(self, keyword: str, country: str = "Worldwide") -> dict[str, Any]:
        geo = normalize_country(country)
        periods: dict[str, dict[str, Any]] = {}
        for period, timeframe in TIMEFRAMES.items():
            result = await self._interest_request([keyword], geo, timeframe)
            metric = result.get(keyword, _empty_interest(keyword, timeframe, country))
            if result.get("error"):
                metric = {**metric, "error": result["error"]}
            periods[period] = metric
        return {"keyword": keyword, "country": country, "periods": periods}

    async def get_related_queries(self, keyword: str, country: str = "Worldwide") -> dict[str, Any]:
        geo = normalize_country(country)
        cache_key = self._cache_key("related_queries", keyword.casefold(), geo)

        def fetch() -> dict[str, Any]:
            trends = self._new_client()
            trends.build_payload([keyword], timeframe=TIMEFRAMES["90d"], geo=geo)
            data = trends.related_queries().get(keyword, {})
            return {
                "top": _dataframe_records(data.get("top")),
                "rising": _dataframe_records(data.get("rising")),
            }

        return await self._cached_call(cache_key, {"top": [], "rising": []}, fetch)

    async def get_rising_queries(self, keyword: str, country: str = "Worldwide") -> list[dict[str, Any]]:
        result = await self.get_related_queries(keyword, country)
        return result.get("rising", [])

    async def get_related_topics(self, keyword: str, country: str = "Worldwide") -> dict[str, Any]:
        geo = normalize_country(country)
        cache_key = self._cache_key("related_topics", keyword.casefold(), geo)

        def fetch() -> dict[str, Any]:
            trends = self._new_client()
            trends.build_payload([keyword], timeframe=TIMEFRAMES["90d"], geo=geo)
            try:
                data = trends.related_topics().get(keyword, {})
            except IndexError:
                return {
                    "top": [],
                    "rising": [],
                    "notice": "Google Trends returned no related topics for this query.",
                }
            return {
                "top": _dataframe_records(data.get("top")),
                "rising": _dataframe_records(data.get("rising")),
            }

        return await self._cached_call(cache_key, {"top": [], "rising": []}, fetch)

    async def get_trending_searches(self, country: str = "Worldwide") -> dict[str, Any]:
        geo = normalize_country(country)
        if not geo:
            return {
                "queries": [],
                "notice": "Google's daily trending-search feed does not provide a worldwide region; "
                "worldwide related and rising queries are included instead.",
            }
        pn = TRENDING_SEARCH_COUNTRIES.get(geo)
        if not pn:
            return {
                "queries": [],
                "notice": f"The daily trending-search feed is not available for {country}; "
                "related and rising queries are included instead.",
            }
        cache_key = self._cache_key("trending_searches", pn)

        def fetch() -> dict[str, Any]:
            trends = self._new_client()
            frame = trends.trending_searches(pn=pn)
            queries = []
            if frame is not None and not frame.empty:
                first_column = frame.columns[0]
                queries = [
                    {"query": str(value)}
                    for value in frame[first_column].tolist()
                    if value is not None and str(value).strip()
                ]
            return {"queries": queries}

        return await self._cached_call(cache_key, {"queries": []}, fetch)

    async def research_keyword(self, keyword: str, country: str = "Worldwide") -> dict[str, Any]:
        normalize_country(country)
        interest, queries, topics, trending = await asyncio.gather(
            self.get_keyword_interest(keyword, country),
            self.get_related_queries(keyword, country),
            self.get_related_topics(keyword, country),
            self.get_trending_searches(country),
        )
        errors = [
            result["error"]
            for result in [
                *interest.get("periods", {}).values(),
                queries,
                topics,
                trending,
            ]
            if result.get("error")
        ]
        return {
            "keyword": keyword,
            "country": country,
            "interest_periods": interest.get("periods", {}),
            "related_queries": queries.get("top", []),
            "rising_queries": queries.get("rising", []),
            "related_topics": topics.get("top", []),
            "rising_topics": topics.get("rising", []),
            "trending_searches": trending.get("queries", []),
            "notices": [
                notice
                for notice in [topics.get("notice"), trending.get("notice")]
                if notice
            ],
            "errors": list(dict.fromkeys(errors)),
        }

    async def research_topics_interest(
        self, topics: list[str], country: str = "Worldwide"
    ) -> dict[str, dict[str, Any]]:
        """
        Fetch interest metrics for a list of topic candidates across 30d, 90d, and 12m
        timeframes.  Returns a dict keyed by topic string with aggregated metrics.
        """
        geo = normalize_country(country)
        output: dict[str, dict[str, Any]] = {}
        for start in range(0, len(topics), 5):
            batch = list(dict.fromkeys(
                t.strip() for t in topics[start:start + 5] if t.strip()
            ))
            if not batch:
                continue
            results_30d, results_90d, results_12m = await asyncio.gather(
                self._interest_request(batch, geo, TIMEFRAMES["30d"]),
                self._interest_request(batch, geo, TIMEFRAMES["90d"]),
                self._interest_request(batch, geo, TIMEFRAMES["12m"]),
                return_exceptions=True,
            )
            for topic in batch:
                m30 = (results_30d or {}).get(topic) if not isinstance(results_30d, Exception) else None
                m90 = (results_90d or {}).get(topic) if not isinstance(results_90d, Exception) else None
                m12 = (results_12m or {}).get(topic) if not isinstance(results_12m, Exception) else None
                # Determine the best available interest score and direction
                interest = None
                direction = "unavailable"
                change = None
                for metric in (m90, m30, m12):
                    if metric and metric.get("latest_interest") is not None:
                        interest = metric["latest_interest"]
                        direction = metric.get("direction", "unavailable")
                        change = metric.get("change_percent")
                        break
                output[topic] = {
                    "latest_interest": interest,
                    "direction": direction,
                    "change_percent": change,
                    "30d": {
                        "latest_interest": m30.get("latest_interest") if m30 else None,
                        "direction": m30.get("direction", "unavailable") if m30 else "unavailable",
                        "change_percent": m30.get("change_percent") if m30 else None,
                    },
                    "90d": {
                        "latest_interest": m90.get("latest_interest") if m90 else None,
                        "direction": m90.get("direction", "unavailable") if m90 else "unavailable",
                        "change_percent": m90.get("change_percent") if m90 else None,
                    },
                    "12m": {
                        "latest_interest": m12.get("latest_interest") if m12 else None,
                        "direction": m12.get("direction", "unavailable") if m12 else "unavailable",
                        "change_percent": m12.get("change_percent") if m12 else None,
                    },
                }
        return output

    async def interest(self, keywords: list[str], country: str) -> dict[str, int | None]:
        """Compatibility adapter for the former trend-change-only service."""
        results = await self.get_interest_over_time_batch(keywords, country)
        return {keyword: item.get("change_percent") for keyword, item in results.items()}

    async def _interest_request(
        self, keywords: list[str], geo: str, timeframe: str
    ) -> dict[str, dict[str, Any]]:
        cache_key = self._cache_key("interest", *keywords, geo, timeframe)

        def fetch() -> dict[str, Any]:
            trends = self._new_client()
            trends.build_payload(keywords, timeframe=timeframe, geo=geo)
            frame = trends.interest_over_time()
            output = {}
            for keyword in keywords:
                points = _interest_points(frame, keyword) if frame is not None else []
                output[keyword] = {
                    **_summarize_interest(keyword, timeframe, points),
                    "country": geo or "Worldwide",
                    "comparison_keywords": list(keywords),
                }
            return output

        return await self._cached_call(
            cache_key,
            {keyword: _empty_interest(keyword, timeframe, geo or "Worldwide") for keyword in keywords},
            fetch,
        )

    async def _cached_call(
        self,
        cache_key: str,
        empty_result: dict[str, Any],
        operation: Callable[[], dict[str, Any]],
    ) -> dict[str, Any]:
        lock = self._get_key_lock(cache_key)
        async with lock:
            now = time.time()
            cached = self._memory_cache.get(cache_key)
            if cached and cached[0] > now:
                return copy.deepcopy(cached[1])
            if self.repository:
                try:
                    cached = await self.repository.get_trends_cache(cache_key)
                    if cached is not None:
                        self._memory_cache[cache_key] = (now + CACHE_TTL_SECONDS, cached)
                        return copy.deepcopy(cached)
                except ResearchRepositoryError:
                    logger.warning("SQLite Google Trends cache lookup failed", exc_info=True)
            try:
                result = await asyncio.to_thread(self._rate_limited, operation)
                ttl = CACHE_TTL_SECONDS
            except Exception as exc:
                logger.warning("Google Trends request failed for cache key %s", cache_key, exc_info=True)
                result = copy.deepcopy(empty_result)
                result["error"] = _describe_trends_error(exc)
                ttl = ERROR_CACHE_TTL_SECONDS
            self._memory_cache[cache_key] = (time.time() + ttl, result)
            if self.repository and "error" not in result:
                try:
                    await self.repository.set_trends_cache(
                        cache_key,
                        result,
                        int(time.time()) + CACHE_TTL_SECONDS,
                    )
                except ResearchRepositoryError:
                    logger.warning("SQLite Google Trends cache save failed", exc_info=True)
            return copy.deepcopy(result)

    def _rate_limited(self, operation: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        with self._request_gate:
            wait = self.minimum_request_interval - (time.monotonic() - self._last_request_at)
            if wait > 0:
                time.sleep(wait)
            self._last_request_at = time.monotonic()
            return operation()

    def _new_client(self) -> TrendReq:
        return TrendReq(
            hl="en-US",
            tz=0,
            timeout=(5, 15),
            retries=0,
            backoff_factor=0,
        )

    def _get_key_lock(self, key: str) -> asyncio.Lock:
        with self._key_locks_guard:
            return self._key_locks.setdefault(key, asyncio.Lock())

    @staticmethod
    def _cache_key(*parts: str) -> str:
        raw = json.dumps(parts, ensure_ascii=True, separators=(",", ":"))
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _interest_points(frame: Any, keyword: str) -> list[dict[str, Any]]:
    if frame is None or getattr(frame, "empty", True) or keyword not in frame.columns:
        return []
    points = []
    for index, row in frame.iterrows():
        value = _to_python(row.get(keyword))
        if value is None:
            continue
        date = index.isoformat() if hasattr(index, "isoformat") else str(index)
        points.append({
            "date": date,
            "interest": int(value),
            "is_partial": bool(_to_python(row.get("isPartial")) or False),
        })
    return points


def _summarize_interest(
    keyword: str, timeframe: str, points: list[dict[str, Any]]
) -> dict[str, Any]:
    values = [point["interest"] for point in points]
    latest = values[-1] if values else None
    average = round(sum(values) / len(values), 1) if values else None
    window = min(4, len(values) // 2)
    if window:
        recent = sum(values[-window:]) / window
        previous = sum(values[-2 * window:-window]) / window
        change = (
            0 if previous == 0 and recent == 0
            else 100 if previous == 0
            else round((recent - previous) / previous * 100)
        )
    else:
        change = None
    direction = "unavailable" if change is None else (
        "rising" if change >= 10 else "falling" if change <= -10 else "stable"
    )
    return {
        "keyword": keyword,
        "timeframe": timeframe,
        "points": points,
        "latest_interest": latest,
        "average_interest": average,
        "change_percent": change,
        "direction": direction,
        "source": "Google Trends relative search-interest index (0–100)",
    }


def _dataframe_records(frame: Any) -> list[dict[str, Any]]:
    if frame is None or getattr(frame, "empty", True):
        return []
    output = []
    for row in frame.to_dict(orient="records"):
        output.append({
            str(key): _to_python(value)
            for key, value in row.items()
            if _to_python(value) is not None
        })
    return output


def _to_python(value: Any) -> Any:
    if value is None:
        return None
    if str(value) in {"<NA>", "NaT"}:
        return None
    if hasattr(value, "item"):
        try:
            value = value.item()
        except (ValueError, TypeError):
            pass
    if isinstance(value, float) and (value != value or value in (float("inf"), float("-inf"))):
        return None
    if hasattr(value, "isoformat") and not isinstance(value, str):
        return value.isoformat()
    if isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _empty_interest(keyword: str, timeframe: str, country: str) -> dict[str, Any]:
    return {
        "keyword": keyword,
        "timeframe": timeframe,
        "points": [],
        "latest_interest": None,
        "average_interest": None,
        "change_percent": None,
        "direction": "unavailable",
        "source": "Google Trends relative search-interest index (0–100)",
        "country": country,
        "comparison_keywords": [keyword],
    }


def _describe_trends_error(error: Exception) -> str:
    error_name = type(error).__name__
    if error_name == "TooManyRequestsError" or "429" in str(error):
        return "Google Trends rate-limited this request; cached data will be reused when available."
    if "timeout" in str(error).casefold() or error_name in {"Timeout", "TimeoutError"}:
        return "Google Trends request timed out; YouTube research will continue without this signal."
    return "Google Trends is temporarily unavailable; YouTube research will continue without this signal."


_default_service = GoogleTrendsService()


async def get_interest_over_time(keyword: str, country: str = "Worldwide") -> dict[str, Any]:
    return await _default_service.get_interest_over_time(keyword, country)


async def get_related_queries(keyword: str, country: str = "Worldwide") -> dict[str, Any]:
    return await _default_service.get_related_queries(keyword, country)


async def get_rising_queries(keyword: str, country: str = "Worldwide") -> list[dict[str, Any]]:
    return await _default_service.get_rising_queries(keyword, country)


async def get_related_topics(keyword: str, country: str = "Worldwide") -> dict[str, Any]:
    return await _default_service.get_related_topics(keyword, country)


async def get_trending_searches(country: str = "Worldwide") -> dict[str, Any]:
    return await _default_service.get_trending_searches(country)


async def get_keyword_interest(keyword: str, country: str = "Worldwide") -> dict[str, Any]:
    return await _default_service.get_keyword_interest(keyword, country)
