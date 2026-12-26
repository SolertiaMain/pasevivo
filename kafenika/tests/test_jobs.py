from decimal import Decimal
import time

import boto3
import pytest
from moto import mock_aws

from app.repository import ActivityRepository


@pytest.fixture
def activity():
    with mock_aws():
        boto3.resource("dynamodb", region_name="us-east-1").create_table(
            TableName="test-coffee-activity",
            KeySchema=[{"AttributeName": "event_id", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "event_id", "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST")
        yield ActivityRepository()


def test_job_lease_checkpoint_and_retry_backoff(activity):
    activity.enqueue_wallet("001", "event-1", metadata={"stamps": 1})
    claimed = activity.claim_job("event-1", "owner-1", now_epoch=100)
    assert claimed and int(claimed["attempts"]) == 1
    assert activity.claim_job("event-1", "owner-2", now_epoch=101) is None
    assert activity.checkpoint_job("event-1", "owner-1", apple_completed=True, apple_devices=2)
    failed = activity.fail_job("event-1", "owner-1", error_code="provider_timeout", retryable=True,
                               retry_after=30, now_epoch=100)
    assert failed["status"] == "retryable" and int(failed["next_retry_at"]) == 130
    claimed_again = activity.claim_job("event-1", "owner-2", now_epoch=130)
    assert claimed_again and int(claimed_again["attempts"]) == 2
    activity.checkpoint_job("event-1", "owner-2", google_completed=True, google_sent=True)
    done = activity.complete_job("event-1", "owner-2")
    assert done["status"] == "completed" and done["apple_completed"] and done["google_completed"]


def test_stale_processing_job_can_be_reclaimed(activity):
    activity.enqueue_wallet("001", "event-2")
    assert activity.claim_job("event-2", "owner-1", now_epoch=100)
    reclaimed = activity.claim_job("event-2", "owner-2", now_epoch=100 + 180)
    assert reclaimed and reclaimed["owner"] == "owner-2"


def test_manual_retry_resets_failed_job(activity):
    activity.enqueue_wallet("001", "event-3")
    activity.claim_job("event-3", "owner", now_epoch=100)
    activity.fail_job("event-3", "owner", error_code="invalid_configuration", retryable=False, now_epoch=100)
    retried = activity.retry_job("event-3")
    assert retried["status"] == "pending" and int(retried["attempts"]) == 0
    audits = [item for item in activity._table.scan()["Items"]
              if item.get("record_type") == "audit" and item.get("action") == "retry_requested"]
    assert any(item.get("job_id") == "event-3" for item in audits)


def test_manual_retry_first_attempt_emits_retry_completed(activity):
    activity.enqueue_wallet("001", "event-manual-complete")
    activity.claim_job("event-manual-complete", "owner", now_epoch=100)
    activity.fail_job("event-manual-complete", "owner", error_code="provider_timeout",
                      retryable=False, now_epoch=100)
    retried = activity.retry_job("event-manual-complete")
    assert int(retried["attempts"]) == 0 and int(retried["manual_retry_count"]) == 1
    activity.claim_job("event-manual-complete", "owner-2", now_epoch=int(time.time()))
    activity.checkpoint_job("event-manual-complete", "owner-2", apple_completed=True, google_completed=True)
    assert activity.complete_job("event-manual-complete", "owner-2")["status"] == "completed"
    audits = [item for item in activity._table.scan()["Items"]
              if item.get("record_type") == "audit" and item.get("action") == "retry_completed"]
    assert any(item.get("job_id") == "event-manual-complete" for item in audits)


def test_completion_requires_both_channel_checkpoints_and_live_owner(activity):
    activity.enqueue_wallet("001", "event-fence")
    activity.claim_job("event-fence", "owner", now_epoch=100)
    activity.checkpoint_job("event-fence", "owner", apple_completed=True)
    assert activity.complete_job("event-fence", "owner") is None
    activity.checkpoint_job("event-fence", "owner", google_completed=True)
    assert activity.complete_job("event-fence", "owner")["status"] == "completed"

    activity.enqueue_wallet("001", "event-expired")
    activity.claim_job("event-expired", "owner", now_epoch=100)
    # Simulate a scheduler observing a lease after expiry.  Clearing the
    # injected test clock makes the repository use the current wall clock.
    activity._clock_hint = None
    assert activity.checkpoint_job("event-expired", "owner", apple_completed=True) is None
    assert activity.complete_job("event-expired", "owner") is None


def test_stale_reclaims_stop_at_max_attempts(activity):
    activity.enqueue_wallet("001", "event-max")
    for attempt in range(8):
        assert activity.claim_job("event-max", f"owner-{attempt}", now_epoch=100 + attempt * 180)
    assert activity.claim_job("event-max", "owner-final", now_epoch=100 + 8 * 180) is None
    assert activity.get("job#event-max")["status"] == "failed"
    assert activity.get("job#event-max")["last_error_code"] == "max_attempts_exceeded"


def test_zero_retry_after_keeps_exponential_backoff(activity):
    activity.enqueue_wallet("001", "event-backoff")
    activity.claim_job("event-backoff", "owner", now_epoch=100)
    failed = activity.fail_job("event-backoff", "owner", error_code="timeout",
                               retryable=True, retry_after=0, now_epoch=100)
    assert failed["status"] == "retryable"
    assert int(failed["next_retry_at"]) > 100


def test_local_activity_matches_checkpoint_and_stale_recovery_contract():
    from app.local import LocalActivities

    activity = LocalActivities()
    activity.enqueue_wallet("001", "local-event")
    assert activity.claim_job("local-event", "owner")
    assert activity.checkpoint_job("local-event", "owner", apple_completed=True)
    assert activity.complete_job("local-event", "owner") is None
    assert activity.checkpoint_job("local-event", "owner", google_completed=True)
    assert activity.complete_job("local-event", "owner")["status"] == "completed"

    activity.enqueue_wallet("001", "local-stale")
    job = activity.claim_job("local-stale", "owner")
    activity.jobs["job#local-stale"]["processing_started_at"] = 1
    assert any(item["job_id"] == "local-stale" for item in activity.list_jobs())
    assert activity.claim_job("local-stale", "recovery")
