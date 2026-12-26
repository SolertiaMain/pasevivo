import json
import zipfile
from datetime import date, datetime, timedelta, timezone
from io import BytesIO
from types import SimpleNamespace

import pytest
import httpx

from app.membership import is_birthday_on, reward_progress
from app.google_wallet import GoogleWalletService
from app.wallet_pass import PASS_ASSETS, STAMP_ASSET_DIR, WalletPassService


CUSTOMER = {
    "customer_number": "001", "name": "María García", "favorite_drink": "Flat white",
    "stamps": 4, "rewards_available": 1, "lifetime_stamps": 14, "status": "active",
    "api_base_url": "https://cafe.example.com", "scan_url": "https://cafe.example.com/scan/001/token",
    "wallet_auth_token": "wallet-token", "cafe_name": "Bruma Café",
    "cafe_city": "Monterrey, NL", "cafe_contact_email": "hola@bruma.mx",
}


def wallet_secret():
    return {"pass_type_identifier": "pass.com.example.kafenika",
            "team_identifier": "TEAM123456", "organization_name": "Bruma Café"}


def promotion_request(*, now: datetime | None = None, **changes):
    current = now or datetime.now(timezone.utc)
    payload = {
        "title": "Tarde de café para {nombre}",
        "body": "Hola {nombre}, disfruta {descuento} en tu bebida favorita.",
        "discount": "20% de descuento",
        "scheduled_for": current.isoformat(),
        "ends_at": (current + timedelta(days=7)).isoformat(),
        "filters": {"min_stamps": 0, "min_lifetime_visits": 0,
                    "min_recent_purchases": 0, "recent_days": 30,
                    "inactive_days": None, "favorite_drink": ""},
    }
    payload.update(changes)
    return payload


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def prototype(monkeypatch):
    from app import local, main
    monkeypatch.setattr(main, "repo", local.LocalRepository())
    monkeypatch.setattr(main, "activities", local.LocalActivities())
    monkeypatch.setattr(main, "registrations", local.LocalRegistrations())
    monkeypatch.setattr(main, "promotions", local.LocalPromotions())
    monkeypatch.setattr(main, "wallet", local.LocalWallet())
    monkeypatch.setattr(main, "google_wallet", local.LocalGoogleWallet())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test") as client:
        yield client, main


async def enroll(client, **changes):
    data = {"name": "María García", "phone": "+52 81 1234 5678",
            "email": "maria@example.com", "birth_date": "1992-02-29",
            "favorite_drink": "Flat white", "consent": "yes", "promotions_consent": "yes", **changes}
    return await client.post("/api/customers", data=data, follow_redirects=False)


def purchase_request(event_id, *, quantity=2, **changes):
    from app.membership import cafe_today
    from app.purchases import catalog_items
    latte = next(item for item in catalog_items() if item["name"] == "Latte" and item["unit_price_cents"] == 7500)
    return {"event_id": event_id, "business_date": cafe_today().isoformat(),
            "items": [{"product_id": latte["id"], "quantity": quantity}], **changes}


def staff_session_headers(main):
    return {"Cookie": f"{main.STAFF_SESSION_COOKIE}={main.staff_session_token()}"}


@pytest.mark.anyio
async def test_registration_is_primary_and_public(prototype):
    client, main = prototype
    page = await client.get("/")
    assert page.status_code == 200
    for text in ("Tu café. Tu tarjeta. Tu Kafenika.", "Registrarme", "Crear mi tarjeta", "10 sellos = 1 bebida", 'name="consent"', "/privacidad"):
        assert text in page.text
    assert 'name="staff_key"' not in page.text
    issued = await enroll(client)
    assert issued.status_code == 303
    assert issued.headers["location"].endswith("/customer/001/" + main.repo.get("001")["access_token"])
    customer = main.repo.get("001")
    assert customer["stamps"] == 0
    assert customer["rewards_available"] == 0
    assert customer["email"] == "maria@example.com"


@pytest.mark.anyio
async def test_https_and_sensitive_response_security_headers(prototype):
    client, _ = prototype
    redirected = await client.get("http://public.example/health", follow_redirects=False)
    assert redirected.status_code == 308
    # Redirect authority comes from configuration, never the caller's Host.
    assert redirected.headers["location"].startswith("https://example.com/")
    secure = await client.get("https://public.example/health")
    assert secure.status_code == 200
    assert secure.headers["strict-transport-security"].startswith("max-age=31536000")
    assert secure.headers["referrer-policy"] == "no-referrer"
    assert secure.headers["x-frame-options"] == "DENY"


