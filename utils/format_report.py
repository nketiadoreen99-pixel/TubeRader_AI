"""
Telegram report formatter for TubeRadar AI.

Produces a clean, structured message in the format:

🔥 TUBERADAR AI
NICHE RESEARCH: <NICHE>

📊 TOP SEARCHED & TRENDING TOPICS
1. Topic Name
   Search Interest: 92/100
   Trend: 🔥 Rising
   Opportunity Score: 95/100
...

🎯 BEST TOPIC TO CREATE CONTENT ABOUT
...

🎥 YOUTUBE PERFORMANCE
...
"""

from typing import Any


# ── Trend direction → human label + emoji ────────────────────────────────────

_TREND_LABEL: dict[str, str] = {
    "rising": "🔥 Rising",
    "stable": "➡️ Consistent",
    "falling": "📉 Losing Interest",
    "unavailable": "❓ Unavailable",
}

# "Newly emerging" is set when: interest is low but direction is rising strongly
_RISING_THRESHOLD = 10   # change_percent above which something is considered rising
_EMERGING_LOW_INTEREST = 30  # interest below this + rising → "newly emerging"


def _trend_label(direction: str, change: int | None, interest: int | None) -> str:
    if direction == "rising":
        if interest is not None and interest < _EMERGING_LOW_INTEREST:
            return "🌱 Newly Emerging"
        if change is not None and change >= 50:
            return "🔥 Trending Upward"
        return "📈 Rising"
    if direction == "falling":
        return "📉 Losing Interest"
    if direction == "stable":
        return "➡️ Consistently Popular"
    return "❓ Unknown"


