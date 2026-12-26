from __future__ import annotations

import re
import calendar
from datetime import date, datetime
from zoneinfo import ZoneInfo
from urllib.parse import urlencode

from .config import get_settings

REWARD_TARGET = 10
CUSTOMER_STATUS_VALUES = {"active", "blocked"}


def normalized_phone(phone: str) -> str:
    """Return the comparable phone identity used to prevent duplicate accounts."""
    digits = "".join(character for character in phone if character.isdigit())
    if len(digits) == 13 and digits.startswith("521"):
        return digits[3:]
    if len(digits) == 12 and digits.startswith("52"):
        return digits[2:]
    return digits


def contact_fields(phone: str = "", email: str = "", birth_date: str = "") -> dict[str, str]:
    phone, email, birth_date = phone.strip(), email.strip().lower(), birth_date.strip()
    if not phone or not re.fullmatch(r"[+()0-9 .-]{7,30}", phone) or not 7 <= sum(c.isdigit() for c in phone) <= 15:
        raise ValueError("Escribe un teléfono válido, con 7 a 15 dígitos.")
    if not email or len(email) > 254 or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        raise ValueError("Escribe un correo electrónico válido.")
    if birth_date:
        try:
            birthday = date.fromisoformat(birth_date)
        except ValueError as exc:
            raise ValueError("Revisa la fecha de nacimiento.") from exc
        if birthday > cafe_today():
            raise ValueError("La fecha de nacimiento no puede estar en el futuro.")
        birth_date = birthday.isoformat()
    return {
        "phone": phone,
        "phone_key": normalized_phone(phone),
        "email": email,
        "birth_date": birth_date,
    }


def cafe_today() -> date:
    return datetime.now(ZoneInfo(get_settings().cafe_timezone)).date()


def is_birthday_on(birth_date: str, day: date) -> bool:
    if not birth_date:
        return False
    try:
        birthday = date.fromisoformat(str(birth_date))
    except ValueError:
        return False
    if birthday.month == day.month and birthday.day == day.day:
        return True
    return birthday.month == 2 and birthday.day == 29 and not calendar.isleap(day.year) and day.month == 2 and day.day == 28


def reward_progress(stamps: int) -> str:
    value = max(0, min(REWARD_TARGET, int(stamps)))
    return "●" * value + "○" * (REWARD_TARGET - value)


def customer_summary(customer: dict) -> dict:
    return {
        "customer_number": str(customer["customer_number"]),
        "name": str(customer["name"]),
        "phone": str(customer.get("phone", "")),
        "email": str(customer.get("email", "")),
        "birth_date": str(customer.get("birth_date", "")),
        "favorite_drink": str(customer.get("favorite_drink", "")),
        "promotions_consent": bool(customer.get("promotions_consent", False)),
        "demo": bool(customer.get("demo", False)),
        "status": str(customer.get("status", "active")),
        "stamps": int(customer.get("stamps", 0)),
        "rewards_available": int(customer.get("rewards_available", 0)),
        "birthday_rewards_available": int(customer.get("birthday_rewards_available", 0)),
        "lifetime_stamps": int(customer.get("lifetime_stamps", 0)),
        "visits_registered": int(customer.get("visits_registered", customer.get("lifetime_stamps", 0))),
        "qualifying_purchases": int(customer.get("qualifying_purchases", 0)),
        "total_spend_cents": int(customer.get("total_spend_cents", 0)),
        "progress": reward_progress(int(customer.get("stamps", 0))),
    }


def birthday_label(value: str) -> str:
    try:
        birthday = date.fromisoformat(value)
    except (ValueError, TypeError):
        return ""
    months = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre")
    return f"{birthday.day} de {months[birthday.month - 1]}"


def directions_url(address: str) -> str:
    return "https://www.google.com/maps/dir/?" + urlencode({"api": 1, "destination": address})