@pytest.mark.anyio
async def test_registration_validation_and_menu(prototype):
    client, main = prototype
    assert (await enroll(client, email="incorrecto")).status_code == 422
    assert (await enroll(client, phone="12")).status_code == 422
    assert main.repo.last_number == 0
    menu = await client.get("/menu")
    assert menu.status_code == 200
    for item in ("Espresso", "Flat white", "Americano", "Espresso tónic", "Cold brew", "Conchas", "Croassaint"):
        assert item in menu.text
    assert menu.text.count('class="menu-price"') == 10
    assert '<span>Grande</span><strong>$50</strong>' in menu.text
    assert '<span>Chico</span><strong>$45</strong>' in menu.text
    assert '<span>Mediano</span><strong>$80</strong>' in menu.text
    assert not any(f"{size} —" in menu.text for size in ("G", "M", "C"))


@pytest.mark.anyio
async def test_registration_rejects_phone_already_associated(prototype):
    client, main = prototype
    assert (await enroll(client, phone="+52 81 1234 5678")).status_code == 303
    duplicate = await enroll(
        client,
        name="Otra Persona",
        phone="8112345678",
        email="otra@example.com",
    )
    assert duplicate.status_code == 409
    assert "Ya hay una cuenta asociada a este número de celular." in duplicate.text
    assert 'value="8112345678"' in duplicate.text
    assert main.repo.last_number == 1
    assert len(main.repo.list_customers()) == 1
    assert (await enroll(client, phone="8111111111", email="otra@example.com")).status_code == 303


@pytest.mark.anyio
async def test_failed_registration_releases_phone_for_retry(prototype, monkeypatch):
    client, main = prototype
    original = main.wallet.generate_and_store

    def fail_once(customer):
        raise RuntimeError("temporary pass failure")

    monkeypatch.setattr(main.wallet, "generate_and_store", fail_once)
    assert (await enroll(client)).status_code == 500
    monkeypatch.setattr(main.wallet, "generate_and_store", original)
    retry = await enroll(client)
    assert retry.status_code == 303
    assert len(main.repo.list_customers()) == 1


@pytest.mark.anyio
async def test_pass_download_retains_private_customer_card(prototype):
    client, main = prototype
    issued = await enroll(client)
    customer = main.repo.get("001")
    access_token = customer["access_token"]
    page = await client.get(f"/customer/001/{access_token}")
    assert page.status_code == 200
    pass_url = f"https://example.com/wallet/001/{access_token}/kafenika.pkpass"
    assert f'href="{pass_url}"' in page.text
    assert (await client.get(f"/customer/002/{access_token}")).status_code == 404
    assert (await client.get(f"/wallet/001/{access_token}")).status_code == 405
    downloaded = await client.post(f"/wallet/001/{access_token}", follow_redirects=False)
    assert downloaded.status_code == 303
    assert downloaded.headers["location"] == pass_url
    direct = await client.get(f"/wallet/001/{access_token}/kafenika.pkpass")
    assert direct.status_code == 200
    assert direct.headers["content-type"] == "application/vnd.apple.pkpass"
    assert direct.headers["content-disposition"] == 'inline; filename="kafenika-001.pkpass"'
    assert direct.headers["cache-control"] == "no-store"
    assert (await client.get("/wallet/001/incorrect/kafenika.pkpass")).status_code == 404
    assert main.repo.get("001")["access_token"] == access_token
    assert (await client.get(issued.headers["location"])).status_code == 200
    assert (await client.post(f"/wallet/001/{access_token}", follow_redirects=False)).status_code == 303
    regenerated = await client.post("/api/customers/001/regenerate-pass-access",
                                    headers={"X-Staff-Key": "solertiacafe"})
    assert regenerated.status_code == 200
    assert (await client.get(regenerated.json()["customer_url"])).status_code == 200
    assert main.repo.get("001")["scan_token"] == customer["scan_token"]


