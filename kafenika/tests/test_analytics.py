from datetime import datetime, timezone

from app.analytics import build_analytics


def test_analytics_uses_completed_stamps_and_business_calendar():
    now = datetime(2026, 9, 14, 1, 0, tzinfo=timezone.utc)  # Sep 13 in Monterrey
    customers = [
        {"customer_number": "001", "status": "active", "favorite_drink": "Flat white", "rewards_available": 2},
        {"customer_number": "002", "status": "blocked", "favorite_drink": "Flat white", "rewards_available": 1},
        {"customer_number": "003", "status": "active", "favorite_drink": "", "rewards_available": 0},
    ]
    activity = [
        {"customer_number": "001", "action": "stamp", "status": "completed", "created_at": "2026-09-13T06:30:00+00:00", "previous_rewards": 0, "new_rewards": 1},
        {"customer_number": "001", "action": "stamp", "status": "pending", "created_at": "2026-09-13T06:40:00+00:00"},
        {"customer_number": "002", "action": "stamp", "status": "completed", "created_at": "2026-09-01T12:00:00+00:00"},
        {"customer_number": "001", "action": "redeem", "status": "completed", "created_at": "2026-09-13T06:50:00+00:00"},
        {"customer_number": "001", "action": "birthday_reward", "status": "completed", "created_at": "2026-09-13T06:55:00+00:00"},
    ]
    result = build_analytics(customers, activity, [], timezone="America/Monterrey", now=now)
    assert result["customers"]["total"] == 3
    assert result["customers"]["new_today"] == 0
    assert result["customers"]["inactive"] == 0
    assert result["visits"] == {"today": 1, "last_7_days": 1, "last_30_days": 2}
    assert result["rewards"] == {"generated": 2, "stamp_generated": 1, "birthday_generated": 1, "redeemed": 1, "available": 3}
    assert result["favorite_drinks"] == {"Flat white": 2}


def test_campaign_delivery_rate_is_explicit_and_non_causal():
    result = build_analytics([], [], [{"id": "c1", "title": "Tarde", "status": "sent", "audience_count": 4,
                                      "google_count": 2, "apple_device_count": 1, "delivered_count": 1, "failed_count": 1}],
                            timezone="America/Monterrey", now=datetime.now(timezone.utc))
    assert result["campaigns"][0]["delivery_rate"] == 0.25
    assert result["campaigns"][0]["delivered"] == 1


def test_analytics_excludes_future_events_and_separates_never_purchased():
    now = datetime(2026, 3, 1, 5, 0, tzinfo=timezone.utc)  # Feb 28 local in Monterrey
    customers = [
        {"customer_number": "001", "status": "active", "created_at": "2026-02-01T12:00:00+00:00"},
        {"customer_number": "002", "status": "active", "created_at": "2026-03-01T06:00:00+00:00"},
        {"customer_number": "003", "status": "active", "created_at": "2026-02-28T06:00:00+00:00"},
        {"customer_number": "004", "status": "blocked", "created_at": "2026-02-28T06:00:00+00:00"},
    ]
    activity = [
        {"customer_number": "001", "action": "stamp", "status": "completed", "created_at": "2026-01-30T12:00:00+00:00", "previous_rewards": 0, "new_rewards": 0},
        {"customer_number": "003", "action": "stamp", "status": "completed", "created_at": "2026-03-01T06:00:00+00:00", "previous_rewards": 0, "new_rewards": 1},
        {"customer_number": "001", "action": "birthday_reward", "status": "completed", "created_at": "2026-03-02T00:00:00+00:00"},
    ]
    result = build_analytics(customers, activity, [], timezone="America/Monterrey", now=now, inactive_days=29)
    assert result["visits"]["today"] == 0
    assert result["rewards"]["generated"] == 0
    assert result["customers"]["never_purchased"] == 3
    assert result["customers"]["inactive"] == 1
    assert result["customers"]["new_today"] == 2
    assert result["customers"]["new_7_days"] == 2


def test_analytics_campaign_delivery_does_not_double_count_channels_and_favorites_are_deterministic():
    result = build_analytics(
        [{"customer_number": "2", "favorite_drink": "Latte"}, {"customer_number": "1", "favorite_drink": "Latte"},
         {"customer_number": "3", "favorite_drink": "Matcha"}], [],
        [{"id": "x", "audience_count": 2, "delivered_count": 1, "google_count": 2, "apple_device_count": 3}],
        timezone="America/Monterrey", now=datetime(2026, 1, 1, tzinfo=timezone.utc),
    )
    assert result["campaigns"][0]["delivered"] == 1
    assert result["favorite_drinks"] == {"Latte": 2, "Matcha": 1}
