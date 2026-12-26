"""Pure analytics calculations for the staff dashboard.

The function in this module deliberately accepts plain dictionaries so it can
be used by both the DynamoDB and local adapters without coupling the UI to a
particular persistence implementation.
"""

from __future__ import annotations

from collections import Counter
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo


def _when(value: object, zone: ZoneInfo) -> datetime | None:
    try:
        result = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if result.tzinfo is None:
        result = result.replace(tzinfo=timezone.utc)
    return result.astimezone(zone)


def _number(value: object) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _window(now: datetime, days: int) -> tuple[date, date]:
    """Return inclusive calendar dates for today and the preceding days."""
    return now.date() - timedelta(days=days - 1), now.date()


def build_analytics(
    customers: list[dict[str, Any]],
    activity: list[dict[str, Any]],
    campaigns: list[dict[str, Any]],
    *,
    timezone: str,
    now: datetime | None = None,
    inactive_days: int = 30,
    purchase_records: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build stable, server-side dashboard metrics.

    Visit windows use business-local calendar dates and include today. A visit
    is an active ticket or a historical completed stamp; birthday rewards are counted separately
    from ordinary generated rewards. ``campaigns`` reports delivery rates and
    does not claim that campaigns caused visits or rewards.
    """
    zone = ZoneInfo(timezone)
    current = now or datetime.now(zone)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone_module.timezone.utc)
    current = current.astimezone(zone)
    valid_customers = [c for c in customers if c.get("generation_status", "ready") == "ready"]
    active = sum(c.get("status", "active") == "active" for c in valid_customers)
    blocked = sum(c.get("status") == "blocked" for c in valid_customers)

    visits: list[tuple[dict[str, Any], datetime]] = []
    last_visit: dict[str, datetime] = {}
    for item in activity:
        if item.get("action") != "stamp" or item.get("status") != "completed" or item.get("purchase_id"):
            continue
        happened = _when(item.get("created_at"), zone)
        if not happened or happened > current:
            continue
        visits.append((item, happened))
        number = str(item.get("customer_number", ""))
        if number and happened > last_visit.get(number, datetime.min.replace(tzinfo=zone)):
            last_visit[number] = happened
    for receipt in purchase_records or []:
        if receipt.get("status") != "active":
            continue
        try:
            happened = datetime.combine(date.fromisoformat(str(receipt["business_date"])), time.min, tzinfo=zone)
        except (KeyError, ValueError):
            continue
        if happened > current:
            continue
        visits.append((receipt, happened))
        number = str(receipt.get("customer_number", ""))
        if number and happened > last_visit.get(number, datetime.min.replace(tzinfo=zone)):
            last_visit[number] = happened

    def count_days(days: int) -> int:
        start, end = _window(current, days)
        return sum(start <= happened.date() <= end for _, happened in visits)

    today_visits = count_days(1)
    visits_7d = count_days(7)
    visits_30d = count_days(30)
    cutoff = current.date() - timedelta(days=max(1, inactive_days))
    inactive = sum(c.get("status", "active") == "active"
                   and str(c.get("customer_number", "")) in last_visit
                   and last_visit[str(c.get("customer_number", ""))].date() <= cutoff
                   for c in valid_customers)
    never_purchased = sum(str(c.get("customer_number", "")) not in last_visit for c in valid_customers)

    generated_stamps = sum(
        max(0, _number(item.get("new_rewards")) - _number(item.get("previous_rewards")))
        for item in activity if item.get("action") in {"stamp", "purchase_correction"}
        and item.get("status") == "completed"
        and (earned_at := _when(item.get("created_at"), zone)) is not None and earned_at <= current
    )
    generated_birthday = sum(1 for item in activity if item.get("action") == "birthday_reward"
                              and item.get("status") == "completed"
                              and (birthday_at := _when(item.get("created_at"), zone)) is not None
                              and birthday_at <= current)
    redeemed = sum(1 for item in activity if item.get("action") == "redeem"
                   and item.get("status") == "completed"
                   and (redeemed_at := _when(item.get("created_at"), zone)) is not None
                   and redeemed_at <= current)
    available = sum(_number(c.get("rewards_available")) for c in valid_customers)
    favorite = Counter(str(c.get("favorite_drink", "")).strip() for c in valid_customers
                       if str(c.get("favorite_drink", "")).strip())

    campaign_metrics = []
    for campaign in campaigns:
        audience = _number(campaign.get("audience_count"))
        delivered = _number(campaign.get("delivered_count"))
        campaign_metrics.append({
            "id": str(campaign.get("id", "")),
            "title": str(campaign.get("title", "")),
            "status": str(campaign.get("status", "")),
            "audience": audience,
            "delivered": delivered,
            "failed": _number(campaign.get("failed_count")),
            "delivery_rate": round(delivered / audience, 4) if audience else 0.0,
        })

    created_dates = [(created.date() if (created := _when(c.get("created_at"), zone)) and created <= current else None)
                     for c in valid_customers]
    return {
        "customers": {"total": len(valid_customers), "active": active, "blocked": blocked,
                       "inactive": inactive, "never_purchased": never_purchased,
                       "new_today": sum(day == current.date() for day in created_dates),
                       "new_7_days": sum(day is not None and _window(current, 7)[0] <= day <= current.date() for day in created_dates),
                       "new_30_days": sum(day is not None and _window(current, 30)[0] <= day <= current.date() for day in created_dates)},
        "visits": {"today": today_visits, "last_7_days": visits_7d, "last_30_days": visits_30d},
        "rewards": {"generated": generated_stamps + generated_birthday, "stamp_generated": generated_stamps,
                    "birthday_generated": generated_birthday,
                    "redeemed": redeemed, "available": available},
        "favorite_drinks": dict(sorted(favorite.items(), key=lambda pair: (-pair[1], pair[0]))),
        "campaigns": campaign_metrics,
        "campaign_delivery": campaign_metrics,
        "inactive_days": inactive_days,
        "as_of": current.isoformat(),
    }


# Avoid shadowing the keyword argument named ``timezone`` above.
import datetime as timezone_module