@pytest.mark.anyio
async def test_customer_can_add_google_wallet_pass(prototype, monkeypatch):
    client, main = prototype

    class FakeGoogleWallet:
        enabled = True
        provisioned = None

        def provision(self, customer):
            self.provisioned = customer
            return "https://pay.google.com/gp/v/save/signed-token"

        @staticmethod
        def update_if_created(customer, *, message=None):
            return True

    google = FakeGoogleWallet()
    monkeypatch.setattr(main, "google_wallet", google)
    assert (await enroll(client)).status_code == 303
    customer = main.repo.get("001")
    access_token = customer["access_token"]
    page = await client.get(f"/customer/001/{access_token}")
    assert page.status_code == 200
    assert "Agregar a Google Wallet" in page.text
    assert f'/google-wallet/001/{access_token}' in page.text
    assert f'href="https://example.com/wallet/001/{access_token}/kafenika.pkpass"' in page.text
    assert 'class="wallet-action google-wallet-button"' in page.text
    assert "/assets/google-wallet/add-badge-es-419-v1.png" in page.text
    button = await client.get("/assets/google-wallet/add-badge-es-419-v1.png")
    hero = await client.get("/assets/google-wallet/hero-v1.png")
    assert button.status_code == 200 and button.headers["content-type"] == "image/png"
    assert hero.status_code == 200 and hero.headers["content-type"] == "image/png"

    response = await client.get(f"/google-wallet/001/{access_token}", follow_redirects=False)
    assert response.status_code == 302
    assert response.headers["location"] == "https://pay.google.com/gp/v/save/signed-token"
    assert google.provisioned["scan_url"].endswith(f"/scan/001/{customer['scan_token']}")


@pytest.mark.anyio
async def test_tenth_stamp_creates_reward_and_refreshes_wallet(prototype, monkeypatch):
    client, main = prototype

    class TrackingGoogleWallet:
        enabled = True

        def __init__(self):
            self.updated = []
            self.messages = []

        def update_if_created(self, customer, *, message=None):
            self.updated.append(customer)
            self.messages.append(message)
            return True

    google = TrackingGoogleWallet()
    monkeypatch.setattr(main, "google_wallet", google)
    assert (await enroll(client)).status_code == 303
    customer = main.repo.items["001"]
    customer.update(stamps=9, lifetime_stamps=9)
    main.registrations.register("device", "pass.com.example.kafenika", WalletPassService.serial_number("001"), "a" * 64)
    response = await client.post(f"/api/scan/001/{customer['scan_token']}/purchases",
                           headers={"X-Staff-Key": "solertiacafe"}, json=purchase_request("event-tenth-stamp-001"))
    assert response.status_code == 200
    assert "Décimo sello" in response.text
    updated = main.repo.get("001")
    assert int(updated["stamps"]) == 0
    assert int(updated["rewards_available"]) == 1
    assert int(updated["lifetime_stamps"]) == 10
    assert google.updated[-1]["stamps"] == 0
    assert google.updated[-1]["rewards_available"] == 1
    assert google.updated[-1]["lifetime_stamps"] == 10
    assert google.messages[-1]["header"] == "¡Tu bebida gratis está lista!"
    assert "Completaste 10 sellos" in google.messages[-1]["body"]
    await client.post(f"/api/scan/001/{customer['scan_token']}/purchases",
                      headers={"X-Staff-Key": "solertiacafe"}, json=purchase_request("event-tenth-stamp-001"))
    assert len(google.messages) == 1
    await client.post(f"/api/scan/001/{customer['scan_token']}/redeem",
                      data={"staff_key": "solertiacafe", "event_id": "event-redeem-reward-001"})
    assert google.messages[-1]["header"] == "¡Disfruta tu bebida!"
    assert "No tienes bebidas pendientes" in google.messages[-1]["body"]


