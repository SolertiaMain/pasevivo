from decimal import Decimal
import re

import boto3
import pytest
from moto import mock_aws
from botocore.exceptions import ClientError

from app.repository import ActivityRepository, CustomerRepository, EventCollisionError, PhoneAlreadyRegisteredError


def _tables():
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    customer = dynamodb.create_table(TableName="test-coffee-customers",
        KeySchema=[{"AttributeName": "id", "KeyType": "HASH"}],
        AttributeDefinitions=[{"AttributeName": "id", "AttributeType": "S"}], BillingMode="PAY_PER_REQUEST")
    activity = dynamodb.create_table(TableName="test-coffee-activity",
        KeySchema=[{"AttributeName": "event_id", "KeyType": "HASH"}],
        AttributeDefinitions=[{"AttributeName": "event_id", "AttributeType": "S"}], BillingMode="PAY_PER_REQUEST")
    return customer, activity


@pytest.fixture
def repositories(monkeypatch):
    with mock_aws():
        _tables()
        customer, activity = CustomerRepository(), ActivityRepository()
        for repository in (customer, activity):
            original = repository._client.transact_write_items
            def checked_transaction(*, TransactItems, _original=original, **kwargs):
                # Moto does not reject every unused DynamoDB placeholder.
                # Enforce the AWS expression contract before the emulator call.
                for operation in TransactItems:
                    request = next(iter(operation.values()))
                    expressions = ' '.join(request.get(key, '') for key in ('UpdateExpression', 'ConditionExpression'))
                    assert set(re.findall(r':[A-Za-z0-9_]+', expressions)) == set(request.get('ExpressionAttributeValues', {}))
                    assert set(re.findall(r'#[A-Za-z0-9_]+', expressions)) == set(request.get('ExpressionAttributeNames', {}))
                return _original(TransactItems=TransactItems, **kwargs)
            monkeypatch.setattr(repository._client, 'transact_write_items', checked_transaction)
        yield customer, activity


def _customer(repo):
    item = {"id": "001", "customer_number": "001", "generation_status": "ready", "status": "active",
            "name": "Ana", "phone": "8112345678", "phone_key": "8112345678", "email": "a@example.com",
            "updated_tag": Decimal(1), "stamps": Decimal(9), "rewards_available": Decimal(0),
            "birthday_rewards_available": Decimal(0), "lifetime_stamps": Decimal(9),
            "access_token": "access", "scan_token": "scan", "wallet_auth_token": "wallet",
            "api_base_url": "https://example.com", "created_at": "2026-01-01T00:00:00+00:00"}
    repo._table.put_item(Item=item)
    return repo.get("001")


def test_reward_transaction_writes_customer_ledger_and_job_once(repositories):
    repo, activity = repositories
    previous = _customer(repo)
    updated = repo.apply_reward_change_atomic(previous, stamps=0, rewards=1, lifetime_stamps=10,
                                              action="stamp", event_id="visit-1", activities=activity)
    assert int(updated["stamps"]) == 0 and int(updated["rewards_available"]) == 1
    assert activity.get("visit-1")["status"] == "completed"
    assert activity.get("job#visit-1")["status"] == "pending"
    replay = repo.apply_reward_change_atomic(previous, stamps=0, rewards=1, lifetime_stamps=10,
                                             action="stamp", event_id="visit-1", activities=activity)
    assert int(replay["rewards_available"]) == 1
    with pytest.raises(EventCollisionError):
        repo.apply_reward_change_atomic(previous, stamps=0, rewards=0, lifetime_stamps=9,
                                        action="redeem", event_id="visit-1", activities=activity)


def test_optimistic_concurrency_rejects_stale_second_event(repositories):
    repo, activity = repositories
    previous = _customer(repo)
    repo.apply_reward_change_atomic(previous, stamps=0, rewards=1, lifetime_stamps=10,
                                    action="stamp", event_id="visit-1", activities=activity)
    with pytest.raises(ClientError):
        repo.apply_reward_change_atomic(previous, stamps=8, rewards=0, lifetime_stamps=8,
                                        action="stamp", event_id="visit-2", activities=activity)
    assert activity.get("visit-2") is None


