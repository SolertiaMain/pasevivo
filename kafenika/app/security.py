"""Application security primitives shared by the HTTP entrypoint and the UI.

The module deliberately keeps authentication state small and stateless: the staff
session is an HMAC signed timestamp and the CSRF value is an HMAC derived from
that exact session token.  Secrets are loaded through ``app.config`` and are
never included in log messages or error responses.
"""

from __future__ import annotations

import contextvars
import hashlib
import hmac
import re
import secrets
import time
import uuid
from typing import Any, Awaitable, Callable
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .config import (
    Settings,
    get_settings,
    get_staff_key,
    get_staff_login_password,
    is_production_runtime,
    validate_runtime_config,
)


STAFF_SESSION_COOKIE = "kafenika_staff_session"
STAFF_SESSION_TTL_SECONDS = 8 * 60 * 60
CSRF_TOKEN_HEADER = "x-csrf-token"
MAX_REQUEST_BODY_BYTES = 16 * 1024
MAX_HEADER_BYTES = 32 * 1024
MAX_HEADER_COUNT = 100
MAX_HEADER_VALUE_BYTES = 8 * 1024
MAX_PATH_BYTES = 2048
MAX_QUERY_BYTES = 4096
MAX_METHOD_BYTES = 32

_MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "test", "testserver"})
_SAFE_HEADER_NAME = re.compile(rb"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
_SAFE_API_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_SAFE_STAGE = re.compile(r"^[A-Za-z0-9_$.~+-]{1,64}$")

_csp_nonce_context: contextvars.ContextVar[str] = contextvars.ContextVar(
    "kafenika_csp_nonce", default=""
)


def csp_nonce() -> str:
    """Return the nonce assigned to the current HTTP request."""
    return _csp_nonce_context.get()


def _key_bytes() -> bytes:
    return get_staff_key().encode("utf-8")


def valid_staff_key(candidate: str) -> bool:
    """Validate a submitted staff key without leaking configuration errors."""
    if not isinstance(candidate, str) or not candidate or len(candidate) > 256:
        return False
    try:
        expected = _key_bytes()
    except (RuntimeError, ValueError, TypeError):
        return False
    return bool(expected) and hmac.compare_digest(expected, candidate.encode("utf-8"))


def valid_staff_login_password(candidate: str) -> bool:
    if not isinstance(candidate, str) or not candidate or len(candidate) > 256:
        return False
    try:
        expected = get_staff_login_password().encode("utf-8")
    except (RuntimeError, ValueError, TypeError):
        return False
    return bool(expected) and hmac.compare_digest(expected, candidate.encode("utf-8"))


def staff_session_token(timestamp: int | None = None) -> str:
    """Create a signed timestamp token for the staff session cookie."""
    issued_at = int(time.time()) if timestamp is None else int(timestamp)
    message = f"kafenika-staff:{issued_at}".encode("ascii")
    signature = hmac.new(_key_bytes(), message, hashlib.sha256).hexdigest()
    return f"{issued_at}.{signature}"


def _session_cookie(request: Request) -> str:
    return request.cookies.get(STAFF_SESSION_COOKIE, "")


def valid_staff_session(request: Request) -> bool:
    """Validate the HMAC cookie and its bounded timestamp."""
    token = _session_cookie(request)
    try:
        timestamp_text, signature = token.split(".", 1)
        if not timestamp_text.isdigit() or not re.fullmatch(r"[0-9a-f]{64}", signature):
            return False
        timestamp = int(timestamp_text)
    except (TypeError, ValueError):
        return False
    now = int(time.time())
    if timestamp > now + 60 or now - timestamp > STAFF_SESSION_TTL_SECONDS:
        return False
    try:
        expected = staff_session_token(timestamp)
    except (RuntimeError, ValueError, TypeError):
        return False
    return hmac.compare_digest(expected, token)


def request_is_secure(request: Request) -> bool:
    """Return the transport policy used for the session cookie.

    Production always sets ``Secure``.  For local/test requests the ASGI scheme
    is used; forwarded headers are intentionally ignored because they are not a
    trustworthy source when the app is exposed directly.
    """
    if is_production_runtime():
        return True
    return str(request.scope.get("scheme", "http")).lower() == "https"


def set_staff_session(
    response: Any,
    request: Request,
    *,
    token: str | None = None,
) -> str:
    """Attach a fresh, HttpOnly, SameSite=Strict session cookie and return it."""
    # API responses refresh cookie attributes, but must not mint a new signed
    # timestamp on every request: the CSRF token is derived from this value.
    session_token = token
    if session_token is None:
        existing = _session_cookie(request)
        session_token = existing if existing and valid_staff_session(request) else staff_session_token()
    response.set_cookie(
        STAFF_SESSION_COOKIE,
        session_token,
        max_age=STAFF_SESSION_TTL_SECONDS,
        httponly=True,
        secure=request_is_secure(request),
        samesite="strict",
        path="/",
    )
    return session_token


def clear_staff_session(response: Any, request: Request) -> None:
    """Expire the staff cookie using the same attributes as the live cookie."""
    response.delete_cookie(
        STAFF_SESSION_COOKIE,
        path="/",
        secure=request_is_secure(request),
        httponly=True,
        samesite="strict",
    )


def _origin(value: str) -> str | None:
    value = value.strip()
    if not value or value.lower() == "null":
        return None
    parsed = urlsplit(value)
    if (
        parsed.scheme.lower() not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        return None
    try:
        hostname = parsed.hostname.lower()
        port = parsed.port
    except ValueError:
        return None
    default_port = (parsed.scheme.lower() == "http" and port == 80) or (
        parsed.scheme.lower() == "https" and port == 443
    )
    port_part = "" if not port or default_port else f":{port}"
    if ":" in hostname and not hostname.startswith("["):
        hostname = f"[{hostname}]"
    return f"{parsed.scheme.lower()}://{hostname}{port_part}"


def _validated_configured_base(value: str) -> str:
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
        raise RuntimeError("PUBLIC_BASE_URL must be an absolute HTTP(S) URL")
    try:
        parsed.port
    except ValueError as exc:
        raise RuntimeError("PUBLIC_BASE_URL has an invalid port") from exc
    if is_production_runtime() and parsed.scheme.lower() != "https":
        raise RuntimeError("PUBLIC_BASE_URL must use HTTPS in production")
    return value


def _event_base_url(request: Request) -> str:
    event = request.scope.get("aws.event", {})
    if not isinstance(event, dict):
        return ""
    context = event.get("requestContext", {})
    if not isinstance(context, dict):
        return ""
    domain = str(context.get("domainName", "")).strip().rstrip(".").lower()
    api_id = str(context.get("apiId", "")).strip()
    stage = str(context.get("stage", "")).strip("/")
    if not domain or not _SAFE_API_ID.fullmatch(api_id) or not _SAFE_STAGE.fullmatch(stage or "$default"):
        return ""
    # Only derive a URL when API Gateway's execute-api hostname proves the API id.
    expected = re.fullmatch(
        r"([a-z0-9_-]{1,64})\.execute-api\.[a-z0-9-]+\.amazonaws\.com(?:\.cn)?",
        domain,
    )
    if not expected or expected.group(1) != api_id.lower():
        return ""
    suffix = "" if stage in {"", "$default"} else f"/{stage}"
    return f"https://{domain}{suffix}"


def trusted_base_url(request: Request, settings: Settings | None = None) -> str:
    """Return a base URL from configuration or a verified API Gateway context.

    Production never persists a caller supplied Host or forwarded host.  Local
    and test servers retain the small localhost/test allowlist for compatibility.
    """
    current = settings or get_settings()
    configured = _validated_configured_base(str(getattr(current, "public_base_url", "") or ""))
    if configured:
        return configured
    if is_production_runtime():
        derived = _event_base_url(request)
        if derived:
            return derived
        raise RuntimeError("PUBLIC_BASE_URL or a verified API Gateway context is required in production")

    scheme = str(request.scope.get("scheme", "http")).lower()
    if scheme not in {"http", "https"}:
        raise RuntimeError("Unsupported local request scheme")
    raw_host = b""
    for name, value in request.scope.get("headers", ()):
        if name.lower() == b"host":
            raw_host = value
            break
    try:
        host = raw_host.decode("ascii").strip()
    except UnicodeDecodeError as exc:
        raise RuntimeError("Invalid local Host header") from exc
    if not host or len(host) > 255:
        raise RuntimeError("A localhost Host header is required for local execution")
    parsed = urlsplit(f"//{host}")
    try:
        hostname = (parsed.hostname or "").lower()
        parsed.port
    except ValueError as exc:
        raise RuntimeError("Invalid local Host header") from exc
    if (
        parsed.username is not None
        or parsed.password is not None
        or parsed.path
        or parsed.query
        or parsed.fragment
        or hostname not in _LOCAL_HOSTS
    ):
        raise RuntimeError("Untrusted Host header")
    root_path = str(request.scope.get("root_path", "")).rstrip("/")
    return f"{scheme}://{host}{root_path}"


def trusted_origin(request: Request, settings: Settings | None = None) -> str:
    base = trusted_base_url(request, settings)
    parsed = urlsplit(base)
    origin = _origin(f"{parsed.scheme}://{parsed.netloc}")
    if not origin:
        raise RuntimeError("Invalid trusted application origin")
    return origin


def csrf_token_for_session(session_token: str) -> str:
    """Derive a CSRF token that is valid only for one signed session token."""
    message = b"kafenika-csrf:" + session_token.encode("ascii")
    return hmac.new(_key_bytes(), message, hashlib.sha256).hexdigest()


def csrf_token(request: Request) -> str:
    if not valid_staff_session(request):
        return ""
    token = _session_cookie(request)
    try:
        return csrf_token_for_session(token)
    except (RuntimeError, UnicodeEncodeError):
        return ""


def is_csrf_exempt_path(path: str) -> bool:
    """Apple Wallet's /v1 protocol does not carry browser CSRF semantics."""
    return path == "/v1" or path.startswith("/v1/")


def valid_csrf(request: Request, supplied: str | None = None) -> bool:
    """Validate the session-bound token and optional same-origin metadata."""
    if is_csrf_exempt_path(str(request.scope.get("path", ""))):
        return True
    if not valid_staff_session(request):
        return False
    expected = csrf_token(request)
    candidate = supplied if supplied is not None else request.headers.get(CSRF_TOKEN_HEADER, "")
    if not candidate:
        # Form endpoints cannot read a body a second time in this helper.  The
        # integration layer may place its validated Form field in request.state.
        candidate = str(getattr(request.state, "csrf_token", "") or "")
    if not isinstance(candidate, str) or not candidate or len(candidate) > 128:
        return False
    if not hmac.compare_digest(expected, candidate):
        return False

    try:
        expected_origin = trusted_origin(request)
    except (RuntimeError, TypeError, ValueError):
        # A cookie without a verifiable application origin must fail closed
        # with the normal CSRF rejection instead of becoming a 500 response.
        return False
    for header_name in ("origin", "referer"):
        value = request.headers.get(header_name)
        if value is not None and _origin(value) != expected_origin:
            return False
    return True


def require_csrf(request: Request, supplied: str | None = None) -> None:
    if not valid_csrf(request, supplied):
        raise HTTPException(status_code=403, detail="Solicitud no válida.")


def staff_authorized(request: Request, candidate: str = "") -> bool:
    """Authorize legacy key bootstrap or a cookie session.

    A valid explicit key is a deliberate bootstrap credential.  A cookie-only
    mutating request must also present the session-bound CSRF token.
    """
    candidate_valid = valid_staff_key(candidate)
    session_valid = valid_staff_session(request)
    if not session_valid:
        return candidate_valid
    if candidate_valid:
        return True
    if str(request.method).upper() in _MUTATING_METHODS:
        return valid_csrf(request)
    return True


def require_staff_authorized(request: Request, candidate: str = "") -> None:
    if not staff_authorized(request, candidate):
        raise HTTPException(status_code=403, detail="La clave del personal no es válida.")


def _sensitive_path(path: str) -> bool:
    return path.startswith(
        (
            "/api/",
            "/demo/",
            "/customer/",
            "/scan/",
            "/wallet/",
            "/google-wallet/",
            "/v1/",
            "/clientes",
            "/promociones",
            "/consumos",
            "/dashboard",
            "/operaciones",
            "/staff",
        )
    )


def _csp_header(nonce: str) -> str:
    return (
        "default-src 'self'; base-uri 'self'; object-src 'none'; frame-ancestors 'none'; "
        f"script-src 'self' 'nonce-{nonce}'; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "font-src 'self' https://fonts.gstatic.com; img-src 'self' data: https:; "
        "connect-src 'self'; form-action 'self'"
    )


def _scope_error(scope: Scope) -> str | None:
    method = str(scope.get("method", ""))
    path = str(scope.get("path", ""))
    raw_path = scope.get("raw_path")
    # ASGI raw_path is optional; the Mangum API Gateway adapter supplies None.
    if raw_path is None:
        raw_path = path.encode("utf-8")
    query = scope.get("query_string", b"")
    if len(method.encode("ascii", "ignore")) > MAX_METHOD_BYTES:
        return "Request method is too long"
    if len(path.encode("utf-8", "ignore")) > MAX_PATH_BYTES or len(query) > MAX_QUERY_BYTES:
        return "Request target is too long"
    if not isinstance(raw_path, bytes):
        return "Invalid request target"
    if len(raw_path) > MAX_PATH_BYTES or (raw_path and not raw_path.startswith(b"/")):
        return "Invalid request target"
    headers = scope.get("headers", ())
    if len(headers) > MAX_HEADER_COUNT:
        return "Too many request headers"
    total = 0
    content_lengths: list[bytes] = []
    for name, value in headers:
        if not isinstance(name, bytes) or not isinstance(value, bytes) or not _SAFE_HEADER_NAME.fullmatch(name):
            return "Invalid request header"
        if len(value) > MAX_HEADER_VALUE_BYTES:
            return "Request header is too large"
        total += len(name) + len(value) + 4
        if name.lower() == b"content-length":
            content_lengths.append(value.strip())
    if total > MAX_HEADER_BYTES:
        return "Request headers are too large"
    if len(set(content_lengths)) > 1:
        return "Conflicting Content-Length headers"
    if content_lengths:
        try:
            length = int(content_lengths[0])
        except (TypeError, ValueError):
            return "Invalid Content-Length header"
        if length < 0:
            return "Invalid Content-Length header"
        if length > MAX_REQUEST_BODY_BYTES:
            return "Request body is too large"
    return None


class SecurityMiddleware:
    """Bound request metadata/body and add security headers to every response."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        max_body_bytes: int = MAX_REQUEST_BODY_BYTES,
        max_header_bytes: int = MAX_HEADER_BYTES,
        max_header_count: int = MAX_HEADER_COUNT,
        max_path_bytes: int = MAX_PATH_BYTES,
    ) -> None:
        self.app = app
        self.max_body_bytes = max_body_bytes
        self.max_header_bytes = max_header_bytes
        self.max_header_count = max_header_count
        self.max_path_bytes = max_path_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        request_id = uuid.uuid4().hex
        nonce = secrets.token_urlsafe(18)
        state = scope.setdefault("state", {})
        if isinstance(state, dict):
            state["request_id"] = request_id
            state["csp_nonce"] = nonce

        # Use instance bounds for callers/tests that intentionally tighten them.
        validation_error = _scope_error(scope)
        if validation_error is None:
            path = str(scope.get("path", ""))
            query = scope.get("query_string", b"")
            if len(path.encode("utf-8", "ignore")) > self.max_path_bytes or len(query) > MAX_QUERY_BYTES:
                validation_error = "Request target is too long"
            if len(scope.get("headers", ())) > self.max_header_count:
                validation_error = "Too many request headers"
            header_size = sum(len(name) + len(value) + 4 for name, value in scope.get("headers", ()))
            if header_size > self.max_header_bytes:
                validation_error = "Request headers are too large"

        nonce_token = _csp_nonce_context.set(nonce)
        response_started = False

        async def send_with_headers(message: Message) -> None:
            nonlocal response_started
            if message.get("type") == "http.response.start":
                response_started = True
                path = str(scope.get("path", ""))
                protected_headers = {
                    b"content-security-policy",
                    b"strict-transport-security",
                    b"referrer-policy",
                    b"x-content-type-options",
                    b"x-frame-options",
                    b"permissions-policy",
                    b"x-request-id",
                }
                headers = [
                    (name, value)
                    for name, value in message.get("headers", [])
                    if name.lower() not in protected_headers
                ]
                headers.extend(
                    [
                        (b"content-security-policy", _csp_header(nonce).encode("ascii")),
                        (b"strict-transport-security", b"max-age=31536000; includeSubDomains"),
                        (b"referrer-policy", b"no-referrer"),
                        (b"x-content-type-options", b"nosniff"),
                        (b"x-frame-options", b"DENY"),
                        (b"permissions-policy", b"camera=(self), geolocation=()"),
                        (b"x-request-id", request_id.encode("ascii")),
                    ]
                )
                if _sensitive_path(path):
                    # Route handlers must not be able to weaken the cache
                    # policy for tokens, PII, staff data, or wallet payloads.
                    headers = [
                        (name, value)
                        for name, value in headers
                        if name.lower() != b"cache-control"
                    ]
                    headers.append((b"cache-control", b"no-store"))
                message = dict(message)
                message["headers"] = headers
            await send(message)

        async def send_error(status: int, detail: str) -> None:
            body = JSONResponse({"detail": detail}).body
            await send_with_headers(
                {
                    "type": "http.response.start",
                    "status": status,
                    "headers": [(b"content-type", b"application/json; charset=utf-8")],
                }
            )
            await send_with_headers({"type": "http.response.body", "body": body, "more_body": False})

        try:
            if validation_error is not None:
                status = 413 if "body" in validation_error.lower() else 400
                await send_error(status, validation_error)
                return

            # Read the request stream before invoking FastAPI.  Raising from a
            # receive callback inside a form/JSON parser can otherwise be
            # converted by Starlette into a generic validation response.  The
            # replayed message is bounded to the same total size, so the app
            # never sees an over-limit body and the client reliably gets 413.
            buffered_body = bytearray()
            disconnected = False
            while True:
                message = await receive()
                message_type = message.get("type")
                if message_type == "http.request":
                    body = message.get("body", b"") or b""
                    if not isinstance(body, (bytes, bytearray)):
                        await send_error(400, "Invalid request body")
                        return
                    if len(buffered_body) + len(body) > self.max_body_bytes:
                        await send_error(413, "Request body is too large")
                        return
                    buffered_body.extend(body)
                    if not message.get("more_body", False):
                        break
                    continue
                if message_type == "http.disconnect":
                    disconnected = True
                break

            replay_messages: list[Message]
            if disconnected:
                replay_messages = [{"type": "http.disconnect"}]
            else:
                replay_messages = [
                    {"type": "http.request", "body": bytes(buffered_body), "more_body": False}
                ]
            replay_index = 0

            async def replay_receive() -> Message:
                nonlocal replay_index
                if replay_index < len(replay_messages):
                    message = replay_messages[replay_index]
                    replay_index += 1
                    return message
                # Preserve the server's real post-body lifecycle.  A synthetic
                # disconnect can make an outer BaseHTTPMiddleware treat a
                # successful response as client cancellation.
                return await receive()

            await self.app(scope, replay_receive, send_with_headers)
        finally:
            _csp_nonce_context.reset(nonce_token)


class StaffLoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    staff_key: str = Field(min_length=1, max_length=256)


staff_router = APIRouter(prefix="/api/staff", tags=["staff"])


def _no_store_headers() -> dict[str, str]:
    return {"Cache-Control": "no-store", "Pragma": "no-cache"}


async def _request_validation_error(
    request: Request, _exc: RequestValidationError
) -> JSONResponse:
    """Return a stable validation response without echoing submitted values.

    FastAPI's default validation payload can include the offending input.  That
    is useful in development but may reflect a staff key, bearer token, or PII
    back to an untrusted client.  Field locations remain server-side in logs
    only; the response carries the request id for support correlation.
    """
    request_id = str(getattr(request.state, "request_id", "") or "")
    body: dict[str, str] = {"detail": "Solicitud no válida."}
    if request_id:
        body["request_id"] = request_id
    return JSONResponse(body, status_code=422, headers=_no_store_headers())


@staff_router.post("/login")
async def staff_login(request: Request, payload: StaffLoginRequest) -> JSONResponse:
    if not valid_staff_login_password(payload.staff_key):
        return JSONResponse(
            {"authenticated": False, "csrf_token": ""},
            status_code=401,
            headers=_no_store_headers(),
        )
    try:
        token = staff_session_token()
        csrf = csrf_token_for_session(token)
        response = JSONResponse(
            {"authenticated": True, "csrf_token": csrf},
            headers=_no_store_headers(),
        )
        set_staff_session(response, request, token=token)
        return response
    except RuntimeError:
        return JSONResponse(
            {"authenticated": False, "csrf_token": ""},
            status_code=503,
            headers=_no_store_headers(),
        )


@staff_router.get("/session")
async def staff_session(request: Request) -> JSONResponse:
    authenticated = valid_staff_session(request)
    token = csrf_token(request) if authenticated else ""
    return JSONResponse(
        {"authenticated": authenticated, "csrf_token": token},
        headers=_no_store_headers(),
    )


@staff_router.post("/logout")
async def staff_logout(request: Request) -> JSONResponse:
    if valid_staff_session(request) and not valid_csrf(request):
        return JSONResponse(
            {"authenticated": True, "csrf_token": ""},
            status_code=403,
            headers=_no_store_headers(),
        )
    response = JSONResponse(
        {"authenticated": False, "csrf_token": ""},
        headers=_no_store_headers(),
    )
    clear_staff_session(response, request)
    return response


def install_security(app: Any) -> Any:
    """Install the middleware and staff router on a FastAPI application."""
    app.add_middleware(SecurityMiddleware)
    app.add_exception_handler(RequestValidationError, _request_validation_error)
    app.include_router(staff_router)
    return app


__all__ = [
    "CSRF_TOKEN_HEADER",
    "MAX_HEADER_BYTES",
    "MAX_HEADER_COUNT",
    "MAX_HEADER_VALUE_BYTES",
    "MAX_PATH_BYTES",
    "MAX_QUERY_BYTES",
    "MAX_REQUEST_BODY_BYTES",
    "STAFF_SESSION_COOKIE",
    "STAFF_SESSION_TTL_SECONDS",
    "SecurityMiddleware",
    "clear_staff_session",
    "csp_nonce",
    "csrf_token",
    "csrf_token_for_session",
    "install_security",
    "is_csrf_exempt_path",
    "request_is_secure",
    "require_csrf",
    "require_staff_authorized",
    "set_staff_session",
    "staff_authorized",
    "staff_router",
    "staff_session_token",
    "trusted_base_url",
    "trusted_origin",
    "valid_csrf",
    "valid_staff_key",
    "valid_staff_session",
    "validate_runtime_config",
]