@pytest.mark.anyio
async def test_scan_is_protected_idempotent_and_can_redeem(prototype):
    client, main = prototype
    assert (await enroll(client)).status_code == 303
    customer = main.repo.get("001"); token = customer["scan_token"]
    public_card = await client.get(f"/scan/001/{token}")
    assert public_card.status_code == 200 and "Hola, María." in public_card.text
    assert "Visitas registradas" in public_card.text and "Tu QR permanente" in public_card.text
    assert "María García" not in public_card.text
    assert (await client.get("/scan/001/wrong")).status_code == 404
    assert (await client.post(f"/api/scan/001/{token}/stamp",
                       data={"staff_key": "wrong", "event_id": "event-protected-001"})).status_code == 403
    data = purchase_request("event-idempotent-001")
    headers = {"X-Staff-Key": "solertiacafe"}
    assert (await client.post(f"/api/scan/001/{token}/stamp", data={"staff_key": "solertiacafe", "event_id": "legacy-blocked-001"})).status_code == 409
    assert (await client.post(f"/api/scan/001/{token}/purchases", headers=headers, json=data)).status_code == 200
    assert (await client.post(f"/api/scan/001/{token}/purchases", headers=headers, json=data)).status_code == 200
    assert int(main.repo.get("001")["stamps"]) == 1
    ledger = (await client.get("/api/customers", headers={"X-Staff-Key": "solertiacafe"})).json()["activity"]
    assert len(ledger) == 1
    assert {k: ledger[0][k] for k in ("customer_number", "action", "created_at", "status", "previous_stamps", "new_stamps", "previous_rewards", "new_rewards")} == {
        "customer_number": "001", "action": "stamp", "created_at": ledger[0]["created_at"],
        "status": "completed", "previous_stamps": 0, "new_stamps": 1,
        "previous_rewards": 0, "new_rewards": 0,
    }
    assert ledger[0]["total_cents"] == 15000
    main.repo.items["001"]["rewards_available"] = 1
    reward_terminal = await client.get(f"/scan/001/{token}", headers=staff_session_headers(main))
    assert "Tiene una bebida gratis disponible" in reward_terminal.text
    assert "pregúntale si desea canjear" in reward_terminal.text
    old_access_token = main.repo.get("001")["access_token"]
    redeemed = await client.post(f"/api/scan/001/{token}/redeem",
                           data={"staff_key": "solertiacafe", "event_id": "event-redeem-001"})
    assert redeemed.status_code == 200
    secured = main.repo.get("001")
    assert int(secured["rewards_available"]) == 0
    assert secured["scan_token"] == token and secured["access_token"] == old_access_token
    assert (await client.get(f"/scan/001/{token}")).status_code == 200
    assert (await client.get(f"/customer/001/{old_access_token}")).status_code == 200
    client.cookies.clear()
    assert (await client.post("/api/customers/001/regenerate-pass-access")).status_code == 403
    history_before = main.activities.list_recent()
    regenerated = await client.post("/api/customers/001/regenerate-pass-access",
                                    headers={"X-Staff-Key": "solertiacafe"})
    assert regenerated.status_code == 200
    regenerated_data = regenerated.json()
    assert (await client.get(regenerated_data["customer_url"])).status_code == 200
    regenerated_scan = await client.get(regenerated_data["staff_scan_url"], headers=staff_session_headers(main))
    assert regenerated_scan.status_code == 200
    assert "María García" in regenerated_scan.text
    assert main.repo.get("001")["scan_token"] == token
    assert len(main.activities.list_recent()) == len(history_before) + 1
    assert any(item["action"] == "regenerate_pass_access" for item in main.activities.list_recent())


@pytest.mark.anyio
async def test_admin_summary_hides_tokens(prototype):
    client, main = prototype
    assert (await enroll(client)).status_code == 303
    assert (await client.get("/api/customers")).status_code == 403
    response = await client.get("/api/customers", headers={"X-Staff-Key": "solertiacafe"})
    assert response.status_code == 200
    cookie = response.headers["set-cookie"]
    assert "kafenika_staff_session=" in cookie and "HttpOnly" in cookie and "SameSite=strict" in cookie
    assert response.json()["summary"] == {"total": 1, "active": 1, "stamps": 0, "rewards": 0}
    customer = response.json()["customers"][0]
    assert "scan_token" not in customer and "wallet_auth_token" not in customer
    assert customer["staff_scan_url"].endswith("/staff/customers/001/scan")
    assert main.repo.get("001")["scan_token"] not in response.text


@pytest.mark.anyio
async def test_customer_terminal_details_are_private_and_have_specific_history(prototype):
    client, main = prototype
    assert (await enroll(client)).status_code == 303
    assert (await enroll(client, name="Ana López", phone="8111111111",
                         email="ana@example.com")).status_code == 303
    first = main.repo.get("001")
    terminal = await client.get(f"/scan/001/{first['scan_token']}")
    assert terminal.status_code == 200
    assert "maria@example.com" not in terminal.text
    assert "+52 81 1234 5678" not in terminal.text
    assert "Hola, María." in terminal.text
    assert "Visitas registradas" in terminal.text
    assert 'id="customer-activity-rows"' not in terminal.text
    assert (await client.get("/api/customers/001/details")).status_code == 403
    for number, event_id in (("001", "event-customer-one"), ("002", "event-customer-two")):
        customer = main.repo.get(number)
        response = await client.post(f"/api/scan/{number}/{customer['scan_token']}/purchases",
                                     headers={"X-Staff-Key": "solertiacafe"}, json=purchase_request(event_id))
        assert response.status_code == 200
    details = await client.get("/api/customers/BC-001/details",
                               headers={"X-Staff-Key": "solertiacafe"})
    assert details.status_code == 200
    assert details.json()["customer"]["email"] == "maria@example.com"
    assert [item["customer_number"] for item in details.json()["activity"]] == ["001"]
    assert details.headers["cache-control"] == "no-store"
    authorized_terminal = await client.get(f"/scan/001/{first['scan_token']}",
                                           headers=staff_session_headers(main))
    assert 'id="customer-activity-rows"' in authorized_terminal.text
    assert 'id="regenerate-links"' in authorized_terminal.text


