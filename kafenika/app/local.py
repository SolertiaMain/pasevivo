from __future__ import annotations

import os
import threading
import time
import secrets
from decimal import Decimal
from urllib.parse import quote

if os.getenv("AWS_LAMBDA_FUNCTION_NAME") or os.getenv("CAFE_ENV", "").lower() in {"prod", "production"}:
    raise RuntimeError("Local preview must not run in production")

os.environ.setdefault("CUSTOMER_TABLE_NAME", "local-kafenika-customers")
os.environ.setdefault("REGISTRATION_TABLE_NAME", "local-kafenika-wallet-registrations")
os.environ.setdefault("ACTIVITY_TABLE_NAME", "local-kafenika-activity")
os.environ.setdefault("PROMOTION_TABLE_NAME", "local-kafenika-promotions")
os.environ.setdefault("BUCKET_NAME", "local-kafenika-rewards")
os.environ.setdefault("WALLET_SECRET_ARN", "pasevivo/kafenika/apple-wallet")
os.environ.setdefault("PUBLIC_BASE_URL", "http://127.0.0.1:8100")
os.environ.setdefault("AWS_REGION", "us-east-1")
os.environ.setdefault("AWS_EC2_METADATA_DISABLED", "true")
os.environ.setdefault("AWS_ACCESS_KEY_ID", "local")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "local")

from botocore.exceptions import ClientError
from fastapi.responses import Response

from . import main
from .repository import CustomerRepository, EventCollisionError, PhoneAlreadyRegisteredError, now_iso
from .promotion_repository import LocalPromotions

LOCAL_STAFF_KEY = main.settings.staff_api_key
LOCAL_SECRET = {"pass_type_identifier": "pass.com.example.kafenika",
                "team_identifier": "LOCALTEAM1", "organization_name": "Kafenika Coffee Rehab"}


