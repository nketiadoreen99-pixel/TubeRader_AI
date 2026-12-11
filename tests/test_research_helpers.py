import unittest
from datetime import datetime, timezone

from services.competition_service import analyze_competition
from services.opportunity_service import score_opportunity
from services.research_service import ResearchService, _grounded_topics, validate_niche
from services.youtube_service import YouTubeService, _duration_seconds, parse_search_results
from utils.format_report import _split_lines, format_report


class ResearchHelperTests(unittest.TestCase):
    def test_validate_niche_normalizes_whitespace_and_rejects_invalid_input(self) -> None:
        self.assertEqual(validate_niche("  Artificial   Intelligence "), "Artificial Intelligence")
        self.assertEqual(validate_niche("人工知能"), "人工知能")
        for value in ("", "  ", "/" + "x" * 100, "x" * 101):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    validate_niche(value)

    def test_topics_must_have_matching_video_title_evidence(self) -> None:
        seed = [{"video_id": "video-1", "title": "Simple Budgeting Tips for Beginners"}]
        result = _grounded_topics([
            {
                "topic": "Budgeting for beginners",
                "keyword": "beginner budgeting",
                "evidence_video_ids": ["video-1"],
            },
            {
                "topic": "Unrelated celebrity gossip",
                "keyword": "celebrity gossip",
                "evidence_video_ids": ["video-1"],
            },
        ], seed, 20)
        self.assertEqual([item["keyword"] for item in result], ["beginner budgeting"])

    def test_opportunity_score_renormalizes_missing_signals(self) -> None:
        competition = analyze_competition([], None)
        score = score_opportunity([], None, competition)
        self.assertEqual(score["score"], 100)
        self.assertEqual(score["components"]["views_per_day_signal"], None)

    def test_youtube_search_items_and_video_duration(self) -> None:
        videos = parse_search_results({
            "items": [{
                "id": {"videoId": "abc"},
                "snippet": {"title": "A video", "channelId": "channel", "channelTitle": "Channel"},
            }]
        })
        self.assertEqual(videos[0]["url"], "https://www.youtube.com/watch?v=abc")
        self.assertEqual(_duration_seconds("PT1H2M3S"), 3723)
        self.assertEqual(_duration_seconds("not-a-duration"), None)

    def test_telegram_chunks_stay_under_message_limit(self) -> None:
        chunks = _split_lines(["A" * 2000, "B" * 2000, "C" * 100], max_chars=3900)
        self.assertEqual(len(chunks), 2)
        self.assertTrue(all(len(chunk) <= 3900 for chunk in chunks))

    def test_google_volume_is_not_labeled_as_youtube_volume(self) -> None:
        report = {
            "niche": "Finance",
            "country": "United States",
            "video_format": "All videos",
            "created_at": "2026-01-01T00:00:00+00:00",
            "topics": [{
                "topic": "Budgeting",
                "keyword": "budgeting",
                "google_volume": 1234,
                "trend_change": None,
                "competition": {"level": "Low", "reason": "sample"},
                "opportunity_score": 82,
                "videos": [],
            }],
            "recommendations": [],
            "emerging_trends": [],
        }
        rendered = "\n".join(format_report(report))
        self.assertIn("Google searches/month: 1,234", rendered)
        self.assertNotIn("YouTube monthly search volume: 1,234", rendered)


class ResearchPipelineTests(unittest.IsolatedAsyncioTestCase):
    async def test_report_uses_retrieved_data_and_calculates_topics(self) -> None:
        class FakeYouTube:
            async def search(self, query, country, video_format, limit=10):
                if query == "Finance":
                    rows = [{
                        "id": {"videoId": f"seed-{i}"},
                        "snippet": {
                            "title": f"Evidence keyword{i} niche",
                            "channelId": f"channel-{i}",
                            "channelTitle": f"Channel {i}",
                        },
                    } for i in range(20)]
                else:
                    rows = [{
                        "id": {"videoId": f"result-{query}"},
                        "snippet": {
                            "title": query,
                            "channelId": f"channel-{query}",
                            "channelTitle": f"Channel {query}",
                        },
                    }]
                return {"items": rows, "pageInfo": {"totalResults": 1200}}

            async def enrich(self, videos):
                now = datetime.now(timezone.utc).isoformat()
                for video in videos:
                    video.update({
                        "views": 10_000,
                        "subscribers": 1_000,
                        "published_at": now,
                        "age_days": 2,
                        "views_per_day": 5_000,
                        "view_subscriber_ratio": 10,
                        "duration_seconds": 55,
                    })
                return videos

        class FakeRepository:
            enabled = False

            async def save(self, row):
                return False

        class FakeGemini:
            async def analyze(self, niche, seed, max_topics, trend_data=None):
                return {
                    "topics": [{
                        "topic": f"Evidence keyword{i}",
                        "keyword": f"Evidence keyword{i}",
                        "evidence_video_ids": [f"seed-{i}"],
                    } for i in range(20)],
                }

            async def analyze_results(self, niche, topics):
                return {"recommendations": [{
                    "topic": topics[0]["topic"],
                    "rationale": "Supported by the retrieved performance data.",
                }]}

        class FakeTrends:
            async def research_keyword(self, keyword, country):
                return {
                    "interest_periods": {},
                    "related_queries": [{"query": "evidence keyword0"}],
                    "rising_queries": [{"query": "evidence keyword1"}],
                    "related_topics": [],
                    "rising_topics": [],
                    "trending_searches": [],
                    "errors": [],
                    "notices": [],
                }

            async def get_interest_over_time_batch(self, keywords, country):
                return {
                    keyword: {
                        "change_percent": 20,
                        "latest_interest": 80,
                        "direction": "rising",
                        "comparison_keywords": keywords[:5],
                    }
                    for keyword in keywords
                }

        class FakeKeywords:
            async def google_search_volumes(self, keywords, country):
                return {}

        service = ResearchService(FakeYouTube(), FakeRepository())
        service.gemini = FakeGemini()
        service.trends = FakeTrends()
        service.keywords = FakeKeywords()
        report = await service.research("Finance", 1)

        self.assertEqual(len(report["topics"]), 20)
        self.assertEqual(report["topics"][0]["opportunity_score"], 68)
        self.assertTrue(report["topics"][0]["viral_opportunity"])
        self.assertIsNone(report["topics"][0]["google_volume"])
        self.assertEqual(len(report["recommendations"]), 10)
        self.assertEqual(report["topics"][0]["google_trends_interest"], 80)
        self.assertTrue(report["related_searches"])


if __name__ == "__main__":
    unittest.main()