def test_store_card_payload_uses_visual_stamp_strip_and_qr(monkeypatch):
    monkeypatch.setattr("app.wallet_pass.get_wallet_secret", wallet_secret)
    payload = WalletPassService.build_pass_json(CUSTOMER)
    assert payload["serialNumber"] == "kafenika-001"
    assert "storeCard" in payload and "generic" not in payload
    assert payload["storeCard"]["primaryFields"] == []
    assert payload["storeCard"]["secondaryFields"][0]["value"] == "4 de 10"
    assert payload["suppressStripShine"] is True
    assert payload["storeCard"]["headerFields"][0]["value"] == 1
    assert "Gracias por elegirnos" in payload["storeCard"]["headerFields"][0]["changeMessage"]
    assert payload["barcodes"][0]["message"] == CUSTOMER["scan_url"]
    assert "altText" not in payload["barcodes"][0]
    assert "María" not in payload["barcodes"][0]["message"]
    assert payload["webServiceURL"] == "https://cafe.example.com"


def test_google_wallet_uses_loyalty_card_points_rewards_and_qr():
    service = GoogleWalletService(
        issuer_id="3388000000000000000",
        class_suffix="cafe_rewards_test",
        service_account={},
    )
    payload = service.build_object(CUSTOMER)
    pass_class = service.build_class(CUSTOMER)

    assert payload["id"] == "3388000000000000000.kafenika_customer_001"
    assert payload["classId"] == "3388000000000000000.cafe_rewards_test"
    assert payload["state"] == "ACTIVE"
    assert payload["accountId"] == "KC-001"
    assert payload["loyaltyPoints"] == {"label": "Sellos", "balance": {"int": 4}}
    assert payload["secondaryLoyaltyPoints"] == {"label": "Premios", "balance": {"int": 1}}
    assert payload["barcode"]["value"] == CUSTOMER["scan_url"]
    assert next(item for item in payload["textModulesData"] if item["id"] == "visits")["body"] == "14"
    assert pass_class["reviewStatus"] == "UNDER_REVIEW"
    assert pass_class["programName"] == "Recompensas"
    assert pass_class["programLogo"]["sourceUri"]["uri"].endswith("/assets/google-wallet/logo-v2.png")
    assert pass_class["heroImage"]["sourceUri"]["uri"].endswith("/assets/google-wallet/stamps-v2/0.png")
    assert payload["heroImage"]["sourceUri"]["uri"].endswith("/assets/google-wallet/stamps-v2/4.png")
    rows = pass_class["classTemplateInfo"]["cardTemplateOverride"]["cardRowTemplateInfos"]
    assert rows[0]["twoItems"]["startItem"]["firstValue"]["fields"][0]["fieldPath"] == (
        "object.textModulesData['progress']"
    )


def test_google_wallet_updates_request_a_push_notification(monkeypatch):
    service = GoogleWalletService(
        issuer_id="3388000000000000000",
        class_suffix="cafe_rewards_test",
        service_account={},
    )
    calls = []

    def fake_request(method, url, **kwargs):
        calls.append((method, url, kwargs))
        return SimpleNamespace(status_code=200, json=lambda: {})

    monkeypatch.setattr(service, "_request", fake_request)
    message = service.activity_message(CUSTOMER | {"stamps": 3}, CUSTOMER, "stamp", "test-visit-001")
    assert service.update_if_created(CUSTOMER, message=message) is True
    assert calls[1][0] == "PATCH"
    assert "notifyPreference" not in calls[1][2]["json"]
    assert calls[2][0] == "POST" and calls[2][1].endswith("/addMessage")
    assert calls[2][2]["json"]["message"]["messageType"] == "TEXT_AND_NOTIFY"
    assert "4 de 10" in calls[2][2]["json"]["message"]["body"]