def test_phone_marker_move_is_transactional(repositories):
    repo, activity = repositories
    previous = _customer(repo)
    repo._table.put_item(Item={"id": "__phone__#8112345678", "record_type": "phone_unique",
                               "phone_key": "8112345678", "customer_number": "001"})
    updated = repo.edit_atomic(previous, {"phone": "8112345679"}, event_id="edit-1", activities=activity)
    assert updated["phone_key"] == "8112345679"
    assert repo.get("__phone__#8112345678") is None
    assert repo.get("__phone__#8112345679")["customer_number"] == "001"
    replay = repo.edit_atomic(previous, {"phone": "8112345679"}, event_id="edit-1", activities=activity)
    assert replay["updated_tag"] == updated["updated_tag"]


def test_phone_duplicate_rolls_back_and_wrong_marker_owner_is_rejected(repositories):
    repo, activity = repositories
    previous = _customer(repo)
    repo._table.put_item(Item={"id": "002", "customer_number": "002", "generation_status": "ready",
                               "status": "active", "updated_tag": Decimal(1), "phone": "8112345680",
                               "phone_key": "8112345680"})
    repo._table.put_item(Item={"id": "__phone__#8112345680", "record_type": "phone_unique",
                               "phone_key": "8112345680", "customer_number": "002"})
    with pytest.raises(PhoneAlreadyRegisteredError):
        repo.edit_atomic(previous, {"phone": "8112345680"}, event_id="edit-duplicate", activities=activity)
    assert repo.get("001")["phone_key"] == "8112345678"
    assert activity.get("edit-duplicate") is None

    repo._table.put_item(Item={"id": "__phone__#8112345678", "record_type": "phone_unique",
                               "phone_key": "8112345678", "customer_number": "002"})
    with pytest.raises(ClientError):
        repo.edit_atomic(previous, {"phone": "8112345679"}, event_id="edit-wrong-owner", activities=activity)
    assert repo.get("001")["phone_key"] == "8112345678"
    assert repo.get("__phone__#8112345679") is None


def test_legacy_customer_without_marker_can_move_phone(repositories):
    repo, activity = repositories
    previous = _customer(repo)
    updated = repo.edit_atomic(previous, {"phone": "8112345690"}, event_id="edit-legacy", activities=activity)
    assert updated["phone_key"] == "8112345690"
    assert repo.get("__phone__#8112345678") is None
    assert repo.get("__phone__#8112345690")["customer_number"] == "001"


def test_block_reactivate_and_birthday_redeem_are_atomic_and_idempotent(repositories):
    repo, activity = repositories
    previous = _customer(repo)
    blocked = repo.set_status_atomic(previous, "blocked", event_id="status-block", activities=activity,
                                      request_id="req-block")
    assert blocked["status"] == "blocked"
    assert activity.get("status-block")["action"] == "customer_blocked"
    reactivated = repo.set_status_atomic(blocked, "active", event_id="status-reactivate", activities=activity,
                                         request_id="req-reactivate")
    assert reactivated["status"] == "active"
    birthday = repo.grant_birthday_reward_atomic(reactivated, 2026, "birthday-2026", activity)
    assert int(birthday["birthday_rewards_available"]) == 1
    assert repo.grant_birthday_reward_atomic(birthday, 2026, "birthday-duplicate", activity) is None
    redeemed = repo.apply_reward_change_atomic(birthday, stamps=9, rewards=0, lifetime_stamps=9,
                                               birthday_rewards=0, action="redeem",
                                               event_id="birthday-redeem", activities=activity)
    assert int(redeemed["birthday_rewards_available"]) == 0
    assert int(redeemed["rewards_available"]) == 0


def test_stale_processing_releases_phone_marker_and_does_not_complete(repositories):
    repo, activity = repositories
    customer = _customer(repo)
    repo._table.update_item(Key={"id": "001"}, UpdateExpression="SET generation_status=:processing, created_at=:created",
                            ExpressionAttributeValues={":processing": "processing", ":created": "2020-01-01T00:00:00+00:00"})
    repo._table.put_item(Item={"id": "__phone__#8112345678", "record_type": "phone_unique",
                               "phone_key": "8112345678", "customer_number": "001"})
    assert repo.recover_stale_processing("001", stale_before="2021-01-01T00:00:00+00:00")
    assert repo.get("001")["generation_status"] == "failed"
    assert repo.get("__phone__#8112345678") is None
    assert not repo.recover_stale_processing("001", stale_before="2021-01-01T00:00:00+00:00")
