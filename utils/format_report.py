from typing import Any


def format_report(report: dict[str, Any]) -> list[str]:
    niche = report["niche"]
    lines = [
        "TUBERADAR AI",
        f"NICHE: {niche.upper()}",
        f"Region: {report['country']} | Format: {report['video_format']}",
        f"Research date: {report['created_at'][:10]}",
        "",
    ]
    trends = report.get("google_trends", {})
    if trends:
        lines.extend(["GOOGLE TRENDS — NICHE SEARCH INTEREST"])
        periods = trends.get("interest_periods", {})
        for label, key in [
            ("Last 7 days", "7d"),
            ("Last 30 days", "30d"),
            ("Last 90 days", "90d"),
            ("Last 12 months", "12m"),
        ]:
            data = periods.get(key, {})
            interest = data.get("latest_interest")
            trend = data.get("direction", "unavailable").title()
            change = data.get("change_percent")
            detail = f"{interest}/100" if interest is not None else "Data unavailable"
            if change is not None:
                detail += f", {trend} ({change:+d}%)"
            elif interest is not None:
                detail += f", {trend}"
            lines.append(f"• {label}: {detail}")
        lines.extend(["", "🔥 RISING TOPICS"])
    else:
        lines.extend(["🔥 RISING TOPICS"])

    for index, topic in enumerate(report.get("topics", []), 1):
        interest = topic.get("google_trends_interest")
        interest_text = f"{interest}/100" if interest is not None else "Data unavailable"
        direction = topic.get("google_trends_direction", "unavailable").title()
        change = topic.get("trend_change")
        trend_text = f"{direction} ({change:+d}%)" if change is not None else direction
        comparison = topic.get("google_trends_comparison_keywords", [])
        comparison_note = (
            f"; compared with {len(comparison)} queries in the same request" if len(comparison) > 1 else ""
        )
        lines.extend([
            f"\n{index}. {topic['topic']} (keyword: {topic['keyword']})",
            f"   Google Trends interest: {interest_text} (relative 90-day index{comparison_note})",
            f"   Trend: {trend_text}",
            f"   Competition: {topic['competition']['level']} — {topic['competition']['reason']}",
            f"   Opportunity score: {topic['opportunity_score']}/100",
            f"   Score reasoning: {topic.get('score_reason', 'Calculated from available trend and YouTube signals.')}",
        ])
        volume = topic.get("google_volume")
        if isinstance(volume, int):
            source = topic.get("google_volume_source") or "Keyword provider"
            lines.append(f"   Google searches/month: {volume:,} ({source}; not YouTube volume)")
        else:
            lines.append("   YouTube monthly search volume: Data unavailable")
        if topic.get("related_keywords"):
            lines.append(f"   Related keywords: {', '.join(topic['related_keywords'])}")
        if topic.get("why_trending"):
            lines.append(f"   Research note: {topic['why_trending']}")
        if topic.get("viral_opportunity"):
            lines.append("   Potential breakout signal: one or more sampled videos outperform channel size or recency baselines.")
        videos = topic.get("videos", [])
        if videos:
            lines.append("   YouTube evidence:")
        for video in videos[:5]:
            uploaded = video.get("published_at")
            uploaded_text = uploaded[:10] if uploaded else "Unknown upload date"
            age = f"{video['age_days']} days old" if video.get("age_days") is not None else "age unknown"
            views = f"{video['views']:,}" if video.get("views") is not None else "views unavailable"
            subscribers = (
                f"{video['subscribers']:,} subscribers"
                if video.get("subscribers") is not None
                else "subscribers unavailable"
            )
            per_day = f"{video['views_per_day']:,} views/day" if video.get("views_per_day") is not None else ""
            breakout = " — potential breakout" if video.get("video_id") in topic.get("viral_video_ids", []) else ""
            lines.append(
                f"   • {video['title']}\n"
                f"     {views}; {subscribers}; {uploaded_text} ({age})"
                f"{'; ' + per_day if per_day else ''}{breakout}\n"
                f"     {video['url']}"
            )

    lines.extend(["", "📈 RELATED SEARCHES"])
    related_searches = report.get("related_searches", [])
    if not related_searches:
        lines.append("Data unavailable.")
    for index, item in enumerate(related_searches[:12], 1):
        value = item.get("formatted_value") or item.get("interest")
        suffix = f" — relative interest {value}" if value is not None else ""
        kind = "Rising" if item.get("kind") == "rising" else "Related"
        lines.append(f"{index}. {item['query']} ({kind}{suffix})")

    related_topics = report.get("related_topics", [])
    if related_topics:
        lines.extend(["", "RELATED GOOGLE TRENDS TOPICS"])
        for index, item in enumerate(related_topics[:8], 1):
            value = item.get("formatted_value") or item.get("interest")
            suffix = f" — relative interest {value}" if value is not None else ""
            kind = "Rising" if item.get("kind") == "rising" else "Related"
            lines.append(f"{index}. {item['query']} ({kind}{suffix})")

    lines.extend(["", "🚀 BEST YOUTUBE OPPORTUNITIES"])
    for index, item in enumerate(report.get("recommendations", [])[:10], 1):
        lines.append(f"{index}. {item['topic']} — {item['rationale']}")
    if report.get("keyword_groups"):
        lines.extend(["", "RELATED KEYWORD GROUPS"])
        for group in report["keyword_groups"]:
            lines.append(f"• {group['group']}: {', '.join(group['keywords'])}")
    lines.extend([
        "",
        "SCORING & DATA NOTES",
        "Google Trends values are relative Google Search interest indexes (0–100), not search volume. "
        "Topic indexes are normalized within each five-keyword comparison request; do not compare "
        "values from different batches as absolute demand. The score weights competition ease 25%, "
        "Trends momentum 25%, views/day 35%, and views/subscribers 15%; missing signals are omitted "
        "and remaining weights renormalized. Scores are heuristic prioritization, not ranking guarantees.",
    ])
    if report.get("google_trends", {}).get("notices"):
        lines.extend(["", "TRENDS COVERAGE"])
        lines.extend(f"• {notice}" for notice in report["google_trends"]["notices"])
    if report.get("warnings"):
        lines.extend(["", "DATA LIMITATIONS", *(f"• {warning}" for warning in report["warnings"])])
    return _split_lines(lines)


def _split_lines(lines: list[str], max_chars: int = 3900) -> list[str]:
    chunks: list[str] = []
    current = ""
    for line in lines:
        if len(line) > max_chars:
            line = line[:max_chars - 20] + " [line shortened]"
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
