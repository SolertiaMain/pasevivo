from __future__ import annotations

import base64
import hashlib
import json
import logging
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

from .config import get_google_service_account, get_settings
from .membership import REWARD_TARGET, birthday_label, directions_url
from .wallet_pass import (
    KAFENIKA_BRAND,
    KAFENIKA_INSTAGRAM,
    PUBLIC_GOOGLE_LOGO_PATH,
    PUBLIC_GOOGLE_STAMP_PATH,
    WalletPassService,
)

logger = logging.getLogger(__name__)

API_BASE = "https://walletobjects.googleapis.com/walletobjects/v1"
SAVE_BASE = "https://pay.google.com/gp/v/save"
TOKEN_URL = "https://oauth2.googleapis.com/token"
WALLET_SCOPE = "https://www.googleapis.com/auth/wallet_object.issuer"


def _base64url(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def sign_jwt(service_account: dict[str, str], claims: dict[str, Any]) -> str:
    header = {
        "alg": "RS256",
        "typ": "JWT",
        "kid": service_account["private_key_id"],
    }
    encoded_header = _base64url(json.dumps(header, separators=(",", ":")).encode())
    encoded_claims = _base64url(json.dumps(claims, separators=(",", ":")).encode())
    signing_input = f"{encoded_header}.{encoded_claims}".encode()
    private_key = serialization.load_pem_private_key(
        service_account["private_key"].encode(), password=None
    )
    signature = private_key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
    return f"{encoded_header}.{encoded_claims}.{_base64url(signature)}"


class GoogleWalletError(RuntimeError):
    def __init__(self, message: str, *, status_code: int | None = None,
                 retry_after: int = 0, notification_quota: bool | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retry_after = retry_after
        self.notification_quota = notification_quota


def retry_after_seconds(value: str) -> int:
    try:
        return min(86400, max(0, int(value)))
    except (ValueError, TypeError):
        try:
            return min(86400, max(0, int((parsedate_to_datetime(value) - datetime.now(timezone.utc)).total_seconds())))
        except (ValueError, TypeError, OverflowError):
            return 0


class GoogleWalletService:
    def __init__(
        self,
        issuer_id: str | None = None,
        class_suffix: str | None = None,
        service_account: dict[str, str] | None = None,
    ) -> None:
        settings = get_settings()
        self.issuer_id = issuer_id if issuer_id is not None else settings.google_wallet_issuer_id
        self.class_suffix = (
            class_suffix if class_suffix is not None else settings.google_wallet_class_suffix
        )
        self._provided_service_account = service_account
        self._access_token = ""
        self._access_token_expires = 0
        self._class_ready = False

    @property
    def enabled(self) -> bool:
        settings = get_settings()
        return bool(
            self.issuer_id
            and self.class_suffix
            and (self._provided_service_account is not None or settings.google_wallet_secret_arn)
        )

    @property
    def class_id(self) -> str:
        return f"{self.issuer_id}.{self.class_suffix}"

    def object_id(self, customer_number: str) -> str:
        return f"{self.issuer_id}.kafenika_customer_{customer_number}"

    def _service_account(self) -> dict[str, str]:
        return self._provided_service_account or get_google_service_account()

    @staticmethod
    def _localized(value: str) -> dict[str, dict[str, str]]:
        return {"defaultValue": {"language": "es-MX", "value": value}}

    @staticmethod
    def _template_item(field_path: str) -> dict[str, Any]:
        return {"firstValue": {"fields": [{"fieldPath": field_path}]}}

    def build_class_template_info(self) -> dict[str, Any]:
        item = self._template_item
        return {
            "cardTemplateOverride": {
                "cardRowTemplateInfos": [
                    {
                        "twoItems": {
                            "startItem": item("object.textModulesData['progress']"),
                            "endItem": item("object.textModulesData['rewards']"),
                        }
                    }
                ]
            }
        }

    def build_class(self, customer: dict[str, Any]) -> dict[str, Any]:
        asset_base_url = str(customer["api_base_url"]).rstrip("/")
        cafe_name = str(customer.get("cafe_name") or KAFENIKA_BRAND)
        logo_uri = WalletPassService._asset_url(asset_base_url, PUBLIC_GOOGLE_LOGO_PATH)
        hero_uri = WalletPassService._asset_url(asset_base_url, f"{PUBLIC_GOOGLE_STAMP_PATH}/0.png")
        return {
            "id": self.class_id,
            "issuerName": cafe_name,
            "programName": "Recompensas",
            "reviewStatus": "UNDER_REVIEW",
            "programLogo": {
                "sourceUri": {"uri": logo_uri},
                "contentDescription": self._localized(f"Logotipo de {cafe_name}"),
            },
            "heroImage": {
                "sourceUri": {"uri": hero_uri},
                "contentDescription": self._localized(
                    "Diez sellos para completar tu tarjeta de recompensas"
                ),
            },
            "accountNameLabel": "Cliente",
            "accountIdLabel": "Número",
            "hexBackgroundColor": "#071B45",
            "classTemplateInfo": self.build_class_template_info(),
            "homepageUri": {
                "uri": asset_base_url,
                "description": cafe_name,
            },
        }

    def build_object(self, customer: dict[str, Any]) -> dict[str, Any]:
        number = str(customer["customer_number"])
        stamps = int(customer.get("stamps", 0))
        rewards = int(customer.get("rewards_available", 0))
        birthday_rewards = int(customer.get("birthday_rewards_available", 0))
        displayed_stamps = WalletPassService.displayed_stamps(stamps, rewards, birthday_rewards)
        state = "ACTIVE" if customer.get("status", "active") == "active" else "INACTIVE"
        favorite = str(customer.get("favorite_drink", "")).strip() or "Por descubrir"
        base_url = str(customer["api_base_url"]).rstrip("/")
        cafe_name = str(customer.get("cafe_name") or KAFENIKA_BRAND)
        instagram = str(customer.get("cafe_instagram") or KAFENIKA_INSTAGRAM)
        hero_uri = WalletPassService._asset_url(
            base_url, f"{PUBLIC_GOOGLE_STAMP_PATH}/{displayed_stamps}.png"
        )
        modules = [
            {
                "id": "progress",
                "header": "Sellos",
                "body": f"{displayed_stamps} de {REWARD_TARGET}",
            },
            {
                "id": "favorite_drink",
                "header": "Bebida favorita",
                "body": favorite,
            },
            {
                "id": "rewards",
                "header": "Bebidas gratis",
                "body": str(rewards),
            },
            {
                "id": "visits",
                "header": "Visitas",
                "body": str(int(customer.get("visits_registered", customer.get("lifetime_stamps", 0)))),
            },
            {
                "id": "purchase_rule",
                "header": "Cómo obtener sellos",
                "body": f"Un sello por ticket de ${int(customer.get('minimum_purchase_cents', 15000)) / 100:,.2f} MXN o más.",
            },
        ]
        if birthday_rewards:
            modules.append(
                {
                    "id": "birthday_reward",
                    "header": "Regalo de cumpleaños",
                    "body": f"Tienes una bebida de cumpleaños disponible en {cafe_name}.",
                }
            )
        promotion_active = False
        if customer.get("promotion_id") and customer.get("promotion_ends_at"):
            try:
                ends = datetime.fromisoformat(str(customer["promotion_ends_at"]).replace("Z", "+00:00"))
                promotion_active = bool(ends.tzinfo) and ends > datetime.now(timezone.utc)
            except ValueError:
                pass
        if promotion_active and state == "ACTIVE":
            modules.insert(0, {
                "id": "active_promotion",
                "header": str(customer.get("promotion_title", "Promoción")),
                "body": (f"{customer.get('promotion_discount', '')} · "
                         f"{customer.get('promotion_body', '')}"),
            })
        payload = {
            "id": self.object_id(number),
            "classId": self.class_id,
            "state": state,
            "accountName": str(customer["name"]),
            "accountId": f"KC-{number}",
            "loyaltyPoints": {
                "label": "Sellos",
                "balance": {"int": stamps},
            },
            "secondaryLoyaltyPoints": {
                "label": "Premios",
                "balance": {"int": rewards},
            },
            "barcode": {
                "type": "QR_CODE",
                "value": str(customer["scan_url"]),
                "alternateText": f"CLIENTE KC-{number}",
            },
            "textModulesData": modules,
            "heroImage": {
                "sourceUri": {"uri": hero_uri},
                "contentDescription": self._localized(
                    f"{displayed_stamps} de {REWARD_TARGET} sellos"
                ),
            },
            "linksModuleData": {
                "uris": [
                    {
                        "id": "menu",
                        "uri": f"{base_url}/menu",
                        "description": "Ver el menú",
                    },
                    {
                        "id": "instagram",
                        "uri": instagram,
                        "description": "Instagram",
                    },
                ]
            },
        }
        birthday = birthday_label(str(customer.get("birth_date", "")))
        if birthday:
            payload["textModulesData"].append({"id": "birthday", "header": "Cumpleaños", "body": birthday})
        if customer.get("cafe_address"):
            address = str(customer["cafe_address"])
            payload["textModulesData"].append({"id": "address", "header": "Ubicación", "body": address})
            payload["linksModuleData"]["uris"].append({"id": "directions", "uri": directions_url(address), "description": "Cómo llegar"})
        if customer.get("cafe_latitude") and customer.get("cafe_longitude"):
            payload["merchantLocations"] = [
                {
                    "latitude": float(customer["cafe_latitude"]),
                    "longitude": float(customer["cafe_longitude"]),
                }
            ]
        return payload

    @staticmethod
    def activity_message(previous: dict[str, Any], customer: dict[str, Any],
                         action: str, event_id: str) -> dict[str, Any]:
        """Describe the actual transaction, never infer it from a stale last_activity."""
        stamps = int(customer.get("stamps", 0))
        rewards = int(customer.get("rewards_available", 0))
        remaining = REWARD_TARGET - stamps
        cafe_name = str(customer.get("cafe_name") or KAFENIKA_BRAND)
        if action == "birthday_reward":
            header = "¡Feliz cumpleaños!"
            body = f"Hoy celebramos contigo. Tienes una bebida gratis de cumpleaños en {cafe_name}."
        elif action == "stamp" and rewards > int(previous.get("rewards_available", 0)):
            header = "¡Tu bebida gratis está lista!"
            body = f"Completaste {REWARD_TARGET} sellos. Presenta tu tarjeta en {cafe_name} y disfruta tu premio."
        elif action == "stamp":
            header = "¡Nueva visita, nuevo sello!"
            left = "Te falta 1 sello" if remaining == 1 else f"Te faltan {remaining} sellos"
            body = f"Gracias por volver a {cafe_name}. Llevas {stamps} de {REWARD_TARGET} sellos. {left} para una bebida gratis."
        elif action == "redeem":
            header = "¡Disfruta tu bebida!"
            gift = " de cumpleaños" if int(previous.get("birthday_rewards_available", 0)) > 0 else ""
            balance = ("No tienes bebidas pendientes de canjear." if rewards == 0 else
                       "Te queda 1 bebida gratis." if rewards == 1 else
                       f"Te quedan {rewards} bebidas gratis.")
            body = f"Canjeaste tu bebida gratis{gift} en {cafe_name}. {balance}"
        else:
            raise ValueError(f"Unsupported Wallet activity: {action}")
        return {
            "id": "kafenika_" + hashlib.sha256(event_id.encode()).hexdigest()[:32],
            "header": header,
            "body": body,
            "messageType": "TEXT_AND_NOTIFY",
        }

    def _token(self) -> str:
        if self._access_token and time.time() < self._access_token_expires - 60:
            return self._access_token
        service_account = self._service_account()
        now = int(time.time())
        assertion = sign_jwt(
            service_account,
            {
                "iss": service_account["client_email"],
                "scope": WALLET_SCOPE,
                "aud": TOKEN_URL,
                "iat": now,
                "exp": now + 3600,
            },
        )
        response = httpx.post(
            TOKEN_URL,
            data={
                "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                "assertion": assertion,
            },
            timeout=15,
        )
        if response.status_code != 200:
            raise GoogleWalletError(
                f"google_oauth_http_{response.status_code}", status_code=response.status_code,
                retry_after=retry_after_seconds(response.headers.get("Retry-After", "")),
            )
        body = response.json()
        self._access_token = str(body["access_token"])
        self._access_token_expires = now + int(body.get("expires_in", 3600))
        return self._access_token

    def _request(
        self,
        method: str,
        url: str,
        *,
        allow_not_found: bool = False,
        allow_conflict: bool = False,
        **kwargs: Any,
    ) -> httpx.Response:
        supplied_headers = kwargs.pop("headers", {})
        headers = {**supplied_headers, "Authorization": f"Bearer {self._token()}"}
        response = httpx.request(method, url, headers=headers, timeout=20, **kwargs)
        allowed = (allow_not_found and response.status_code == 404) or (
            allow_conflict and response.status_code == 409
        )
        if response.status_code >= 400 and not allowed:
            # Inspect only to classify, never retain/log a provider response body.
            quota = any(marker in response.text.lower() for marker in
                        ("quotaexceeded", "quota_exceeded", "quota exceeded"))
            raise GoogleWalletError(
                f"google_wallet_http_{response.status_code}",
                status_code=response.status_code,
                retry_after=retry_after_seconds(response.headers.get("Retry-After", "")),
                notification_quota=quota,
            )
        return response

    def ensure_class(self, customer: dict[str, Any]) -> None:
        if self._class_ready:
            return
        resource_url = f"{API_BASE}/loyaltyClass/{self.class_id}"
        current = self._request("GET", resource_url, allow_not_found=True)
        desired = self.build_class(customer)
        if current.status_code == 404:
            self._request(
                "POST",
                f"{API_BASE}/loyaltyClass",
                json=desired,
                allow_conflict=True,
            )
        else:
            current_data = current.json()
            design_changed = any(
                (
                    current_data.get("programName") != desired["programName"],
                    current_data.get("issuerName") != desired["issuerName"],
                    current_data.get("hexBackgroundColor") != desired["hexBackgroundColor"],
                    current_data.get("programLogo", {}).get("sourceUri", {}).get("uri")
                    != desired["programLogo"]["sourceUri"]["uri"],
                    current_data.get("heroImage", {}).get("sourceUri", {}).get("uri")
                    != desired["heroImage"]["sourceUri"]["uri"],
                    current_data.get("classTemplateInfo") != desired["classTemplateInfo"],
                )
            )
            if design_changed:
                patch = {key: value for key, value in desired.items() if key != "id"}
                self._request("PATCH", resource_url, json=patch)
        self._class_ready = True

    def provision(self, customer: dict[str, Any]) -> str:
        self.ensure_class(customer)
        object_id = self.object_id(str(customer["customer_number"]))
        resource_url = f"{API_BASE}/loyaltyObject/{object_id}"
        current = self._request("GET", resource_url, allow_not_found=True)
        if current.status_code == 404:
            created = self._request("POST", f"{API_BASE}/loyaltyObject", json=self.build_object(customer),
                                    allow_conflict=True)
            if created.status_code == 409:
                patch = self.build_object(customer)
                patch.pop("id")
                patch.pop("classId")
                self._request("PATCH", resource_url, json=patch)
        else:
            patch = self.build_object(customer)
            patch.pop("id")
            patch.pop("classId")
            self._request("PATCH", resource_url, json=patch)
        return self.save_url(object_id)

    def update_if_created(self, customer: dict[str, Any], *,
                          message: dict[str, Any] | None = None) -> bool:
        object_id = self.object_id(str(customer["customer_number"]))
        resource_url = f"{API_BASE}/loyaltyObject/{object_id}"
        current = self._request("GET", resource_url, allow_not_found=True)
        if current.status_code == 404:
            return False
        messages = current.json().get("messages", [])
        if message and any(item.get("id") == message["id"] for item in messages):
            message = None
        patch = self.build_object(customer)
        patch.pop("id")
        patch.pop("classId")
        # Field notifications expose Google's raw balance rendering (e.g. "int: 0").
        # Update balances silently and send our own transaction message separately.
        if message and len(messages) >= 10:
            patch["messages"] = [dict(item, messageType="TEXT") for item in messages[-9:]]
        self._request("PATCH", resource_url, json=patch)
        if message:
            try:
                self._request("POST", f"{resource_url}/addMessage", json={"message": message})
            except GoogleWalletError as exc:
                # Google permits only three notifying messages per pass per 24 hours.
                # Keep the message on the pass even when the push quota is exhausted.
                quota_error = exc.notification_quota if exc.notification_quota is not None else (exc.status_code == 429 or any(
                    marker in str(exc).lower()
                    for marker in ("quotaexceeded", "quota_exceeded", "quota exceeded")
                ))
                if not quota_error:
                    raise
                logger.info("Google Wallet push quota exhausted; saving message without push")
                self._request("POST", f"{resource_url}/addMessage",
                              json={"message": dict(message, messageType="TEXT")})
        return True

    def save_url(self, object_id: str) -> str:
        service_account = self._service_account()
        token = sign_jwt(
            service_account,
            {
                "iss": service_account["client_email"],
                "aud": "google",
                "typ": "savetowallet",
                "iat": int(time.time()),
                "origins": [],
                "payload": {
                    "loyaltyObjects": [
                        {"id": object_id, "classId": self.class_id}
                    ]
                },
            },
        )
        return f"{SAVE_BASE}/{token}"
