import sqlite3
import tempfile
import unittest
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from database.research_repository import ResearchRepository, ResearchRepositoryError
from telegram.ext import Application


class ResearchRepositoryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_path = Path(self.temp_dir.name) / "youtube_research.db"
        self.repository = ResearchRepository(self.database_path)
        await self.repository.initialize()
        await self.repository.initialize()

    async def asyncTearDown(self) -> None:
        self.temp_dir.cleanup()

    async def test_initialization_creates_local_database_and_tables(self) -> None:
        self.assertTrue(self.database_path.is_file())
        with closing(sqlite3.connect(self.database_path)) as connection:
            tables = {
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = ?", ("table",)
                )
            }
        self.assertTrue({
            "research_reports",
            "research_topics",
            "research_keywords",
            "research_videos",
            "google_trends_cache",
        }.issubset(tables))

    async def test_report_and_nested_research_data_can_be_saved_retrieved_and_searched(self) -> None:
        report = {
            "id": "report-1",
            "niche": "Finance",
            "country": "Worldwide",
            "video_format": "All videos",
            "created_at": "2026-12-10T12:00:00+00:00",
            "topics": [{
                "topic": "Beginner investing",
                "keyword": "beginner investing",
                "related_keywords": ["index funds"],
                "google_volume": 1200,
                "google_volume_source": "DataForSEO / Google Ads",
                "trend_change": 15,
                "competition": {"level": "Medium"},
                "opportunity_score": 81,
                "videos": [{
                    "video_id": "video-1",
                    "title": "Investing for beginners",
                    "url": "https://www.youtube.com/watch?v=video-1",
                    "channel_name": "Example Channel",
                    "views": 25000,
                    "subscribers": 5000,
                    "published_at": "2026-12-01T00:00:00+00:00",
                    "age_days": 9,
                    "views_per_day": 2778,
                }],
            }],
            "recommendations": [],
            "emerging_trends": [],
            "warnings": [],
        }
        row = {
            "id": "report-1",
            "telegram_user_id": 42,
            "niche": "Finance",
            "country": "Worldwide",
            "video_format": "All videos",
            "created_at": report["created_at"],
            "report": report,
        }

        self.assertTrue(await self.repository.save(row))
        retrieved = await self.repository.get(42, "report-1")
        self.assertEqual(retrieved["report"]["topics"][0]["google_volume"], 1200)
        self.assertEqual(
            retrieved["report"]["topics"][0]["videos"][0]["video_id"],
            "video-1",
        )
        self.assertIsNone(await self.repository.get(7, "report-1"))
        self.assertEqual((await self.repository.recent(42))[0]["id"], "report-1")
        self.assertEqual((await self.repository.search(42, "index funds"))[0]["id"], "report-1")
        self.assertEqual(await self.repository.search(42, "' OR 1=1 --"), [])

    async def test_each_report_and_children_are_saved_atomically(self) -> None:
        report = {
            "topics": [{
                "topic": "Topic",
                "keyword": "keyword",
                "videos": [],
            }],
        }
        row = {
            "id": "broken-report",
            "telegram_user_id": 1,
            "niche": "Test",
            "country": "Worldwide",
            "video_format": "All videos",
            "created_at": "2026-12-10T12:00:00+00:00",
            "report": report,
        }
        with self.assertRaises(ResearchRepositoryError):
            await self.repository.save({**row, "report": {"topics": None}})
        self.assertIsNone(await self.repository.get(1, "broken-report"))

    async def test_bot_startup_initializes_sqlite_without_external_database(self) -> None:
        import bot

        application = Application.builder().token("123456:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghi").build()
        test_settings = replace(bot.settings, sqlite_db_path=self.database_path)
        with (
            patch("bot.settings", test_settings),
            patch("database.research_repository.settings", test_settings),
        ):
            await bot._post_init(application)
            try:
                self.assertTrue(self.database_path.is_file())
                self.assertIsInstance(application.bot_data["repository"], ResearchRepository)
            finally:
                await bot._post_shutdown(application)


if __name__ == "__main__":
    unittest.main()
