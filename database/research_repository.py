import json
import logging
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from config import settings

logger = logging.getLogger(__name__)


class ResearchRepositoryError(Exception):
    """Raised when local research history cannot be accessed or persisted."""


class ResearchRepository:
    def __init__(self, database_path: Path | str | None = None) -> None:
        self.database_path = Path(database_path or settings.sqlite_db_path)

    async def initialize(self) -> None:
        try:
            self.database_path.parent.mkdir(parents=True, exist_ok=True)
            with self._connection() as connection:
                connection.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS research_reports (
                        id TEXT PRIMARY KEY,
                        telegram_user_id INTEGER NOT NULL,
                        niche TEXT NOT NULL,
                        country TEXT NOT NULL,
                        video_format TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        report_json TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS research_topics (
                        report_id TEXT NOT NULL REFERENCES research_reports(id) ON DELETE CASCADE,
                        position INTEGER NOT NULL,
                        topic TEXT NOT NULL,
                        keyword TEXT NOT NULL,
                        monthly_search_volume INTEGER,
                        volume_source TEXT,
                        trend_change INTEGER,
                        competition TEXT,
                        opportunity_score INTEGER,
                        topic_json TEXT NOT NULL,
                        PRIMARY KEY (report_id, position)
                    );

                    CREATE TABLE IF NOT EXISTS research_keywords (
                        report_id TEXT NOT NULL,
                        topic_position INTEGER NOT NULL,
                        keyword TEXT NOT NULL,
                        monthly_search_volume INTEGER,
                        volume_source TEXT,
                        FOREIGN KEY (report_id, topic_position)
                            REFERENCES research_topics(report_id, position) ON DELETE CASCADE
                    );

                    CREATE TABLE IF NOT EXISTS research_videos (
                        report_id TEXT NOT NULL,
                        topic_position INTEGER NOT NULL,
                        video_id TEXT NOT NULL,
                        title TEXT NOT NULL,
                        video_url TEXT NOT NULL,
                        channel_name TEXT,
                        views INTEGER,
                        subscribers INTEGER,
                        uploaded_at TEXT,
                        age_days INTEGER,
                        views_per_day INTEGER,
                        video_json TEXT NOT NULL,
                        FOREIGN KEY (report_id, topic_position)
                            REFERENCES research_topics(report_id, position) ON DELETE CASCADE,
                        PRIMARY KEY (report_id, topic_position, video_id)
                    );

                    CREATE TABLE IF NOT EXISTS google_trends_cache (
                        cache_key TEXT PRIMARY KEY,
                        payload_json TEXT NOT NULL,
                        expires_at INTEGER NOT NULL,
                        cached_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                    );

                    CREATE INDEX IF NOT EXISTS research_reports_user_created_idx
                        ON research_reports (telegram_user_id, created_at DESC);
                    CREATE INDEX IF NOT EXISTS research_reports_niche_idx
                        ON research_reports (niche COLLATE NOCASE);
                    CREATE INDEX IF NOT EXISTS research_keywords_keyword_idx
                        ON research_keywords (keyword COLLATE NOCASE);
                    """
                )
        except (sqlite3.Error, OSError) as exc:
            logger.exception("Could not initialize SQLite research database")
            raise ResearchRepositoryError("Could not initialize local research history.") from exc

    async def save(self, row: dict[str, Any]) -> bool:
        try:
            report = row["report"]
            with self._connection() as connection:
                connection.execute(
                    """
                    INSERT INTO research_reports
                        (id, telegram_user_id, niche, country, video_format, created_at, report_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        row["id"],
                        row["telegram_user_id"],
                        row["niche"],
                        row["country"],
                        row["video_format"],
                        row["created_at"],
                        json.dumps(report, ensure_ascii=False),
                    ),
                )
                for position, topic in enumerate(report.get("topics", []), start=1):
                    connection.execute(
                        """
                        INSERT INTO research_topics
                            (report_id, position, topic, keyword, monthly_search_volume, volume_source,
                             trend_change, competition, opportunity_score, topic_json)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            row["id"],
                            position,
                            topic.get("topic", ""),
                            topic.get("keyword", ""),
                            topic.get("google_volume"),
                            topic.get("google_volume_source"),
                            topic.get("trend_change"),
                            (topic.get("competition") or {}).get("level"),
                            topic.get("opportunity_score"),
                            json.dumps(topic, ensure_ascii=False),
                        ),
                    )
                    keywords = [topic.get("keyword", ""), *topic.get("related_keywords", [])]
                    for keyword in dict.fromkeys(item for item in keywords if item):
                        connection.execute(
                            """
                            INSERT INTO research_keywords
                                (report_id, topic_position, keyword, monthly_search_volume, volume_source)
                            VALUES (?, ?, ?, ?, ?)
                            """,
                            (
                                row["id"],
                                position,
                                keyword,
                                topic.get("google_volume") if keyword == topic.get("keyword") else None,
                                topic.get("google_volume_source") if keyword == topic.get("keyword") else None,
                            ),
                        )
                    for video in topic.get("videos", []):
                        connection.execute(
                            """
                            INSERT INTO research_videos
                                (report_id, topic_position, video_id, title, video_url, channel_name,
                                 views, subscribers, uploaded_at, age_days, views_per_day, video_json)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                row["id"],
                                position,
                                video.get("video_id", ""),
                                video.get("title", ""),
                                video.get("url", ""),
                                video.get("channel_name"),
                                video.get("views"),
                                video.get("subscribers"),
                                video.get("published_at"),
                                video.get("age_days"),
                                video.get("views_per_day"),
                                json.dumps(video, ensure_ascii=False),
                            ),
                        )
            return True
        except (sqlite3.Error, KeyError, TypeError, ValueError) as exc:
            logger.exception("Could not save research report to SQLite")
            raise ResearchRepositoryError("Could not save this research report to local history.") from exc

    async def recent(self, user_id: int, limit: int = 5) -> list[dict[str, Any]]:
        try:
            with self._connection() as connection:
                rows = connection.execute(
                    """
                    SELECT id, niche, country, video_format, created_at
                    FROM research_reports
                    WHERE telegram_user_id = ?
                    ORDER BY created_at DESC
                    LIMIT ?
                    """,
                    (user_id, limit),
                ).fetchall()
            return [dict(row) for row in rows]
        except sqlite3.Error as exc:
            logger.exception("Could not read recent SQLite research history")
            raise ResearchRepositoryError("Could not read local research history.") from exc

    async def get(self, user_id: int, report_id: str) -> dict[str, Any] | None:
        try:
            with self._connection() as connection:
                row = connection.execute(
                    """
                    SELECT id, report_json
                    FROM research_reports
                    WHERE telegram_user_id = ? AND id = ?
                    LIMIT 1
                    """,
                    (user_id, report_id),
                ).fetchone()
            if row is None:
                return None
            return {"id": row["id"], "report": json.loads(row["report_json"])}
        except (sqlite3.Error, json.JSONDecodeError) as exc:
            logger.exception("Could not retrieve SQLite research report")
            raise ResearchRepositoryError("Could not retrieve local research report.") from exc

    async def search(self, user_id: int, query: str, limit: int = 10) -> list[dict[str, Any]]:
        pattern = f"%{query.strip()}%"
        try:
            with self._connection() as connection:
                rows = connection.execute(
                    """
                    SELECT DISTINCT r.id, r.niche, r.country, r.video_format, r.created_at
                    FROM research_reports AS r
                    LEFT JOIN research_topics AS t ON t.report_id = r.id
                    LEFT JOIN research_keywords AS k ON k.report_id = r.id
                    WHERE r.telegram_user_id = ?
                      AND (r.niche LIKE ? COLLATE NOCASE
                           OR t.topic LIKE ? COLLATE NOCASE
                           OR t.keyword LIKE ? COLLATE NOCASE
                           OR k.keyword LIKE ? COLLATE NOCASE)
                    ORDER BY r.created_at DESC
                    LIMIT ?
                    """,
                    (user_id, pattern, pattern, pattern, pattern, limit),
                ).fetchall()
            return [dict(row) for row in rows]
        except sqlite3.Error as exc:
            logger.exception("Could not search SQLite research history")
            raise ResearchRepositoryError("Could not search local research history.") from exc

    async def get_trends_cache(self, cache_key: str) -> dict[str, Any] | None:
        try:
            with self._connection() as connection:
                row = connection.execute(
                    """
                    SELECT payload_json
                    FROM google_trends_cache
                    WHERE cache_key = ? AND expires_at > ?
                    """,
                    (cache_key, int(datetime.now(timezone.utc).timestamp())),
                ).fetchone()
            return json.loads(row["payload_json"]) if row else None
        except (sqlite3.Error, json.JSONDecodeError) as exc:
            logger.exception("Could not read Google Trends cache from SQLite")
            raise ResearchRepositoryError("Could not read local Google Trends cache.") from exc

    async def set_trends_cache(
        self, cache_key: str, payload: dict[str, Any], expires_at: int
    ) -> None:
        try:
            with self._connection() as connection:
                connection.execute(
                    """
                    INSERT INTO google_trends_cache (cache_key, payload_json, expires_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(cache_key) DO UPDATE SET
                        payload_json = excluded.payload_json,
                        expires_at = excluded.expires_at,
                        cached_at = CURRENT_TIMESTAMP
                    """,
                    (cache_key, json.dumps(payload, ensure_ascii=False), expires_at),
                )
        except (sqlite3.Error, TypeError, ValueError) as exc:
            logger.exception("Could not save Google Trends cache to SQLite")
            raise ResearchRepositoryError("Could not save local Google Trends cache.") from exc

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.database_path, timeout=10)
        try:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()
