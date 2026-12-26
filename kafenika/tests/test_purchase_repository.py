from hashlib import sha256

import pytest
from botocore.exceptions import ClientError

from app.membership import cafe_today
from app.purchases import PurchaseInput, CorrectionInput, build_purchase, purchase_balance
from app.repository import EventCollisionError
from test_dynamodb import repositories, _customer


def _receipt_request(event_id, quantity=2, **changes):
    return dict(event_id=event_id, business_date=cafe_today(), items=[dict(product_id="latte-grande", quantity=quantity)], **changes)


def _commit(repo, activity, customer, payload, prior=None, wallet_job=True):
    purchase = build_purchase(payload, "001", 15000, prior_purchase=prior)
    event_id = "purchase-event#" + sha256(payload.event_id.encode()).hexdigest()
    metadata = {"purchase_id": purchase["event_id"], "request_hash": sha256(payload.model_dump_json().encode()).hexdigest(),
                "purchase_before": prior or {}, "purchase_after": purchase, "correction_reason": getattr(payload, "reason", "")}
    updated = repo.commit_purchase(customer, purchase=purchase, prior_purchase=prior,
                                   fields=purchase_balance(customer, purchase, prior_purchase=prior), event_id=event_id,
                                   action="purchase_correction" if prior else ("stamp" if purchase["awarded_stamps"] else "visit"),
                                   activities=activity, audit_fields=metadata, wallet_job=wallet_job)
    return updated, activity.get(purchase["event_id"]), event_id


def test_dynamodb_ticket_counter_and_corrections_are_atomic(repositories):
    repo, activity = repositories
    original = _customer(repo)
    # The tenth stamp and the receipt are created in one transaction.
    payload = PurchaseInput(**_receipt_request("first-transaction-001"))
    updated, receipt, ledger_id = _commit(repo, activity, original, payload)
    assert receipt["ticket"] == "KC-T000001"
    assert updated["stamps"] == 0 and updated["rewards_available"] == 1
    assert activity.get(ledger_id)["purchase_after"]["ticket"] == receipt["ticket"]
    assert activity.get(ledger_id)["previous_stamps"] == 9
    assert activity.get("job#" + ledger_id)["status"] == "pending"
    replay, repeated, _ = _commit(repo, activity, original, payload)
    assert repeated["ticket"] == receipt["ticket"] and replay["rewards_available"] == 1
    with pytest.raises(EventCollisionError):
        _commit(repo, activity, original, PurchaseInput(**_receipt_request("first-transaction-001", quantity=1)))
    stale_payload = PurchaseInput(**_receipt_request("stale-transaction-002"))
    with pytest.raises(ClientError):
        _commit(repo, activity, original, stale_payload)
    assert activity.get("purchase-counter")["last_number"] == 1
    assert len(activity.list_purchases()) == 1

    correction = CorrectionInput(**_receipt_request("correction-003", quantity=1,
                                                    expected_revision=1, reason="Ajuste de cantidad"))
    adjusted, new_receipt, correction_event = _commit(repo, activity, updated, correction, receipt, wallet_job=False)
    assert new_receipt["revision"] == 2 and new_receipt["ticket"] == receipt["ticket"]
    assert new_receipt["awarded_stamps"] == 1 and not new_receipt["qualifies"]
    assert adjusted["rewards_available"] == 1
    assert adjusted["total_spend_cents"] == 7500
    assert activity.get(correction_event)["purchase_before"]["total_cents"] == 15000
    assert activity.get("job#" + correction_event) is None
    assert activity.get("purchase-counter")["last_number"] == 1
    with pytest.raises(ClientError):
        _commit(repo, activity, adjusted, CorrectionInput(**_receipt_request("correction-stale-004", quantity=1,
                   expected_revision=1, reason="Revisión anterior")), receipt, wallet_job=False)

    third, next_receipt, _ = _commit(repo, activity, adjusted, PurchaseInput(**_receipt_request("next-transaction-005", quantity=1)), wallet_job=False)
    assert next_receipt["ticket"] == "KC-T000002"
    assert third["stamps"] == 0 and third["visits_registered"] == 11
    assert len(activity.list_purchases("001")) == 2
