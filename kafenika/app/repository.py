from __future__ import annotations

from datetime import datetime, timezone, timedelta
from decimal import Decimal
import random
import secrets
from typing import Any

import boto3
from boto3.dynamodb.types import TypeSerializer
from boto3.dynamodb.conditions import Attr, Key
from botocore.exceptions import ClientError

from .config import get_settings
from .membership import normalized_phone

COUNTER_ID = "__customer_counter__"
PHONE_PREFIX = "__phone__#"


class PhoneAlreadyRegisteredError(ValueError):
    pass


class EventCollisionError(ValueError):
    """The idempotency key was already used for another logical operation."""


class EventAlreadyPendingError(ValueError):
    """A legacy/non-atomic event is still pending and must be reconciled."""


MAX_JOB_ATTEMPTS = 8
JOB_LEASE_SECONDS = 180


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def now_tag() -> int:
    return int(datetime.now(timezone.utc).timestamp() * 1000)


class CustomerRepository:
    def __init__(self) -> None:
        settings = get_settings()
        self._start_number = int(settings.customer_start_number)
        self._scheduler_indexes = settings.scheduler_indexes_enabled
        self._table = boto3.resource("dynamodb", region_name=settings.aws_region).Table(
            settings.customer_table_name
        )
        self._client = boto3.client("dynamodb", region_name=settings.aws_region)
        self._serializer = TypeSerializer()

    def _serialize_item(self, item: dict[str, Any]) -> dict[str, dict[str, Any]]:
        return {key: self._serializer.serialize(value) for key, value in item.items()}

    @staticmethod
    def _phone_marker_id(phone_key: str) -> str:
        return f"{PHONE_PREFIX}{phone_key}"

    def get(self, customer_number: str) -> dict[str, Any] | None:
        return self._table.get_item(Key={"id": customer_number}, ConsistentRead=True).get("Item")

    def list_customers(self) -> list[dict[str, Any]]:
        customers: list[dict[str, Any]] = []
        args: dict[str, Any] = {"ConsistentRead": True}
        while True:
            response = self._table.scan(**args)
            customers.extend(item for item in response.get("Items", []) if item.get("generation_status") == "ready")
            if not response.get("LastEvaluatedKey"):
                return customers
            args["ExclusiveStartKey"] = response["LastEvaluatedKey"]

    def phone_exists(self, phone_key: str) -> bool:
        marker = self.get(self._phone_marker_id(phone_key))
        if marker:
            return True
        args: dict[str, Any] = {"ConsistentRead": True}
        while True:
            response = self._table.scan(**args)
            for item in response.get("Items", []):
                if (
                    item.get("customer_number")
                    and item.get("generation_status") in {"processing", "ready"}
                    and normalized_phone(str(item.get("phone", ""))) == phone_key
                ):
                    return True
            if not response.get("LastEvaluatedKey"):
                return False
            args["ExclusiveStartKey"] = response["LastEvaluatedKey"]

    def allow_request(self, key: str, *, expires_at: int, limit: int) -> bool:
        """Atomically limit requests within a bounded time window; TTL removes counters."""
        try:
            self._table.update_item(
                Key={"id": f"__rate__#{key}"},
                UpdateExpression="SET expires_at=:expiry ADD attempts :one",
                ConditionExpression="attribute_not_exists(attempts) OR attempts < :limit",
                ExpressionAttributeValues={":expiry": expires_at, ":one": 1, ":limit": limit},
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return False
            raise
        return True

    def _ensure_counter(self) -> dict[str, Any]:
        counter = self.get(COUNTER_ID)
        if counter:
            return counter
        counter = {"id": COUNTER_ID, "last_number": Decimal(self._start_number - 1), "updated_at": now_iso()}
        try:
            self._table.put_item(Item=counter, ConditionExpression="attribute_not_exists(id)")
            return counter
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                raise
            return self.get(COUNTER_ID) or counter

    def next_customer_number(self) -> str:
        counter = self._ensure_counter()
        return f"{int(counter['last_number']) + 1:03d}"

    def reserve(self, *, name: str, phone: str, phone_key: str, email: str, birth_date: str,
                favorite_drink: str, access_token: str, scan_token: str,
                wallet_auth_token: str, api_base_url: str, privacy_version: str = "",
                promotions_consent: bool = False, demo: bool = False) -> dict[str, Any]:
        if self.phone_exists(phone_key):
            raise PhoneAlreadyRegisteredError
        self._ensure_counter()
        response = self._table.update_item(
            Key={"id": COUNTER_ID},
            UpdateExpression="SET #last = if_not_exists(#last, :initial) + :one, updated_at = :now",
            ExpressionAttributeNames={"#last": "last_number"},
            ExpressionAttributeValues={":initial": Decimal(self._start_number - 1), ":one": Decimal(1), ":now": now_iso()},
            ReturnValues="ALL_NEW",
        )
        number = f"{int(response['Attributes']['last_number']):03d}"
        customer: dict[str, Any] = {
            "id": number, "customer_number": number, "name": name, "phone": phone,
            "phone_key": phone_key,
            "email": email, "birth_date": birth_date, "favorite_drink": favorite_drink,
            "access_token": access_token, "scan_token": scan_token,
            "wallet_auth_token": wallet_auth_token, "api_base_url": api_base_url,
            "privacy_version": privacy_version, "consent_at": now_iso(),
            "promotions_consent": promotions_consent,
            "demo": demo,
            "generation_status": "processing", "status": "active", "stamps": Decimal(0),
            "rewards_available": Decimal(0), "lifetime_stamps": Decimal(0),
            "birthday_rewards_available": Decimal(0),
            "updated_tag": Decimal(now_tag()), "created_at": now_iso(),
        }
        marker = {
            "id": self._phone_marker_id(phone_key),
            "record_type": "phone_unique",
            "phone_key": phone_key,
            "customer_number": number,
            "created_at": now_iso(),
        }
        try:
            self._client.transact_write_items(
                TransactItems=[
                    {
                        "Put": {
                            "TableName": self._table.name,
                            "Item": self._serialize_item(marker),
                            "ConditionExpression": "attribute_not_exists(id)",
                        }
                    },
                    {
                        "Put": {
                            "TableName": self._table.name,
                            "Item": self._serialize_item(customer),
                            "ConditionExpression": "attribute_not_exists(id)",
                        }
                    },
                ]
            )
        except ClientError as exc:
            if (
                exc.response.get("Error", {}).get("Code") == "TransactionCanceledException"
                and self.phone_exists(phone_key)
            ):
                raise PhoneAlreadyRegisteredError from exc
            raise
        return customer

    def complete(self, customer_number: str, pass_s3_key: str) -> dict[str, Any]:
        return self._table.update_item(
            Key={"id": customer_number},
            UpdateExpression="SET generation_status=:ready, pass_s3_key=:pass_key, issued_at=:now, updated_at=:now, updated_tag=:tag",
            ConditionExpression="generation_status=:processing",
            ExpressionAttributeValues={":ready": "ready", ":processing": "processing", ":pass_key": pass_s3_key, ":now": now_iso(), ":tag": Decimal(now_tag())},
            ReturnValues="ALL_NEW",
        )["Attributes"]

    def apply_reward_change(self, previous: dict, *, stamps: int, rewards: int,
                            lifetime_stamps: int, action: str,
                            birthday_rewards: int = 0, access_token: str | None = None,
                            scan_token: str | None = None) -> dict[str, Any]:
        next_access_token = str(previous.get("access_token", "")) if access_token is None else access_token
        next_scan_token = str(previous.get("scan_token", "")) if scan_token is None else scan_token
        return self._table.update_item(
            Key={"id": previous["customer_number"]},
            UpdateExpression=("SET stamps=:stamps, rewards_available=:rewards, lifetime_stamps=:lifetime, "
                              "birthday_rewards_available=:birthday_rewards, last_activity=:action, "
                              "access_token=:access_token, scan_token=:scan_token, "
                              "updated_at=:now, updated_tag=:tag"),
            ConditionExpression="generation_status=:ready AND #status=:active AND updated_tag=:previous",
            ExpressionAttributeNames={"#status": "status"},
            ExpressionAttributeValues={
                ":stamps": Decimal(stamps), ":rewards": Decimal(rewards),
                ":birthday_rewards": Decimal(birthday_rewards),
                ":lifetime": Decimal(lifetime_stamps), ":action": action,
                ":access_token": next_access_token, ":scan_token": next_scan_token,
                ":ready": "ready", ":active": "active", ":previous": previous["updated_tag"],
                ":now": now_iso(), ":tag": Decimal(max(now_tag(), int(previous["updated_tag"]) + 1)),
            },
            ReturnValues="ALL_NEW",
        )["Attributes"]

    def commit_change(self, previous: dict, *, fields: dict[str, Any], event_id: str,
                      action: str, activities: "ActivityRepository",
                      require_active: bool = False, remove_fields: tuple[str, ...] = (),
                      audit_fields: dict[str, Any] | None = None,
                      extra_condition: str = "", extra_names: dict[str, str] | None = None,
                      extra_values: dict[str, Any] | None = None,
                      job_type: str = "wallet_refresh",
                      job_metadata: dict[str, Any] | None = None) -> dict[str, Any]:
        """Atomically apply a customer mutation, ledger entry and wallet job.

        The ledger is written as completed in the same transaction as the
        customer update.  Wallet is deliberately represented by a durable job
        because it is an external side effect.  Callers should treat
        ``EventCollisionError`` as a 409 and retry a conditional failure with
        a fresh customer snapshot.
        """
        if not event_id or not action:
            raise ValueError("event_id and action are required")
        existing = activities.get(event_id)
        if existing:
            if (str(existing.get("customer_number")) != str(previous["customer_number"])
                    or str(existing.get("action")) != action):
                raise EventCollisionError(event_id)
            if existing.get("status") == "completed":
                return self.get(str(previous["customer_number"])) or previous
            raise EventAlreadyPendingError(event_id)

        names = {f"#f{i}": key for i, key in enumerate(fields)}
        values: dict[str, Any] = {f":v{i}": value for i, value in enumerate(fields.values())}
        assignments = [f"#f{i}=:v{i}" for i in range(len(fields))]
        names.update(extra_names or {})
        values.update(extra_values or {})
        values.update({":ready": "ready", ":previous": previous["updated_tag"], ":now": now_iso(),
                       ":tag": Decimal(max(now_tag(), int(previous["updated_tag"]) + 1))})
        condition = "generation_status=:ready AND updated_tag=:previous"
        if require_active:
            condition += " AND #status=:active"
            values[":active"] = "active"
        if extra_condition:
            condition += f" AND ({extra_condition})"
        update = {
            "TableName": self._table.name,
            "Key": self._serialize_item({"id": previous["customer_number"]}),
            "UpdateExpression": "SET " + ", ".join([*assignments, "updated_at=:now", "updated_tag=:tag"])
                              + (" REMOVE " + ", ".join(f"#rm{i}" for i in range(len(remove_fields))) if remove_fields else ""),
            "ConditionExpression": condition,
            "ExpressionAttributeNames": ({"#status": "status"} if require_active else {})
                                          | names | {f"#rm{i}": key for i, key in enumerate(remove_fields)},
            "ExpressionAttributeValues": self._serialize_item(values),
        }
        before = {
            "stamps": Decimal(int(previous.get("stamps", 0))),
            "rewards": Decimal(int(previous.get("rewards_available", 0))),
            "birthday_rewards": Decimal(int(previous.get("birthday_rewards_available", 0))),
        }
        after = dict(before)
        for key, target in (("stamps", "stamps"), ("rewards_available", "rewards"),
                            ("birthday_rewards_available", "birthday_rewards")):
            if key in fields:
                after[target] = Decimal(int(fields[key]))
        ledger = activities.build_ledger_item(
            event_id, str(previous["customer_number"]), action, before=before, after=after
        )
        ledger.update(audit_fields or {})
        job = activities.build_job_item(
            event_id, str(previous["customer_number"]), action, job_type=job_type,
            metadata={**after, **(job_metadata or {})}
        )
        try:
            self._client.transact_write_items(TransactItems=[
                {"Update": update},
                {"Put": {"TableName": activities._table.name,
                          "Item": self._serialize_item(ledger),
                          "ConditionExpression": "attribute_not_exists(event_id)"}},
                {"Put": {"TableName": activities._table.name,
                          "Item": self._serialize_item(job),
                          "ConditionExpression": "attribute_not_exists(event_id)"}},
            ] )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "TransactionCanceledException":
                concurrent = activities.get(event_id)
                if concurrent:
                    if (str(concurrent.get("customer_number")) != str(previous["customer_number"])
                            or str(concurrent.get("action")) != action):
                        raise EventCollisionError(event_id) from exc
                    if concurrent.get("status") == "completed":
                        return self.get(str(previous["customer_number"])) or previous
            raise
        return self.get(str(previous["customer_number"])) or {
            **previous, **fields, "updated_tag": values[":tag"]
        }

    def commit_purchase(self, previous: dict, *, purchase: dict[str, Any],
                        prior_purchase: dict[str, Any] | None, fields: dict[str, Any],
                        event_id: str, action: str, activities: "ActivityRepository",
                        audit_fields: dict[str, Any], wallet_job: bool) -> dict[str, Any]:
        """Atomically persist a ticket correction and its customer balance.

        A purchase occupies the stable ``purchase#...`` activity key.  A
        correction replaces that item only when its previous revision and
        customer still match, so retries cannot overwrite a concurrent edit.
        """
        if not event_id or not action:
            raise ValueError("event_id and action are required")
        purchase_id = str(purchase.get("event_id", ""))
        if not purchase_id:
            raise ValueError("purchase.event_id is required")
        customer_number = str(previous["customer_number"])
        if str(purchase.get("customer_number", customer_number)) != customer_number:
            raise EventCollisionError(event_id)
        if not purchase.get("record_type"):
            purchase = {**purchase, "record_type": "purchase"}
        if purchase.get("record_type") != "purchase":
            raise ValueError("purchase.record_type must be purchase")

        expected_revision = int(prior_purchase.get("revision", 0)) + 1 if prior_purchase else 1
        if int(purchase.get("revision", expected_revision)) != expected_revision:
            raise ValueError("invalid purchase revision")
        if prior_purchase and str(prior_purchase.get("customer_number")) != customer_number:
            raise EventCollisionError(event_id)

        operation = activities.get(event_id)
        if operation:
            if operation.get("record_type") != "ledger" or str(operation.get("customer_number")) != customer_number:
                raise EventCollisionError(event_id)
            if (str(operation.get("purchase_event_id", "")) != purchase_id
                    or (audit_fields.get("request_hash") is not None
                        and operation.get("request_hash") != audit_fields["request_hash"])):
                raise EventCollisionError(event_id)
            return self.get(customer_number) or previous
        existing_purchase = activities.get(purchase_id)
        if existing_purchase and (existing_purchase.get("record_type") != "purchase"
                                  or str(existing_purchase.get("customer_number")) != customer_number):
            raise EventCollisionError(purchase_id)
        if prior_purchase and existing_purchase and int(existing_purchase.get("revision", 0)) != int(prior_purchase.get("revision", 0)):
            raise ClientError({"Error": {"Code": "ConditionalCheckFailedException"}}, "PutItem")

        stored_purchase = dict(purchase)
        stored_purchase["event_id"] = purchase_id
        stored_purchase["record_type"] = "purchase"
        stored_purchase["customer_number"] = customer_number
        stored_purchase["revision"] = int(purchase["revision"])
        stored_purchase.setdefault("status", "active")
        if prior_purchase:
            stored_purchase["ticket"] = prior_purchase.get("ticket", stored_purchase.get("ticket", ""))
        stored_purchase.setdefault("created_at", (prior_purchase or {}).get("created_at", now_iso()))
        stored_purchase["updated_at"] = now_iso()
        # A purchase's folio is generated below for a creation.  It is copied
        # into audit data only after the transaction payload is complete.

        counter = None
        counter_operation: dict[str, Any] | None = None
        if prior_purchase is None:
            counter = activities.get("purchase-counter")
            next_number = int(counter.get("last_number", 0)) + 1 if counter else 1
            stored_purchase["ticket"] = f"KC-T{next_number:06d}"
            if counter:
                counter_operation = {"Update": {
                    "TableName": activities._table.name,
                    "Key": self._serialize_item({"event_id": "purchase-counter"}),
                    "UpdateExpression": "SET last_number=:next, updated_at=:now",
                    "ConditionExpression": "record_type=:counter AND last_number=:previous",
                    "ExpressionAttributeValues": self._serialize_item({
                        ":counter": "purchase_counter", ":next": Decimal(next_number),
                        ":previous": Decimal(int(counter.get("last_number", 0))), ":now": now_iso()}),
                }}
            else:
                counter_operation = {"Put": {
                    "TableName": activities._table.name,
                    "Item": self._serialize_item({"event_id": "purchase-counter", "record_type": "purchase_counter",
                                                   "last_number": Decimal(next_number), "updated_at": now_iso()}),
                    "ConditionExpression": "attribute_not_exists(event_id)",
                }}
        stored_audit = dict(audit_fields or {})
        if "purchase_after" in stored_audit:
            stored_audit["purchase_after"] = dict(stored_purchase)

        names = {f"#f{i}": key for i, key in enumerate(fields)}
        values: dict[str, Any] = {f":v{i}": value for i, value in enumerate(fields.values())}
        assignments = [f"#f{i}=:v{i}" for i in range(len(fields))]
        values.update({":ready": "ready", ":previous": previous["updated_tag"],
                       ":now": now_iso(), ":tag": Decimal(max(now_tag(), int(previous["updated_tag"]) + 1)),
                       ":purchase": "purchase", ":purchase_customer": customer_number})
        condition = "generation_status=:ready AND updated_tag=:previous"
        if prior_purchase is None:
            condition += " AND #status=:active"
            values[":active"] = "active"
        purchase_condition = "attribute_not_exists(event_id)"
        if prior_purchase:
            values[":prior_revision"] = Decimal(int(prior_purchase["revision"]))
            purchase_condition = ("record_type=:purchase AND customer_number=:purchase_customer "
                                  "AND revision=:prior_revision")
        update = {
            "TableName": self._table.name,
            "Key": self._serialize_item({"id": customer_number}),
            "UpdateExpression": "SET " + ", ".join([*assignments, "updated_at=:now", "updated_tag=:tag"]),
            "ConditionExpression": condition,
            "ExpressionAttributeNames": ({"#status": "status"} if prior_purchase is None else {}) | names,
            "ExpressionAttributeValues": self._serialize_item({
                **{key: values[key] for key in [f":v{i}" for i in range(len(fields))]},
                **{key: values[key] for key in (":ready", ":previous", ":now", ":tag", ":active") if key in values},
            }),
        }
        before = {"stamps": Decimal(int(previous.get("stamps", 0))),
                  "rewards": Decimal(int(previous.get("rewards_available", 0))),
                  "birthday_rewards": Decimal(int(previous.get("birthday_rewards_available", 0)))}
        after = dict(before)
        for key, target in (("stamps", "stamps"), ("rewards_available", "rewards"),
                            ("birthday_rewards_available", "birthday_rewards")):
            if key in fields:
                after[target] = Decimal(int(fields[key]))
        ledger = activities.build_ledger_item(event_id, customer_number, action,
                                              before=before, after=after)
        ledger.update({"purchase_event_id": purchase_id, "purchase_revision": Decimal(int(purchase["revision"]))})
        ledger.update(stored_audit)
        operations = [
            {"Update": update},
        ]
        if counter_operation:
            operations.append(counter_operation)
        purchase_put: dict[str, Any] = {"TableName": activities._table.name, "Item": self._serialize_item(stored_purchase),
                                        "ConditionExpression": purchase_condition}
        if prior_purchase:
            purchase_put["ExpressionAttributeValues"] = self._serialize_item({key: values[key] for key in
                (":purchase", ":purchase_customer", ":prior_revision") if key in values})
        operations.extend([
            {"Put": purchase_put},
        ])
        ledger_put: dict[str, Any] = {"TableName": activities._table.name, "Item": self._serialize_item(ledger),
                                      "ConditionExpression": "attribute_not_exists(event_id)"}
        operations.append({"Put": ledger_put})
        if wallet_job:
            job = activities.build_job_item(event_id, customer_number, action,
                                            metadata={**after, "previous_stamps": before["stamps"],
                                                      "previous_rewards": before["rewards"]})
            job_put: dict[str, Any] = {"TableName": activities._table.name, "Item": self._serialize_item(job),
                                       "ConditionExpression": "attribute_not_exists(event_id)"}
            if prior_purchase:
                job_put["ConditionExpression"] = (
                    "attribute_not_exists(event_id) OR (record_type=:job AND job_id=:job_id)")
                job_put["ExpressionAttributeValues"] = self._serialize_item({
                    ":job": "wallet_job", ":job_id": event_id})
            operations.append({"Put": job_put})
        try:
            self._client.transact_write_items(TransactItems=operations)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "TransactionCanceledException":
                concurrent = activities.get(event_id)
                if (concurrent and concurrent.get("record_type") == "ledger"
                        and str(concurrent.get("customer_number")) == customer_number
                        and str(concurrent.get("purchase_event_id", "")) == purchase_id
                        and (audit_fields.get("request_hash") is None
                             or concurrent.get("request_hash") == audit_fields["request_hash"])):
                    return self.get(customer_number) or previous
                if concurrent and (concurrent.get("record_type") != "ledger"
                                   or str(concurrent.get("customer_number")) != customer_number):
                    raise EventCollisionError(event_id) from exc
            raise
        return self.get(customer_number) or {**previous, **fields, "updated_tag": values[":tag"]}

    def apply_reward_change_atomic(self, previous: dict, *, stamps: int, rewards: int,
                                   lifetime_stamps: int, action: str, event_id: str,
                                   activities: "ActivityRepository",
                                   birthday_rewards: int = 0) -> dict[str, Any]:
        return self.commit_change(
            previous,
            fields={"stamps": Decimal(stamps), "rewards_available": Decimal(rewards),
                    "lifetime_stamps": Decimal(lifetime_stamps),
                    "birthday_rewards_available": Decimal(birthday_rewards),
                    "last_activity": action},
            event_id=event_id, action=action, activities=activities,
            require_active=True,
            job_metadata={"previous_stamps": int(previous.get("stamps", 0)),
                          "previous_rewards": int(previous.get("rewards_available", 0))},
        )

    def apply_reward_transaction(self, previous: dict, *, event_id: str, action: str,
                                 stamps: int, rewards: int, lifetime_stamps: int,
                                 birthday_rewards: int = 0, birthday_year: int | None = None,
                                 activities: "ActivityRepository") -> tuple[dict[str, Any] | None, bool]:
        if birthday_year is not None or action == "birthday_reward":
            updated = self.grant_birthday_reward_atomic(previous, birthday_year or datetime.now(timezone.utc).year,
                                                        event_id, activities)
        else:
            updated = self.apply_reward_change_atomic(previous, stamps=stamps, rewards=rewards,
                                                      lifetime_stamps=lifetime_stamps, action=action,
                                                      event_id=event_id, activities=activities,
                                                      birthday_rewards=birthday_rewards)
        return updated, bool(updated)

    def grant_birthday_reward_atomic(self, previous: dict, year: int, event_id: str,
                                     activities: "ActivityRepository") -> dict[str, Any] | None:
        try:
            return self.commit_change(
                previous,
                fields={"rewards_available": Decimal(int(previous.get("rewards_available", 0)) + 1),
                        "birthday_rewards_available": Decimal(int(previous.get("birthday_rewards_available", 0)) + 1),
                        "last_birthday_reward_year": Decimal(year),
                        "last_activity": "birthday_reward"},
                event_id=event_id, action="birthday_reward", activities=activities,
                require_active=True,
                extra_condition=("attribute_not_exists(last_birthday_reward_year) "
                                 "OR last_birthday_reward_year<>:birthday_year"),
                extra_values={":birthday_year": Decimal(year)},
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "TransactionCanceledException":
                # A duplicate year is the expected conditional conflict.  Do
                # not turn throttling, validation, or a malformed transaction
                # into a false idempotent success.
                current = self.get(str(previous["customer_number"]))
                if current and int(current.get("last_birthday_reward_year", 0)) == int(year):
                    return None
            raise

    def set_promotion_atomic(self, previous: dict, promotion: dict[str, Any], *, event_id: str,
                             activities: "ActivityRepository") -> dict[str, Any]:
        fields = {"promotion_id": promotion["id"], "promotion_title": promotion["title"],
                  "promotion_body": promotion["body"], "promotion_discount": promotion["discount"],
                  "promotion_starts_at": promotion["scheduled_for"],
                  "promotion_ends_at": promotion["ends_at"]}
        return self.commit_change(previous, fields=fields, event_id=event_id,
                                  action="promotion_set", activities=activities,
                                  require_active=True,
                                  audit_fields={"campaign_id": str(promotion["id"])})

    def clear_promotion_atomic(self, previous: dict, promotion_id: str, *, event_id: str,
                               activities: "ActivityRepository") -> dict[str, Any] | None:
        try:
            return self.commit_change(previous, fields={}, remove_fields=("promotion_id", "promotion_title",
                                         "promotion_body", "promotion_discount", "promotion_starts_at", "promotion_ends_at"),
                                      event_id=event_id, action="promotion_clear", activities=activities,
                                      extra_condition="promotion_id=:promotion_id",
                                      extra_values={":promotion_id": promotion_id})
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return None
            raise

    def regenerate_pass_access(self, previous: dict, *, access_token: str) -> dict[str, Any]:
        return self._table.update_item(
            Key={"id": previous["customer_number"]},
            UpdateExpression="SET access_token=:access, updated_at=:now, updated_tag=:tag",
            ConditionExpression="generation_status=:ready AND updated_tag=:previous",
            ExpressionAttributeValues={
                ":access": access_token, ":ready": "ready",
                ":previous": previous["updated_tag"], ":now": now_iso(),
                ":tag": Decimal(max(now_tag(), int(previous["updated_tag"]) + 1)),
            },
            ReturnValues="ALL_NEW",
        )["Attributes"]

    def set_promotion(self, previous: dict, promotion: dict[str, Any]) -> dict[str, Any]:
        return self._table.update_item(
            Key={"id": previous["customer_number"]},
            UpdateExpression=("SET promotion_id=:id, promotion_title=:title, promotion_body=:body, "
                              "promotion_discount=:discount, promotion_starts_at=:starts, "
                              "promotion_ends_at=:ends, updated_at=:now, updated_tag=:tag"),
            ConditionExpression="generation_status=:ready AND updated_tag=:previous",
            ExpressionAttributeValues={
                ":id": promotion["id"], ":title": promotion["title"],
                ":body": promotion["body"], ":discount": promotion["discount"],
                ":starts": promotion["scheduled_for"], ":ends": promotion["ends_at"],
                ":ready": "ready", ":previous": previous["updated_tag"], ":now": now_iso(),
                ":tag": Decimal(max(now_tag(), int(previous["updated_tag"]) + 1)),
            },
            ReturnValues="ALL_NEW",
        )["Attributes"]

    def clear_promotion(self, previous: dict, promotion_id: str) -> dict[str, Any] | None:
        try:
            return self._table.update_item(
                Key={"id": previous["customer_number"]},
                UpdateExpression=("SET updated_at=:now, updated_tag=:tag REMOVE promotion_id, "
                                  "promotion_title, promotion_body, promotion_discount, "
                                  "promotion_starts_at, promotion_ends_at"),
                ConditionExpression="generation_status=:ready AND updated_tag=:previous AND promotion_id=:id",
                ExpressionAttributeValues={
                    ":ready": "ready", ":previous": previous["updated_tag"], ":id": promotion_id,
                    ":now": now_iso(), ":tag": Decimal(max(now_tag(), int(previous["updated_tag"]) + 1)),
                },
                ReturnValues="ALL_NEW",
            )["Attributes"]
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return None
            raise

    def consume_pass_access(self, previous: dict) -> dict[str, Any]:
        return self._table.update_item(
            Key={"id": previous["customer_number"]},
            UpdateExpression="SET access_token=:empty, access_consumed_at=:now, updated_at=:now, updated_tag=:tag",
            ConditionExpression=("generation_status=:ready AND updated_tag=:previous "
                                 "AND access_token=:access AND access_token<>:empty"),
            ExpressionAttributeValues={
                ":empty": "", ":ready": "ready", ":access": previous["access_token"],
                ":previous": previous["updated_tag"], ":now": now_iso(),
                ":tag": Decimal(max(now_tag(), int(previous["updated_tag"]) + 1)),
            },
            ReturnValues="ALL_NEW",
        )["Attributes"]

    def grant_birthday_reward(self, previous: dict, year: int) -> dict[str, Any] | None:
        try:
            return self._table.update_item(
                Key={"id": previous["customer_number"]},
                UpdateExpression=("SET rewards_available=if_not_exists(rewards_available,:zero)+:one, "
                                  "birthday_rewards_available=if_not_exists(birthday_rewards_available,:zero)+:one, "
                                  "last_birthday_reward_year=:year, last_activity=:action, "
                                  "updated_at=:now, updated_tag=:tag"),
                ConditionExpression=("generation_status=:ready AND #status=:active AND updated_tag=:previous "
                                     "AND (attribute_not_exists(last_birthday_reward_year) "
                                     "OR last_birthday_reward_year<>:year)"),
                ExpressionAttributeNames={"#status": "status"},
                ExpressionAttributeValues={
                    ":zero": Decimal(0), ":one": Decimal(1), ":year": Decimal(year),
                    ":action": "birthday_reward", ":ready": "ready", ":active": "active",
                    ":previous": previous["updated_tag"], ":now": now_iso(),
                    ":tag": Decimal(max(now_tag(), int(previous["updated_tag"]) + 1)),
                },
                ReturnValues="ALL_NEW",
            )["Attributes"]
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return None
            raise

    def edit(self, previous: dict, fields: dict[str, str]) -> dict[str, Any]:
        allowed = {"name", "phone", "email", "birth_date", "favorite_drink", "status", "promotions_consent"}
        if not fields or not set(fields) <= allowed:
            raise ValueError("Unsupported customer fields")
        names = {f"#f{i}": key for i, key in enumerate(fields)}
        values = {f":v{i}": value for i, value in enumerate(fields.values())}
        assignments = [f"#f{i}=:v{i}" for i in range(len(fields))]
        values.update({":ready": "ready", ":previous": previous["updated_tag"], ":now": now_iso(),
                       ":tag": Decimal(max(now_tag(), int(previous["updated_tag"]) + 1))})
        return self._table.update_item(
            Key={"id": previous["customer_number"]},
            UpdateExpression="SET " + ", ".join([*assignments, "updated_at=:now", "updated_tag=:tag"]),
            ConditionExpression="generation_status=:ready AND updated_tag=:previous",
            ExpressionAttributeNames=names, ExpressionAttributeValues=values, ReturnValues="ALL_NEW",
        )["Attributes"]

    def set_status_atomic(self, previous: dict, status: str, *, event_id: str,
                          activities: "ActivityRepository", request_id: str = "") -> dict[str, Any]:
        if status not in {"active", "blocked"}:
            raise ValueError("Unsupported customer status")
        action = "customer_blocked" if status == "blocked" else "customer_reactivated"
        return self.commit_change(previous, fields={"status": status}, event_id=event_id,
                                  action=action, activities=activities,
                                  audit_fields={"changed_fields": ["status"],
                                                "previous_status": str(previous.get("status", "active")),
                                                "new_status": status, "request_id": request_id,
                                                "actor_type": "staff"})

    def regenerate_pass_access_atomic(self, previous: dict, *, access_token: str,
                                      event_id: str, activities: "ActivityRepository", request_id: str = "") -> dict[str, Any]:
        return self.commit_change(previous, fields={"access_token": access_token},
                                  event_id=event_id, action="regenerate_pass_access",
                                  activities=activities, audit_fields={"request_id": request_id,
                                                                        "actor_type": "staff"})

    def edit_atomic(self, previous: dict, fields: dict[str, str], *, event_id: str,
                    activities: "ActivityRepository", request_id: str = "") -> dict[str, Any]:
        allowed = {"name", "phone", "email", "birth_date", "favorite_drink", "status", "promotions_consent"}
        if not fields or not set(fields) <= allowed:
            raise ValueError("Unsupported customer fields")
        if "status" in fields and fields["status"] not in {"active", "blocked"}:
            raise ValueError("Unsupported customer status")
        old_phone = str(previous.get("phone_key") or normalized_phone(str(previous.get("phone", ""))))
        clean = dict(fields)
        new_phone = normalized_phone(clean["phone"]) if "phone" in clean else old_phone
        if "phone" in clean:
            clean["phone_key"] = new_phone
        changed_fields = sorted(key for key in fields if previous.get(key) != fields[key])
        if new_phone == old_phone:
            return self.commit_change(previous, fields=clean, event_id=event_id,
                                      action="customer_profile_updated", activities=activities,
                                      audit_fields={"changed_fields": changed_fields, "request_id": request_id,
                                                    "actor_type": "staff"})
        # Marker changes and the customer CAS are one transaction.  The
        # ledger/job entries make the profile change replayable by Wallet.
        existing = activities.get(event_id)
        if existing:
            if (str(existing.get("customer_number")) != str(previous["customer_number"])
                    or str(existing.get("action")) != "customer_profile_updated"):
                raise EventCollisionError(event_id)
            if existing.get("status") == "completed":
                return self.get(str(previous["customer_number"])) or previous
            raise EventAlreadyPendingError(event_id)
        # Check replay before phone uniqueness: a successful replay owns the
        # new marker already and must not be rejected as a duplicate phone.
        if self.phone_exists(new_phone):
            raise PhoneAlreadyRegisteredError
        names = {f"#f{i}": key for i, key in enumerate(clean)}
        vals = {f":v{i}": value for i, value in enumerate(clean.values())}
        vals.update({":ready": "ready", ":previous": previous["updated_tag"],
                     ":now": now_iso(), ":tag": Decimal(max(now_tag(), int(previous["updated_tag"]) + 1))})
        ledger = activities.build_ledger_item(event_id, str(previous["customer_number"]), "customer_profile_updated",
                                              before={}, after={})
        ledger.update({"changed_fields": changed_fields, "request_id": request_id, "actor_type": "staff"})
        job = activities.build_job_item(event_id, str(previous["customer_number"]), "profile_edit",
                                        job_type="wallet_refresh", metadata={})
        try:
            self._client.transact_write_items(TransactItems=[
                {"Put": {"TableName": self._table.name, "Item": self._serialize_item({
                    "id": self._phone_marker_id(new_phone), "record_type": "phone_unique",
                    "phone_key": new_phone, "customer_number": previous["customer_number"],
                    "created_at": now_iso()}), "ConditionExpression": "attribute_not_exists(id)"}},
                {"Delete": {"TableName": self._table.name,
                             "Key": self._serialize_item({"id": self._phone_marker_id(old_phone)}),
                             "ConditionExpression": "attribute_not_exists(customer_number) OR customer_number=:number",
                             "ExpressionAttributeValues": self._serialize_item({":number": previous["customer_number"]})}},
                {"Update": {"TableName": self._table.name,
                             "Key": self._serialize_item({"id": previous["customer_number"]}),
                             "UpdateExpression": "SET " + ", ".join([*(f"#f{i}=:v{i}" for i in range(len(clean))), "updated_at=:now", "updated_tag=:tag"]),
                             "ConditionExpression": "generation_status=:ready AND updated_tag=:previous",
                              "ExpressionAttributeNames": names,
                              "ExpressionAttributeValues": self._serialize_item(vals)}},
                {"Put": {"TableName": activities._table.name, "Item": self._serialize_item(ledger),
                          "ConditionExpression": "attribute_not_exists(event_id)"}},
                {"Put": {"TableName": activities._table.name, "Item": self._serialize_item(job),
                          "ConditionExpression": "attribute_not_exists(event_id)"}},
            ])
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "TransactionCanceledException":
                concurrent = activities.get(event_id)
                if (concurrent and str(concurrent.get("customer_number")) == str(previous["customer_number"])
                        and concurrent.get("action") == "customer_profile_updated"
                        and concurrent.get("status") == "completed"):
                    return self.get(str(previous["customer_number"])) or previous
                if concurrent:
                    raise EventCollisionError(event_id) from exc
                if self.get(self._phone_marker_id(new_phone)):
                    raise PhoneAlreadyRegisteredError from exc
            raise
        return self.get(str(previous["customer_number"])) or {**previous, **clean, "updated_tag": vals[":tag"]}

    def recover_stale_processing(self, customer_number: str, *, stale_before: str) -> bool:
        customer = self.get(customer_number)
        if not customer:
            return False
        phone_key = str(customer.get("phone_key") or normalized_phone(str(customer.get("phone", ""))))
        try:
            self._client.transact_write_items(TransactItems=[
                {"Update": {"TableName": self._table.name,
                             "Key": self._serialize_item({"id": customer_number}),
                             "UpdateExpression": "SET generation_status=:failed, failed_at=:now",
                             "ConditionExpression": "generation_status=:processing AND created_at<=:stale_before",
                             "ExpressionAttributeValues": self._serialize_item({":failed": "failed", ":processing": "processing",
                                                                                 ":now": now_iso(), ":stale_before": stale_before})}},
                {"Delete": {"TableName": self._table.name,
                             "Key": self._serialize_item({"id": self._phone_marker_id(phone_key)}),
                             "ConditionExpression": "attribute_not_exists(customer_number) OR customer_number=:number",
                             "ExpressionAttributeValues": self._serialize_item({":number": customer_number})}},
            ])
            return True
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code")
            reasons = exc.response.get("CancellationReasons") or []
            if code == "ConditionalCheckFailedException" or (
                    code == "TransactionCanceledException" and reasons
                    and reasons[0].get("Code") == "ConditionalCheckFailed"):
                return False
            raise

    def list_stale_processing(self, *, stale_before: str, limit: int = 20) -> list[dict[str, Any]]:
        if self._scheduler_indexes:
            response = self._table.query(
                IndexName="ByGenerationStatus",
                KeyConditionExpression=Key("generation_status").eq("processing") & Key("created_at").lte(stale_before),
                Limit=limit,
            )
            # The stale-recovery transaction rechecks current generation status/version.
            return [{"customer_number": item["id"]} for item in response.get("Items", [])]
        items: list[dict[str, Any]] = []
        args: dict[str, Any] = {"ConsistentRead": True, "Limit": max(1, min(limit, 100))}
        while len(items) < limit:
            response = self._table.scan(**args)
            items.extend(item for item in response.get("Items", [])
                         if item.get("generation_status") == "processing"
                         and str(item.get("created_at", "")) <= stale_before)
            if not response.get("LastEvaluatedKey"):
                break
            args["ExclusiveStartKey"] = response["LastEvaluatedKey"]
        return items[:limit]

    def mark_failed(self, customer_number: str) -> None:
        customer = self.get(customer_number)
        phone_key = str(customer.get("phone_key", "")) if customer else ""
        if not phone_key:
            phone_key = normalized_phone(str(customer.get("phone", ""))) if customer else ""
        if not phone_key:
            return
        values = self._serialize_item({":failed": "failed", ":now": now_iso(), ":number": customer_number})
        self._client.transact_write_items(
            TransactItems=[
                {
                    "Update": {
                        "TableName": self._table.name,
                        "Key": self._serialize_item({"id": customer_number}),
                        "UpdateExpression": "SET generation_status=:failed, updated_at=:now",
                        "ExpressionAttributeValues": {key: values[key] for key in (":failed", ":now")},
                    }
                },
                {
                    "Delete": {
                        "TableName": self._table.name,
                        "Key": self._serialize_item({"id": self._phone_marker_id(phone_key)}),
                        "ConditionExpression": "attribute_not_exists(customer_number) OR customer_number=:number",
                        "ExpressionAttributeValues": {":number": values[":number"]},
                    }
                },
            ]
        )


class ActivityRepository:
    def __init__(self) -> None:
        settings = get_settings()
        self._scheduler_indexes = settings.scheduler_indexes_enabled
        self._table = boto3.resource("dynamodb", region_name=settings.aws_region).Table(settings.activity_table_name)
        self._client = boto3.client("dynamodb", region_name=settings.aws_region)
        self._serializer = TypeSerializer()
        # Tests may inject a deterministic epoch through claim/fail.  Normal
        # callers omit it and therefore always use wall clock time.
        self._clock_hint: int | None = None

    def _job_now(self) -> int:
        return int(self._clock_hint if self._clock_hint is not None else datetime.now(timezone.utc).timestamp())

    def _serialize_item(self, item: dict[str, Any]) -> dict[str, dict[str, Any]]:
        return {key: self._serializer.serialize(value) for key, value in item.items()}

    def get(self, event_id: str) -> dict[str, Any] | None:
        return self._table.get_item(Key={"event_id": event_id}, ConsistentRead=True).get("Item")

    def list_purchases(self, customer_number: str | None = None) -> list[dict[str, Any]]:
        """Read the committed ticket revisions, including an immediately saved ticket."""
        items: list[dict[str, Any]] = []
        condition = Attr("record_type").eq("purchase")
        if customer_number is not None:
            condition &= Attr("customer_number").eq(str(customer_number))
        args: dict[str, Any] = {"ConsistentRead": True, "FilterExpression": condition}
        while True:
            response = self._table.scan(**args)
            items.extend(response.get("Items", []))
            if not response.get("LastEvaluatedKey"):
                break
            args["ExclusiveStartKey"] = response["LastEvaluatedKey"]
        items.sort(key=lambda item: str(item.get("updated_at", item.get("created_at", ""))), reverse=True)
        return items

    def purchase_history(self, purchase_id: str) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        args: dict[str, Any] = {"ConsistentRead": True, "FilterExpression": Attr("record_type").eq("ledger") & Attr("purchase_id").eq(purchase_id)}
        while True:
            response = self._table.scan(**args)
            items.extend(response.get("Items", []))
            if not response.get("LastEvaluatedKey"):
                return items
            args["ExclusiveStartKey"] = response["LastEvaluatedKey"]

    def build_ledger_item(self, event_id: str, customer_number: str, action: str, *,
                          before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
        return {"event_id": event_id, "record_type": "ledger", "customer_number": customer_number,
                "action": action, "status": "completed", "created_at": now_iso(),
                "completed_at": now_iso(), "previous_stamps": before.get("stamps", Decimal(0)),
                "new_stamps": after.get("stamps", Decimal(0)), "previous_rewards": before.get("rewards", Decimal(0)),
                "new_rewards": after.get("rewards", Decimal(0)),
                "previous_birthday_rewards": before.get("birthday_rewards", Decimal(0)),
                "new_birthday_rewards": after.get("birthday_rewards", Decimal(0))}

    def build_job_item(self, event_id: str, customer_number: str, action: str, *,
                       job_type: str = "wallet_refresh", metadata: dict[str, Any] | None = None) -> dict[str, Any]:
        allowed = {"previous_stamps", "previous_rewards", "stamps", "rewards",
                   "birthday_rewards", "previous_birthday_rewards", "new_birthday_rewards"}
        safe = {key: (Decimal(int(value)) if isinstance(value, (int, Decimal)) else str(value)[:120])
                for key, value in (metadata or {}).items() if key in allowed}
        return {"event_id": f"job#{event_id}", "record_type": "wallet_job", "job_id": event_id,
                "customer_number": customer_number, "action": action, "job_type": job_type,
                "status": "pending", "attempts": Decimal(0), "created_at": now_iso(),
                "next_retry_at": Decimal(0), "apple_completed": False, "google_completed": False, **safe}

    def list_jobs(self, *, now_epoch: int | None = None, limit: int = 100) -> list[dict[str, Any]]:
        now_value = int(now_epoch if now_epoch is not None else datetime.now(timezone.utc).timestamp())
        jobs: list[dict[str, Any]] = []
        if self._scheduler_indexes:
            # Only three unfinished statuses are read; ledger history incurs no per-minute scans.
            for status in ("pending", "retryable", "processing"):
                args = {"IndexName": "ByJobStatus", "KeyConditionExpression": (
                    Key("status").eq(status) & Key("next_retry_at").lte(now_value))}
                while True:
                    response = self._table.query(**args)
                    for item in response.get("Items", []):
                        if item.get("record_type") != "wallet_job":
                            continue
                        if status != "processing" or int(item.get("processing_started_at", 0)) <= now_value - JOB_LEASE_SECONDS:
                            jobs.append(item)
                    if not response.get("LastEvaluatedKey"):
                        break
                    args["ExclusiveStartKey"] = response["LastEvaluatedKey"]
            jobs.sort(key=lambda item: int(item.get("next_retry_at", 0)))
            return jobs[:max(1, min(limit, 500))]
        args: dict[str, Any] = {}
        while True:
            response = self._table.scan(**args)
            for item in response.get("Items", []):
                if item.get("record_type") != "wallet_job":
                    continue
                status = item.get("status")
                due = int(item.get("next_retry_at", 0)) <= now_value
                stale = status == "processing" and int(item.get("processing_started_at", 0)) <= now_value - JOB_LEASE_SECONDS
                if (status in {"pending", "retryable"} and due) or stale:
                    jobs.append(item)
            if not response.get("LastEvaluatedKey"):
                break
            args["ExclusiveStartKey"] = response["LastEvaluatedKey"]
        jobs.sort(key=lambda item: int(item.get("next_retry_at", 0)))
        return jobs[:max(1, min(limit, 500))]

    def claim_job(self, job_id: str, owner: str | None = None, *, now_epoch: int | None = None,
                  lease_seconds: int = JOB_LEASE_SECONDS) -> dict[str, Any] | None:
        now_value = int(now_epoch if now_epoch is not None else datetime.now(timezone.utc).timestamp())
        if now_epoch is not None:
            self._clock_hint = now_value
        owner = owner or secrets.token_urlsafe(16)
        before = self.get(f"job#{job_id}") or {}
        stale_reclaim = before.get("status") == "processing" and int(before.get("processing_started_at", 0)) <= now_value - lease_seconds
        if stale_reclaim and int(before.get("attempts", 0)) >= MAX_JOB_ATTEMPTS:
            try:
                self._table.update_item(Key={"event_id": f"job#{job_id}"},
                    UpdateExpression="SET #status=:failed, last_error_code=:error, failed_at=:now",
                    ConditionExpression="record_type=:job AND #status=:processing AND #owner=:old_owner AND attempts>=:max",
                    ExpressionAttributeNames={"#status": "status", "#owner": "owner"},
                    ExpressionAttributeValues={":job": "wallet_job", ":processing": "processing",
                                                ":failed": "failed", ":error": "max_attempts_exceeded",
                                                ":now": now_iso(), ":old_owner": before.get("owner", ""),
                                                ":max": Decimal(MAX_JOB_ATTEMPTS)})
                self.audit("retry_failed", str(before.get("customer_number", "")),
                           {"job_id": job_id, "attempts": int(before.get("attempts", 0)), "error_code": "max_attempts_exceeded"})
            except ClientError as exc:
                if exc.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                    raise
            return None
        try:
            result = self._table.update_item(
                Key={"event_id": f"job#{job_id}"},
                UpdateExpression="SET #status=:processing, #owner=:owner, processing_started_at=:now, last_attempt_at=:now, attempts=if_not_exists(attempts,:zero)+:one",
                ConditionExpression=("record_type=:job AND ((#status IN (:pending,:retryable) AND "
                                     "(attribute_not_exists(attempts) OR attempts<:max) AND "
                                     "(attribute_not_exists(next_retry_at) OR next_retry_at<=:now)) OR "
                                     "(#status=:processing AND processing_started_at<=:stale))"),
                ExpressionAttributeNames={"#status": "status", "#owner": "owner"},
                ExpressionAttributeValues={":job": "wallet_job", ":processing": "processing",
                                            ":pending": "pending", ":retryable": "retryable",
                                            ":zero": Decimal(0), ":one": Decimal(1), ":owner": owner,
                                            ":now": Decimal(now_value), ":stale": Decimal(now_value - lease_seconds),
                                            ":max": Decimal(MAX_JOB_ATTEMPTS)},
                ReturnValues="ALL_NEW",
            )["Attributes"]
            if stale_reclaim:
                self.audit("stale_recovered", str(result.get("customer_number", "")),
                           {"job_id": job_id, "attempts": int(result.get("attempts", 0)), "stale": True})
            return result
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return None
            raise

    def complete_job(self, job_id: str, owner: str, *, apple_completed: bool = True,
                     google_completed: bool = True) -> dict[str, Any] | None:
        now_value = self._job_now()
        try:
            result = self._table.update_item(
                Key={"event_id": f"job#{job_id}"},
                UpdateExpression="SET #status=:completed, completed_at=:now",
                ConditionExpression=("record_type=:job AND #status=:processing AND #owner=:owner "
                                     "AND processing_started_at>:stale AND apple_completed=:true "
                                     "AND google_completed=:true"),
                ExpressionAttributeNames={"#status": "status", "#owner": "owner"},
                ExpressionAttributeValues={":job": "wallet_job", ":processing": "processing",
                                            ":completed": "completed", ":owner": owner,
                                            ":stale": Decimal(now_value - JOB_LEASE_SECONDS),
                                            ":true": True,
                                            ":now": now_iso()}, ReturnValues="ALL_NEW",
            )["Attributes"]
            if (int(result.get("attempts", 0)) > 1
                    or int(result.get("manual_retry_count", 0)) > 0):
                self.audit("retry_completed", str(result.get("customer_number", "")),
                           {"job_id": job_id, "attempts": int(result.get("attempts", 0))})
            return result
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return None
            raise

    def fail_job(self, job_id: str, owner: str, *, error_code: str, retryable: bool = True,
                 retry_after: int | None = None, now_epoch: int | None = None,
                 max_attempts: int = MAX_JOB_ATTEMPTS) -> dict[str, Any] | None:
        now_value = int(now_epoch if now_epoch is not None else datetime.now(timezone.utc).timestamp())
        current = self.get(f"job#{job_id}") or {}
        attempts = int(current.get("attempts", 0))
        retry = retryable and attempts < max_attempts
        base_delay = min(3600, 2 ** min(attempts, 10)) + random.randint(0, 30)
        delay = max(1, base_delay, int(retry_after or 0)) if retry else 0
        status = "retryable" if retry else "failed"
        try:
            result = self._table.update_item(
                Key={"event_id": f"job#{job_id}"},
                UpdateExpression="SET #status=:status, last_error_code=:error, next_retry_at=:next, failed_at=:failed_at",
                ConditionExpression=("record_type=:job AND #status=:processing AND #owner=:owner "
                                     "AND processing_started_at>:stale"),
                ExpressionAttributeNames={"#status": "status", "#owner": "owner"},
                ExpressionAttributeValues={":job": "wallet_job", ":processing": "processing", ":status": status,
                                            ":error": error_code[:120], ":next": Decimal(now_value + delay),
                                            ":failed_at": now_iso(), ":owner": owner,
                                            ":stale": Decimal(now_value - JOB_LEASE_SECONDS)}, ReturnValues="ALL_NEW",
            )["Attributes"]
            if retry:
                self.audit("retry_requested", str(result.get("customer_number", "")),
                           {"job_id": job_id, "attempts": attempts, "error_code": error_code[:120]})
            else:
                self.audit("retry_failed", str(result.get("customer_number", "")),
                           {"job_id": job_id, "attempts": attempts, "error_code": error_code[:120]})
            return result
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return None
            raise

    def retry_job(self, job_id: str) -> dict[str, Any] | None:
        current = self.get(f"job#{job_id}")
        if not current or current.get("status") not in {"failed", "retryable"}:
            return None
        audit_item = {"event_id": f"audit#{secrets.token_hex(12)}", "record_type": "audit",
                      "customer_number": str(current.get("customer_number", "")),
                      "action": "retry_requested", "job_id": job_id,
                      "created_at": now_iso()}
        try:
            self._client.transact_write_items(TransactItems=[
                {"Update": {"TableName": self._table.name,
                             "Key": self._serialize_item({"event_id": f"job#{job_id}"}),
                             "UpdateExpression": "SET #status=:pending, next_retry_at=:now, attempts=:zero, manual_retry_count=if_not_exists(manual_retry_count,:zero)+:one, last_error_code=:empty REMOVE #owner, processing_started_at",
                             "ConditionExpression": "record_type=:job AND #status IN (:failed,:retryable)",
                             "ExpressionAttributeNames": {"#status": "status", "#owner": "owner"},
                             "ExpressionAttributeValues": self._serialize_item({
                                 ":job": "wallet_job", ":pending": "pending", ":failed": "failed",
                                 ":retryable": "retryable", ":now": Decimal(int(datetime.now(timezone.utc).timestamp())),
                                 ":zero": Decimal(0), ":one": Decimal(1), ":empty": ""})}},
                {"Put": {"TableName": self._table.name, "Item": self._serialize_item(audit_item),
                          "ConditionExpression": "attribute_not_exists(event_id)"}},
            ])
            return self.get(f"job#{job_id}")
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return None
            raise

    def checkpoint_job(self, job_id: str, owner: str, *, apple_completed: bool | None = None,
                      google_completed: bool | None = None, apple_devices: int | None = None,
                      google_sent: bool | None = None) -> dict[str, Any] | None:
        sets: list[str] = ["last_checkpoint_at=:now"]
        values: dict[str, Any] = {":job": "wallet_job", ":processing": "processing",
                                  ":owner": owner, ":now": now_iso()}
        if apple_completed is not None:
            sets.append("apple_completed=:apple"); values[":apple"] = apple_completed
        if google_completed is not None:
            sets.append("google_completed=:google"); values[":google"] = google_completed
        if apple_devices is not None:
            sets.append("apple_devices=:apple_devices"); values[":apple_devices"] = Decimal(apple_devices)
        if google_sent is not None:
            sets.append("google_sent=:google_sent"); values[":google_sent"] = google_sent
        # A channel checkpoint may leave the job processing.  The worker calls
        # complete_job after both channels have converged.
        try:
            return self._table.update_item(
                Key={"event_id": f"job#{job_id}"}, UpdateExpression="SET " + ", ".join(sets),
                ConditionExpression=("record_type=:job AND #status=:processing AND #owner=:owner "
                                     "AND processing_started_at>:stale"),
                ExpressionAttributeNames={"#status": "status", "#owner": "owner"},
                ExpressionAttributeValues={**values, ":stale": Decimal(self._job_now() - JOB_LEASE_SECONDS)}, ReturnValues="ALL_NEW",
            )["Attributes"]
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return None
            raise

    def acquire_customer_lease(self, customer_number: str, owner: str, *, now_epoch: int | None = None,
                               lease_seconds: int = JOB_LEASE_SECONDS) -> bool:
        now_value = int(now_epoch if now_epoch is not None else datetime.now(timezone.utc).timestamp())
        if now_epoch is not None:
            self._clock_hint = now_value
        key = f"lease#customer#{customer_number}"
        try:
            self._table.update_item(
                Key={"event_id": key},
                UpdateExpression="SET record_type=:lease, customer_number=:number, #owner=:owner, expires_at=:expires, updated_at=:now",
                ConditionExpression="attribute_not_exists(expires_at) OR expires_at<=:now OR #owner=:owner",
                ExpressionAttributeNames={"#owner": "owner"},
                ExpressionAttributeValues={":lease": "customer_lease", ":number": customer_number,
                                            ":owner": owner, ":expires": Decimal(now_value + lease_seconds),
                                            ":now": Decimal(now_value)},
            )
            return True
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code")
            reasons = exc.response.get("CancellationReasons") or []
            if code == "ConditionalCheckFailedException" or (
                    code == "TransactionCanceledException" and reasons
                    and reasons[0].get("Code") == "ConditionalCheckFailed"):
                return False
            raise

    def release_customer_lease(self, customer_number: str, owner: str) -> bool:
        try:
            self._table.delete_item(
                Key={"event_id": f"lease#customer#{customer_number}"},
                ConditionExpression="record_type=:lease AND #owner=:owner",
                ExpressionAttributeNames={"#owner": "owner"},
                ExpressionAttributeValues={":lease": "customer_lease", ":owner": owner},
            )
            return True
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return False
            raise

    def enqueue_wallet(self, customer_number: str, event_id: str, action: str = "wallet_refresh",
                       metadata: dict[str, Any] | None = None) -> dict[str, Any]:
        item = self.build_job_item(event_id, customer_number, action, metadata=metadata)
        try:
            self._table.put_item(Item=item, ConditionExpression="attribute_not_exists(event_id)")
            return item
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return self.get(item["event_id"]) or item
            raise

    def list_operations(self, limit: int = 200) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        args: dict[str, Any] = {}
        while True:
            response = self._table.scan(**args)
            items.extend(item for item in response.get("Items", [])
                         if item.get("record_type") == "wallet_job" and item.get("status") != "completed")
            if not response.get("LastEvaluatedKey"):
                break
            args["ExclusiveStartKey"] = response["LastEvaluatedKey"]
        items.sort(key=lambda item: str(item.get("created_at", "")), reverse=True)
        return items[:max(1, min(limit, 500))]

    def audit(self, action: str, customer_number: str = "", metadata: dict[str, Any] | None = None,
              request_id: str = "") -> dict[str, Any]:
        allowed = {"changed_fields", "previous_status", "new_status", "campaign_id", "error_code",
                   "job_id", "attempts", "owner", "actor_type", "stale"}
        safe = {key: value for key, value in (metadata or {}).items() if key in allowed}
        item = {"event_id": f"audit#{secrets.token_hex(12)}", "record_type": "audit",
                "customer_number": customer_number, "action": action, "created_at": now_iso(),
                **safe}
        if request_id:
            item["request_id"] = request_id[:120]
        self._table.put_item(Item=item, ConditionExpression="attribute_not_exists(event_id)")
        return item

    def claim(self, event_id: str, customer_number: str, action: str) -> bool:
        try:
            self._table.put_item(
                Item={"event_id": event_id, "record_type": "ledger", "customer_number": customer_number, "action": action,
                      "status": "pending", "created_at": now_iso()},
                ConditionExpression="attribute_not_exists(event_id)",
            )
            return True
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return False
            raise

    @staticmethod
    def _balance_values(customer: dict) -> dict[str, Decimal]:
        return {
            "stamps": Decimal(int(customer.get("stamps", 0))),
            "rewards": Decimal(int(customer.get("rewards_available", 0))),
        }

    def complete(self, event_id: str, previous: dict, updated: dict) -> None:
        before, after = self._balance_values(previous), self._balance_values(updated)
        self._table.update_item(
            Key={"event_id": event_id},
            UpdateExpression=("SET #status=:completed, completed_at=:now, "
                              "previous_stamps=:previous_stamps, new_stamps=:new_stamps, "
                              "previous_rewards=:previous_rewards, new_rewards=:new_rewards"),
            ConditionExpression="#status=:pending",
            ExpressionAttributeNames={"#status": "status"},
            ExpressionAttributeValues={
                ":pending": "pending", ":completed": "completed", ":now": now_iso(),
                ":previous_stamps": before["stamps"], ":new_stamps": after["stamps"],
                ":previous_rewards": before["rewards"], ":new_rewards": after["rewards"],
            },
        )

    def fail(self, event_id: str, reason: str) -> None:
        self._table.update_item(
            Key={"event_id": event_id},
            UpdateExpression="SET #status=:failed, failed_at=:now, failure_reason=:reason",
            ExpressionAttributeNames={"#status": "status"},
            ExpressionAttributeValues={":failed": "failed", ":now": now_iso(), ":reason": reason[:200]},
        )

    def record_completed(self, event_id: str, customer_number: str, action: str,
                         previous: dict, updated: dict) -> None:
        before, after = self._balance_values(previous), self._balance_values(updated)
        item = {
            "event_id": event_id, "customer_number": customer_number, "action": action,
            "status": "completed", "created_at": now_iso(), "completed_at": now_iso(),
            "previous_stamps": before["stamps"], "new_stamps": after["stamps"],
            "previous_rewards": before["rewards"], "new_rewards": after["rewards"],
        }
        try:
            self._table.put_item(Item=item, ConditionExpression="attribute_not_exists(event_id)")
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                raise

    def list_recent(self, limit: int = 100) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        args: dict[str, Any] = {}
        while True:
            response = self._table.scan(**args)
            items.extend(response.get("Items", []))
            if not response.get("LastEvaluatedKey"):
                break
            args["ExclusiveStartKey"] = response["LastEvaluatedKey"]
        visible = [item for item in items if item.get("record_type", "ledger") == "ledger"
                   and item.get("status") in (None, "completed")]
        visible.sort(key=lambda item: str(item.get("created_at", "")), reverse=True)
        return visible[:max(1, min(limit, 500))]

    def list_all(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        args: dict[str, Any] = {}
        while True:
            response = self._table.scan(**args)
            items.extend(response.get("Items", []))
            if not response.get("LastEvaluatedKey"):
                return [item for item in items if item.get("record_type", "ledger") == "ledger"
                        and item.get("status") in (None, "completed")]
            args["ExclusiveStartKey"] = response["LastEvaluatedKey"]

    def for_customer(self, customer_number: str, limit: int = 100) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        args: dict[str, Any] = {
            "IndexName": "ByCustomer",
            "KeyConditionExpression": Key("customer_number").eq(customer_number),
            "ScanIndexForward": False,
        }
        while True:
            response = self._table.query(**args)
            items.extend(response.get("Items", []))
            if not response.get("LastEvaluatedKey"):
                break
            args["ExclusiveStartKey"] = response["LastEvaluatedKey"]
        visible = [item for item in items if item.get("record_type", "ledger") == "ledger"
                   and item.get("status") in (None, "completed")]
        visible.sort(key=lambda item: str(item.get("created_at", "")), reverse=True)
        return visible[:max(1, min(limit, 500))]


class WalletRegistrationRepository:
    def __init__(self) -> None:
        settings = get_settings()
        self._table = boto3.resource("dynamodb", region_name=settings.aws_region).Table(settings.registration_table_name)

    @staticmethod
    def pass_key(pass_type_identifier: str, serial_number: str) -> str:
        return f"{pass_type_identifier}#{serial_number}"

    def register(self, device_library_id: str, pass_type_identifier: str,
                 serial_number: str, push_token: str) -> bool:
        key = self.pass_key(pass_type_identifier, serial_number)
        item = {"device_library_id": device_library_id, "pass_key": key,
                "pass_type_identifier": pass_type_identifier, "serial_number": serial_number,
                "push_token": push_token, "updated_at": now_iso()}
        try:
            self._table.put_item(Item=item, ConditionExpression="attribute_not_exists(device_library_id) AND attribute_not_exists(pass_key)")
            return True
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                raise
            self._table.update_item(Key={"device_library_id": device_library_id, "pass_key": key},
                                    UpdateExpression="SET push_token=:token, updated_at=:now",
                                    ExpressionAttributeValues={":token": push_token, ":now": now_iso()})
            return False

    def unregister(self, device_library_id: str, pass_type_identifier: str, serial_number: str) -> None:
        self._table.delete_item(Key={"device_library_id": device_library_id,
                                     "pass_key": self.pass_key(pass_type_identifier, serial_number)})

    def for_device(self, device_library_id: str) -> list[dict[str, Any]]:
        return self._table.query(KeyConditionExpression=Key("device_library_id").eq(device_library_id)).get("Items", [])

    def for_pass(self, pass_type_identifier: str, serial_number: str) -> list[dict[str, Any]]:
        return self._table.query(IndexName="ByPass", KeyConditionExpression=Key("pass_key").eq(
            self.pass_key(pass_type_identifier, serial_number))).get("Items", [])


class PromotionRepository:
    def __init__(self) -> None:
        settings = get_settings()
        self._table = boto3.resource("dynamodb", region_name=settings.aws_region).Table(
            settings.promotion_table_name
        )

    def create(self, campaign: dict[str, Any]) -> dict[str, Any]:
        self._table.put_item(Item=campaign, ConditionExpression="attribute_not_exists(id)")
        return campaign

    def get(self, campaign_id: str) -> dict[str, Any] | None:
        return self._table.get_item(Key={"id": campaign_id}, ConsistentRead=True).get("Item")

    def list_campaigns(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        args: dict[str, Any] = {}
        while True:
            response = self._table.scan(**args)
            items.extend(item for item in response.get("Items", []) if item.get("record_type") == "campaign")
            if not response.get("LastEvaluatedKey"):
                break
            args["ExclusiveStartKey"] = response["LastEvaluatedKey"]
        return sorted(items, key=lambda item: str(item.get("created_at", "")), reverse=True)

    def due(self, now_epoch: int) -> list[dict[str, Any]]:
        return [item for item in self.list_campaigns()
                if item.get("status") == "scheduled"
                and int(item.get("scheduled_epoch", 0)) <= now_epoch]

    def expiring(self, now_epoch: int) -> list[dict[str, Any]]:
        return [item for item in self.list_campaigns()
                if item.get("status") in {"sent", "partial"}
                and int(item.get("ends_epoch", 0)) <= now_epoch]

    def mark_processing(self, campaign_id: str) -> bool:
        try:
            self._table.update_item(
                Key={"id": campaign_id}, UpdateExpression="SET #status=:processing, started_at=:now",
                ConditionExpression="#status=:scheduled",
                ExpressionAttributeNames={"#status": "status"},
                ExpressionAttributeValues={":processing": "processing", ":scheduled": "scheduled", ":now": now_iso()},
            )
            return True
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return False
            raise

    def mark_complete(self, campaign_id: str, *, status: str, audience_count: int,
                      google_count: int, apple_count: int, failed_count: int) -> None:
        self._table.update_item(
            Key={"id": campaign_id},
            UpdateExpression=("SET #status=:status, sent_at=:now, audience_count=:audience, "
                              "google_count=:google, apple_device_count=:apple, failed_count=:failed"),
            ExpressionAttributeNames={"#status": "status"},
            ExpressionAttributeValues={
                ":status": status, ":now": now_iso(), ":audience": Decimal(audience_count),
                ":google": Decimal(google_count), ":apple": Decimal(apple_count),
                ":failed": Decimal(failed_count),
            },
        )

    def claim_delivery(self, campaign_id: str, customer_number: str) -> bool:
        item_id = f"delivery#{campaign_id}#{customer_number}"
        try:
            self._table.put_item(
                Item={"id": item_id, "record_type": "delivery", "campaign_id": campaign_id,
                      "customer_number": customer_number, "status": "processing", "created_at": now_iso()},
                ConditionExpression="attribute_not_exists(id)",
            )
            return True
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return False
            raise

    def complete_delivery(self, campaign_id: str, customer_number: str, *, status: str,
                          google_sent: bool, apple_devices: int, error: str = "") -> None:
        self._table.update_item(
            Key={"id": f"delivery#{campaign_id}#{customer_number}"},
            UpdateExpression=("SET #status=:status, completed_at=:now, google_sent=:google, "
                              "apple_devices=:apple, error_message=:error"),
            ExpressionAttributeNames={"#status": "status"},
            ExpressionAttributeValues={
                ":status": status, ":now": now_iso(), ":google": google_sent,
                ":apple": Decimal(apple_devices), ":error": error[:300],
            },
        )

    def delivery_customer_numbers(self, campaign_id: str) -> list[str]:
        items: list[dict[str, Any]] = []
        args: dict[str, Any] = {}
        while True:
            response = self._table.scan(**args)
            items.extend(item for item in response.get("Items", [])
                         if item.get("record_type") == "delivery"
                         and item.get("campaign_id") == campaign_id)
            if not response.get("LastEvaluatedKey"):
                return [str(item["customer_number"]) for item in items]
            args["ExclusiveStartKey"] = response["LastEvaluatedKey"]

    def mark_expired(self, campaign_id: str) -> None:
        self._table.update_item(
            Key={"id": campaign_id}, UpdateExpression="SET #status=:status, expired_at=:now",
            ExpressionAttributeNames={"#status": "status"},
            ExpressionAttributeValues={":status": "expired", ":now": now_iso()},
        )