def test_google_wallet_existing_class_receives_new_design(monkeypatch):
    service = GoogleWalletService(
        issuer_id="3388000000000000000",
        class_suffix="cafe_rewards_test",
        service_account={},
    )
    calls = []

    def fake_request(method, url, **kwargs):
        calls.append((method, url, kwargs))
        return SimpleNamespace(status_code=200, json=lambda: {"programName": "Club Bruma"})

    monkeypatch.setattr(service, "_request", fake_request)
    service.ensure_class(CUSTOMER)
    assert calls[1][0] == "PATCH"
    patch = calls[1][2]["json"]
    assert patch["reviewStatus"] == "UNDER_REVIEW"
    assert patch["heroImage"]["sourceUri"]["uri"].endswith("/assets/google-wallet/stamps-v2/0.png")
    assert "classTemplateInfo" in patch


def test_pkpass_contains_required_assets(monkeypatch):
    monkeypatch.setattr("app.wallet_pass.get_wallet_secret", wallet_secret)
    monkeypatch.setattr(WalletPassService, "_sign_manifest", staticmethod(lambda _: b"signature"))
    service = object.__new__(WalletPassService); service.settings = SimpleNamespace()
    with zipfile.ZipFile(BytesIO(service.build_pkpass(CUSTOMER))) as archive:
        assert {"pass.json", "manifest.json", "signature", "strip.png", "strip@2x.png", "strip@3x.png", *PASS_ASSETS} <= set(archive.namelist())
        assert archive.read("strip.png") == (STAMP_ASSET_DIR / "strip-4.png").read_bytes()
        assert "storeCard" in json.loads(archive.read("pass.json"))


def test_completed_card_keeps_all_ten_cups_visible_until_next_cycle(monkeypatch):
    monkeypatch.setattr("app.wallet_pass.get_wallet_secret", wallet_secret)
    completed = CUSTOMER | {"stamps": 0, "rewards_available": 1}
    payload = WalletPassService.build_pass_json(completed)
    assert payload["storeCard"]["secondaryFields"][0]["value"] == "10 de 10"
    assert WalletPassService.strip_assets(0, 1)["strip.png"] == (STAMP_ASSET_DIR / "strip-10.png").read_bytes()


def test_birthday_wallet_message(monkeypatch):
    monkeypatch.setattr("app.wallet_pass.get_wallet_secret", wallet_secret)
    birthday_customer = CUSTOMER | {"rewards_available": 2, "birthday_rewards_available": 1}
    payload = WalletPassService.build_pass_json(birthday_customer)
    assert "Feliz cumpleaños" in payload["storeCard"]["headerFields"][0]["changeMessage"]
    assert "Gracias por ser parte" in payload["storeCard"]["headerFields"][0]["changeMessage"]
    assert "Ahora tienes" not in payload["storeCard"]["headerFields"][0]["changeMessage"]
    assert payload["storeCard"]["auxiliaryFields"][0]["key"] == "birthdayReward"
    assert "bebida gratis" in payload["storeCard"]["auxiliaryFields"][0]["value"]


@pytest.mark.anyio
async def test_scan_prominently_alerts_cashier_on_birthday(prototype, monkeypatch):
    client, main = prototype
    birthday = date(2026, 9, 12)
    monkeypatch.setattr(main, "cafe_today", lambda: birthday)
    monkeypatch.setattr("app.templates.cafe_today", lambda: birthday)
    assert (await enroll(client, birth_date="1990-09-12")).status_code == 303
    customer = main.repo.get("001")
    terminal = await client.get(f"/scan/001/{customer['scan_token']}",
                                headers=staff_session_headers(main))
    assert "¡Hoy es cumpleaños de María!" in terminal.text
    assert "Felicítale y ofrécele su bebida gratis de cumpleaños" in terminal.text
    assert 'class="cashier-alert birthday"' in terminal.text


@pytest.mark.anyio
async def test_daily_birthday_reward_is_annual_and_redeemable(prototype):
    client, main = prototype
    assert (await enroll(client)).status_code == 303
    customer = main.repo.get("001")
    main.registrations.register("device", "pass.com.example.kafenika", WalletPassService.serial_number("001"), "a" * 64)

    first = main.grant_due_birthday_rewards(date(2025, 2, 28))
    second = main.grant_due_birthday_rewards(date(2025, 2, 28))
    updated = main.repo.get("001")
    assert first == {"scanned": 1, "awarded": 1, "notified": 1, "failed": 0}
    assert second == {"scanned": 1, "awarded": 0, "notified": 0, "failed": 0}
    assert int(updated["rewards_available"]) == 1
    assert int(updated["birthday_rewards_available"]) == 1
    assert int(updated["last_birthday_reward_year"]) == 2025
    birthday_history = main.activities.list_recent()
    assert birthday_history[0]["action"] == "birthday_reward"
    assert birthday_history[0]["previous_rewards"] == 0
    assert birthday_history[0]["new_rewards"] == 1

    birthday_terminal = await client.get(f"/scan/001/{updated['scan_token']}",
                                         headers=staff_session_headers(main))
    assert "Bebida de cumpleaños pendiente" in birthday_terminal.text
    assert "Ofrécele usarlo en esta compra" in birthday_terminal.text

    redeemed = await client.post(f"/api/scan/001/{updated['scan_token']}/redeem",
                                 data={"staff_key": "solertiacafe", "event_id": "birthday-redeem-001"})
    assert redeemed.status_code == 200
    assert "cumpleaños canjeada" in redeemed.text
    assert int(main.repo.get("001")["birthday_rewards_available"]) == 0


