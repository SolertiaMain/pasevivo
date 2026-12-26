from datetime import date, timedelta
from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.purchases import (
    CorrectionInput,
    PurchaseInput,
    build_purchase,
    catalog_items,
    purchase_balance,
    purchase_summary,
)


def payload(*, discount_cents=0, items=None, event_id="backend-event-001"):
    return PurchaseInput(
        event_id=event_id,
        business_date=date.today(),
        items=items or [{"product_id": "americano-grande", "quantity": 3}],
        discount_cents=discount_cents,
    )


def test_catalog_contains_menu_prices_and_extras_in_stable_shape():
    items = catalog_items()
    assert items == catalog_items()
    assert {item["id"] for item in items} >= {
        "americano-grande", "conchas", "shot", "cambio-de-leche"
    }
    assert next(item for item in items if item["id"] == "americano-grande")["unit_price_cents"] == 5000
    assert next(item for item in items if item["id"] == "shot")["unit_price_cents"] == 600


def test_threshold_is_inclusive_at_150_pesos():
    below = build_purchase(payload(discount_cents=1), "001", 15_000)
    exact = build_purchase(payload(), "001", 15_000)
    assert below["total_cents"] == 14_999
    assert below["qualifies"] is False and below["awarded_stamps"] == 0
    assert exact["total_cents"] == 15_000
    assert exact["qualifies"] is True and exact["awarded_stamps"] == 1


def test_quantities_and_extras_are_priced_in_centavos():
    purchase = build_purchase(
        PurchaseInput(
            event_id="backend-event-002",
            business_date=date.today(),
            items=[
                {"product_id": "shot", "quantity": 2},
                {"product_id": "conchas", "quantity": 3},
            ],
        ),
        "001",
        15_000,
    )
    assert purchase["subtotal_cents"] == 2 * 600 + 3 * 3000
    assert [line["line_total_cents"] for line in purchase["items"]] == [1200, 9000]


def test_correction_preserves_historical_price_and_sticky_stamp():
    original = build_purchase(payload(), "001", 15_000)
    correction = CorrectionInput(
        event_id="another-backend-key",
        business_date=date.today(),
        items=[{"product_id": "americano-grande", "quantity": 2}],
        expected_revision=1,
        reason="Corrección de cantidad",
    )
    revised = build_purchase(correction, "001", 15_000, original)
    assert revised["event_id"] == original["event_id"]
    assert revised["total_cents"] == 10_000
    assert revised["awarded_stamps"] == 1
    assert revised["qualifies"] is False
    assert revised["items"][0]["unit_price_cents"] == original["items"][0]["unit_price_cents"]


def test_correction_can_add_stamp_when_it_reaches_threshold_and_void_keeps_it():
    original = build_purchase(payload(discount_cents=1), "001", 15_000)
    correction = CorrectionInput(
        event_id="another-backend-key",
        business_date=date.today(),
        items=[{"product_id": "americano-grande", "quantity": 3}],
        expected_revision=1,
        reason="Se corrigió descuento",
    )
    revised = build_purchase(correction, "001", 15_000, original)
    assert revised["awarded_stamps"] == 1 and revised["qualifies"] is True
    void = build_purchase(
        CorrectionInput(
            event_id="void-key-0001",
            business_date=date.today(),
            items=[],
            expected_revision=2,
            reason="Compra anulada",
            voided=True,
        ),
        "001",
        15_000,
        revised,
    )
    assert void["status"] == "voided"
    assert void["awarded_stamps"] == 1


def test_reactivation_of_void_does_not_duplicate_sticky_stamp():
    original = build_purchase(payload(), "001", 15_000)
    void = build_purchase(
        CorrectionInput(
            event_id="void-key-0001",
            business_date=date.today(),
            items=[],
            expected_revision=1,
            reason="Compra anulada",
            voided=True,
        ),
        "001",
        15_000,
        original,
    )
    reactivated = build_purchase(
        CorrectionInput(
            event_id="react-key-0001",
            business_date=date.today(),
            items=[{"product_id": "americano-grande", "quantity": 3}],
            expected_revision=2,
            reason="Compra restaurada",
        ),
        "001",
        15_000,
        void,
    )
    state = purchase_balance({}, original)
    state = purchase_balance(state, void, original)
    state = purchase_balance(state, reactivated, void)
    assert state["lifetime_stamps"] == 1
    assert state["stamps"] == 1
    assert state["visits_registered"] == 1


def test_balance_deltas_and_legacy_defaults():
    purchase = build_purchase(payload(), "001", 15_000)
    balance = purchase_balance({}, purchase)
    assert balance["stamps"] == balance["lifetime_stamps"] == 1
    assert balance["visits_registered"] == 1
    assert balance["qualifying_purchases"] == 1
    assert balance["total_spend_cents"] == 15_000


def test_validation_rejects_duplicates_invalid_ids_future_and_negative_total():
    with pytest.raises(ValidationError):
        PurchaseInput(
            event_id="backend-event-003",
            business_date=date.today(),
            items=[
                {"product_id": "conchas", "quantity": 1},
                {"product_id": "conchas", "quantity": 2},
            ],
        )
    with pytest.raises(ValueError):
        build_purchase(
            PurchaseInput(
                event_id="backend-event-004",
                business_date=date.today(),
                items=[{"product_id": "not-a-product", "quantity": 1}],
            ),
            "001",
            15_000,
        )
    with pytest.raises(ValueError):
        build_purchase(
            PurchaseInput(
                event_id="backend-event-005",
                business_date=date.today() + timedelta(days=1),
                items=[{"product_id": "conchas", "quantity": 1}],
            ),
            "001",
            15_000,
        )
    with pytest.raises(ValueError):
        build_purchase(payload(discount_cents=30_001), "001", 15_000)


def test_purchase_summary_adds_id_and_converts_decimal():
    summary = purchase_summary({"event_id": "purchase#1", "amount": Decimal("10.00")})
    assert summary == {"event_id": "purchase#1", "amount": 10, "id": "purchase#1"}