class LocalRepository:
    def __init__(self) -> None:
        self.items: dict[str, dict] = {}; self.last_number = 0
        self.phone_owners: dict[str, str] = {}
        self._lock = threading.RLock()

    def get(self, number: str) -> dict | None:
        return self.items.get(number, {}).copy() or None

    def next_customer_number(self) -> str:
        return f"{self.last_number + 1:03d}"

    def list_customers(self) -> list[dict]:
        return [c.copy() for c in self.items.values() if c.get("generation_status") == "ready"]

    def reserve(self, **fields) -> dict:
        phone_key = str(fields["phone_key"])
        if phone_key in self.phone_owners:
            raise PhoneAlreadyRegisteredError
        self.last_number += 1; number = f"{self.last_number:03d}"
        item = {"id": number, "customer_number": number, **fields, "generation_status": "processing",
                "status": "active", "stamps": Decimal(0), "rewards_available": Decimal(0),
                "birthday_rewards_available": Decimal(0), "lifetime_stamps": Decimal(0),
                "updated_tag": Decimal(1), "created_at": now_iso()}
        self.items[number] = item; self.phone_owners[phone_key] = number
        return item.copy()

    def complete(self, number: str, pass_s3_key: str) -> dict:
        if self.items[number].get("generation_status") != "processing":
            raise ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "UpdateItem")
        self.items[number].update(generation_status="ready", pass_s3_key=pass_s3_key,
                                  issued_at=now_iso(), updated_at=now_iso())
        return self.items[number].copy()

    def apply_reward_change(self, previous: dict, *, stamps: int, rewards: int,
                            lifetime_stamps: int, action: str,
                            birthday_rewards: int = 0, access_token: str | None = None,
                            scan_token: str | None = None) -> dict:
        item = self.items.get(previous["customer_number"])
        if not item or item["updated_tag"] != previous["updated_tag"] or item["status"] != "active":
            raise ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "UpdateItem")
        item.update(stamps=Decimal(stamps), rewards_available=Decimal(rewards),
                    birthday_rewards_available=Decimal(birthday_rewards),
                    lifetime_stamps=Decimal(lifetime_stamps), last_activity=action,
                    updated_at=now_iso(), updated_tag=item["updated_tag"] + 1)
        if access_token is not None: item["access_token"] = access_token
        if scan_token is not None: item["scan_token"] = scan_token
        return item.copy()

    def regenerate_pass_access(self, previous: dict, *, access_token: str) -> dict:
        item = self.items.get(previous["customer_number"])
        if not item or item["updated_tag"] != previous["updated_tag"]:
            raise ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "UpdateItem")
        item.update(access_token=access_token, updated_at=now_iso(),
                    updated_tag=item["updated_tag"] + 1)
        return item.copy()

    def set_promotion(self, previous: dict, promotion: dict) -> dict:
        item = self.items.get(previous["customer_number"])
        if not item or item["updated_tag"] != previous["updated_tag"]:
            raise ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "UpdateItem")
        item.update(
            promotion_id=promotion["id"], promotion_title=promotion["title"],
            promotion_body=promotion["body"], promotion_discount=promotion["discount"],
            promotion_starts_at=promotion["scheduled_for"], promotion_ends_at=promotion["ends_at"],
            updated_at=now_iso(), updated_tag=item["updated_tag"] + 1,
        )
        return item.copy()

    def clear_promotion(self, previous: dict, promotion_id: str) -> dict | None:
        item = self.items.get(previous["customer_number"])
        if (not item or item["updated_tag"] != previous["updated_tag"]
                or item.get("promotion_id") != promotion_id):
            return None
        for field in ("promotion_id", "promotion_title", "promotion_body", "promotion_discount",
                      "promotion_starts_at", "promotion_ends_at"):
            item.pop(field, None)
        item.update(updated_at=now_iso(), updated_tag=item["updated_tag"] + 1)
        return item.copy()
    def consume_pass_access(self, previous: dict) -> dict:
        item = self.items.get(previous["customer_number"])
        if (not item or item["updated_tag"] != previous["updated_tag"]
                or item.get("access_token") != previous.get("access_token")
                or not item.get("access_token")):
            raise ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "UpdateItem")
        item.update(access_token="", access_consumed_at=now_iso(), updated_at=now_iso(),
                    updated_tag=item["updated_tag"] + 1)
        return item.copy()

    def grant_birthday_reward(self, previous: dict, year: int) -> dict | None:
        item = self.items.get(previous["customer_number"])
        if (not item or item["updated_tag"] != previous["updated_tag"] or item["status"] != "active"
                or int(item.get("last_birthday_reward_year", 0)) == year):
            return None
        item.update(
            rewards_available=Decimal(int(item.get("rewards_available", 0)) + 1),
            birthday_rewards_available=Decimal(int(item.get("birthday_rewards_available", 0)) + 1),
            last_birthday_reward_year=Decimal(year), last_activity="birthday_reward",
            updated_at=now_iso(), updated_tag=item["updated_tag"] + 1,
        )
        return item.copy()

    def edit(self, previous: dict, fields: dict[str, str]) -> dict:
        self.items[previous["customer_number"]].update(fields)
        return self.items[previous["customer_number"]].copy()

    def commit_change(self, previous: dict, *, fields: dict, event_id: str, action: str,
                      activities, require_active: bool = False, remove_fields: tuple[str, ...] = (),
                      audit_fields: dict | None = None, **_kwargs) -> dict:
        with self._lock:
            existing = activities.get(event_id)
            if existing:
                if (existing.get("customer_number") != previous["customer_number"]
                        or existing.get("action") != action):
                    raise ValueError(event_id)
                return self.get(previous["customer_number"]) or previous
            item = self.items.get(previous["customer_number"])
            if (not item or item.get("generation_status") != "ready"
                    or item.get("updated_tag") != previous.get("updated_tag")
                    or (require_active and item.get("status") != "active")):
                raise ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "UpdateItem")
            item.update(fields, updated_at=now_iso(), updated_tag=item["updated_tag"] + 1)
            for field in remove_fields:
                item.pop(field, None)
            activities.record_atomic(event_id, str(item["customer_number"]), action, previous, item,
                                     audit_fields=audit_fields)
            activities.enqueue_wallet(str(item["customer_number"]), event_id, action,
                                      metadata={"previous_stamps": int(previous.get("stamps", 0)),
                                                "previous_rewards": int(previous.get("rewards_available", 0)),
                                                "stamps": int(item.get("stamps", 0)),
                                                "rewards": int(item.get("rewards_available", 0))})
            return item.copy()

    def commit_purchase(self, previous: dict, *, purchase: dict, prior_purchase: dict | None,
                        fields: dict, event_id: str, action: str, activities,
                        audit_fields: dict, wallet_job: bool) -> dict:
        """Local equivalent of the DynamoDB purchase transaction."""
        with self._lock, activities._lock:
            customer_number = str(previous["customer_number"])
            purchase_id = str(purchase.get("event_id", ""))
            if not purchase_id or str(purchase.get("customer_number", customer_number)) != customer_number:
                raise EventCollisionError(event_id)
            revision = int(prior_purchase.get("revision", 0)) + 1 if prior_purchase else 1
            if int(purchase.get("revision", revision)) != revision:
                raise ValueError("invalid purchase revision")
            operation = activities.get(event_id)
            if operation:
                if (operation.get("record_type") != "ledger"
                        or str(operation.get("customer_number")) != customer_number
                        or str(operation.get("purchase_event_id", "")) != purchase_id
                        or (audit_fields.get("request_hash") is not None
                            and operation.get("request_hash") != audit_fields["request_hash"])):
                    raise EventCollisionError(event_id)
                return self.get(customer_number) or previous
            existing = activities.get(purchase_id)
            if existing and (existing.get("record_type") != "purchase"
                             or str(existing.get("customer_number")) != customer_number):
                raise EventCollisionError(purchase_id)
            if ((prior_purchase is None and existing is not None)
                    or (prior_purchase is not None and (not existing or int(existing.get("revision", 0)) != int(prior_purchase.get("revision", 0))))):
                raise ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "PutItem")
            item = self.items.get(customer_number)
            require_active = prior_purchase is None
            if (not item or item.get("generation_status") != "ready"
                    or item.get("updated_tag") != previous.get("updated_tag")
                    or (require_active and item.get("status") != "active")):
                raise ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "UpdateItem")
            stored = dict(purchase)
            stored.update(event_id=purchase_id, record_type="purchase", customer_number=customer_number,
                          revision=revision, status=stored.get("status", "active"),
                          created_at=(prior_purchase or {}).get("created_at", now_iso()), updated_at=now_iso())
            if prior_purchase:
                stored["ticket"] = prior_purchase.get("ticket", stored.get("ticket", ""))
            else:
                next_counter = activities.purchase_counter + 1
                stored["ticket"] = f"KC-T{next_counter:06d}"
            stored_audit = dict(audit_fields or {})
            if "purchase_after" in stored_audit:
                stored_audit["purchase_after"] = dict(stored)
            before = {"stamps": int(item.get("stamps", 0)), "rewards": int(item.get("rewards_available", 0)),
                      "birthday_rewards": int(item.get("birthday_rewards_available", 0))}
            item.update(fields, updated_at=now_iso(), updated_tag=item["updated_tag"] + 1)
            after = {"stamps": int(item.get("stamps", 0)), "rewards": int(item.get("rewards_available", 0)),
                     "birthday_rewards": int(item.get("birthday_rewards_available", 0))}
            activities.purchases[purchase_id] = stored
            ledger = activities.build_ledger_item(event_id, customer_number, action,
                                                  before=before, after=after)
            ledger["purchase_event_id"] = purchase_id
            ledger["purchase_revision"] = revision
            ledger.update(stored_audit)
            activities.events[ledger["event_id"]] = ledger
            if wallet_job:
                if prior_purchase:
                    activities.jobs[f"job#{event_id}"] = activities.build_job_item(event_id, customer_number, action)
                else:
                    activities.enqueue_wallet(customer_number, event_id, action)
            if not prior_purchase:
                activities.purchase_counter = next_counter
            return item.copy()

    def apply_reward_change_atomic(self, previous: dict, *, stamps: int, rewards: int,
                                   lifetime_stamps: int, action: str, birthday_rewards: int = 0,
                                   event_id: str, activities) -> dict:
        return self.commit_change(previous, fields={"stamps": Decimal(stamps), "rewards_available": Decimal(rewards),
                                                     "lifetime_stamps": Decimal(lifetime_stamps),
                                                     "birthday_rewards_available": Decimal(birthday_rewards),
                                                     "last_activity": action}, event_id=event_id, action=action,
                                  activities=activities, require_active=True)

    def grant_birthday_reward_atomic(self, previous: dict, year: int, event_id: str, activities) -> dict | None:
        if int(previous.get("last_birthday_reward_year", 0)) == year:
            return None
        return self.commit_change(previous, fields={"rewards_available": Decimal(int(previous.get("rewards_available", 0)) + 1),
                                                     "birthday_rewards_available": Decimal(int(previous.get("birthday_rewards_available", 0)) + 1),
                                                     "last_birthday_reward_year": Decimal(year),
                                                     "last_activity": "birthday_reward"}, event_id=event_id,
                                  action="birthday_reward", activities=activities, require_active=True)

    def set_promotion_atomic(self, previous: dict, promotion: dict, *, event_id: str, activities) -> dict:
        return self.commit_change(previous, fields={"promotion_id": promotion["id"],
                                                     "promotion_title": promotion["title"],
                                                     "promotion_body": promotion["body"],
                                                     "promotion_discount": promotion["discount"],
                                                     "promotion_starts_at": promotion["scheduled_for"],
                                                     "promotion_ends_at": promotion["ends_at"]},
                                  event_id=event_id, action="promotion_set", activities=activities,
                                  require_active=True,
                                  audit_fields={"campaign_id": str(promotion["id"])})

    def clear_promotion_atomic(self, previous: dict, promotion_id: str, *, event_id: str, activities) -> dict | None:
        """Clear only the campaign observed by this expiry attempt in one CAS."""
        if str(previous.get("promotion_id", "")) != str(promotion_id):
            return None
        return self.commit_change(
            previous, fields={}, remove_fields=("promotion_id", "promotion_title", "promotion_body",
                                                 "promotion_discount", "promotion_starts_at", "promotion_ends_at"),
            event_id=event_id, action="promotion_clear", activities=activities,
            audit_fields={"campaign_id": str(promotion_id)})

    def apply_reward_transaction(self, previous: dict, *, event_id: str, action: str,
                                 stamps: int, rewards: int, lifetime_stamps: int,
                                 birthday_rewards: int = 0, birthday_year: int | None = None,
                                 activities) -> tuple[dict | None, bool]:
        if birthday_year is not None or action == "birthday_reward":
            if int(previous.get("last_birthday_reward_year", 0)) == (birthday_year or 0):
                return None, False
            fields = {"rewards_available": Decimal(int(previous.get("rewards_available", 0)) + 1),
                      "birthday_rewards_available": Decimal(int(previous.get("birthday_rewards_available", 0)) + 1),
                      "last_birthday_reward_year": Decimal(birthday_year or time.gmtime().tm_year),
                      "last_activity": "birthday_reward"}
            return self.commit_change(previous, fields=fields, event_id=event_id, action="birthday_reward",
                                      activities=activities, require_active=True), True
        updated = self.commit_change(previous, fields={"stamps": Decimal(stamps),
                                                        "rewards_available": Decimal(rewards),
                                                        "lifetime_stamps": Decimal(lifetime_stamps),
                                                        "birthday_rewards_available": Decimal(birthday_rewards),
                                                        "last_activity": action}, event_id=event_id,
                                     action=action, activities=activities, require_active=True)
        return updated, True

    def edit_atomic(self, previous: dict, fields: dict[str, str], *, event_id: str, activities, request_id: str = "") -> dict:
        from .membership import normalized_phone
        from .repository import EventCollisionError, EventAlreadyPendingError
        with self._lock:
            existing = activities.get(event_id)
            if existing:
                if existing.get("customer_number") != previous["customer_number"] or existing.get("action") != "customer_profile_updated":
                    raise EventCollisionError(event_id)
                if existing.get("status") != "completed":
                    raise EventAlreadyPendingError(event_id)
                return self.get(previous["customer_number"])
            current = self.get(previous["customer_number"])
            if not current or current.get("updated_tag") != previous.get("updated_tag"):
                raise ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "UpdateItem")
            clean = dict(fields)
            changed_fields = sorted(key for key, value in fields.items() if previous.get(key) != value)
            old = str(previous.get("phone_key") or normalized_phone(str(previous.get("phone", ""))))
            new = normalized_phone(clean["phone"]) if "phone" in clean else old
            if new != old:
                if self.phone_owners.get(old, previous["customer_number"]) != previous["customer_number"]:
                    raise ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "UpdateItem")
                if new in self.phone_owners or any(number != previous["customer_number"]
                    and item.get("generation_status") in {"ready", "processing"}
                    and normalized_phone(str(item.get("phone", ""))) == new
                    for number, item in self.items.items()):
                    raise PhoneAlreadyRegisteredError
            if "phone" in clean:
                clean["phone_key"] = new
            result = self.commit_change(previous, fields=clean, event_id=event_id, action="customer_profile_updated",
                                        activities=activities, audit_fields={"changed_fields": changed_fields,
                                            "request_id": request_id, "actor_type": "staff"})
            if new != old:
                self.phone_owners.pop(old, None)
                self.phone_owners[new] = previous["customer_number"]
            return result

    def set_status_atomic(self, previous: dict, status: str, *, event_id: str, activities, request_id: str = "") -> dict:
        action = "customer_blocked" if status == "blocked" else "customer_reactivated"
        return self.commit_change(previous, fields={"status": status}, event_id=event_id, action=action,
                                  activities=activities, audit_fields={"changed_fields": ["status"],
                                                                        "request_id": request_id,
                                                                        "actor_type": "staff"})

    def regenerate_pass_access_atomic(self, previous: dict, *, access_token: str, event_id: str, activities, request_id: str = "") -> dict:
        return self.commit_change(previous, fields={"access_token": access_token}, event_id=event_id,
                                  action="regenerate_pass_access", activities=activities,
                                  audit_fields={"request_id": request_id, "actor_type": "staff"})

    def list_stale_processing(self, *, stale_before: str, limit: int = 20) -> list[dict]:
        return [item.copy() for item in self.items.values()
                if item.get("generation_status") == "processing" and str(item.get("created_at", "")) <= stale_before][:limit]

    def recover_stale_processing(self, number: str, *, stale_before: str) -> bool:
        item = self.items.get(number)
        if not item or item.get("generation_status") != "processing" or str(item.get("created_at", "")) > stale_before:
            return False
        item["generation_status"] = "failed"; item["failed_at"] = now_iso()
        phone_key = str(item.get("phone_key", ""))
        if self.phone_owners.get(phone_key) == number:
            self.phone_owners.pop(phone_key)
        return True

    def mark_failed(self, number: str) -> None:
        self.items[number]["generation_status"] = "failed"
        phone_key = str(self.items[number].get("phone_key", ""))
        if self.phone_owners.get(phone_key) == number:
            self.phone_owners.pop(phone_key)


