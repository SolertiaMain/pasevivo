from __future__ import annotations

import json
import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

import boto3


DEFAULT_STAFF_API_KEY = "solertiacafe"
MIN_PRODUCTION_STAFF_KEY_LENGTH = 32
_PRODUCTION_ENVIRONMENTS = frozenset({"prod", "production"})


@dataclass(frozen=True)
class Settings:
    customer_table_name: str
    registration_table_name: str
    activity_table_name: str
    promotion_table_name: str
    bucket_name: str
    wallet_secret_arn: str
    google_wallet_secret_arn: str
    google_wallet_issuer_id: str
    google_wallet_class_suffix: str
    staff_secret_arn: str
    public_base_url: str
    aws_region: str
    presigned_url_ttl_seconds: int
    cafe_name: str
    cafe_city: str
    cafe_contact_email: str
    cafe_timezone: str
    staff_api_key: str
    customer_start_number: str
    cafe_latitude: float | None
    cafe_longitude: float | None
    image_dir: Path
    cafe_address: str
    cafe_instagram: str
    birthday_rewards_enabled: bool
    enrollment_enabled: bool
    apple_pass_type_id: str
    apple_team_id: str
    scheduler_indexes_enabled: bool
    minimum_purchase_cents: int


def _optional_float(name: str) -> float | None:
    value = os.getenv(name, "").strip()
    return float(value) if value else None


def is_aws_runtime() -> bool:
    """Return whether the process is running in an AWS managed runtime."""
    return bool(os.getenv("AWS_LAMBDA_FUNCTION_NAME") or os.getenv("AWS_EXECUTION_ENV"))


def is_production_runtime() -> bool:
    """Treat AWS Lambda and an explicit production environment as production.

    The local development fallback is intentionally retained for the local app and
    tests, while a production process must use the Secrets Manager credential.
    """
    environment = os.getenv("CAFE_ENV", "").strip().lower()
    return environment in _PRODUCTION_ENVIRONMENTS or is_aws_runtime()


