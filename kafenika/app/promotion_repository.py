"""Recoverable campaign coordination; Wallet effects live in the durable outbox."""
from __future__ import annotations

import copy
import threading
import time
import uuid
from decimal import Decimal

import boto3
from botocore.exceptions import ClientError
from boto3.dynamodb.conditions import Key

from .config import get_settings
from .repository import now_iso

LEASE_SECONDS = 180  # Longer than the deployed Lambda's 120 second timeout.
MAX_PREPARATION_FAILURES = 8


class CampaignState:
    def create(self, campaign: dict) -> dict:
        item = {**campaign, "record_type": "campaign", "revision": 1}
        if not self._save(item, None):
            raise ValueError("Campaign already exists")
        return item

    def edit_scheduled(self, campaign_id: str, changes: dict) -> dict | None:
        item = self.get(campaign_id)
        if not item or item.get("record_type") != "campaign" or item.get("status") != "scheduled":
            return None
        if int(item.get("lease_until", 0)) > int(time.time()) or int(item.get("scheduled_epoch", 0)) <= int(time.time()):
            return None
        updated = {**item, **changes, "revision": int(item["revision"]) + 1}
        return updated if self._save(updated, item["revision"]) else None

    def list_campaigns(self) -> list[dict]:
        return sorted((i for i in self._all() if i.get("record_type") == "campaign"),
                      key=lambda i: i.get("created_at", ""), reverse=True)

    def scheduler_campaigns(self) -> list[dict]:
        return self.list_campaigns()

    def due(self, now_epoch: int) -> list[dict]:
        return [i for i in self.scheduler_campaigns()
                if i.get("status") in {"scheduled", "retryable", "processing"}
                and int(i.get("scheduled_epoch", 0)) <= now_epoch
                and int(i.get("next_retry_at", 0)) <= now_epoch
                and int(i.get("lease_until", 0)) <= now_epoch
                and int(i.get("ends_epoch", 0)) > now_epoch]

    def expiring(self, now_epoch: int) -> list[dict]:
        return [i for i in self.scheduler_campaigns() if i.get("status") != "expired"
                and int(i.get("ends_epoch", 0)) <= now_epoch
                and int(i.get("lease_until", 0)) <= now_epoch]

    def claim_campaign(self, campaign_id: str, *, expiry: bool = False) -> dict | None:
        item = self.get(campaign_id)
        now = int(time.time())
        if not item or int(item.get("lease_until", 0)) > now:
            return None
        if expiry:
            if item.get("status") == "expired" or int(item["ends_epoch"]) > now:
                return None
        elif (item.get("status") not in {"scheduled", "retryable", "processing"}
              or int(item.get("next_retry_at", 0)) > now
              or int(item["scheduled_epoch"]) > now or int(item["ends_epoch"]) <= now):
            return None
        updated = {**item, "status": "processing", "lease_owner": uuid.uuid4().hex,
                   "lease_until": now + LEASE_SECONDS, "started_at": now_iso(),
                   "attempts": int(item.get("attempts", 0)) + 1,
                   "recovered_stale": item.get("status") == "processing",
                   "revision": int(item.get("revision", 0)) + 1}
        return updated if self._save(updated, item.get("revision", 0)) else None

    def save_recipients(self, campaign: dict, numbers: list[str]) -> dict:
        # Snapshot once: retries use the exact audience originally selected.
        updated = {**campaign, "recipient_numbers": numbers,
                   "audience_count": len(numbers), "revision": int(campaign["revision"]) + 1}
        if not self._save(updated, campaign.get("revision")):
            raise RuntimeError("campaign_conflict")
        return updated

    def finish_campaign(self, campaign: dict, *, status: str, **counts) -> bool:
        current = self.get(campaign["id"])
        if not current or current.get("lease_owner") != campaign.get("lease_owner"):
            return False
        if int(current.get("lease_until", 0)) <= int(time.time()):
            return False
        updated = {**current, **counts, "status": status, "lease_until": 0,
                   "revision": int(current["revision"]) + 1,
                   "next_retry_at": int(time.time()) + 30 if status == "retryable" else 0}
        if status in {"sent", "partial"}:
            updated["sent_at"] = now_iso()
        if status == "expired":
            updated["expired_at"] = now_iso()
        return self._save(updated, current.get("revision"))

    @staticmethod
    def delivery_id(campaign_id: str, customer_number: str) -> str:
        return f"delivery#{campaign_id}#{customer_number}"

    def delivery(self, campaign_id: str, number: str) -> dict | None:
        return self.get(self.delivery_id(campaign_id, number))

    def claim_delivery(self, campaign_id: str, number: str) -> dict | None:
        item = self.delivery(campaign_id, number)
        now = int(time.time())
        if item and (item.get("status") in {"sent", "failed", "skipped"}
                     or int(item.get("lease_until", 0)) > now
                     or int(item.get("next_retry_at", 0)) > now):
            return None
        crash_count = int((item or {}).get("unacknowledged_attempts", 0))
        if item and item.get("status") == "processing" and crash_count >= MAX_PREPARATION_FAILURES:
            failed = {**item, "status": "failed", "error_code": "max_attempts_exceeded",
                      "lease_until": 0, "completed_at": now_iso(), "revision": int(item["revision"]) + 1}
            self._save(failed, item.get("revision", 0))
            return None
        updated = {**(item or {}), "id": self.delivery_id(campaign_id, number),
                   "record_type": "delivery", "campaign_id": campaign_id,
                   "customer_number": number, "status": "processing",
                   "created_at": (item or {}).get("created_at", now_iso()),
                   "lease_owner": uuid.uuid4().hex, "lease_until": now + LEASE_SECONDS,
                   "attempts": int((item or {}).get("attempts", 0)) + 1,
                   "unacknowledged_attempts": crash_count + 1,
                   "last_attempt_at": now_iso(), "revision": int((item or {}).get("revision", 0)) + 1}
        return updated if self._save(updated, item.get("revision", 0) if item else None) else None

    def finish_delivery(self, claimed: dict, *, status: str, google_sent: bool = False,
                        apple_devices: int = 0, error_code: str = "") -> bool:
        current = self.get(claimed["id"])
        if (not current or current.get("lease_owner") != claimed.get("lease_owner")
                or int(current.get("lease_until", 0)) <= int(time.time())):
            return False
        preparation_failures = int(current.get("preparation_failures", 0)) + int(error_code in {"customer_conflict", "preparation_failed"})
        if status == "retryable" and preparation_failures >= MAX_PREPARATION_FAILURES:
            status, error_code = "failed", "max_attempts_exceeded"
        updated = {**current, "status": status, "google_sent": google_sent,
                   "apple_devices": apple_devices,
                   "unacknowledged_attempts": 0, "preparation_failures": preparation_failures,
                   "error_code": error_code if error_code in {"wallet_pending", "wallet_failed", "customer_conflict", "customer_inactive", "preparation_failed", "max_attempts_exceeded"} else "",
                   "lease_until": 0, "next_retry_at": int(time.time()) + 30 if status == "retryable" else 0,
                   "revision": int(current["revision"]) + 1}
        if status in {"sent", "failed", "skipped"}:
            updated["completed_at"] = now_iso()
        return self._save(updated, current.get("revision"))

    def deliveries_for(self, campaign_id: str) -> list[dict]:
        return [i for i in self._all() if i.get("record_type") == "delivery"
                and i.get("campaign_id") == campaign_id]

    def delivery_customer_numbers(self, campaign_id: str) -> list[str]:
        return [str(i["customer_number"]) for i in self.deliveries_for(campaign_id)]