def test_february_29_birthday_policy():
    assert is_birthday_on("1992-02-29", date(2024, 2, 29))
    assert is_birthday_on("1992-02-29", date(2025, 2, 28))
    assert not is_birthday_on("1992-02-29", date(2025, 3, 1))


@pytest.mark.anyio
async def test_apple_wallet_update_contract_remains(prototype):
    client, main = prototype
    assert (await enroll(client)).status_code == 303
    customer = main.repo.get("001"); pass_type = "pass.com.example.kafenika"
    serial = WalletPassService.serial_number("001"); headers = {"Authorization": f"ApplePass {customer['wallet_auth_token']}"}
    registered = await client.post(f"/v1/devices/device-1/registrations/{pass_type}/{serial}",
                             headers=headers, json={"pushToken": "a" * 64})
    assert registered.status_code == 201
    changed = await client.get(f"/v1/devices/device-1/registrations/{pass_type}", params={"passesUpdatedSince": "0"})
    assert changed.status_code == 200 and changed.json()["serialNumbers"] == [serial]
    updated = await client.get(f"/v1/passes/{pass_type}/{serial}", headers=headers)
    assert updated.status_code == 200
    assert updated.headers["content-type"] == "application/vnd.apple.pkpass"


def test_progress_has_exactly_ten_positions():
    assert reward_progress(0) == "○" * 10
    assert reward_progress(10) == "●" * 10
    assert len(reward_progress(6)) == 10


def test_public_registration_never_requests_staff_password():
    from app.templates import enrollment_page
    page = enrollment_page(cafe_name="Bruma Café", cafe_city="Monterrey", base_url="https://example.com",
                           assets={"hero": "/hero.png", "mark": "/mark.png"})
    assert 'name="staff_key"' not in page
    assert "Clave del personal" not in page


@pytest.mark.anyio
async def test_admin_has_camera_scanner_manual_lookup_and_local_decoder(prototype):
    client, _ = prototype
    page = await client.get("/clientes")
    assert page.status_code == 200
    for marker in ('id="start-scanner"', 'id="qr-video"', 'id="lookup-form"',
                   'placeholder="KC-004"', 'id="activity-rows"', "Historial de movimientos",
                   'id="admin-search"', 'id="activity-action-filter"',
                   'id="activity-from"', 'id="activity-to"', 'id="clear-filters"'):
        assert marker in page.text
    assert "/assets/jsQR.js" in page.text
    decoder = await client.get("/assets/jsQR.js")
    assert decoder.status_code == 200
    assert decoder.headers["content-type"].startswith("application/javascript")
    assert len(decoder.content) > 200_000


@pytest.mark.anyio
async def test_promotions_page_and_api_require_staff_access(prototype):
    client, _ = prototype
    page = await client.get("/promociones")
    assert page.status_code == 200
    for marker in ("Promociones personalizadas", 'id="min-stamps"', 'id="min-recent"',
                   'id="inactive-days"', "Ver destinatarios", "Programar envío"):
        assert marker in page.text
    assert (await client.get("/api/promotions")).status_code == 403
    assert (await client.post("/api/promotions/preview", json={"filters": {}})).status_code == 403


