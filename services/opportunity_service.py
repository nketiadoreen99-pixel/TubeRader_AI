from typing import Any


def score_opportunity(
    videos: list[dict[str, Any]], trend_change: int | None, competition: dict[str, Any]
) -> dict[str, Any]:
    views_per_day = [v["views_per_day"] for v in videos if v.get("views_per_day") is not None]
    breakout_ratios = [
        min(10.0, v["view_subscriber_ratio"])
        for v in videos
        if v.get("view_subscriber_ratio") is not None
    ]
    traction = min(100, round(sum(views_per_day) / len(views_per_day) / 100)) if views_per_day else None
    breakout = min(100, round(sum(breakout_ratios) / len(breakout_ratios) * 10)) if breakout_ratios else None
    competition_points = {
        "Very Low": 100, "Low": 80, "Medium": 60, "High": 35, "Very High": 15,
    }[competition["level"]]

    components: list[tuple[int, int]] = [(competition_points, 25)]
    if trend_change is not None:
        components.append((max(0, min(100, 50 + trend_change // 2)), 25))
    if traction is not None:
        components.append((traction, 35))
    if breakout is not None:
        components.append((breakout, 15))
    score = round(sum(value * weight for value, weight in components) / sum(weight for _, weight in components))
    reasoning = [f"competition ease {competition_points}/100"]
    if trend_change is not None:
        reasoning.append(f"90-day Google Trends momentum {trend_change:+d}%")
    if traction is not None:
        reasoning.append(f"observed YouTube views/day signal {traction}/100")
    if breakout is not None:
        reasoning.append(f"views-to-subscribers signal {breakout}/100")
    viral_videos = [
        video["video_id"]
        for video in videos
        if (video.get("view_subscriber_ratio") or 0) >= 3
        or (
            video.get("subscribers") is not None
            and video["subscribers"] <= 10_000
            and (video.get("views") or 0) >= 10_000
        )
        or ((video.get("age_days") or 10_000) <= 14 and (video.get("views_per_day") or 0) >= 1_000)
    ]
    return {
        "score": score,
        "components": {
            "competition_ease": competition_points,
            "google_trends_change_percent": trend_change,
            "views_per_day_signal": traction,
            "views_to_subscribers_signal": breakout,
        },
        "reason": f"{score}/100 from " + ", ".join(reasoning) + ".",
        "viral_opportunity": bool(viral_videos),
        "viral_video_ids": viral_videos,
    }
