from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

import httpx
import pytest

from test_coffee_rewards import anyio_backend, enroll, prototype, purchase_request


async def login(client):
    response = await client.post("/api/staff/login", json={"staff_key": "solertiacafe"})
    assert response.status_code == 200
    return {"X-CSRF-Token": response.json()["csrf_token"]}


def profile(**changes):
    return {"name": "  Ana   Pérez ", "phone": "8112345678", "email": " ANA@EXAMPLE.COM ",
            "birth_date": "1992-02-29", "favorite_drink": " Matcha  latte ", **changes}


@pytest.mark.anyio
async def test_cookie_staff_csrf_and_logout(prototype):
    client, main = prototype
    assert (await client.post("/api/staff/login", json={"staff_key": "wrong"})).status_code == 401
    await enroll(client)
    headers = await login(client)
    assert (await client.get("/api/customers")).status_code == 200
    # A read must not invalidate the CSRF token obtained at login.
    customer = main.repo.get("001")
    url = f"/api/scan/001/{customer['scan_token']}/purchases"
    assert (await client.post(url, json=purchase_request("cookie-stamp-denied"))).status_code == 403
    result = await client.post(url, headers=headers, json=purchase_request("cookie-stamp-success"))
    assert result.status_code == 200
    assert main.repo.get("001")["stamps"] == 1
    assert (await client.post("/api/staff/logout", headers=headers)).status_code == 200
    assert not (await client.get("/api/staff/session")).json()["authenticated"]
    assert (await client.get("/api/customers")).status_code == 403


@pytest.mark.anyio
async def test_json_reward_form_and_replay(prototype):
    client, main = prototype
    await enroll(client)
    headers = await login(client)
    customer = main.repo.get("001")
    url = f"/api/scan/001/{customer['scan_token']}/purchases"
    form = purchase_request("json-stamp-success")
    for expected in (False, True):
        response = await client.post(url, headers=headers, json=form)
        assert response.status_code == 200
        data = response.json()
        assert data.get("replayed", False) == expected
        assert data["customer"]["stamps"] == 1
        assert "scan_token" not in data["customer"]


@pytest.mark.anyio
async def test_stale_phone_edit_keeps_local_markers(prototype):
    from botocore.exceptions import ClientError
    client, main = prototype
    await enroll(client)
    before = main.repo.get("001")
    main.repo.items["001"]["updated_tag"] += 1
    with pytest.raises(ClientError):
        main.repo.edit_atomic(before, {"phone": "8188888888"}, event_id="stale-phone-edit", activities=main.activities)
    assert main.repo.phone_owners[before["phone_key"]] == "001"
    assert "8188888888" not in main.repo.phone_owners


@pytest.mark.anyio
async def test_expired_session_and_bad_origin(prototype):
    client, main = prototype
    await enroll(client)
    headers = await login(client)
    bad = await client.post("/api/staff/logout", headers=headers | {"Origin": "https://attacker.example"})
    assert bad.status_code == 403
    client.cookies.clear()
    client.cookies.set(main.STAFF_SESSION_COOKIE, main.staff_session_token(1))
    assert not (await client.get("/api/staff/session")).json()["authenticated"]


@pytest.mark.anyio
async def test_profile_block_reactivate_are_committed_and_audited(prototype, monkeypatch):
    client, main = prototype
    await enroll(client)
    headers = await login(client)
    customer = main.repo.get("001")
    headers["If-Match"] = str(customer["updated_tag"])
    response = await client.patch("/api/customers/001/profile", json=profile(), headers=headers)
    assert response.status_code == 200, response.text
    changed = main.repo.get("001")
    assert changed["name"] == "Ana Pérez" and changed["email"] == "ana@example.com"
    assert changed["favorite_drink"] == "Matcha latte"
    assert changed["scan_token"] == customer["scan_token"]
    assert (await client.patch("/api/customers/001/profile", json=profile(), headers=headers)).status_code == 409
    headers["If-Match"] = str(changed["updated_tag"])
    monkeypatch.setattr(main.wallet, "generate_and_store", lambda _: (_ for _ in ()).throw(httpx.ConnectError("secret must not be retained")))
    response = await client.post("/api/customers/001/block", headers=headers)
    assert response.status_code == 200
    blocked = main.repo.get("001")
    assert blocked["status"] == "blocked"
    for field in ("stamps", "rewards_available", "birthday_rewards_available", "lifetime_stamps"):
        assert blocked[field] == customer[field]
    for action in ("stamp", "redeem"):
        response = await client.post(f"/api/scan/001/{customer['scan_token']}/{action}",
                                     data={"event_id": f"blocked-{action}-001"}, headers=headers)
        assert response.status_code == 409
    jobs = (await client.get("/api/operations")).json()["jobs"]
    assert any(j["status"] == "retryable" for j in jobs)
    assert "secret must not" not in str(jobs)
    headers["If-Match"] = str(blocked["updated_tag"])
    assert (await client.post("/api/customers/001/reactivate", headers=headers)).status_code == 200
    assert main.repo.get("001")["status"] == "active"
    events = main.activities.for_customer("001")
    actions = [e["action"] for e in events]
    assert "customer_profile_updated" in actions
    assert "customer_blocked" in actions and "customer_reactivated" in actions
    audit = next(e for e in events if e["action"] == "customer_profile_updated")
    assert "name" in audit["changed_fields"] and "phone_key" not in audit["changed_fields"]
    assert "ANA@" not in str(audit) and "Ana Pérez" not in str(audit)


