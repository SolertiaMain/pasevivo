from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any


def _parsed(value: object) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def audience(customers: list[dict[str, Any]], activity: list[dict[str, Any]],
             filters: dict[str, Any], *, now: datetime | None = None,
             purchase_records: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Apply all campaign filters together and include useful preview metrics."""
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    recent_days = int(filters.get("recent_days", 30))
    recent_cutoff = current - timedelta(days=recent_days)
    inactive_days = filters.get("inactive_days")
    inactive_cutoff = current - timedelta(days=int(inactive_days)) if inactive_days else None
    purchases: dict[str, list[datetime]] = {}
    visits: dict[str, list[datetime]] = {}
    ticket_customers: set[str] = set()
    for event in activity:
        if event.get("action") != "stamp" or event.get("status") != "completed" or event.get("purchase_id"):
            continue
        happened = _parsed(event.get("created_at"))
        if happened:
            number = str(event.get("customer_number", ""))
            purchases.setdefault(number, []).append(happened)
            visits.setdefault(number, []).append(happened)
    for receipt in purchase_records or []:
        number = str(receipt.get("customer_number", ""))
        ticket_customers.add(number)
        if receipt.get("status") != "active":
            continue
        happened = _parsed(receipt.get("business_date") or receipt.get("created_at"))
        if happened:
            visits.setdefault(number, []).append(happened)
            if receipt.get("qualifies"):
                purchases.setdefault(number, []).append(happened)

    favorite = str(filters.get("favorite_drink", "")).strip().casefold()
    matches: list[dict[str, Any]] = []
    for customer in customers:
        if customer.get("status", "active") != "active":
            continue
        number = str(customer.get("customer_number", ""))
        dates = purchases.get(number, [])
        if number in ticket_customers and not dates:
            continue
        recent = sum(day >= recent_cutoff for day in dates)
        last = max(dates) if dates else None
        last_visit = max(visits.get(number, []), default=None)
        if int(customer.get("stamps", 0)) < int(filters.get("min_stamps", 0)):
            continue
        if int(customer.get("visits_registered", customer.get("lifetime_stamps", 0))) < int(filters.get("min_lifetime_visits", 0)):
            continue
        if recent < int(filters.get("min_recent_purchases", 0)):
            continue
        if inactive_cutoff and last_visit and last_visit > inactive_cutoff:
            continue
        if favorite and str(customer.get("favorite_drink", "")).strip().casefold() != favorite:
            continue
        matches.append({
            **customer,
            "recent_purchases": recent,
            "last_purchase": last.isoformat() if last else None,
        })
    matches.sort(key=lambda item: int(item["customer_number"]))
    return matches


def personalized_text(template: str, customer: dict[str, Any], discount: str) -> str:
    first_name = str(customer.get("name", "Cliente")).strip().split()[0]
    return template.replace("{nombre}", first_name).replace("{descuento}", discount)
