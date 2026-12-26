from __future__ import annotations

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse, Response

from app import config, security


def _security_app() -> FastAPI:
    application = FastAPI(docs_url=None, redoc_url=None)
    security.install_security(application)

    @application.post("/echo")
    async def echo(request: Request) -> PlainTextResponse:
        return PlainTextResponse(str(len(await request.body())))

    @application.get("/nonce")
    async def nonce() -> PlainTextResponse:
        return PlainTextResponse(security.csp_nonce())

    @application.get("/api/cache-check")
    async def cache_check() -> Response:
        return Response("private", headers={"Cache-Control": "public, max-age=60"})

    return application


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(autouse=True)
def local_staff_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CAFE_ENV", "test")
    monkeypatch.delenv("AWS_LAMBDA_FUNCTION_NAME", raising=False)
    monkeypatch.delenv("AWS_EXECUTION_ENV", raising=False)
    monkeypatch.delenv("STAFF_SECRET_ARN", raising=False)
    monkeypatch.setenv("CAFE_STAFF_API_KEY", "local-test-staff-key")
    monkeypatch.setenv("PUBLIC_BASE_URL", "")
    config.get_settings.cache_clear()
    config.get_staff_credentials.cache_clear()
    monkeypatch.setattr(security, "get_staff_key", config.get_staff_key)
    yield
    config.get_settings.cache_clear()
    config.get_staff_credentials.cache_clear()


@pytest.mark.anyio
async def test_staff_login_session_csrf_and_logout() -> None:
    application = _security_app()
    transport = httpx.ASGITransport(app=application)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        login = await client.post("/api/staff/login", json={"staff_key": "local-test-staff-key"})
        assert login.status_code == 200
        payload = login.json()
        assert payload["authenticated"] is True
        assert payload["csrf_token"]
        cookie = login.headers["set-cookie"].lower()
        assert "httponly" in cookie and "samesite=strict" in cookie
        assert "secure" not in cookie

        session = await client.get("/api/staff/session")
        assert session.json() == {"authenticated": True, "csrf_token": payload["csrf_token"]}
        rejected = await client.post("/api/staff/logout")
        assert rejected.status_code == 403
        logout = await client.post(
            "/api/staff/logout",
            headers={"X-CSRF-Token": payload["csrf_token"], "Origin": "http://testserver"},
        )
        assert logout.status_code == 200
        assert logout.json() == {"authenticated": False, "csrf_token": ""}


@pytest.mark.anyio
async def test_security_middleware_limits_stream_without_content_length() -> None:
    application = _security_app()
    messages: list[dict] = []
    chunks = iter(
        [
            {"type": "http.request", "body": b"a" * 9000, "more_body": True},
            {"type": "http.request", "body": b"b" * 9000, "more_body": False},
        ]
    )

    async def receive() -> dict:
        try:
            return next(chunks)
        except StopIteration:
            return {"type": "http.disconnect"}

    async def send(message: dict) -> None:
        messages.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/echo",
        "raw_path": b"/echo",
        "query_string": b"",
        "headers": [(b"host", b"testserver"), (b"content-type", b"text/plain")],
        "client": ("127.0.0.1", 1),
        "server": ("testserver", 80),
        "root_path": "",
    }
    await application(scope, receive, send)
    assert messages[0]["status"] == 413


def test_production_staff_secret_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CAFE_ENV", "production")
    monkeypatch.delenv("STAFF_SECRET_ARN", raising=False)
    monkeypatch.setenv("CAFE_STAFF_API_KEY", "local-test-staff-key")
    config.get_settings.cache_clear()
    config.get_staff_credentials.cache_clear()
    with pytest.raises(RuntimeError, match="STAFF_SECRET_ARN"):
        config.get_staff_key()


def test_production_startup_rejects_short_staff_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CAFE_ENV", "production")
    monkeypatch.setenv("STAFF_SECRET_ARN", "arn:aws:secretsmanager:us-east-1:123:secret:staff")
    config.get_settings.cache_clear()
    config.get_staff_credentials.cache_clear()

    class FakeSecretsManager:
        def get_secret_value(self, *, SecretId: str) -> dict[str, str]:
            assert SecretId.endswith(":staff")
            return {"SecretString": '{"staff_api_key":"too-short"}'}

    monkeypatch.setattr(config.boto3, "client", lambda *args, **kwargs: FakeSecretsManager())
    with pytest.raises(RuntimeError, match="too short"):
        config.validate_runtime_config()


def test_trusted_api_gateway_context_does_not_use_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CAFE_ENV", "production")
    monkeypatch.setenv("STAFF_SECRET_ARN", "arn:aws:secretsmanager:us-east-1:123:secret:staff")
    config.get_settings.cache_clear()
    request = Request(
        {
            "type": "http",
            "scheme": "https",
            "path": "/",
            "headers": [(b"host", b"attacker.example")],
            "aws.event": {
                "requestContext": {
                    "domainName": "abc123.execute-api.us-east-1.amazonaws.com",
                    "apiId": "abc123",
                    "stage": "prod",
                }
            },
        }
    )
    assert security.trusted_base_url(request).startswith("https://abc123.execute-api.us-east-1.amazonaws.com/prod")