class PromotionRepository(CampaignState):
    def __init__(self) -> None:
        settings = get_settings()
        self._scheduler_indexes = settings.scheduler_indexes_enabled
        self._table = boto3.resource("dynamodb", region_name=settings.aws_region).Table(settings.promotion_table_name)

    def scheduler_campaigns(self) -> list[dict]:
        if not self._scheduler_indexes:
            return super().scheduler_campaigns()
        items = []
        args = {"IndexName": "ByCampaignType", "KeyConditionExpression": Key("record_type").eq("campaign")}
        while True:
            response = self._table.query(**args)
            items.extend(response.get("Items", []))
            if not response.get("LastEvaluatedKey"):
                return sorted(items, key=lambda item: item.get("created_at", ""), reverse=True)
            args["ExclusiveStartKey"] = response["LastEvaluatedKey"]

    def get(self, item_id: str) -> dict | None:
        return self._table.get_item(Key={"id": item_id}, ConsistentRead=True).get("Item")

    def _all(self) -> list[dict]:
        items, args = [], {"ConsistentRead": True}
        while True:
            response = self._table.scan(**args)
            items.extend(response.get("Items", []))
            if not response.get("LastEvaluatedKey"):
                return items
            args["ExclusiveStartKey"] = response["LastEvaluatedKey"]

    def _save(self, item: dict, previous_revision: int | None) -> bool:
        args = {"Item": item}
        if previous_revision is None:
            args["ConditionExpression"] = "attribute_not_exists(id)"
        elif previous_revision == 0:
            args["ConditionExpression"] = "attribute_exists(id) AND attribute_not_exists(revision)"
        else:
            args.update(ConditionExpression="revision=:previous",
                        ExpressionAttributeValues={":previous": Decimal(previous_revision)})
        try:
            self._table.put_item(**args)
            return True
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise


class LocalPromotions(CampaignState):
    def __init__(self) -> None:
        self.items: dict[str, dict] = {}
        self.deliveries: dict[tuple[str, str], dict] = {}
        self._lock = threading.RLock()

    def get(self, item_id: str) -> dict | None:
        with self._lock:
            return copy.deepcopy(self.items.get(item_id))

    def _all(self) -> list[dict]:
        with self._lock:
            return copy.deepcopy(list(self.items.values()))

    def _save(self, item: dict, previous_revision: int | None) -> bool:
        with self._lock:
            previous = self.items.get(item["id"])
            if previous_revision is None:
                if previous is not None:
                    return False
            elif not previous or previous.get("revision", 0) != previous_revision:
                return False
            self.items[item["id"]] = copy.deepcopy(item)
            if item.get("record_type") == "delivery":
                self.deliveries[item["campaign_id"], item["customer_number"]] = copy.deepcopy(item)
            return True
