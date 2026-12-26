"""Shared Kafenika purchase catalogue and pure purchase-domain functions.

The module deliberately has no AWS or repository dependency.  A repository can
use :func:`build_purchase` as its immutable purchase record and then commit the
delta returned by :func:`purchase_balance`.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
import hashlib
import re
import unicodedata
from typing import Any, Mapping

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr, field_validator, model_validator

from . import membership


# These values mirror the public menu in app/templates.py.  Prices in this
# module are pesos (the templates' historical shape), and are converted to
# centavos by catalog_items().
MENU_ITEMS = [
    ("Americano", 50, None, None),
    ("Espresso", None, None, 45),
    ("Latte", 75, None, None),
    ("Capuchino", None, 70, None),
    ("Moca", None, 72, None),
    ("Espresso tónic", 78, 72, None),
    ("Cold brew", 85, 80, None),
    ("Flat white", None, None, 72),
]

PANECITOS = [
    ("Conchas", "$30"),
    ("Chocolatines", "$40"),
    ("Croassaint", "$27"),
    ("Danés", "$45"),
    ("Donas", "$32"),
]

EXTRAS = [
    ("Shot", 6),
    ("Cambio de leche", 7),
    ("Sabor", 5),
    ("Frío", 4),
]

_SIZES = ("Grande", "Mediano", "Chico")
_MIN_EVENT_ID = 12


def _slug(value: str) -> str:
    value = unicodedata.normalize("NFKD", value)
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")


def _catalog() -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for name, *prices in MENU_ITEMS:
        for size, price in zip(_SIZES, prices):
            if price is None:
                continue
            items.append({
                "id": f"{_slug(name)}-{_slug(size)}",
                "name": name,
                "size": size,
                "unit_price_cents": int(price) * 100,
                "category": "coffee",
            })
    for name, price in PANECITOS:
        amount = int(str(price).replace("$", "").strip())
        items.append({
            "id": _slug(name), "name": name, "size": None,
            "unit_price_cents": amount * 100, "category": "pastry",
        })
    for name, price in EXTRAS:
        items.append({
            "id": _slug(name), "name": name, "size": None,
            "unit_price_cents": int(price) * 100, "category": "extra",
        })
    return items


def catalog_items() -> list[dict[str, Any]]:
    """Return a fresh, stable catalogue suitable for rendering a purchase UI."""
    return [item.copy() for item in _catalog()]


_CATALOG_BY_ID = {item["id"]: item for item in _catalog()}


class PurchaseLine(BaseModel):
    model_config = ConfigDict(extra="forbid")

    product_id: StrictStr = Field(max_length=100)
    quantity: StrictInt = Field(ge=1, le=99)

    @field_validator("product_id")
    @classmethod
    def product_id_not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("product_id es obligatorio")
        return value


class PurchaseInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_id: StrictStr = Field(
        min_length=_MIN_EVENT_ID,
        max_length=100,
        pattern=r"^[A-Za-z0-9_-]+$",
    )
    business_date: date
    items: list[PurchaseLine] = Field(max_length=40)
    discount_cents: StrictInt = Field(default=0, ge=0)
    invoice_reference: StrictStr = Field(default="", max_length=120)

    @field_validator("event_id", "invoice_reference")
    @classmethod
    def trim_text(cls, value: str) -> str:
        return value.strip()

    @field_validator("event_id")
    @classmethod
    def event_id_not_blank(cls, value: str) -> str:
        if not value:
            raise ValueError("event_id es obligatorio")
        return value

    @model_validator(mode="after")
    def validate_lines(self) -> "PurchaseInput":
        # CorrectionInput applies the stricter empty-list rule after it has
        # inspected ``voided``; the base model must therefore let that subtype
        # construct an empty list first.
        if not self.items and self.__class__.__name__ != "CorrectionInput":
            raise ValueError("items no puede estar vacío")
        _ensure_unique_lines(self.items)
        return self


class CorrectionInput(PurchaseInput):
    expected_revision: StrictInt = Field(ge=1)
    reason: StrictStr = Field(min_length=1, max_length=300)
    voided: bool = False

    @field_validator("reason")
    @classmethod
    def reason_not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("reason es obligatorio")
        return value

    @model_validator(mode="after")
    def allow_empty_items_only_when_voided(self) -> "CorrectionInput":
        if not self.items and not self.voided:
            raise ValueError("items vacío sólo es válido al anular")
        # PurchaseInput's validator has already checked uniqueness for nonempty
        # lines; this branch is intentionally a no-op for a void correction.
        return self


def _ensure_unique_lines(lines: list[PurchaseLine]) -> None:
    ids = [line.product_id for line in lines]
    if len(ids) != len(set(ids)):
        raise ValueError("No se permiten productos duplicados en una compra")


def _as_input(payload: PurchaseInput | Mapping[str, Any]) -> PurchaseInput:
    if isinstance(payload, PurchaseInput):
        return payload
    return PurchaseInput.model_validate(payload)


def _is_correction(payload: Any) -> bool:
    return isinstance(payload, CorrectionInput) or (
        isinstance(payload, Mapping)
        and {"expected_revision", "reason"}.issubset(payload)
    )


def _local_today() -> date:
    # Delegate to the same configured cafe timezone used by the rest of the
    # membership domain (rather than baking a timezone into this module).
    return membership.cafe_today()


def _integer(value: Any, default: int = 0) -> int:
    if value is None:
        return default
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, Decimal):
        if value != value.to_integral_value():
            raise ValueError("Los centavos deben ser enteros")
        return int(value)
    if isinstance(value, float) and not value.is_integer():
        raise ValueError("Los centavos deben ser enteros")
    return int(value)


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _record_event_id(source_event_id: str) -> str:
    return "purchase#" + hashlib.sha256(source_event_id.encode("utf-8")).hexdigest()


def _line_from_catalog(product_id: str, quantity: int, historical: Mapping[str, Any] | None = None) -> dict[str, Any]:
    item = _CATALOG_BY_ID.get(product_id)
    if historical is not None and historical.get("product_id") == product_id:
        item = historical
    if item is None:
        raise ValueError(f"Producto inválido: {product_id}")
    unit_price = _integer(item["unit_price_cents"])
    return {
        "product_id": product_id,
        "name": item["name"],
        "size": item["size"],
        "quantity": quantity,
        "unit_price_cents": unit_price,
        "line_total_cents": unit_price * quantity,
    }


def build_purchase(
    payload: PurchaseInput | Mapping[str, Any],
    customer_number: str,
    minimum_cents: int,
    prior_purchase: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a purchase record, or a revision of ``prior_purchase``.

    ``event_id`` in the input is the backend idempotency key.  The persisted
    record receives a deterministic ``purchase#...`` key.  A correction keeps
    the original persisted key, folio placeholder and business date.
    """
    correction = _is_correction(payload)
    parsed: PurchaseInput | CorrectionInput
    if correction:
        parsed = payload if isinstance(payload, CorrectionInput) else CorrectionInput.model_validate(payload)
    else:
        parsed = _as_input(payload)
    old = prior_purchase or {}
    if parsed.business_date > _local_today():
        raise ValueError("La fecha de negocio no puede estar en el futuro")
    minimum = _integer(minimum_cents)
    if minimum < 0:
        raise ValueError("minimum_cents no puede ser negativo")
    if correction and old.get("minimum_cents") is not None:
        # A revision is evaluated against the threshold that governed the
        # original sale, even if configuration changed since then.
        minimum = _integer(old.get("minimum_cents"), minimum)

    if correction and not old:
        raise ValueError("Una corrección requiere la compra previa")
    if correction and _integer(old.get("revision"), 1) != parsed.expected_revision:
        raise ValueError("expected_revision no coincide con la revisión actual")
    if correction and "business_date" in old:
        old_date = old["business_date"]
        if isinstance(old_date, str):
            old_date = date.fromisoformat(old_date[:10])
        if parsed.business_date != old_date:
            raise ValueError("La fecha de negocio no puede cambiar en una corrección")

    old_lines = {str(line.get("product_id")): line for line in old.get("items", []) if isinstance(line, Mapping)}
    source_lines = parsed.items
    if correction and isinstance(parsed, CorrectionInput) and parsed.voided and not parsed.items:
        # A void remains a complete audit record, while its awarded stamp is
        # sticky and its qualifying status is recomputed as false below.
        source_lines = [
            PurchaseLine(product_id=pid, quantity=_integer(line.get("quantity"), 0))
            for pid, line in old_lines.items()
            if _integer(line.get("quantity"), 0) > 0
        ]
    if not source_lines:
        raise ValueError("Una compra debe contener al menos un artículo")

    lines = [_line_from_catalog(line.product_id, int(line.quantity), old_lines.get(line.product_id)) for line in source_lines]
    subtotal = sum(line["line_total_cents"] for line in lines)
    discount = _integer(parsed.discount_cents)
    # An empty correction reference intentionally clears the old reference.
    invoice_reference = parsed.invoice_reference
    if correction and isinstance(parsed, CorrectionInput) and parsed.voided:
        # Keep the item lines for audit/history, but an annulled purchase has
        # no billable amount.  This also makes the balance delta unambiguous.
        lines = [dict(line, line_total_cents=0) for line in lines]
        subtotal = 0
        discount = 0
    total = subtotal - discount
    if total < 0:
        raise ValueError("El total no puede ser negativo")

    status = "voided" if correction and isinstance(parsed, CorrectionInput) and parsed.voided else "active"
    qualifies = status == "active" and total >= minimum
    previous_awarded = _integer(old.get("awarded_stamps"), 0)
    # Once awarded, a stamp remains awarded across revisions.  A revision
    # that newly reaches the threshold can award the first stamp; lowering a
    # qualifying purchase (or voiding it) never takes that stamp back.
    awarded = max(previous_awarded, 1 if qualifies else 0) if correction else (1 if qualifies else 0)
    if not correction and awarded not in (0, 1):
        raise ValueError("awarded_stamps inválido")
    if correction and previous_awarded not in (0, 1):
        raise ValueError("awarded_stamps inválido en la compra previa")

    event_id = str(old.get("event_id")) if correction and old.get("event_id") else _record_event_id(parsed.event_id)
    created_at = old.get("created_at", _iso_now()) if correction else _iso_now()
    updated_at = _iso_now()
    business_date = old.get("business_date", parsed.business_date) if correction else parsed.business_date
    if isinstance(business_date, date) and not isinstance(business_date, datetime):
        business_date = business_date.isoformat()
    return {
        "event_id": event_id,
        "record_type": "purchase",
        "customer_number": str(customer_number),
        "ticket": str(old.get("ticket", "")) if correction else "",
        "business_date": business_date,
        "items": lines,
        "subtotal_cents": subtotal,
        "discount_cents": discount,
        "total_cents": total,
        "minimum_cents": minimum,
        "qualifies": qualifies,
        "awarded_stamps": awarded,
        "invoice_reference": invoice_reference,
        "revision": _integer(old.get("revision"), 0) + 1,
        "status": status,
        "created_at": created_at,
        "updated_at": updated_at,
        **({"correction_reason": parsed.reason} if correction else {}),
    }


