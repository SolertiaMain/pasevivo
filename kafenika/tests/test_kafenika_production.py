from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from test_coffee_rewards import enroll, prototype, anyio_backend, promotion_request


@pytest.mark.anyio
async def test_consent_is_required_and_recorded(prototype):
    client, main = prototype
    assert (await enroll(client, consent="")).status_code == 422
    assert not main.repo.list_customers()
    response = await enroll(client, promotions_consent="")
    assert response.status_code == 303
    customer = main.repo.get("001")
    assert customer["privacy_version"] == "2026-12-22"
    assert customer["promotions_consent"] is False
    assert (await client.get("/privacidad")).status_code == 200


@pytest.mark.anyio
async def test_private_qr_and_persistent_card(prototype):
    client, main = prototype
    await enroll(client)
    token = main.repo.get("001")["access_token"]
    response = await client.get(f"/customer/001/{token}/qr.svg")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["content-type"].startswith("image/svg+xml")
    assert b"<svg" in response.content
    assert (await client.get("/customer/001/incorrect/qr.svg")).status_code == 404
    assert (await client.post(f"/wallet/001/{token}", follow_redirects=False)).status_code == 303
    assert (await client.get(f"/customer/001/{token}")).status_code == 200


@pytest.mark.anyio
async def test_campaign_edit_and_opt_in(prototype):
    client, main = prototype
    await enroll(client, promotions_consent="")
    await enroll(client, phone="55 1234 5679", email="two@example.com")
    headers = {"X-Staff-Key": main.settings.staff_api_key}
    schedule = datetime.now(timezone.utc) + timedelta(hours=2)
    payload = promotion_request(now=schedule)
    preview = await client.post("/api/promotions/preview", json={"filters": {}}, headers=headers)
    assert preview.json()["count"] == 1
    created = await client.post("/api/promotions", json=payload, headers=headers)
    assert created.status_code == 201
    campaign = created.json()["campaign"]
    assert campaign["audience_count"] == 1
    path = f"/api/promotions/{campaign['id']}"
    changed_payload = {**payload, "title": "Promoción de prueba"}
    assert (await client.patch(path, json=changed_payload)).status_code == 403
    changed = await client.patch(path, json=changed_payload, headers=headers)
    assert changed.status_code == 200
    assert changed.json()["campaign"]["title"] == "Promoción de prueba"
    assert main.promotions.get(campaign["id"])["recipient_numbers"] == ["002"]
    main.promotions.items[campaign["id"]]["status"] = "processing"
    assert (await client.patch(path, json=payload, headers=headers)).status_code == 409