class LocalActivities:
    def __init__(self) -> None:
        self.events: dict[str, dict] = {}; self.jobs: dict[str, dict] = {}; self.purchases: dict[str, dict] = {}
        self.purchase_counter = 0
        self.leases: dict[str, tuple[str, int]] = {}; self._lock = threading.RLock()
    def get(self, event_id: str) -> dict | None:
        return (self.purchases.get(event_id) or self.events.get(event_id) or self.jobs.get(event_id) or self.jobs.get(f"job#{event_id}"))
    def list_purchases(self, customer_number: str | None = None) -> list[dict]:
        items = [item.copy() for item in self.purchases.values()
                 if customer_number is None or str(item.get("customer_number")) == str(customer_number)]
        return sorted(items, key=lambda item: str(item.get("updated_at", item.get("created_at", ""))), reverse=True)
    def purchase_history(self, purchase_id: str) -> list[dict]:
        return [item.copy() for item in self.events.values() if item.get("purchase_id") == purchase_id]
    def claim(self, event_id: str, customer_number: str, action: str) -> bool:
        if event_id in self.events: return False
        self.events[event_id] = {"event_id": event_id, "customer_number": customer_number,
                                 "action": action, "status": "pending", "created_at": now_iso()}
        return True
    def build_job_item(self, event_id, customer_number, action, *, job_type="wallet_refresh", metadata=None):
        return {"event_id": f"job#{event_id}", "job_id": event_id, "record_type": "wallet_job",
                "customer_number": customer_number, "action": action, "job_type": job_type,
                "status": "pending", "attempts": 0, "next_retry_at": 0,
                "apple_completed": False, "google_completed": False, **(metadata or {})}
    def build_ledger_item(self, event_id, customer_number, action, *, before, after):
        return {"event_id": event_id, "record_type": "ledger", "customer_number": customer_number,
                "action": action, "status": "completed", "created_at": now_iso(),
                "previous_stamps": before.get("stamps", 0), "new_stamps": after.get("stamps", 0),
                "previous_rewards": before.get("rewards", 0), "new_rewards": after.get("rewards", 0)}
    def record_atomic(self, event_id, customer_number, action, previous, updated, *, audit_fields=None):
        self.events[event_id] = self.build_ledger_item(event_id, customer_number, action,
                                                        before={"stamps": int(previous.get("stamps", 0)), "rewards": int(previous.get("rewards_available", 0))},
                                                        after={"stamps": int(updated.get("stamps", 0)), "rewards": int(updated.get("rewards_available", 0))})
        self.events[event_id].update(audit_fields or {}, completed_at=now_iso())
    def enqueue_wallet(self, customer_number, event_id, action="wallet_refresh", metadata=None):
        key = f"job#{event_id}"
        self.jobs.setdefault(key, self.build_job_item(event_id, customer_number, action, metadata=metadata))
        return self.jobs[key].copy()
    def list_jobs(self, *, now_epoch=None, limit=100):
        now = int(now_epoch if now_epoch is not None else time.time())
        jobs = [job.copy() for job in self.jobs.values()
                if ((job.get("status") in {"pending", "retryable"}
                     and int(job.get("next_retry_at", 0)) <= now)
                    or (job.get("status") == "processing"
                        and int(job.get("processing_started_at", 0)) <= now - 180))]
        return jobs[:max(1, min(int(limit), 500))]
    def claim_job(self, job_id, owner=None, *, now_epoch=None, lease_seconds=180):
        job = self.jobs.get(f"job#{job_id}") or self.jobs.get(job_id)
        now = int(now_epoch if now_epoch is not None else time.time())
        if not job: return None
        stale = job.get("status") == "processing" and int(job.get("processing_started_at", 0)) <= now - lease_seconds
        if job.get("status") == "processing" and not stale: return None
        if job.get("status") not in {"pending", "retryable", "processing"}: return None
        attempts = int(job.get("attempts", 0))
        if job.get("status") in {"pending", "retryable"} and attempts >= 8:
            job.update(status="failed", last_error_code="max_attempts_exceeded", failed_at=now_iso())
            self.audit("retry_failed", str(job.get("customer_number", "")),
                       {"job_id": job_id, "attempts": attempts, "error_code": "max_attempts_exceeded"})
            return None
        if stale and attempts >= 8:
            job.update(status="failed", last_error_code="max_attempts_exceeded", failed_at=now_iso())
            self.audit("retry_failed", str(job.get("customer_number", "")),
                       {"job_id": job_id, "attempts": attempts, "error_code": "max_attempts_exceeded"})
            return None
        job.update(status="processing", owner=owner or secrets.token_urlsafe(8), processing_started_at=now,
                   attempts=attempts + 1)
        if stale:
            self.audit("stale_recovered", str(job.get("customer_number", "")),
                       {"job_id": job_id, "attempts": attempts + 1, "stale": True})
        return job.copy()
    def checkpoint_job(self, job_id, owner, *, apple_completed=None, google_completed=None, apple_devices=None, google_sent=None):
        job = self.jobs.get(f"job#{job_id}")
        now = int(time.time())
        if (not job or job.get("status") != "processing" or job.get("owner") != owner
                or int(job.get("processing_started_at", 0)) <= now - 180): return None
        for key, value in (("apple_completed", apple_completed), ("google_completed", google_completed),
                           ("apple_devices", apple_devices), ("google_sent", google_sent)):
            if value is not None: job[key] = value
        return job.copy()
    def complete_job(self, job_id, owner, *, apple_completed=True, google_completed=True):
        job = self.jobs.get(f"job#{job_id}")
        now = int(time.time())
        if (not job or job.get("status") != "processing" or job.get("owner") != owner
                or int(job.get("processing_started_at", 0)) <= now - 180
                or not job.get("apple_completed") or not job.get("google_completed")):
            return None
        attempts = int(job.get("attempts", 0))
        job.update(status="completed", completed_at=now_iso())
        if attempts > 1 or int(job.get("manual_retry_count", 0)) > 0:
            self.audit("retry_completed", str(job.get("customer_number", "")),
                       {"job_id": job_id, "attempts": attempts})
        return job.copy()
    def fail_job(self, job_id, owner, *, error_code, retryable=True, retry_after=None, now_epoch=None, max_attempts=8):
        job = self.jobs.get(f"job#{job_id}")
        now = int(now_epoch if now_epoch is not None else time.time())
        if (not job or job.get("status") != "processing" or job.get("owner") != owner
                or int(job.get("processing_started_at", 0)) <= now - 180): return None
        attempts = int(job.get("attempts", 0))
        retry = retryable and attempts < max_attempts
        base_delay = min(3600, 2 ** min(attempts, 10)) + __import__("random").randint(0, 30)
        delay = max(1, base_delay, int(retry_after or 0)) if retry else 0
        job.update(status="retryable" if retry else "failed", last_error_code=str(error_code)[:120], next_retry_at=now + delay)
        self.audit("retry_requested" if retry else "retry_failed", str(job.get("customer_number", "")),
                   {"job_id": job_id, "attempts": attempts, "error_code": str(error_code)[:120]})
        return job.copy()
    def retry_job(self, job_id):
        job = self.jobs.get(f"job#{job_id}")
        if not job or job.get("status") not in {"failed", "retryable"}: return None
        job.update(status="pending", next_retry_at=int(time.time()), attempts=0,
                   manual_retry_count=int(job.get("manual_retry_count", 0)) + 1)
        self.audit("retry_requested", str(job.get("customer_number", "")), {"job_id": job_id})
        return job.copy()
    def list_operations(self, limit=200):
        return [item.copy() for item in self.jobs.values() if item.get("status") != "completed"][:limit]
    def acquire_customer_lease(self, customer_number, owner, *, now_epoch=None, lease_seconds=180):
        now = int(now_epoch if now_epoch is not None else time.time())
        with self._lock:
            current = self.leases.get(str(customer_number))
            if current and current[0] != owner and current[1] > now:
                return False
            self.leases[str(customer_number)] = (owner, now + lease_seconds)
            return True
    def release_customer_lease(self, customer_number, owner):
        with self._lock:
            current = self.leases.get(str(customer_number))
            if current and current[0] == owner:
                self.leases.pop(str(customer_number), None); return True
            return False
    def audit(self, action, customer_number="", metadata=None, request_id=""):
        item = {"event_id": f"audit#{secrets.token_hex(8)}", "record_type": "audit", "action": action,
                "customer_number": customer_number, "created_at": now_iso(), **(metadata or {})}
        self.events[item["event_id"]] = item; return item
    @staticmethod
    def _balance(customer: dict) -> tuple[int, int]:
        return int(customer.get("stamps", 0)), int(customer.get("rewards_available", 0))
    def complete(self, event_id: str, previous: dict, updated: dict) -> None:
        before_stamps, before_rewards = self._balance(previous)
        after_stamps, after_rewards = self._balance(updated)
        self.events[event_id].update(status="completed", completed_at=now_iso(),
            previous_stamps=before_stamps, new_stamps=after_stamps,
            previous_rewards=before_rewards, new_rewards=after_rewards)
    def fail(self, event_id: str, reason: str) -> None:
        self.events[event_id].update(status="failed", failed_at=now_iso(), failure_reason=reason[:200])
    def record_completed(self, event_id: str, customer_number: str, action: str,
                         previous: dict, updated: dict) -> None:
        if event_id in self.events: return
        self.events[event_id] = {"event_id": event_id, "customer_number": customer_number,
                                 "action": action, "status": "completed", "created_at": now_iso()}
        self.complete(event_id, previous, updated)
    def list_recent(self, limit: int = 100) -> list[dict]:
        visible = [item.copy() for item in self.events.values()
                   if item.get("record_type", "ledger") == "ledger" and item.get("status") in (None, "completed")]
        visible.sort(key=lambda item: item.get("created_at", ""), reverse=True)
        return visible[:max(1, min(limit, 500))]
    def list_all(self) -> list[dict]:
        return [item.copy() for item in self.events.values()
                if item.get("record_type", "ledger") == "ledger" and item.get("status") in (None, "completed")]
    def for_customer(self, customer_number: str, limit: int = 100) -> list[dict]:
        visible = [item.copy() for item in self.events.values()
                   if item.get("record_type", "ledger") == "ledger" and item.get("customer_number") == customer_number
                   and item.get("status") in (None, "completed")]
        visible.sort(key=lambda item: item.get("created_at", ""), reverse=True)
        return visible[:max(1, min(limit, 500))]


