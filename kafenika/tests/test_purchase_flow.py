import pytest

from test_coffee_rewards import anyio_backend, enroll, prototype, purchase_request


STAFF = {"X-Staff-Key": "solertiacafe"}


@pytest.mark.anyio
async def test_ticket_flow_tracks_visits_and_keeps_earned_stamp_on_correction(prototype):
    client, main = prototype
    await enroll(client)
    customer = main.repo.get("001")
    route = f"/api/scan/001/{customer['scan_token']}/purchases"
    below = purchase_request("ticket-threshold-low-001", discount_cents=1)
    assert (await client.post(route, json=below)).status_code == 403
    assert (await client.get("/api/purchases")).status_code == 403
    assert (await client.post(f"/api/scan/001/{customer['scan_token']}/stamp", headers=STAFF,
                              data={"event_id": "legacy-without-ticket", "staff_key": "solertiacafe"})).status_code == 409
    first = (await client.post(route, headers=STAFF, json=below)).json()
    assert first["purchase"]["ticket"] == "KC-T000001"
    assert first["purchase"]["total_cents"] == 14999
    assert first["purchase"]["awarded_stamps"] == 0
    assert first["customer"]["stamps"] == 0
    assert first["customer"]["visits_registered"] == 1
    assert first["customer"]["total_spend_cents"] == 14999
    assert first["customer"]["qualifying_purchases"] == 0

    preview = await client.post("/api/promotions/preview", headers=STAFF, json={"filters": {}})
    assert preview.status_code == 200
    assert not main.promotion_audience({})

    order = purchase_request("ticket-threshold-exact-002")
    second = (await client.post(route, headers=STAFF, json=order)).json()
    assert second["purchase"]["ticket"] == "KC-T000002"
    assert second["purchase"]["total_cents"] == 15000
    assert second["purchase"]["awarded_stamps"] == 1
    assert second["customer"]["stamps"] == 1
    assert second["customer"]["visits_registered"] == 2
    assert second["customer"]["total_spend_cents"] == 29999
    assert second["customer"]["qualifying_purchases"] == 1
    assert len(main.promotion_audience({})) == 1
    replay = (await client.post(route, headers=STAFF, json=order)).json()
    assert replay["replayed"] and replay["purchase"]["ticket"] == "KC-T000002"
    assert replay["customer"]["stamps"] == 1
    assert (await client.post(route, headers=STAFF, json={**order, "discount_cents": 5})).status_code == 409

    purchase_url = "/api/purchases/" + second["purchase"]["id"].replace("#", "%23")
    correction = purchase_request("ticket-adjustment-003", quantity=1, expected_revision=1, reason="Se corrigió la cantidad")
    adjusted = (await client.patch(purchase_url, headers=STAFF, json=correction)).json()
    assert adjusted["purchase"]["ticket"] == second["purchase"]["ticket"]
    assert adjusted["purchase"]["revision"] == 2
    assert adjusted["purchase"]["total_cents"] == 7500
    assert not adjusted["purchase"]["qualifies"]
    assert adjusted["purchase"]["awarded_stamps"] == 1
    assert adjusted["customer"]["stamps"] == 1
    assert adjusted["customer"]["qualifying_purchases"] == 0
    assert adjusted["customer"]["total_spend_cents"] == 22499
    assert not main.promotion_audience({})
    assert (await client.patch(purchase_url, headers=STAFF, json=correction)).json()["replayed"]
    assert (await client.patch(purchase_url, headers=STAFF, json={**correction, "event_id": "stale-correction-004"})).status_code == 409

    first_id = first["purchase"]["id"].replace("#", "%23")
    upgraded = (await client.patch(f"/api/purchases/{first_id}", headers=STAFF,
                                   json=purchase_request("ticket-upgraded-005", expected_revision=1, reason="Ajuste de descuento"))).json()
    assert upgraded["purchase"]["awarded_stamps"] == 1
    assert upgraded["customer"]["stamps"] == 2
    assert upgraded["customer"]["qualifying_purchases"] == 1

    history = (await client.get(purchase_url + "/history", headers=STAFF)).json()["history"]
    assert len(history) == 2
    assert history[0]["purchase_after"]["total_cents"] == 15000
    assert history[1]["purchase_before"]["total_cents"] == 15000
    assert history[1]["purchase_after"]["total_cents"] == 7500
    assert history[1]["correction_reason"] == "Se corrigió la cantidad"
    report = (await client.get("/api/purchases", headers=STAFF)).json()
    assert report["summary"] == {"visits": 2, "qualifying": 1, "total_spend_cents": 22500}
    assert len(report["purchases"]) == 2
    assert (await client.get("/api/analytics", headers=STAFF)).json()["visits"]["today"] == 2
    client.cookies.clear()
    assert (await client.get(purchase_url + "/history")).status_code == 403


@pytest.mark.anyio
async def test_new_ticket_requires_valid_catalog_and_one_stamp_per_ticket(prototype):
    client, main = prototype
    await enroll(client)
    scanned = main.repo.get("001")
    route = f"/api/scan/001/{scanned['scan_token']}/purchases"
    assert (await client.post(route, headers=STAFF, json=purchase_request("empty-purchase-001", items=[]))).status_code == 422
    invalid = purchase_request("invalid-product-001", items=[{"product_id": "not-on-menu", "quantity": 1}])
    assert (await client.post(route, headers=STAFF, json=invalid)).status_code == 422
    assert (await client.post(route, headers=STAFF, json=purchase_request("invalid-discount-001", discount_cents=20000))).status_code == 422
    big = (await client.post(route, headers=STAFF, json=purchase_request("large-purchase-001", quantity=6))).json()
    assert big["purchase"]["ticket"] == "KC-T000001"
    assert big["purchase"]["total_cents"] == 45000
    assert big["customer"]["stamps"] == 1
    assert len(main.activities.list_purchases()) == 1
