from __future__ import annotations

import hashlib
import io
import json
import re
import secrets
import ssl
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import boto3
import httpx
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.x509.oid import NameOID
from cryptography.hazmat.primitives.serialization import pkcs7

from .config import get_settings, get_wallet_secret
from .membership import REWARD_TARGET, birthday_label, directions_url

ASSET_DIR = Path(__file__).parent / "assets"
# Source artwork is versioned under Kafenika's own namespace.  The stable
# public Google routes are mapped to this directory by the web application.
KAFENIKA_WALLET_ASSET_DIR = ASSET_DIR / "kafenika" / "wallet-production"
# Keep v1 available to the web routes for already-issued/demo URLs. New pass
# packages and Google objects use the v2 artwork namespace exclusively.
LEGACY_STAMP_ASSET_DIR = KAFENIKA_WALLET_ASSET_DIR / "stamps-v1"
STAMP_ASSET_DIR = KAFENIKA_WALLET_ASSET_DIR / "stamps-v2"
PUBLIC_GOOGLE_LOGO_PATH = "/assets/google-wallet/logo-v2.png"
PUBLIC_GOOGLE_STAMP_PATH = "/assets/google-wallet/stamps-v2"
PASS_ASSETS = (
    "icon.png",
    "icon@2x.png",
    "icon@3x.png",
    "logo.png",
    "logo@2x.png",
    "logo@3x.png",
)
SERIAL_PREFIX = "kafenika-"
KAFENIKA_INSTAGRAM = "https://www.instagram.com/kafenika.mx/"
KAFENIKA_BRAND = "Kafenika"


class ApplePushError(RuntimeError):
    def __init__(self, status_code: int, retry_after: int = 0) -> None:
        super().__init__(f"apple_apns_http_{status_code}")
        self.status_code = status_code
        self.retry_after = retry_after


