import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from database.research_repository import ResearchRepository
from services.google_trends_service import (
    GoogleTrendsService,
    InvalidCountryCodeError,
    normalize_country,
)


class GoogleTrendsServiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_country_normalization_supports_worldwide_names_and_iso_codes(self) -> None:
        self.assertEqual(normalize_country("Worldwide"), "")
        self.assertEqual(normalize_country("United States"), "US")
        self.assertEqual(normalize_country("ca"), "CA")
        with self.assertRaises(InvalidCountryCodeError):
            normalize_country("ZZ")

    async def test_interest_over_time_returns_normalized_points_and_direction(self) -> None:
        values = [10, 15, 20, 25, 30, 40, 50, 60]
        frame = pd.DataFrame(
            {"Finance": values, "isPartial": [False] * len(values)},
            index=pd.date_range("2026-01-01", periods=len(values), freq="D"),
        )
        fake_client = type("FakeClient", (), {
            "build_payload": lambda self, *args, **kwargs: None,
            "interest_over_time": lambda self: frame,
        })()
        service = GoogleTrendsService(minimum_request_interval=0)

        with patch("services.google_trends_service.TrendReq", return_value=fake_client):
            result = await service.get_interest_over_time("Finance", "United States")

        self.assertEqual(result["latest_interest"], 60)
        self.assertEqual(result["direction"], "rising")
        self.assertEqual(result["country"], "US")
        self.assertEqual(len(result["points"]), 8)

    async def test_keyword_interest_requests_all_four_timeframes_and_caches_results(self) -> None:
        frames = [
            pd.DataFrame(
                {"Finance": [20, 30, 50, 80], "isPartial": [False] * 4},
                index=pd.date_range("2026-01-01", periods=4, freq="D"),
            )
        ]
        fake_client = type("FakeClient", (), {
            "build_payload": lambda self, *args, **kwargs: None,
            "interest_over_time": lambda self: frames[0],
        })()
        service = GoogleTrendsService(minimum_request_interval=0)
        with patch("services.google_trends_service.TrendReq", return_value=fake_client) as trend_req:
            result = await service.get_keyword_interest("Finance")
            repeated = await service.get_keyword_interest("Finance")

        self.assertEqual(set(result["periods"]), {"7d", "30d", "90d", "12m"})
        self.assertEqual(result["periods"]["90d"]["latest_interest"], 80)
        self.assertEqual(repeated["periods"]["12m"]["latest_interest"], 80)
        self.assertEqual(trend_req.call_count, 4)

    async def test_related_and_rising_queries_topics_and_trending_searches(self) -> None:
        fake_client = type("FakeClient", (), {
            "build_payload": lambda self, *args, **kwargs: None,
            "related_queries": lambda self: {
                "Finance": {
                    "top": pd.DataFrame({"query": ["saving money"], "value": [100]}),
                    "rising": pd.DataFrame({"query": ["high yield savings"], "value": ["Breakout"]}),
                }
            },
            "related_topics": lambda self: {
                "Finance": {
                    "top": pd.DataFrame({"topic_title": ["Personal finance"], "value": [80]}),
                    "rising": pd.DataFrame({"topic_title": ["Retirement planning"], "value": [45]}),
                }
            },
            "trending_searches": lambda self, pn: pd.DataFrame({"query": ["current search"]}),
        })()
        service = GoogleTrendsService(minimum_request_interval=0)
        with patch("services.google_trends_service.TrendReq", return_value=fake_client):
            queries = await service.get_related_queries("Finance")
            rising = await service.get_rising_queries("Finance")
            topics = await service.get_related_topics("Finance")
            worldwide = await service.get_trending_searches()
            us_trending = await service.get_trending_searches("United States")

        self.assertEqual(queries["top"][0]["query"], "saving money")
        self.assertEqual(rising[0]["query"], "high yield savings")
        self.assertEqual(topics["rising"][0]["topic_title"], "Retirement planning")
        self.assertIn("worldwide", worldwide["notice"])
        self.assertEqual(us_trending["queries"][0]["query"], "current search")

    async def test_failures_return_an_error_for_graceful_youtube_fallback(self) -> None:
        fake_client = type("FakeClient", (), {
            "build_payload": lambda self, *args, **kwargs: (_ for _ in ()).throw(TimeoutError()),
            "interest_over_time": lambda self: pd.DataFrame(),
        })()
        service = GoogleTrendsService(minimum_request_interval=0)
        with patch("services.google_trends_service.TrendReq", return_value=fake_client):
            result = await service.get_interest_over_time("Finance")
        self.assertIn("timed out", result["error"])
        self.assertIsNone(result["latest_interest"])

    async def test_empty_related_topics_response_is_a_coverage_notice(self) -> None:
        fake_client = type("FakeClient", (), {
            "build_payload": lambda self, *args, **kwargs: None,
            "related_topics": lambda self: (_ for _ in ()).throw(IndexError("empty rankedList")),
        })()
        service = GoogleTrendsService(minimum_request_interval=0)
        with patch("services.google_trends_service.TrendReq", return_value=fake_client):
            result = await service.get_related_topics("Finance")

        self.assertEqual(result["top"], [])
        self.assertEqual(result["rising"], [])
        self.assertIn("no related topics", result["notice"])
        self.assertNotIn("error", result)

    async def test_trends_cache_is_persisted_in_existing_sqlite_database(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            repository = ResearchRepository(Path(temp_dir) / "youtube_research.db")
            await repository.initialize()
            first = GoogleTrendsService(repository, minimum_request_interval=0)
            second = GoogleTrendsService(repository, minimum_request_interval=0)
            frame = pd.DataFrame(
                {"Finance": [25, 45], "isPartial": [False, False]},
                index=pd.date_range("2026-01-01", periods=2, freq="D"),
            )
            fake_client = type("FakeClient", (), {
                "build_payload": lambda self, *args, **kwargs: None,
                "interest_over_time": lambda self: frame,
            })()
            with patch("services.google_trends_service.TrendReq", return_value=fake_client) as trend_req:
                await first.get_interest_over_time("Finance")
                cached = await second.get_interest_over_time("Finance")

            self.assertEqual(cached["latest_interest"], 45)
            self.assertEqual(trend_req.call_count, 1)


if __name__ == "__main__":
    unittest.main()