def format_report(report: dict[str, Any]) -> list[str]:
    niche = report["niche"]
    country = report.get("country", "Worldwide")
    created = report.get("created_at", "")[:10]
    topics = report.get("topics", [])

    lines: list[str] = []

    # ── Header ────────────────────────────────────────────────────────────────
    lines += [
        "🔥 TUBERADAR AI",
        f"NICHE RESEARCH: {niche.upper()}",
        f"Region: {country} | Format: {report.get('video_format', 'All videos')} | Date: {created}",
        "",
    ]

    # ── Niche-level Google Trends overview ───────────────────────────────────
    trends = report.get("google_trends", {})
    periods = trends.get("interest_periods", {})
    if periods:
        lines.append("📊 NICHE SEARCH INTEREST (Google Trends)")
        for label, key in [
            ("30 days", "30d"),
            ("90 days", "90d"),
            ("12 months", "12m"),
        ]:
            data = periods.get(key, {})
            interest = data.get("latest_interest")
            direction = data.get("direction", "unavailable")
            change = data.get("change_percent")
            if interest is not None:
                trend_str = _trend_label(direction, change, interest)
                change_str = f" ({change:+d}%)" if change is not None else ""
                lines.append(f"  • {label}: {interest}/100 — {trend_str}{change_str}")
            else:
                lines.append(f"  • {label}: Data unavailable")
        lines.append("")

    # ── Top searched & trending topics ───────────────────────────────────────
    lines.append("📊 TOP SEARCHED & TRENDING TOPICS")
    lines.append("")

    for index, topic in enumerate(topics, 1):
        interest = topic.get("google_trends_interest")
        direction = topic.get("google_trends_direction", "unavailable")
        change = topic.get("trend_change")
        score = topic.get("opportunity_score", 0)

        interest_str = f"{interest}/100" if interest is not None else "Data unavailable"
        trend_str = _trend_label(direction, change, interest)

        lines.append(f"{index}. {topic['topic']}")
        lines.append(f"   Search Interest: {interest_str}")
        lines.append(f"   Trend: {trend_str}")
        lines.append(f"   Opportunity Score: {score}/100")

        # Timeframe breakdown when multi-period data is available
        t30 = topic.get("google_trends_30d", {})
        t90 = topic.get("google_trends_90d", {})
        t12 = topic.get("google_trends_12m", {})
        if any(d.get("latest_interest") is not None for d in (t30, t90, t12)):
            parts = []
            if t30.get("latest_interest") is not None:
                parts.append(f"30d: {t30['latest_interest']}/100")
            if t90.get("latest_interest") is not None:
                parts.append(f"90d: {t90['latest_interest']}/100")
            if t12.get("latest_interest") is not None:
                parts.append(f"12m: {t12['latest_interest']}/100")
            if parts:
                lines.append(f"   Interest history: {' | '.join(parts)}")

        lines.append("")

    # ── Best topic recommendation ─────────────────────────────────────────────
    if topics:
        best = topics[0]
        lines.append("🎯 BEST TOPIC TO CREATE CONTENT ABOUT")
        lines.append("")
        lines.append(best["topic"])
        lines.append("")
        why = best.get("why_trending", "").strip()
        if why:
            lines.append("Why:")
            lines.append(why)
        else:
            # Build a brief automatic explanation
            interest = best.get("google_trends_interest")
            direction = best.get("google_trends_direction", "unavailable")
            score = best.get("opportunity_score", 0)
            n_videos = len(best.get("videos", []))
            reason_parts = []
            if interest is not None:
                reason_parts.append(f"search interest of {interest}/100")
            if direction and direction != "unavailable":
                reason_parts.append(f"{direction} search trend")
            if score:
                reason_parts.append(f"opportunity score of {score}/100")
            if n_videos:
                reason_parts.append(
                    f"{n_videos} relevant YouTube video{'s' if n_videos != 1 else ''} to study"
                )
            if reason_parts:
                lines.append("Why:")
                lines.append("Strong " + ", ".join(reason_parts[:2]) + ".")
                if len(reason_parts) > 2:
                    lines.append(f"There are {', '.join(reason_parts[2:])}.")
        lines.append("")

    # ── YouTube performance ───────────────────────────────────────────────────
    # Show top 3–5 videos from the top-ranked topics
    lines.append("🎥 YOUTUBE PERFORMANCE")
    lines.append("")
    video_count = 0
    for topic in topics[:5]:
        videos = topic.get("videos", [])[:3]
        if not videos:
            continue
        lines.append(f"▸ {topic['topic']}")
        for video in videos:
            uploaded = (video.get("published_at") or "")[:10] or "Unknown date"
            views = f"{video['views']:,}" if video.get("views") is not None else "Views unavailable"
            channel = video.get("channel_name", "Unknown channel")
            breakout = " ⚡" if video.get("video_id") in topic.get("viral_video_ids", []) else ""
            lines.append(f"  • {video['title']}{breakout}")
            lines.append(f"    {views} views | {channel} | {uploaded}")
            lines.append(f"    {video['url']}")
            video_count += 1
        lines.append("")
        if video_count >= 15:
            break

    # ── Rising searches ───────────────────────────────────────────────────────
    related_searches = report.get("related_searches", [])
    if related_searches:
        lines.append("🔍 RISING & RELATED SEARCHES (Google Trends)")
        for idx, item in enumerate(related_searches[:12], 1):
            value = item.get("formatted_value") or item.get("interest")
            suffix = f" — interest {value}" if value is not None else ""
            kind = "🔥 Rising" if item.get("kind") == "rising" else "Related"
            lines.append(f"  {idx}. {item['query']} ({kind}{suffix})")
        lines.append("")

    # ── Opportunities list ────────────────────────────────────────────────────
    recommendations = report.get("recommendations", [])
    if recommendations:
        lines.append("🚀 CONTENT OPPORTUNITIES")
        for idx, item in enumerate(recommendations[:10], 1):
            lines.append(f"  {idx}. {item['topic']}")
            lines.append(f"     {item['rationale']}")
        lines.append("")

    # ── Scoring notes ─────────────────────────────────────────────────────────
    lines += [
        "📌 DATA NOTES",
        "Google Trends values are relative search-interest indexes (0–100), not monthly search volumes. "
        "Opportunity scores weigh competition ease, Trends momentum, YouTube views/day, and "
        "views-to-subscribers ratio. Scores are heuristic guides, not ranking guarantees.",
    ]

    # Warnings
    if report.get("warnings"):
        lines.append("")
        lines.append("⚠️ DATA LIMITATIONS")
        for warning in report["warnings"]:
            lines.append(f"  • {warning}")

    return _split_messages(lines)


def _split_messages(lines: list[str], max_chars: int = 3900) -> list[str]:
    """
    Split lines into Telegram-safe message chunks (≤ max_chars each).
    Each chunk is a single string with newline separators.
    """
    chunks: list[str] = []
    current = ""
    for line in lines:
        if len(line) > max_chars:
            line = line[: max_chars - 20] + " [truncated]"
        candidate = f"{current}\n{line}" if current else line
        if len(candidate) > max_chars:
            if current:
                chunks.append(current)
            current = line
        else:
            current = candidate
    if current:
        chunks.append(current)
    return chunks