def test_csp_nonce_is_request_scoped() -> None:
    application = _security_app()

    async def run() -> tuple[httpx.Response, httpx.Response]:
        transport = httpx.ASGITransport(app=application)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            return await client.get("/nonce"), await client.get("/nonce")

    import anyio

    first, second = anyio.run(run)
    assert first.text and second.text and first.text != second.text
    assert first.headers["content-security-policy"].find(first.text) >= 0
    assert first.headers["x-request-id"]


@pytest.mark.anyio
async def test_validation_errors_do_not_echo_submitted_secret() -> None:
    application = _security_app()
    transport = httpx.ASGITransport(app=application)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.post(
            "/api/staff/login", json={"staff_key": ["do-not-echo-this"]}
        )
    assert response.status_code == 422
    assert "do-not-echo-this" not in response.text
    assert response.json()["detail"] == "Solicitud no válida."


@pytest.mark.anyio
async def test_sensitive_responses_cannot_opt_into_public_cache() -> None:
    application = _security_app()
    transport = httpx.ASGITransport(app=application)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.get("/api/cache-check")
    assert response.headers["cache-control"] == "no-store"


def test_local_trusted_base_rejects_host_userinfo() -> None:
    request = Request(
        {
            "type": "http",
            "scheme": "http",
            "path": "/",
            "headers": [(b"host", b"attacker@localhost")],
        }
    )
    with pytest.raises(RuntimeError, match="Untrusted Host"):
        security.trusted_base_url(request)


def test_scope_path_limit_counts_encoded_raw_path() -> None:
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/" + ("a" * 10),
        "raw_path": b"/" + (b"%61" * security.MAX_PATH_BYTES),
        "query_string": b"",
        "headers": [],
    }
    assert security._scope_error(scope) == "Invalid request target"


@pytest.mark.parametrize('field, wrong', [('pass_type_identifier', 'pass.com.example.other'), ('team_identifier', 'OTHERTEAM')])
def test_production_wallet_secret_rejects_other_identity(monkeypatch, field, wrong):
    import json
    from types import SimpleNamespace

    monkeypatch.setenv('CAFE_ENV', 'production')
    monkeypatch.setenv('WALLET_SECRET_ARN', 'pasevivo/kafenika/apple-wallet')
    monkeypatch.setenv('APPLE_PASS_TYPE_ID', 'pass.com.pasevivo.kafenika.loyalty')
    monkeypatch.setenv('APPLE_TEAM_ID', 'LY46NBJ9S4')
    secret = {'pass_type_identifier': 'pass.com.pasevivo.kafenika.loyalty', 'team_identifier': 'LY46NBJ9S4',
              'organization_name': 'Kafenika Coffee Rehab', 'certificate_pem': 'test-cert',
              'private_key_pem': 'test-key', 'wwdr_certificate_pem': 'test-intermediate'}
    secret[field] = wrong
    config.get_settings.cache_clear()
    config.get_wallet_secret.cache_clear()
    monkeypatch.setattr(config.boto3, 'client', lambda *args, **kwargs: SimpleNamespace(
        get_secret_value=lambda **kwargs: {'SecretString': json.dumps(secret)}))
    try:
        with pytest.raises(RuntimeError, match='does not match its configured identity'):
            config.get_wallet_secret()
    finally:
        config.get_wallet_secret.cache_clear()


@pytest.mark.anyio
async def test_staff_password_can_differ_from_technical_key(monkeypatch):
    import hashlib
    import hmac
    import json
    import time
    from types import SimpleNamespace

    technical_key = 'long-technical-key-used-for-hmac-123456789'
    login_password = 'test-cafe-login'
    monkeypatch.setenv('CAFE_ENV', 'production')
    monkeypatch.setenv('STAFF_SECRET_ARN', 'test-staff-secret')
    config.get_settings.cache_clear()
    config.get_staff_credentials.cache_clear()
    monkeypatch.setattr(config.boto3, 'client', lambda *args, **kwargs: SimpleNamespace(
        get_secret_value=lambda **kwargs: {'SecretString': json.dumps({
            'staff_api_key': technical_key, 'staff_login_password': login_password})}))
    app = _security_app()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='https://testserver') as client:
        rejected = await client.post('/api/staff/login', json={'staff_key': technical_key})
        assert rejected.status_code == 401
        accepted = await client.post('/api/staff/login', json={'staff_key': login_password})
        assert accepted.status_code == 200
        assert (await client.get('/api/staff/session')).json()['authenticated']
        assert not security.valid_staff_key(login_password)
        timestamp = int(time.time())
        forged_signature = hmac.new(login_password.encode(), f'kafenika-staff:{timestamp}'.encode(), hashlib.sha256).hexdigest()
        forged = Request({'type':'http','headers':[(b'cookie', f'{security.STAFF_SESSION_COOKIE}={timestamp}.{forged_signature}'.encode())]})
        assert not security.valid_staff_session(forged)