class LocalRegistrations:
    def __init__(self) -> None: self.items: dict[tuple[str, str, str], dict] = {}
    def register(self, device: str, pass_type: str, serial: str, token: str) -> bool:
        key=(device,pass_type,serial); created=key not in self.items
        self.items[key]={"device_library_id":device,"pass_type_identifier":pass_type,"serial_number":serial,"push_token":token}; return created
    def unregister(self, device: str, pass_type: str, serial: str) -> None: self.items.pop((device,pass_type,serial),None)
    def for_device(self, device: str) -> list[dict]: return [v.copy() for k,v in self.items.items() if k[0]==device]
    def for_pass(self, pass_type: str, serial: str) -> list[dict]: return [v.copy() for k,v in self.items.items() if k[1:]==(pass_type,serial)]


class LocalWallet:
    def generate_and_store(self, customer: dict, photo_assets=None) -> str:
        return f"local/{customer['customer_number']}.pkpass"
    def build_pkpass(self, customer: dict, photo_assets=None) -> bytes:
        return b"Local preview only. Configure Apple signing credentials for a valid pass."
    def create_download_url(self, key: str) -> str:
        return f"{main.settings.public_base_url}/local-wallet/{quote(key, safe='')}"
    @staticmethod
    def send_update_notification(push_token: str) -> int: return 200


class LocalGoogleWallet:
    enabled = False

    @staticmethod
    def update_if_created(customer: dict, *, message: dict | None = None) -> bool:
        return False


main.repo = LocalRepository(); main.activities = LocalActivities()
main.registrations = LocalRegistrations(); main.wallet = LocalWallet()
main.google_wallet = LocalGoogleWallet()
main.promotions = LocalPromotions()
main.get_wallet_secret = lambda: LOCAL_SECRET
app = main.app


@app.get("/local-wallet/{key:path}")
async def local_wallet(key: str) -> Response:
    return Response(b"Local preview only. Configure Apple signing credentials for a valid pass.",
                    media_type="application/vnd.apple.pkpass",
                    headers={"Content-Disposition": 'attachment; filename="kafenika-rewards.pkpass"'})