def _purchase_effect(purchase: Mapping[str, Any] | None) -> tuple[int, int, int, int, bool]:
    if not purchase:
        return 0, 0, 0, 0, False
    awarded = _integer(purchase.get("awarded_stamps"), 0)
    if purchase.get("status", "active") != "active":
        # A void contributes no visit/spend/qualifying purchase, but its
        # awarded stamp remains sticky for a later reactivation revision.
        return 0, 0, 0, awarded, False
    total = _integer(purchase.get("total_cents"), 0)
    minimum = _integer(purchase.get("minimum_cents"), 0)
    qualifies = bool(purchase.get("qualifies", total >= minimum))
    return (1 if qualifies else 0, _integer(purchase.get("total_cents"), 0), 1, awarded, qualifies)


def purchase_balance(
    customer: Mapping[str, Any],
    new_purchase: Mapping[str, Any],
    prior_purchase: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Return integer/Decimal-compatible customer metrics after a purchase."""
    old_q, old_spend, old_visit, old_awarded, _ = _purchase_effect(prior_purchase)
    new_q, new_spend, new_visit, new_awarded, _ = _purchase_effect(new_purchase)
    # Stamps are sticky: corrections never decrement lifetime stamps or the
    # current cycle.  A newly qualifying correction may add its one stamp.
    stamp_delta = max(0, new_awarded - old_awarded)
    current_stamps = _integer(customer.get("stamps"), 0)
    current_rewards = _integer(customer.get("rewards_available"), 0)
    if stamp_delta:
        current_stamps += stamp_delta
        while current_stamps >= membership.REWARD_TARGET:
            current_stamps -= membership.REWARD_TARGET
            current_rewards += 1
    result = {
        "stamps": current_stamps,
        "rewards_available": current_rewards,
        "birthday_rewards_available": _integer(customer.get("birthday_rewards_available"), 0),
        "lifetime_stamps": _integer(customer.get("lifetime_stamps"), 0) + stamp_delta,
        "visits_registered": _integer(customer.get("visits_registered"), _integer(customer.get("lifetime_stamps"), 0)) + new_visit - old_visit,
        "qualifying_purchases": _integer(customer.get("qualifying_purchases"), 0) + new_q - old_q,
        "total_spend_cents": _integer(customer.get("total_spend_cents"), 0) + new_spend - old_spend,
        "last_activity": new_purchase.get("updated_at") or new_purchase.get("business_date"),
    }
    for key in ("stamps", "rewards_available", "birthday_rewards_available", "lifetime_stamps", "visits_registered", "qualifying_purchases", "total_spend_cents"):
        if result[key] < 0:
            result[key] = 0
    return result


def _json_safe(value: Any) -> Any:
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item) for item in value]
    return value


def purchase_summary(purchase: Mapping[str, Any]) -> dict[str, Any]:
    result = _json_safe(dict(purchase))
    result["id"] = result.get("event_id")
    return result

