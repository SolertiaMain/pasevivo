from datetime import datetime, timedelta, timezone
import time

import boto3
import pytest
from moto import mock_aws

from app.config import get_settings
from app.promotion_repository import LocalPromotions, PromotionRepository


@pytest.fixture(params=["local", "dynamodb"])
def campaigns(request):
    if request.param == "local":
        yield LocalPromotions()
    else:
        with mock_aws():
            boto3.client("dynamodb", region_name=get_settings().aws_region).create_table(
                TableName=get_settings().promotion_table_name,
                KeySchema=[{"AttributeName": "id", "KeyType": "HASH"}],
                AttributeDefinitions=[{"AttributeName": "id", "AttributeType": "S"}],
                BillingMode="PAY_PER_REQUEST",
            )
            yield PromotionRepository()


def seed(store, **fields):
    now = int(time.time())
    return store.create({"id": "campaign-1", "status": "scheduled", "scheduled_epoch": now - 10,
                         "ends_epoch": now + 1000, "created_at": datetime.now(timezone.utc).isoformat(),
                         **fields})


def test_duplicate_scheduler_has_only_one_lease(campaigns):
    seed(campaigns)
    assert campaigns.claim_campaign("campaign-1")
    assert campaigns.claim_campaign("campaign-1") is None
    assert campaigns.due(int(time.time())) == []


def test_stale_campaign_is_recovered_and_old_owner_fenced(campaigns):
    seed(campaigns)
    first = campaigns.claim_campaign("campaign-1")
    expired = {**first, "lease_until": int(time.time()) - 1, "revision": first["revision"] + 1}
    assert campaigns._save(expired, first["revision"])
    assert len(campaigns.due(int(time.time()))) == 1
    second = campaigns.claim_campaign("campaign-1")
    assert second["recovered_stale"]
    assert second["lease_owner"] != first["lease_owner"]
    assert not campaigns.finish_campaign(first, status="sent")
    assert campaigns.finish_campaign(second, status="sent")


def test_stale_delivery_and_success_are_distinct(campaigns):
    first = campaigns.claim_delivery("campaign-1", "001")
    assert first
    assert campaigns.claim_delivery("campaign-1", "001") is None
    expired = {**first, "lease_until": 1, "revision": first["revision"] + 1}
    assert campaigns._save(expired, first["revision"])
    second = campaigns.claim_delivery("campaign-1", "001")
    assert second["attempts"] == 2
    assert not campaigns.finish_delivery(first, status="sent")
    assert campaigns.finish_delivery(second, status="sent", google_sent=True)
    assert campaigns.claim_delivery("campaign-1", "001") is None
    assert campaigns.delivery("campaign-1", "001")["google_sent"]


def test_transient_delivery_can_retry_but_permanent_cannot(campaigns, monkeypatch):
    first = campaigns.claim_delivery("campaign-1", "001")
    assert campaigns.finish_delivery(first, status="retryable", error_code="wallet_pending")
    assert campaigns.claim_delivery("campaign-1", "001") is None
    current = int(time.time())
    monkeypatch.setattr("app.promotion_repository.time.time", lambda: current + 31)
    retry = campaigns.claim_delivery("campaign-1", "001")
    assert retry
    assert campaigns.finish_delivery(retry, status="failed", error_code="wallet_failed")
    assert campaigns.claim_delivery("campaign-1", "001") is None


def test_expired_scheduled_campaign_is_not_sent(campaigns):
    seed(campaigns, ends_epoch=int(time.time()) - 1)
    assert not campaigns.due(int(time.time()))
    assert campaigns.claim_campaign("campaign-1") is None
    assert len(campaigns.expiring(int(time.time()))) == 1
    claimed = campaigns.claim_campaign("campaign-1", expiry=True)
    assert campaigns.finish_campaign(claimed, status="expired")
    assert not campaigns.expiring(int(time.time()))


def test_campaign_recipient_snapshot_survives_retry(campaigns):
    seed(campaigns)
    claimed = campaigns.claim_campaign("campaign-1")
    claimed = campaigns.save_recipients(claimed, ["001", "002"])
    assert campaigns.finish_campaign(claimed, status="retryable")
    assert campaigns.get("campaign-1")["recipient_numbers"] == ["001", "002"]


def test_google_omits_expired_promotion():
    from app.google_wallet import GoogleWalletService
    from test_coffee_rewards import CUSTOMER
    service = GoogleWalletService(issuer_id="123", class_suffix="test", service_account={})
    payload = service.build_object(CUSTOMER | {"promotion_id": "old", "promotion_title": "Ended",
                                              "promotion_ends_at": (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()})
    assert all(i["id"] != "active_promotion" for i in payload["textModulesData"])


def test_repeated_preparation_failure_is_bounded(campaigns, monkeypatch):
    epoch = int(time.time())
    for attempt in range(8):
        monkeypatch.setattr("app.promotion_repository.time.time", lambda: epoch + attempt * 31)
        delivery = campaigns.claim_delivery("campaign-1", "001")
        assert delivery
        assert campaigns.finish_delivery(delivery, status="retryable", error_code="preparation_failed")
    assert campaigns.delivery("campaign-1", "001")["status"] == "failed"
    assert campaigns.claim_delivery("campaign-1", "001") is None


def test_waiting_for_outbox_does_not_exhaust_preparation_budget(campaigns, monkeypatch):
    epoch = int(time.time())
    for attempt in range(10):
        monkeypatch.setattr("app.promotion_repository.time.time", lambda: epoch + attempt * 31)
        delivery = campaigns.claim_delivery("campaign-1", "001")
        assert delivery
        assert campaigns.finish_delivery(delivery, status="retryable", error_code="wallet_pending")
    assert campaigns.delivery("campaign-1", "001")["status"] == "retryable"