@pytest.mark.anyio
@pytest.mark.parametrize("changes", [{"email": "invalid"}, {"birth_date": "2999-01-01"}, {"name": "   "},
                                        {"status": "blocked"}, {"stamps": 999}, {"updated_tag": 0},
                                        {"access_token": "attacker"}, {"scan_token": "attacker"},
                                        {"customer_number": "002"}])
async def test_profile_rejects_invalid_or_internal_fields(prototype, changes):
    client, main = prototype
    await enroll(client)
    headers = await login(client)
    headers["If-Match"] = str(main.repo.get("001")["updated_tag"])
    response = await client.patch("/api/customers/001/profile", json=profile(**changes), headers=headers)
    assert response.status_code == 422
    assert main.repo.get("001")["name"] == "María García"


@pytest.mark.anyio
async def test_staff_new_apis_are_private_and_token_free(prototype):
    client, main = prototype
    await enroll(client)
    for path in ("/api/analytics", "/api/operations", "/api/customers/001/details"):
        assert (await client.get(path)).status_code == 403
    for path in ("/dashboard", "/operaciones"):
        page = await client.get(path)
        assert 'id="staff-login"' in page.text
        assert "maria@example.com" not in page.text
    await login(client)
    for path in ("/api/analytics", "/api/operations", "/api/customers", "/api/customers/001/details"):
        result = await client.get(path)
        assert result.status_code == 200
        for field in ("scan_token", "access_token", "wallet_auth_token"):
            assert main.repo.get("001")[field] not in result.text
        assert result.headers["cache-control"] == "no-store"


@pytest.mark.anyio
async def test_wallet_retry_never_repeats_reward_and_keeps_successful_channel(prototype, monkeypatch):
    client, main = prototype
    await enroll(client)
    headers = await login(client)
    customer = main.repo.get("001")
    apple_calls, google_calls = [], []
    monkeypatch.setattr(main, "refresh_apple_wallet", lambda c: apple_calls.append(c["stamps"]) or 1)
    def broken_google(c, *, message=None):
        google_calls.append(message)
        raise httpx.ReadTimeout("sensitive provider body")
    monkeypatch.setattr(main, "refresh_google_wallet", broken_google)
    result = await client.post(f"/api/scan/001/{customer['scan_token']}/purchases",
                               json=purchase_request("retry-reward-001"), headers=headers)
    assert result.status_code == 200
    assert main.repo.get("001")["stamps"] == 1
    import hashlib
    event_id = "purchase-event#" + hashlib.sha256(b"retry-reward-001").hexdigest()
    job = main.activities.get("job#" + event_id)
    assert job["status"] == "retryable" and job["apple_completed"]
    assert job["next_retry_at"] > 0 and job["attempts"] == 1
    client.cookies.clear()
    assert (await client.post(f"/api/operations/jobs/{event_id.replace('#', '%23')}/retry")).status_code == 403
    headers = await login(client)
    monkeypatch.setattr(main, "refresh_google_wallet", lambda c, message=None: google_calls.append(message) or True)
    result = await client.post(f"/api/operations/jobs/{event_id.replace('#', '%23')}/retry", headers=headers)
    assert result.status_code == 200 and result.json()["job"]["status"] == "completed"
    assert (await client.post(f"/api/operations/jobs/{event_id.replace('#', '%23')}/retry", headers=headers)).status_code == 200
    assert len(apple_calls) == 1 and len(google_calls) == 2
    assert main.repo.get("001")["stamps"] == 1
    assert not (await client.get("/api/operations")).json()["jobs"]


