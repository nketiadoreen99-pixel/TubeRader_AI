from typing import Any


def analyze_competition(videos: list[dict[str, Any]], total_results: int | None) -> dict[str, Any]:
    count = total_results or len(videos)
    subscribers = sorted(v["subscribers"] for v in videos if v.get("subscribers") is not None)
    median_subscribers = subscribers[len(subscribers) // 2] if subscribers else None
    if count < 1000:
        level = "Very Low"
    elif count < 10_000:
        level = "Low"
    elif count < 100_000:
        level = "Medium"
    elif count < 1_000_000:
        level = "High"
    else:
        level = "Very High"
    basis = f"YouTube reports about {count:,} results"
    if median_subscribers is not None:
        basis += f"; median observed channel size is {median_subscribers:,} subscribers"
    if not subscribers:
        basis += "; subscriber data unavailable"
    return {
        "level": level,
        "result_count": count,
        "median_subscribers": median_subscribers,
        "reason": basis + ". Search-result counts are approximate and do not measure ranking difficulty directly.",
    }
