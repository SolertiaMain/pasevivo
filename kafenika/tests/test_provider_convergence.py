from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import time

import httpx
import pytest
from botocore.exceptions import ClientError

from app.google_wallet import GoogleWalletService, GoogleWalletError, retry_after_seconds
from test_coffee_rewards import CUSTOMER, anyio_backend, enroll, prototype


@pytest.mark.parametrize("status,retryable", [(408, True), (429, True), (503, True), (400, False), (403, False)])
@pytest.mark.anyio
async def test_google_errors_are_classified_without_body(prototype, monkeypatch, status, retryable):
    _, main = prototype
    service = GoogleWalletService(issuer_id="123", class_suffix="test", service_account={})
    monkeypatch.setattr(service, "_token", lambda: "fake-token")
    monkeypatch.setattr("app.google_wallet.httpx.request", lambda *a, **kw: httpx.Response(
        status, headers={"Retry-After": "120"}, text="private provider payload"))
    with pytest.raises(GoogleWalletError) as error:
        service._request("GET", "https://walletobjects.googleapis.com/test")
    assert "private" not in str(error.value)
    assert main.classify_wallet_error(error.value) == (f"provider_http_{status}", retryable, 120)


def test_google_create_conflict_converges_by_patch(monkeypatch):
    service = GoogleWalletService(issuer_id="123", class_suffix="test", service_account={})
    calls = []
    monkeypatch.setattr(service, "ensure_class", lambda c: None)
    monkeypatch.setattr(service, "save_url", lambda object_id: "https://pay.google.com/fake")
    def request(method, url, **kwargs):
        calls.append((method, kwargs))
        return SimpleNamespace(status_code={"GET": 404, "POST": 409, "PATCH": 200}[method])
    monkeypatch.setattr(service, "_request", request)
    service.provision(CUSTOMER)
    assert [c[0] for c in calls] == ["GET", "POST", "PATCH"]
    assert calls[1][1]["allow_conflict"]
    assert calls[2][1]["json"]["loyaltyPoints"]["balance"]["int"] == 4


def test_retry_after_http_date_and_invalid():
    from email.utils import format_datetime
    value = format_datetime(datetime.now(timezone.utc) + timedelta(minutes=2), usegmt=True)
    assert 118 <= retry_after_seconds(value) <= 120
    assert retry_after_seconds("invalid") == 0
    assert retry_after_seconds("-100") == 0


@pytest.mark.anyio
async def test_promotion_retry_keeps_audience_and_does_not_repeat_success(prototype, monkeypatch):
    client, main = prototype
    await enroll(client)
    epoch = int(time.time())
    calls = []
    monkeypatch.setattr(main, "refresh_apple_wallet", lambda c: calls.append(c["customer_number"]) or 1)
    monkeypatch.setattr(main, "refresh_google_wallet", lambda *a, **kw: True)
    main.promotions.create({"id": "fixed", "title": "Hola {nombre}", "body": "Ven por tu café",
        "discount": "10%", "status": "scheduled", "created_at": datetime.now(timezone.utc).isoformat(),
        "scheduled_for": datetime.now(timezone.utc).isoformat(), "ends_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
        "scheduled_epoch": epoch - 1, "ends_epoch": epoch + 3600, "recipient_numbers": ["001"]})
    main.execute_promotion("fixed")
    main.execute_promotion("fixed")
    assert calls == ["001"]
    assert main.promotions.get("fixed")["delivered_count"] == 1
    assert main.repo.get("001")["promotion_id"] == "fixed"
    before = main.repo.get("001")["stamps"]
    # Expiration races once with another customer write; retry uses a fresh CAS.
    campaign = main.promotions.get("fixed")
    main.promotions._save({**campaign, "ends_epoch": epoch - 1, "revision": campaign["revision"] + 1}, campaign["revision"])
    clear = main.repo.clear_promotion_atomic
    attempts = []
    def racing_clear(*args, **kwargs):
        attempts.append(1)
        if len(attempts) == 1:
            main.repo.items["001"]["updated_tag"] += 1
            raise ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "UpdateItem")
        return clear(*args, **kwargs)
    monkeypatch.setattr(main.repo, "clear_promotion_atomic", racing_clear)
    assert main.expire_promotion(main.promotions.get("fixed")) == 1
    assert "promotion_id" not in main.repo.get("001")
    assert main.repo.get("001")["stamps"] == before
    assert main.promotions.get("fixed")["status"] == "expired"