def _configured_public_base(value: str) -> str:
    value = value.strip().rstrip("/")
    if not value:
        return ""
    parsed = urlsplit(value)
    if (
        parsed.scheme.lower() not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise RuntimeError("PUBLIC_BASE_URL must be an absolute HTTP(S) URL without credentials or query data")
    try:
        parsed.port
    except ValueError as exc:
        raise RuntimeError("PUBLIC_BASE_URL has an invalid port") from exc
    if is_production_runtime() and parsed.scheme.lower() != "https":
        raise RuntimeError("PUBLIC_BASE_URL must use HTTPS in production")
    return value


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings(
        customer_table_name=os.getenv("CUSTOMER_TABLE_NAME", os.getenv("MEMBER_TABLE_NAME", "local-kafenika-customers")),
        registration_table_name=os.getenv("REGISTRATION_TABLE_NAME", "local-kafenika-wallet-registrations"),
        activity_table_name=os.getenv("ACTIVITY_TABLE_NAME", "local-kafenika-reward-activity"),
        promotion_table_name=os.getenv("PROMOTION_TABLE_NAME", "local-kafenika-promotions"),
        bucket_name=os.getenv("BUCKET_NAME", "local-kafenika-rewards"),
        wallet_secret_arn=os.getenv("WALLET_SECRET_ARN", "pasevivo/kafenika/apple-wallet"),
        google_wallet_secret_arn=os.getenv("GOOGLE_WALLET_SECRET_ARN", ""),
        google_wallet_issuer_id=os.getenv("GOOGLE_WALLET_ISSUER_ID", ""),
        google_wallet_class_suffix=os.getenv("GOOGLE_WALLET_CLASS_SUFFIX", ""),
        staff_secret_arn=os.getenv("STAFF_SECRET_ARN", ""),
        public_base_url=os.getenv("PUBLIC_BASE_URL", "").rstrip("/"),
        aws_region=os.getenv("AWS_REGION", "us-east-1"),
        presigned_url_ttl_seconds=int(os.getenv("PRESIGNED_URL_TTL_SECONDS", "900")),
        cafe_name=os.getenv("CAFE_NAME", "Kafenika Coffee Rehab"),
        cafe_city=os.getenv("CAFE_CITY", "Ciudad de México, CDMX"),
        cafe_contact_email=os.getenv("CAFE_CONTACT_EMAIL", ""),
        cafe_timezone=os.getenv("CAFE_TIMEZONE", "America/Mexico_City"),
        staff_api_key=os.getenv("CAFE_STAFF_API_KEY", DEFAULT_STAFF_API_KEY),
        customer_start_number=os.getenv("CAFE_CUSTOMER_START_NUMBER", "001"),
        cafe_latitude=_optional_float("CAFE_LATITUDE"),
        cafe_longitude=_optional_float("CAFE_LONGITUDE"),
        cafe_address=os.getenv("CAFE_ADDRESS", "C. Amberes 24, Juárez, Cuauhtémoc, 06600 Ciudad de México, CDMX, México"),
        cafe_instagram=os.getenv("CAFE_INSTAGRAM", "https://www.instagram.com/kafenika.mx/"),
        birthday_rewards_enabled=os.getenv("BIRTHDAY_REWARDS_ENABLED", "true").lower() == "true",
        enrollment_enabled=os.getenv("ENROLLMENT_ENABLED", "true").lower() == "true",
        apple_pass_type_id=os.getenv("APPLE_PASS_TYPE_ID", "pass.com.pasevivo.kafenika.loyalty"),
        apple_team_id=os.getenv("APPLE_TEAM_ID", "LY46NBJ9S4"),
        scheduler_indexes_enabled=os.getenv("SCHEDULER_INDEXES_ENABLED", "false").lower() == "true",
        minimum_purchase_cents=int(os.getenv("CAFE_MINIMUM_PURCHASE_CENTS", "15000")),
        image_dir=Path(os.getenv("CAFE_IMAGE_DIR", Path(__file__).parents[1] / "images")),
    )


def validate_runtime_config(settings: Settings | None = None) -> None:
    """Validate configuration that must fail closed before serving production traffic.

    The application startup hook should call it before accepting requests.  In
    production it also resolves the staff secret once so a missing, malformed,
    short, or development-default credential fails startup instead of leaving an
    apparently healthy service that can never authenticate staff.
    """
    current = settings or get_settings()
    if current.minimum_purchase_cents <= 0:
        raise RuntimeError("CAFE_MINIMUM_PURCHASE_CENTS must be positive")
    if not is_production_runtime():
        return
    if not current.staff_secret_arn.strip():
        raise RuntimeError("STAFF_SECRET_ARN is required in production")
    # A configured public URL is optional for API Gateway events, where
    # trusted_base_url() can derive and verify the execute-api context.  When it
    # is present, reject malformed or plaintext values immediately.
    _configured_public_base(current.public_base_url)
    get_staff_credentials()


@lru_cache(maxsize=1)
def get_wallet_secret() -> dict[str, str]:
    settings = get_settings()
    response = boto3.client("secretsmanager", region_name=settings.aws_region).get_secret_value(
        SecretId=settings.wallet_secret_arn
    )
    payload = response.get("SecretString")
    if not payload:
        raise RuntimeError("Wallet secret must be JSON stored as SecretString")
    secret = json.loads(payload)
    required = {
        "pass_type_identifier",
        "team_identifier",
        "organization_name",
        "certificate_pem",
        "private_key_pem",
        "wwdr_certificate_pem",
    }
    missing = sorted(required - secret.keys())
    if missing:
        raise RuntimeError(f"Wallet secret is missing: {', '.join(missing)}")
    if is_production_runtime() and (not settings.apple_pass_type_id or secret["pass_type_identifier"] != settings.apple_pass_type_id):
        raise RuntimeError("Kafenika Apple Pass Type ID does not match its configured identity")
    if is_production_runtime() and secret["team_identifier"] != settings.apple_team_id:
        raise RuntimeError("Kafenika Apple Team ID does not match its configured identity")
    return secret


@lru_cache(maxsize=1)
def get_google_service_account() -> dict[str, str]:
    settings = get_settings()
    if not settings.google_wallet_secret_arn:
        raise RuntimeError("Google Wallet is not configured")
    response = boto3.client("secretsmanager", region_name=settings.aws_region).get_secret_value(
        SecretId=settings.google_wallet_secret_arn
    )
    payload = response.get("SecretString")
    if not payload:
        raise RuntimeError("Google Wallet credential must be stored as SecretString")
    service_account = json.loads(payload)
    required = {"client_email", "private_key", "private_key_id"}
    missing = sorted(required - service_account.keys())
    if missing:
        raise RuntimeError(f"Google service account credential is missing: {', '.join(missing)}")
    return service_account


@lru_cache(maxsize=1)
def get_staff_credentials() -> tuple[str, str]:
    """Return the technical signing key and the staff's login password."""
    settings = get_settings()
    if not settings.staff_secret_arn:
        if is_production_runtime():
            raise RuntimeError("Staff key must come from STAFF_SECRET_ARN in production")
        return settings.staff_api_key, settings.staff_api_key
    response = boto3.client("secretsmanager", region_name=settings.aws_region).get_secret_value(
        SecretId=settings.staff_secret_arn
    )
    payload = response.get("SecretString")
    if not payload:
        raise RuntimeError("Staff secret must be stored as SecretString")
    credentials = json.loads(payload)
    key = credentials.get("staff_api_key", "")
    if not isinstance(key, str) or not key:
        raise RuntimeError("Staff secret is missing staff_api_key")
    if is_production_runtime() and (
        key == DEFAULT_STAFF_API_KEY or len(key) < MIN_PRODUCTION_STAFF_KEY_LENGTH
    ):
        raise RuntimeError("Staff secret is too short or uses the development default")
    password = credentials.get("staff_login_password", key)
    if not isinstance(password, str) or not password or len(password) > 256:
        raise RuntimeError("Staff login password is invalid")
    if is_production_runtime() and password == DEFAULT_STAFF_API_KEY:
        raise RuntimeError("Staff login password uses the development default")
    return key, password


def get_staff_key() -> str:
    return get_staff_credentials()[0]


def get_staff_login_password() -> str:
    return get_staff_credentials()[1]
