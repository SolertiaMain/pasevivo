from datetime import date
from types import SimpleNamespace

import pytest

from app.google_wallet import GoogleWalletError, GoogleWalletService
from app.wallet_pass import STAMP_ASSET_DIR
from test_coffee_rewards import CUSTOMER, prototype, anyio_backend, enroll


def service_with_requests(monkeypatch, *, messages=(), post_error=None, missing=False):
    service = GoogleWalletService(issuer_id="123", class_suffix="test", service_account={})
    calls = []

    def request(method, url, **kwargs):
        calls.append((method, url, kwargs.get("json")))
        if method == "POST" and post_error and kwargs["json"]["message"]["messageType"] == "TEXT_AND_NOTIFY":
            raise post_error
        return SimpleNamespace(status_code=404 if missing else 200,
                               json=lambda: {"messages": list(messages)})

    monkeypatch.setattr(service, "_request", request)
    return service, calls


@pytest.mark.parametrize("stamps,rewards,expected", [(0, 0, 0), (2, 0, 2), (0, 1, 10), (1, 1, 1)])
def test_stamp_image_matches_apple_cycle(stamps, rewards, expected):
    service = GoogleWalletService(issuer_id="123", class_suffix="test", service_account={})
    obj = service.build_object(CUSTOMER | {"stamps": stamps, "rewards_available": rewards})
    assert obj["heroImage"]["sourceUri"]["uri"].endswith(f"/stamps-v2/{expected}.png")
    progress = next(item for item in obj["textModulesData"] if item["id"] == "progress")
    assert progress["body"] == f"{expected} de 10"


@pytest.mark.anyio
async def test_stamp_images_are_public_and_bounded(prototype):
    client, _ = prototype
    for count in range(11):
        response = await client.get(f"/assets/google-wallet/stamps-v2/{count}.png")
        assert response.status_code == 200
        assert response.content == (STAMP_ASSET_DIR / f"google-{count}.png").read_bytes()
        assert "immutable" in response.headers["cache-control"]
    for invalid in (-1, 11):
        assert (await client.get(f"/assets/google-wallet/stamps-v2/{invalid}.png")).status_code == 404


@pytest.mark.parametrize("action,previous,updated,header,body", [
    ("stamp", {"stamps": 8}, {"stamps": 9}, "¡Nueva visita, nuevo sello!", "Te falta 1 sello"),
    ("stamp", {"stamps": 9, "rewards_available": 0}, {"stamps": 0, "rewards_available": 1},
     "¡Tu bebida gratis está lista!", "Completaste 10 sellos"),
    ("birthday_reward", {}, {"birthday_rewards_available": 1}, "¡Feliz cumpleaños!", "bebida gratis de cumpleaños"),
    ("redeem", {"birthday_rewards_available": 1}, {"rewards_available": 0},
     "¡Disfruta tu bebida!", "Canjeaste tu bebida gratis de cumpleaños"),
])
def test_transaction_copy(action, previous, updated, header, body):
    message = GoogleWalletService.activity_message(CUSTOMER | previous, CUSTOMER | updated, action, "event-id")
    assert message["header"] == header
    assert body in message["body"]


@pytest.mark.parametrize("error", [GoogleWalletError("rate limited", status_code=429),
                                  GoogleWalletError("QuotaExceededException", status_code=400)])
def test_quota_keeps_balance_and_saves_message_without_push(monkeypatch, error):
    service, calls = service_with_requests(monkeypatch, post_error=error)
    message = service.activity_message(CUSTOMER, CUSTOMER, "stamp", "quota-event")
    assert service.update_if_created(CUSTOMER, message=message)
    assert calls[1][0] == "PATCH" and calls[1][2]["loyaltyPoints"]["balance"]["int"] == 4
    assert "notifyPreference" not in calls[1][2]
    assert calls[2][2]["message"]["messageType"] == "TEXT_AND_NOTIFY"
    assert calls[3][2]["message"] == dict(message, messageType="TEXT")


def test_unrelated_api_error_is_not_silently_treated_as_quota(monkeypatch):
    service, calls = service_with_requests(monkeypatch, post_error=GoogleWalletError("Forbidden", status_code=403))
    message = service.activity_message(CUSTOMER, CUSTOMER, "stamp", "forbidden-event")
    with pytest.raises(GoogleWalletError, match="Forbidden"):
        service.update_if_created(CUSTOMER, message=message)
    assert len(calls) == 3


def test_retry_does_not_send_same_message_twice(monkeypatch):
    message = GoogleWalletService.activity_message(CUSTOMER, CUSTOMER, "stamp", "same-event")
    service, calls = service_with_requests(monkeypatch, messages=[message])
    assert service.update_if_created(CUSTOMER, message=message)
    assert [call[0] for call in calls] == ["GET", "PATCH"]


def test_design_sync_and_edits_are_silent_even_with_previous_activity(monkeypatch):
    service, calls = service_with_requests(monkeypatch)
    assert service.update_if_created(CUSTOMER | {"last_activity": "stamp"})
    assert [call[0] for call in calls] == ["GET", "PATCH"]
    assert "notifyPreference" not in calls[-1][2]


def test_message_history_leaves_room_under_google_limit(monkeypatch):
    history = [{"id": f"old-{i}", "header": "Visita", "body": "Gracias", "messageType": "textAndNotify"}
               for i in range(10)]
    service, calls = service_with_requests(monkeypatch, messages=history)
    message = service.activity_message(CUSTOMER, CUSTOMER, "stamp", "next-event")
    service.update_if_created(CUSTOMER, message=message)
    retained = calls[1][2]["messages"]
    assert len(retained) == 9
    assert [item["id"] for item in retained] == [item["id"] for item in history[1:]]
    assert all(item["messageType"] == "TEXT" for item in retained)
    assert calls[2][2]["message"] == message


def test_missing_google_pass_does_not_receive_messages(monkeypatch):
    service, calls = service_with_requests(monkeypatch, missing=True)
    message = service.activity_message(CUSTOMER, CUSTOMER, "stamp", "missing-event")
    assert not service.update_if_created(CUSTOMER, message=message)
    assert len(calls) == 1


@pytest.mark.anyio
async def test_birthday_grant_sends_one_personalized_message(prototype, monkeypatch):
    client, main = prototype
    monkeypatch.setattr(main, "cafe_today", lambda: date(2026, 9, 13))
    await enroll(client, birth_date="1990-09-14")
    messages = []

    def update(customer, *, message=None):
        messages.append(message)
        return True

    monkeypatch.setattr(main, "google_wallet", SimpleNamespace(enabled=True, update_if_created=update))
    customer = main.repo.get("001")
    updated, _ = main.grant_birthday_reward(customer, date(2026, 9, 14))
    assert messages[0]["header"] == "¡Feliz cumpleaños!"
    assert "bebida gratis de cumpleaños" in messages[0]["body"]
    assert main.grant_birthday_reward(updated, date(2026, 9, 14)) == (None, 0)
    assert len(messages) == 1