@pytest.mark.anyio
async def test_promotion_preview_combines_stamp_and_recent_purchase_filters(prototype):
    client, main = prototype
    assert (await enroll(client)).status_code == 303
    assert (await enroll(client, name="Ana López", phone="8111111111",
                         email="ana@example.com", favorite_drink="Matcha")).status_code == 303
    main.repo.items["001"].update(stamps=5, lifetime_stamps=8)
    main.repo.items["002"].update(stamps=7, lifetime_stamps=3)
    current = datetime.now(timezone.utc)
    for index in range(2):
        main.activities.events[f"recent-{index}"] = {
            "event_id": f"recent-{index}", "customer_number": "001", "action": "stamp",
            "status": "completed", "created_at": (current - timedelta(days=index + 1)).isoformat(),
        }
    main.activities.events["old"] = {
        "event_id": "old", "customer_number": "002", "action": "stamp",
        "status": "completed", "created_at": (current - timedelta(days=50)).isoformat(),
    }
    payload = {"filters": {"min_stamps": 5, "min_lifetime_visits": 5,
                           "min_recent_purchases": 2, "recent_days": 30,
                           "inactive_days": None, "favorite_drink": "Flat white"}}
    result = await client.post("/api/promotions/preview", json=payload,
                               headers={"X-Staff-Key": "solertiacafe"})
    assert result.status_code == 200
    assert result.json()["count"] == 1
    assert result.json()["recipients"][0]["customer_number"] == "001"
    assert result.json()["recipients"][0]["recent_purchases"] == 2


@pytest.mark.anyio
async def test_create_and_deliver_personalized_wallet_promotion(prototype, monkeypatch):
    client, main = prototype
    assert (await enroll(client)).status_code == 303
    deliveries = []
    monkeypatch.setattr(main, "refresh_apple_wallet", lambda customer: 2)
    monkeypatch.setattr(main, "refresh_google_wallet",
                        lambda customer, message=None: deliveries.append((customer.copy(), message)) or True)
    created = await client.post("/api/promotions", json=promotion_request(),
                                headers={"X-Staff-Key": "solertiacafe"})
    assert created.status_code == 201
    campaign_id = created.json()["campaign"]["id"]
    result = main.execute_promotion(campaign_id)
    assert result == {"audience": 1, "google": 1, "apple": 2, "failed": 0}
    customer = main.repo.get("001")
    assert customer["promotion_title"] == "Tarde de café para María"
    assert customer["promotion_body"] == "Hola María, disfruta 20% de descuento en tu bebida favorita."
    assert deliveries[0][1]["messageType"] == "TEXT_AND_NOTIFY"
    assert deliveries[0][1]["displayInterval"]["end"]["date"]
    assert main.promotions.get(campaign_id)["status"] == "sent"
    assert main.promotions.get(campaign_id)["google_count"] == 1
    assert main.promotions.get(campaign_id)["apple_device_count"] == 2


def test_apple_pass_shows_active_promotion_without_marketing_change_message(monkeypatch):
    from app import wallet_pass
    monkeypatch.setattr(wallet_pass, "get_wallet_secret", wallet_secret)
    member = {**CUSTOMER, "promotion_id": "promo-1", "promotion_title": "Tarde de café",
              "promotion_body": "20% en bebidas", "promotion_discount": "20% de descuento",
              "promotion_ends_at": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
              "cafe_latitude": "25.6469678", "cafe_longitude": "-100.2868598"}
    payload = WalletPassService.build_pass_json(member)
    promotion = payload["storeCard"]["auxiliaryFields"][0]
    assert promotion == {"key": "promotion", "label": "PROMOCIÓN", "value": "20% de descuento"}
    assert "changeMessage" not in promotion
    assert payload["storeCard"]["backFields"][0]["key"] == "promotionDetails"
    assert payload["locations"] == [{
        "latitude": 25.6469678,
        "longitude": -100.2868598,
        "relevantText": "20% de descuento disponible cerca de aquí.",
    }]
    assert payload["maxDistance"] == 250


def test_apple_pass_uses_neutral_location_text_without_promotion(monkeypatch):
    from app import wallet_pass
    monkeypatch.setattr(wallet_pass, "get_wallet_secret", wallet_secret)
    payload = WalletPassService.build_pass_json({
        **CUSTOMER,
        "cafe_latitude": "25.6469678",
        "cafe_longitude": "-100.2868598",
    })
    assert payload["locations"][0]["relevantText"] == "Tu tarjeta está lista para sumar un sello."
    assert payload["maxDistance"] == 250


@pytest.mark.anyio
async def test_bulk_wallet_location_refresh_continues_after_customer_failure(prototype, monkeypatch):
    client, main = prototype
    await enroll(client)
    await enroll(client, phone="8188888888")

    def refresh(customer, google_message=None):
        if customer["customer_number"] == "002":
            raise ValueError("test invalid configuration")
        return 2

    monkeypatch.setattr(main, "refresh_apple_wallet", refresh)
    assert main.refresh_all_wallet_locations() == {
        "customers": 2,
        "refreshed": 1,
        "apple_devices": 2,
        "failed": 1,
        "pending": 0,
    }
