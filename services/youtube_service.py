import asyncio
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from config import settings

logger = logging.getLogger(__name__)
API_ROOT = "https://www.googleapis.com/youtube/v3"


class YouTubeError(Exception):
    pass


class YouTubeQuotaError(YouTubeError):
    pass


class YouTubeService:
    def __init__(self) -> None:
        self.client = httpx.AsyncClient(timeout=25)
        self._semaphore = asyncio.Semaphore(4)

    async def close(self) -> None:
        await self.client.aclose()

    async def search(self, query: str, country: str, video_format: str, limit: int = 10) -> dict[str, Any]:
        if not settings.youtube_api_key:
            raise YouTubeError("YOUTUBE_API_KEY is not configured.")
        params: dict[str, Any] = {
            "part": "snippet",
            "type": "video",
            "q": query,
            "maxResults": min(50, max(1, limit)),
            "order": "viewCount",
            "publishedAfter": (datetime.now(timezone.utc) - timedelta(days=90)).isoformat(),
            "key": settings.youtube_api_key,
        }
        region_codes = {"United States": "US", "United Kingdom": "GB", "Canada": "CA", "Ghana": "GH"}
        region_code = region_codes.get(country, country if re.fullmatch(r"[A-Z]{2}", country) else None)
        if region_code:
            params["regionCode"] = region_code
        if video_format.startswith("YouTube Shorts"):
            params["videoDuration"] = "short"
        elif video_format == "Long-form":
            params["videoDuration"] = "long"
        return await self._request("search", params)

    async def enrich(self, results: list[dict[str, Any]]) -> list[dict[str, Any]]:
        ids = list(dict.fromkeys(item["video_id"] for item in results if item.get("video_id")))
        channel_ids = list(dict.fromkeys(item["channel_id"] for item in results if item.get("channel_id")))
        if not ids:
            return results
        video_batches = [ids[index:index + 50] for index in range(0, len(ids), 50)]
        channel_batches = [channel_ids[index:index + 50] for index in range(0, len(channel_ids), 50)]
        video_responses = await asyncio.gather(*[
            self._request("videos", {
                "part": "snippet,statistics,contentDetails",
                "id": ",".join(batch),
                "key": settings.youtube_api_key,
            })
            for batch in video_batches
        ])
        channel_responses = await asyncio.gather(*[
            self._request("channels", {
                "part": "statistics",
                "id": ",".join(batch),
                "key": settings.youtube_api_key,
            })
            for batch in channel_batches
        ]) if channel_batches else []
        video_by_id = {
            video["id"]: video
            for response in video_responses
            for video in response.get("items", [])
        }
        channel_by_id = {
            item["id"]: item
            for response in channel_responses
            for item in response.get("items", [])
        }
        now = datetime.now(timezone.utc)
        for item in results:
            video = video_by_id.get(item["video_id"], {})
            snippet = video.get("snippet", item.get("snippet", {}))
            stats = video.get("statistics", {})
            uploaded = _parse_datetime(snippet.get("publishedAt"))
            age_days = max(1, (now - uploaded).days) if uploaded else None
            views = _int_or_none(stats.get("viewCount"))
            duration_seconds = _duration_seconds(video.get("contentDetails", {}).get("duration"))
            channel = channel_by_id.get(item.get("channel_id"), {})
            subscribers = _int_or_none(channel.get("statistics", {}).get("subscriberCount"))
            item.update({
                "title": snippet.get("title", item.get("title", "")),
                "channel_name": snippet.get("channelTitle", item.get("channel_name", "Unknown")),
                "url": f"https://www.youtube.com/watch?v={item['video_id']}",
                "published_at": uploaded.isoformat() if uploaded else None,
                "age_days": age_days,
                "views": views,
                "views_per_day": round(views / age_days) if views is not None and age_days else None,
                "subscribers": subscribers,
                "view_subscriber_ratio": round(views / subscribers, 2) if views and subscribers else None,
                "duration_seconds": duration_seconds,
            })
        return results

    async def _request(self, endpoint: str, params: dict[str, Any]) -> dict[str, Any]:
        try:
            async with self._semaphore:
                response = await self.client.get(f"{API_ROOT}/{endpoint}", params=params)
            data = response.json()
            if response.status_code == 403:
                reason = " ".join(
                    error.get("reason", "") for error in data.get("error", {}).get("errors", [])
                ).casefold()
                if "quota" in reason:
                    raise YouTubeQuotaError("YouTube API quota is exhausted. Try again after quota reset.")
            if response.status_code >= 400:
                message = data.get("error", {}).get("message", response.reason_phrase)
                raise YouTubeError(f"YouTube API error: {message}")
            return data
        except httpx.TimeoutException as exc:
            raise YouTubeError("YouTube API request timed out.") from exc
        except httpx.HTTPError as exc:
            raise YouTubeError(f"YouTube API network error: {exc}") from exc


def parse_search_results(payload: dict[str, Any]) -> list[dict[str, Any]]:
    videos = []
    for row in payload.get("items", []):
        video_id = row.get("id", {}).get("videoId")
        if not video_id:
            continue
        snippet = row.get("snippet", {})
        videos.append({
            "video_id": video_id,
            "channel_id": snippet.get("channelId"),
            "title": snippet.get("title", ""),
            "channel_name": snippet.get("channelTitle", "Unknown"),
            "snippet": snippet,
            "url": f"https://www.youtube.com/watch?v={video_id}",
        })
    return videos


def _parse_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError:
        return None


def _int_or_none(value: Any) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _duration_seconds(value: str | None) -> int | None:
    if not value:
        return None
    match = re.fullmatch(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", value)
    if not match:
        return None
    hours, minutes, seconds = (int(part or 0) for part in match.groups())
    return hours * 3600 + minutes * 60 + seconds