@pytest.mark.anyio
async def test_same_second_apple_update_does_not_return_stale_304(prototype):
    client, main = prototype
    await enroll(client)
    customer = main.repo.get("001")
    path = "/v1/passes/pass.com.example.kafenika/kafenika-001"
    auth = {"Authorization": "ApplePass " + customer["wallet_auth_token"]}
    main.repo.items["001"]["updated_at"] = "2026-09-14T12:00:00.100000+00:00"
    first = await client.get(path, headers=auth)
    assert first.status_code == 200
    main.repo.items["001"]["updated_at"] = "2026-09-14T12:00:00.200000+00:00"
    main.repo.items["001"]["updated_tag"] += 1
    second = await client.get(path, headers=auth | {"If-Modified-Since": first.headers["last-modified"]})
    assert second.status_code == 200
    assert second.headers["etag"] != first.headers["etag"]
    assert (await client.get(path, headers=auth | {"If-None-Match": second.headers["etag"]})).status_code == 304


@pytest.mark.anyio
@pytest.mark.parametrize("status,retryable", [(429, True), (503, True), (400, False), (403, False)])
async def test_apns_status_enters_durable_job(prototype, monkeypatch, status, retryable):
    client, main = prototype
    await enroll(client)
    customer = main.repo.get("001")
    main.registrations.register("device", "pass.com.example.kafenika", "kafenika-001", "a" * 64)
    monkeypatch.setattr(main.wallet, "send_update_notification", lambda _: status)
    event = "apns-status-" + str(status)
    main.activities.enqueue_wallet("001", event)
    main.process_wallet_event(event)
    job = main.activities.get("job#" + event)
    assert job["status"] == ("retryable" if retryable else "failed")


@pytest.mark.anyio
async def test_apns_410_unregisters_and_200_completes(prototype, monkeypatch):
    client, main = prototype
    await enroll(client)
    for device in ("gone", "live"):
        main.registrations.register(device, "pass.com.example.kafenika", "kafenika-001", device)
    monkeypatch.setattr(main.wallet, "send_update_notification", lambda token: 410 if token == "gone" else 200)
    main.activities.enqueue_wallet("001", "apns-devices-001")
    assert main.process_wallet_event("apns-devices-001")["status"] == "completed"
    assert not main.registrations.for_device("gone") and main.registrations.for_device("live")


@pytest.mark.anyio
async def test_scheduler_recovers_acknowledgement_crash_without_duplicate_effect(prototype, monkeypatch):
    client, main = prototype
    await enroll(client)
    apple, google = [], []
    monkeypatch.setattr(main, "refresh_apple_wallet", lambda c: apple.append(c["customer_number"]) or 1)
    monkeypatch.setattr(main, "refresh_google_wallet", lambda c, message=None: google.append(c["customer_number"]) or True)
    main.activities.enqueue_wallet("001", "crash-ack-001")
    complete = main.activities.complete_job
    monkeypatch.setattr(main.activities, "complete_job", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("simulated crash before ack")))
    main.process_wallet_event("crash-ack-001")
    job = main.activities.get("job#crash-ack-001")
    assert job["status"] == "processing"
    assert job["apple_completed"] and job["google_completed"]
    main.activities.jobs["job#crash-ack-001"]["processing_started_at"] = 1
    monkeypatch.setattr(main.activities, "complete_job", complete)
    result = main.handler({"source": "coffee-rewards.promotion-schedule"}, None)
    assert result["jobs"]["completed"] == 1
    assert len(apple) == len(google) == 1


@pytest.mark.anyio
async def test_profile_phone_duplicate_preserves_original_and_markers(prototype):
    client, main = prototype
    await enroll(client)
    await enroll(client, name="Segunda", phone="8188888888", email="b@example.com")
    original = main.repo.get("001")
    headers = await login(client)
    headers["If-Match"] = str(original["updated_tag"])
    result = await client.patch("/api/customers/001/profile", json=profile(phone="8188888888"), headers=headers)
    assert result.status_code == 409
    assert main.repo.get("001") == original
    result = await client.patch("/api/customers/001/profile", json=profile(phone="8199999999"), headers=headers)
    assert result.status_code == 200
    assert original["phone_key"] not in main.repo.phone_owners
    assert main.repo.phone_owners["8199999999"] == "001"


@pytest.mark.anyio
async def test_regenerated_access_succeeds_when_wallet_fails(prototype, monkeypatch):
    client, main = prototype
    await enroll(client)
    original = main.repo.get("001")
    headers = await login(client)
    monkeypatch.setattr(main, "refresh_apple_wallet", lambda _: (_ for _ in ()).throw(httpx.ReadTimeout("timeout")))
    response = await client.post("/api/customers/001/regenerate-pass-access", headers=headers)
    assert response.status_code == 200
    assert main.repo.get("001")["access_token"] != original["access_token"]
    assert (await client.get(response.json()["customer_url"])).status_code == 200
    assert any(j["status"] == "retryable" for j in main.activities.list_operations())