class WalletPassService:
    def __init__(self) -> None:
        self.settings = get_settings()
        self.s3 = boto3.client("s3", region_name=self.settings.aws_region)

    @staticmethod
    def serial_number(member_number: str) -> str:
        return f"{SERIAL_PREFIX}{member_number}"

    @staticmethod
    def displayed_stamps(stamps: int, rewards: int, birthday_rewards: int = 0) -> int:
        """Show the completed card only for rewards earned from stamp cycles.

        Birthday drinks share the rewards balance but must not turn the artwork
        into the tenth-stamp dog. The optional argument keeps the two-argument
        API compatible with callers that only have the ordinary reward balance.
        """
        value = max(0, min(REWARD_TARGET, int(stamps)))
        seal_rewards = max(0, int(rewards) - max(0, int(birthday_rewards)))
        return REWARD_TARGET if value == 0 and seal_rewards > 0 else value

    @staticmethod
    def strip_assets(stamps: int, rewards: int, birthday_rewards: int = 0) -> dict[str, bytes]:
        count = WalletPassService.displayed_stamps(stamps, rewards, birthday_rewards)
        sources = {
            "strip.png": STAMP_ASSET_DIR / f"strip-{count}.png",
            "strip@2x.png": STAMP_ASSET_DIR / f"strip-{count}@2x.png",
            "strip@3x.png": STAMP_ASSET_DIR / f"strip-{count}@3x.png",
        }
        missing = [str(path) for path in sources.values() if not path.exists()]
        if missing:
            raise RuntimeError(f"Required Wallet stamp asset is missing: {', '.join(missing)}")
        return {filename: path.read_bytes() for filename, path in sources.items()}

    @staticmethod
    def package_pass(files: dict[str, bytes]) -> bytes:
        """Create a signed ``.pkpass`` archive from an already-built payload."""
        manifest = json.dumps(
            {name: WalletPassService._sha1(data) for name, data in sorted(files.items())},
            separators=(",", ":"),
            sort_keys=True,
        ).encode()
        packaged = dict(files)
        packaged["manifest.json"] = manifest
        packaged["signature"] = WalletPassService._sign_manifest(manifest)
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, data in packaged.items():
                archive.writestr(name, data)
        return output.getvalue()

    @staticmethod
    def _asset_url(base_url: str, path: str) -> str:
        """Return an absolute HTTPS URL suitable for a Wallet image source."""
        base = str(base_url).rstrip("/")
        parsed = urlsplit(base)
        if parsed.scheme.lower() != "https" or not parsed.hostname:
            raise ValueError("Wallet asset URLs require an HTTPS api_base_url")
        return f"{base}{path}"

    @staticmethod
    def build_pass_json(member: dict[str, str]) -> dict[str, Any]:
        secret = get_wallet_secret()
        cafe_name = str(member.get("cafe_name") or KAFENIKA_BRAND)
        instagram = str(member.get("cafe_instagram") or KAFENIKA_INSTAGRAM)
        stamps = int(member.get("stamps", 0))
        rewards = int(member.get("rewards_available", 0))
        birthday_rewards = int(member.get("birthday_rewards_available", 0))
        minimum_cents = int(member.get("minimum_purchase_cents", 15000))
        minimum_text = f"${minimum_cents / 100:,.2f} MXN"
        displayed_stamps = WalletPassService.displayed_stamps(stamps, rewards, birthday_rewards)
        active = member.get("status", "active") == "active" and member.get("voided") != "true"
        reward_change_message = (
            f"¡Feliz cumpleaños! Gracias por ser parte de {cafe_name}. "
            "Te regalamos una bebida gratis. Premios disponibles: %@."
            if birthday_rewards else
            f"Gracias por elegirnos y ser parte de {cafe_name}. "
            "Te regalamos una bebida gratis. Premios disponibles: %@."
        )
        occasion_field = ({"key": "birthdayReward", "label": "REGALO DE CUMPLEAÑOS",
                           "value": "¡Una bebida gratis para ti! 🎂"}
                          if birthday_rewards else
                          {"key": "favorite", "label": "FAVORITA",
                           "value": member.get("favorite_drink") or "Tu bebida favorita"})
        promotion_active = False
        if member.get("promotion_id") and member.get("promotion_ends_at"):
            try:
                promotion_active = datetime.fromisoformat(
                    str(member["promotion_ends_at"]).replace("Z", "+00:00")
                ).astimezone(timezone.utc) > datetime.now(timezone.utc)
            except ValueError:
                promotion_active = False
        payload: dict[str, Any] = {
            "formatVersion": 1,
            "passTypeIdentifier": secret["pass_type_identifier"],
            "teamIdentifier": secret["team_identifier"],
            "organizationName": cafe_name,
            "serialNumber": WalletPassService.serial_number(member["customer_number"]),
            "description": f"Tarjeta de recompensas de {cafe_name}",
            "backgroundColor": "rgb(7, 27, 69)",
            "foregroundColor": "rgb(248, 250, 252)",
            "labelColor": "rgb(220, 231, 242)",
            "sharingProhibited": True,
            "suppressStripShine": True,
            "voided": not active,
            "webServiceURL": member["api_base_url"].rstrip("/"),
            "authenticationToken": member["wallet_auth_token"],
            "barcodes": [
                {
                    "format": "PKBarcodeFormatQR",
                    "message": member["scan_url"],
                    "messageEncoding": "iso-8859-1",
                }
            ],
            "storeCard": {
                "headerFields": [
                    {
                        "key": "rewards",
                        "label": "BEBIDAS GRATIS",
                        "value": rewards,
                        "changeMessage": reward_change_message,
                    }
                ],
                "primaryFields": [],
                "secondaryFields": [
                    {
                        "key": "stamps",
                        "label": "SELLOS",
                        "value": f"{displayed_stamps} de {REWARD_TARGET}",
                        "changeMessage": "¡Nuevo café! Tu tarjeta ahora tiene %@ sellos.",
                    },
                    {"key": "customer", "label": "CLIENTE", "value": member["name"]},
                ],
                "auxiliaryFields": [
                    occasion_field,
                    {"key": "customerNumber", "label": "NÚMERO", "value": f"KC-{member['customer_number']}"},
                ],
                "backFields": [
                    {
                        "key": "howItWorks",
                        "label": "CÓMO FUNCIONA",
                        "value": f"Presenta este QR al pagar. Los tickets de {minimum_text} o más otorgan un sello; los menores registran una visita. Con 10 sellos recibes una bebida gratis.",
                    },
                    {
                        "key": "privacy",
                        "label": "PRIVACIDAD",
                        "value": "El QR contiene una URL con un token aleatorio y no expone tus datos de contacto.",
                    },
                    {
                        "key": "contact",
                        "label": "CONTACTO DEL EMISOR",
                        "value": member.get("cafe_contact_email") or instagram,
                    },
                    {
                        "key": "instagram",
                        "label": "INSTAGRAM",
                        "value": instagram,
                    },
                ],
            },
        }
        birthday = birthday_label(str(member.get("birth_date", "")))
        if birthday:
            payload["storeCard"]["backFields"].append({"key": "birthday", "label": "CUMPLEAÑOS", "value": birthday})
        if member.get("cafe_address"):
            address = str(member["cafe_address"])
            payload["storeCard"]["backFields"].insert(0, {"key": "address", "label": "UBICACIÓN", "value": address})
            payload["storeCard"]["backFields"].append({"key": "directions", "label": "CÓMO LLEGAR", "value": directions_url(address)})
        if promotion_active:
            promotion_field = {
                "key": "promotion", "label": "PROMOCIÓN",
                "value": member.get("promotion_discount") or member.get("promotion_title"),
            }
            payload["storeCard"]["auxiliaryFields"].insert(0, promotion_field)
            payload["storeCard"]["backFields"].insert(0, {
                "key": "promotionDetails", "label": str(member.get("promotion_title", "PROMOCIÓN")).upper(),
                "value": (f"{member.get('promotion_body', '')}\n"
                          f"Válida hasta: {member.get('promotion_ends_at', '')}"),
            })
        if member.get("cafe_latitude") and member.get("cafe_longitude"):
            relevant_text = "Tu tarjeta está lista para sumar un sello."
            if promotion_active:
                promotion_label = str(
                    member.get("promotion_discount") or member.get("promotion_title") or "Promoción"
                ).strip()
                relevant_text = f"{promotion_label} disponible cerca de aquí."
            payload["locations"] = [
                {
                    "latitude": float(member["cafe_latitude"]),
                    "longitude": float(member["cafe_longitude"]),
                    "relevantText": relevant_text,
                }
            ]
            payload["maxDistance"] = 250
        return payload

    @staticmethod
    def _sha1(data: bytes) -> str:
        return hashlib.sha1(data, usedforsecurity=False).hexdigest()

    @staticmethod
    def _sign_manifest(manifest: bytes) -> bytes:
        secret = get_wallet_secret()
        WalletPassService.validate_signing_material(secret)
        certificate = x509.load_pem_x509_certificate(secret["certificate_pem"].encode())
        wwdr = x509.load_pem_x509_certificate(secret["wwdr_certificate_pem"].encode())
        password = secret.get("private_key_password")
        private_key = serialization.load_pem_private_key(
            secret["private_key_pem"].encode(),
            password=password.encode() if password else None,
        )
        return (
            pkcs7.PKCS7SignatureBuilder()
            .set_data(manifest)
            .add_signer(certificate, private_key, hashes.SHA256())
            .add_certificate(wwdr)
            .sign(
                serialization.Encoding.DER,
                [pkcs7.PKCS7Options.DetachedSignature, pkcs7.PKCS7Options.Binary],
            )
        )

    @staticmethod
    def validate_signing_material(secret: dict[str, str], *, now: datetime | None = None) -> None:
        """Fail closed when Apple signing credentials do not describe this pass.

        This is a local preflight only: it parses the configured material and
        never contacts Apple or writes credentials anywhere.  It catches the
        common production mistakes (wrong pass type/team, expired certificate,
        mismatched private key, or unrelated WWDR intermediate) before a job
        starts uploading a pass.
        """
        required = {
            "pass_type_identifier", "team_identifier", "certificate_pem",
            "private_key_pem", "wwdr_certificate_pem",
        }
        missing = sorted(required - secret.keys())
        if missing:
            raise ValueError(f"Apple Wallet signing material is missing: {', '.join(missing)}")
        try:
            certificate = x509.load_pem_x509_certificate(secret["certificate_pem"].encode())
            wwdr = x509.load_pem_x509_certificate(secret["wwdr_certificate_pem"].encode())
            private_key = serialization.load_pem_private_key(
                secret["private_key_pem"].encode(),
                password=(secret.get("private_key_password") or "").encode() or None,
            )
        except (ValueError, TypeError) as exc:
            raise ValueError("Apple Wallet signing material is not valid PEM") from exc

        instant = now or datetime.now(timezone.utc)
        if instant.tzinfo is None:
            instant = instant.replace(tzinfo=timezone.utc)
        instant = instant.astimezone(timezone.utc)
        cert_start = certificate.not_valid_before_utc
        cert_end = certificate.not_valid_after_utc
        wwdr_start = wwdr.not_valid_before_utc
        wwdr_end = wwdr.not_valid_after_utc
        if not cert_start <= instant <= cert_end:
            raise ValueError("Apple Wallet certificate is outside its validity window")
        if not wwdr_start <= instant <= wwdr_end:
            raise ValueError("Apple WWDR certificate is outside its validity window")

        user_ids = certificate.subject.get_attributes_for_oid(NameOID.USER_ID)
        if not user_ids or user_ids[0].value != str(secret["pass_type_identifier"]):
            raise ValueError("Apple certificate UID does not match pass_type_identifier")
        organizational_units = certificate.subject.get_attributes_for_oid(NameOID.ORGANIZATIONAL_UNIT_NAME)
        if not organizational_units or organizational_units[0].value != str(secret["team_identifier"]):
            raise ValueError("Apple certificate OU does not match team_identifier")
        if not hasattr(private_key, "public_key") or (
            private_key.public_key().public_bytes(
                serialization.Encoding.DER,
                serialization.PublicFormat.SubjectPublicKeyInfo,
            )
            != certificate.public_key().public_bytes(
                serialization.Encoding.DER,
                serialization.PublicFormat.SubjectPublicKeyInfo,
            )
        ):
            raise ValueError("Apple Wallet private key does not match certificate")
        if certificate.issuer != wwdr.subject:
            raise ValueError("Apple Wallet certificate is not issued by the configured WWDR certificate")

    def build_pkpass(
        self,
        member: dict[str, str],
        photo_assets: dict[str, bytes] | None = None,
    ) -> bytes:
        files = {
            "pass.json": json.dumps(
                self.build_pass_json(member),
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode()
        }
        for filename in PASS_ASSETS:
            path = STAMP_ASSET_DIR / filename
            if not path.exists():
                raise RuntimeError(f"Required Wallet asset is missing: {path}")
            files[filename] = path.read_bytes()
        files.update(self.strip_assets(
            int(member.get("stamps", 0)),
            int(member.get("rewards_available", 0)),
            int(member.get("birthday_rewards_available", 0)),
        ))
        if photo_assets:
            files.update(photo_assets)

        return self.package_pass(files)

    def generate_and_store(
        self,
        member: dict[str, str],
        photo_assets: dict[str, bytes] | None = None,
    ) -> str:
        member_number = member["customer_number"]
        key = f"passes/{member_number}/kafenika-{member_number}.pkpass"
        self.s3.put_object(
            Bucket=self.settings.bucket_name,
            Key=key,
            Body=self.build_pkpass(member, photo_assets),
            ContentType="application/vnd.apple.pkpass",
            ContentDisposition=f'attachment; filename="kafenika-rewards-{member_number}.pkpass"',
            CacheControl="no-store",
            ServerSideEncryption="AES256",
        )
        return key

    def store_profile_photo(self, member_number: str, photo: bytes) -> str:
        key = f"members/{member_number}/profile-{secrets.token_hex(12)}.jpg"
        self.s3.put_object(
            Bucket=self.settings.bucket_name,
            Key=key,
            Body=photo,
            ContentType="image/jpeg",
            CacheControl="private, max-age=3600",
            ServerSideEncryption="AES256",
        )
        return key

    def download_profile_photo(self, key: str) -> bytes:
        return self.s3.get_object(Bucket=self.settings.bucket_name, Key=key)["Body"].read()

    def create_download_url(self, key: str) -> str:
        return self.s3.generate_presigned_url(
            "get_object",
            Params={
                "Bucket": self.settings.bucket_name,
                "Key": key,
                "ResponseContentType": "application/vnd.apple.pkpass",
                "ResponseContentDisposition": f'attachment; filename="{key.rsplit("/", 1)[-1]}"',
            },
            ExpiresIn=self.settings.presigned_url_ttl_seconds,
        )

    def create_photo_url(self, key: str) -> str:
        return self.s3.generate_presigned_url(
            "get_object",
            Params={
                "Bucket": self.settings.bucket_name,
                "Key": key,
                "ResponseContentType": "image/jpeg",
            },
            ExpiresIn=self.settings.presigned_url_ttl_seconds,
        )

    @staticmethod
    def send_update_notification(push_token: str) -> int:
        if not re.fullmatch(r"[0-9a-fA-F]{32,256}", push_token):
            raise ValueError("Invalid Wallet push token")
        secret = get_wallet_secret()
        context = ssl.create_default_context()
        with tempfile.NamedTemporaryFile(mode="w", suffix=".pem") as cert_file, tempfile.NamedTemporaryFile(
            mode="w", suffix=".pem"
        ) as key_file:
            cert_file.write(secret["certificate_pem"])
            cert_file.write("\n")
            cert_file.write(secret["wwdr_certificate_pem"])
            key_file.write(secret["private_key_pem"])
            cert_file.flush()
            key_file.flush()
            context.load_cert_chain(
                certfile=cert_file.name,
                keyfile=key_file.name,
                password=secret.get("private_key_password") or None,
            )
        with httpx.Client(http2=True, verify=context, timeout=10) as client:
            response = client.post(
                f"https://api.push.apple.com/3/device/{push_token}",
                headers={"apns-topic": secret["pass_type_identifier"]},
                content=b"{}",
            )
        if response.status_code not in {200, 410}:
            # Preserve status and retry delay without retaining provider diagnostics.
            from .google_wallet import retry_after_seconds
            raise ApplePushError(response.status_code,
                                 retry_after_seconds(response.headers.get("Retry-After", "")))
        return response.status_code
