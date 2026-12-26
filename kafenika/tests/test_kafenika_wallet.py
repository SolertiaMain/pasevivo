import json
import zipfile
from io import BytesIO

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from datetime import datetime, timedelta, timezone

from app.google_wallet import GoogleWalletService
from app.wallet_pass import (
    KAFENIKA_WALLET_ASSET_DIR,
    SERIAL_PREFIX,
    STAMP_ASSET_DIR,
    WalletPassService,
)


CUSTOMER = {
    "customer_number": "042",
    "name": "Ana García",
    "favorite_drink": "Latte",
    "stamps": 9,
    "rewards_available": 0,
    "lifetime_stamps": 19,
    "status": "active",
    "api_base_url": "https://wallet.kafenika.example",
    "scan_url": "https://wallet.kafenika.example/scan/042/opaque-scan-token",
    "wallet_auth_token": "opaque-wallet-token",
    "cafe_name": "Kafenika",
    "cafe_contact_email": "hola@kafenika.mx",
    "cafe_address": "Monterrey, NL",
    "cafe_latitude": "25.6469678",
    "cafe_longitude": "-100.2868598",
}


def test_kafenika_assets_cover_all_pass_images_and_stamp_balances():
    assert KAFENIKA_WALLET_ASSET_DIR.is_dir()
    assert {f"strip-{count}.png" for count in range(11)} <= {
        path.name for path in STAMP_ASSET_DIR.glob("strip-*.png")
        if "@" not in path.name
    }
    assert {"icon.png", "icon@2x.png", "icon@3x.png", "logo.png", "logo@2x.png", "logo@3x.png"} <= {
        path.name for path in STAMP_ASSET_DIR.iterdir()
    }


def test_apple_payload_uses_persistent_kafenika_identity_qr_location_and_instagram(monkeypatch):
    monkeypatch.setattr(
        "app.wallet_pass.get_wallet_secret",
        lambda: {
            "pass_type_identifier": "pass.com.kafenika.rewards",
            "team_identifier": "TEAM123",
            "organization_name": "Kafenika",
        },
    )
    payload = WalletPassService.build_pass_json(CUSTOMER)

    assert SERIAL_PREFIX == "kafenika-"
    assert payload["serialNumber"] == "kafenika-042"
    assert payload["organizationName"] == "Kafenika"
    assert "logoText" not in payload
    assert payload["backgroundColor"] == "rgb(7, 27, 69)"
    assert payload["labelColor"] == "rgb(220, 231, 242)"
    assert payload["barcodes"][0]["message"] == CUSTOMER["scan_url"]
    assert payload["storeCard"]["secondaryFields"][0]["value"] == "9 de 10"
    assert {field["key"] for field in payload["storeCard"]["backFields"]} >= {"address", "instagram"}
    assert payload["locations"] == [{
        "latitude": 25.6469678,
        "longitude": -100.2868598,
        "relevantText": "Tu tarjeta está lista para sumar un sello.",
    }]


def test_google_loyalty_payload_uses_https_kafenika_assets_qr_and_location():
    service = GoogleWalletService(issuer_id="123456", class_suffix="kafenika_v1", service_account={})
    klass = service.build_class(CUSTOMER)
    obj = service.build_object(CUSTOMER)

    assert obj["id"] == "123456.kafenika_customer_042"
    assert obj["classId"] == "123456.kafenika_v1"
    assert obj["loyaltyPoints"] == {"label": "Sellos", "balance": {"int": 9}}
    assert obj["barcode"]["value"] == CUSTOMER["scan_url"]
    assert klass["programLogo"]["sourceUri"]["uri"] == (
        "https://wallet.kafenika.example/assets/google-wallet/logo-v2.png"
    )
    assert klass["programName"] == "Recompensas"
    assert "tacita" not in json.dumps(klass, ensure_ascii=False).lower()
    assert klass["hexBackgroundColor"] == "#071B45"
    assert obj["heroImage"]["sourceUri"]["uri"].endswith("/assets/google-wallet/stamps-v2/9.png")
    assert {link["id"] for link in obj["linksModuleData"]["uris"]} >= {"instagram"}
    assert obj["merchantLocations"] == [{"latitude": 25.6469678, "longitude": -100.2868598}]


def test_wallet_image_sources_reject_plain_http():
    insecure = CUSTOMER | {"api_base_url": "http://wallet.kafenika.example"}
    service = GoogleWalletService(issuer_id="123456", class_suffix="kafenika_v1", service_account={})
    with pytest.raises(ValueError, match="HTTPS"):
        service.build_class(insecure)


def test_birthday_reward_does_not_show_the_tenth_stamp_dog(monkeypatch):
    monkeypatch.setattr(
        "app.wallet_pass.get_wallet_secret",
        lambda: {
            "pass_type_identifier": "pass.com.kafenika.rewards",
            "team_identifier": "TEAM123",
            "organization_name": "Kafenika",
        },
    )
    birthday = CUSTOMER | {
        "stamps": 0,
        "rewards_available": 1,
        "birthday_rewards_available": 1,
    }
    apple = WalletPassService.build_pass_json(birthday)
    google = GoogleWalletService(issuer_id="123456", class_suffix="kafenika_v1", service_account={})
    google_payload = google.build_object(birthday)
    assert apple["storeCard"]["secondaryFields"][0]["value"] == "0 de 10"
    assert google_payload["heroImage"]["sourceUri"]["uri"].endswith("/stamps-v2/0.png")


def test_package_pass_contains_manifest_and_signature(monkeypatch):
    monkeypatch.setattr(WalletPassService, "_sign_manifest", staticmethod(lambda _: b"signature"))
    archive = WalletPassService.package_pass({"pass.json": b"{}", "logo.png": b"logo"})
    with zipfile.ZipFile(BytesIO(archive)) as package:
        manifest = json.loads(package.read("manifest.json"))
        assert set(manifest) == {"logo.png", "pass.json"}
        assert package.read("signature") == b"signature"


def test_apple_signing_preflight_validates_synthetic_certificate(monkeypatch):
    now = datetime.now(timezone.utc)
    wwdr_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    wwdr_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Synthetic Apple WWDR")])
    wwdr = (
        x509.CertificateBuilder()
        .subject_name(wwdr_name)
        .issuer_name(wwdr_name)
        .public_key(wwdr_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=365))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(wwdr_key, hashes.SHA256())
    )
    leaf_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    leaf_name = x509.Name([
        x509.NameAttribute(NameOID.USER_ID, "pass.com.kafenika.rewards"),
        x509.NameAttribute(NameOID.ORGANIZATIONAL_UNIT_NAME, "TEAM123"),
        x509.NameAttribute(NameOID.COMMON_NAME, "Synthetic Pass Type ID"),
    ])
    leaf = (
        x509.CertificateBuilder()
        .subject_name(leaf_name)
        .issuer_name(wwdr_name)
        .public_key(leaf_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=30))
        .sign(wwdr_key, hashes.SHA256())
    )
    pem = lambda value: value.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption(),
    )
    secret = {
        "pass_type_identifier": "pass.com.kafenika.rewards",
        "team_identifier": "TEAM123",
        "certificate_pem": leaf.public_bytes(serialization.Encoding.PEM).decode(),
        "private_key_pem": pem(leaf_key).decode(),
        "wwdr_certificate_pem": wwdr.public_bytes(serialization.Encoding.PEM).decode(),
    }
    WalletPassService.validate_signing_material(secret, now=now)
    monkeypatch.setattr("app.wallet_pass.get_wallet_secret", lambda: secret)
    assert WalletPassService._sign_manifest(b'{"pass.json":"hash"}')