def test_request_budget_is_atomic_and_expires():
    import boto3
    from moto import mock_aws
    from app.config import get_settings
    from app.repository import CustomerRepository
    with mock_aws():
        boto3.client("dynamodb", region_name=get_settings().aws_region).create_table(
            TableName=get_settings().customer_table_name,
            KeySchema=[{"AttributeName": "id", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "id", "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST",
        )
        repo = CustomerRepository()
        assert repo.allow_request("hash-window-one", expires_at=1800, limit=2)
        assert repo.allow_request("hash-window-one", expires_at=1800, limit=2)
        assert not repo.allow_request("hash-window-one", expires_at=1800, limit=2)
        assert repo.allow_request("hash-window-two", expires_at=2700, limit=2)
        assert repo.get("__rate__#hash-window-one")["expires_at"] == Decimal(1800)
        assert repo.list_customers() == []


def test_scheduler_indexes_exclude_completed_activity_and_non_campaigns(monkeypatch):
    import boto3
    from dataclasses import replace
    from moto import mock_aws
    from app.config import get_settings
    from app import repository, promotion_repository
    settings = replace(get_settings(), scheduler_indexes_enabled=True)
    monkeypatch.setattr(repository, "get_settings", lambda: settings)
    monkeypatch.setattr(promotion_repository, "get_settings", lambda: settings)
    with mock_aws():
        database = boto3.client("dynamodb", region_name=settings.aws_region)
        for table, primary, index, partition, sorting, sorting_type in [
            (settings.customer_table_name, "id", "ByGenerationStatus", "generation_status", "created_at", "S"),
            (settings.activity_table_name, "event_id", "ByJobStatus", "status", "next_retry_at", "N"),
            (settings.promotion_table_name, "id", "ByCampaignType", "record_type", "ends_epoch", "N"),
        ]:
            database.create_table(TableName=table, BillingMode="PAY_PER_REQUEST",
                KeySchema=[{"AttributeName": primary, "KeyType": "HASH"}],
                AttributeDefinitions=[{"AttributeName": primary, "AttributeType": "S"},
                    {"AttributeName": partition, "AttributeType": "S"}, {"AttributeName": sorting, "AttributeType": sorting_type}],
                GlobalSecondaryIndexes=[{"IndexName": index, "KeySchema": [
                    {"AttributeName": partition, "KeyType": "HASH"}, {"AttributeName": sorting, "KeyType": "RANGE"}],
                    "Projection": {"ProjectionType": "ALL"}}])
        customers = repository.CustomerRepository()
        customers._table.put_item(Item={"id":"001", "generation_status":"processing", "created_at":"2026-12-01"})
        customers._table.put_item(Item={"id":"002", "generation_status":"ready", "created_at":"2026-12-01"})
        assert customers.list_stale_processing(stale_before="2026-12-22") == [{"customer_number":"001"}]
        jobs = repository.ActivityRepository()
        jobs._table.put_item(Item=jobs.build_job_item("due", "001", "stamp"))
        jobs._table.put_item(Item=jobs.build_job_item("completed", "001", "stamp") | {"status":"completed"})
        jobs._table.put_item(Item=jobs.build_job_item("stale", "001", "stamp") | {"status":"processing", "processing_started_at":Decimal(1)})
        jobs._table.put_item(Item=jobs.build_job_item("fresh", "001", "stamp") | {"status":"processing", "processing_started_at":Decimal(999)})
        assert {job["job_id"] for job in jobs.list_jobs(now_epoch=1000)} == {"due", "stale"}
        campaigns = promotion_repository.PromotionRepository()
        campaigns.create({"id":"campaign-1", "status":"scheduled", "scheduled_epoch":100, "ends_epoch":2000})
        campaigns._table.put_item(Item={"id":"delivery", "record_type":"delivery", "ends_epoch":2000})
        assert [item["id"] for item in campaigns.due(1000)] == ["campaign-1"]


def test_mangum_gateway_event_accepts_optional_raw_path_and_protects_staff():
    import asyncio
    from app.main import handler
    event = {"resource": "/{proxy+}", "httpMethod": "GET",
             "headers": {"Host": "kafenikacoffee.com", "X-Forwarded-Proto": "https"},
             "requestContext": {"stage": "prod", "identity": {"sourceIp": "127.0.0.1"},
                                "domainName": "kafenikacoffee.com", "apiId": "local-test"},
             "isBase64Encoded": False}
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        for path, expected in {"/health": 200, "/": 200, "/menu": 200, "/clientes": 200,
                               "/promociones": 200, "/api/customers": 403,
                               "/assets/google-wallet/stamps-v1/4.png": 200}.items():
            response = handler(event | {"path": path}, None)
            assert response["statusCode"] == expected, path
    finally:
        loop.close()
        asyncio.set_event_loop(None)


@pytest.mark.anyio
async def test_staff_demo_onboarding_respects_public_launch_gate(prototype, monkeypatch):
    from dataclasses import replace
    client, main = prototype
    monkeypatch.setattr(main, 'settings', replace(main.settings, enrollment_enabled=False))
    fields = {'name': 'Cliente Demo', 'phone': '5550100009', 'email': 'demo@example.invalid',
              'favorite_drink': 'Latte', 'consent': 'yes', 'promotions_consent': 'yes'}
    assert (await client.post('/api/customers', data=fields)).status_code == 503
    locked = await client.get('/demo/onboarding')
    assert locked.status_code == 200 and 'staff-login' in locked.text
    assert locked.headers['cache-control'] == 'no-store'
    assert (await client.post('/demo/onboarding', data=fields)).status_code == 403
    login = await client.post('/api/staff/login', json={'staff_key': main.settings.staff_api_key})
    assert login.status_code == 200
    assert 'name="form_csrf"' in (await client.get('/demo/onboarding')).text
    assert (await client.post('/demo/onboarding', data=fields)).status_code == 403
    issued = await client.post('/demo/onboarding', data=fields | {'form_csrf': login.json()['csrf_token']}, follow_redirects=False)
    assert issued.status_code == 303
    customer = main.repo.get('001')
    assert customer['demo'] is True and customer['promotions_consent'] is False
    card = await client.get(issued.headers['location'])
    assert card.status_code == 200 and 'DEMO · KC-001' in card.text
    assert card.text.count('mask-empty.png') == 9 and card.text.count('dog-empty.png') == 1


def test_web_brand_stamps_only_completes_with_stamp_reward():
    from app.templates import brand_stamps
    base = 'https://kafenikacoffee.com'
    count, html = brand_stamps({'stamps': 0, 'rewards_available': 1, 'birthday_rewards_available': 0}, base)
    assert count == 10 and html.count('mask-earned.png') == 9 and 'dog-earned.png' in html
    count, html = brand_stamps({'stamps': 0, 'rewards_available': 1, 'birthday_rewards_available': 1}, base)
    assert count == 0 and html.count('mask-empty.png') == 9 and 'dog-empty.png' in html
