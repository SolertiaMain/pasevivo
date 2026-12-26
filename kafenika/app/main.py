from __future__ import annotations

import hmac
import io
import mimetypes
from html import escape
import hashlib
import json
import logging
import os
import secrets
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from email.utils import format_datetime, parsedate_to_datetime
from pathlib import Path

import boto3
import httpx
from botocore.exceptions import ClientError
from fastapi import FastAPI, Form, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from mangum import Mangum
from pydantic import BaseModel, Field

from .config import get_settings, get_staff_key, get_wallet_secret, validate_runtime_config, is_production_runtime
from .security import (install_security, trusted_base_url, valid_staff_key, staff_session_token, csrf_token, valid_csrf,
                       valid_staff_session, set_staff_session, staff_authorized, request_is_secure,
                       STAFF_SESSION_COOKIE, STAFF_SESSION_TTL_SECONDS)
from .google_wallet import GoogleWalletService
from .membership import REWARD_TARGET, cafe_today, contact_fields, customer_summary, is_birthday_on
from .customer_admin import ProfileUpdate
from .analytics import build_analytics
from .repository import (
    ActivityRepository,
    CustomerRepository,
    EventCollisionError,
    EventAlreadyPendingError,
    PhoneAlreadyRegisteredError,
    WalletRegistrationRepository,
)
from .promotion_repository import PromotionRepository
from .promotions import audience, personalized_text
from .purchases import PurchaseInput, CorrectionInput, build_purchase, purchase_balance, purchase_summary
from .templates import (admin_page, customer_page, enrollment_page, menu_page,
                        promotions_page, public_scan_page, scan_page, login_page,
                        dashboard_page, operations_page, purchases_page)
from .wallet_pass import SERIAL_PREFIX, ApplePushError, WalletPassService

logging.basicConfig(level=logging.INFO)
# Default transport logs reveal token-bearing URLs and external request paths.
for transport_logger in ("mangum", "mangum.http", "httpx", "httpcore"):
    logging.getLogger(transport_logger).setLevel(logging.WARNING)
logger = logging.getLogger("kafenika-rewards")

settings = get_settings()
validate_runtime_config(settings)
if is_production_runtime():
    WalletPassService.validate_signing_material(get_wallet_secret())
app = FastAPI(title="Kafenika Coffee Rehab", version="1.0.0", docs_url=None, redoc_url=None, openapi_url=None)
repo = CustomerRepository()
activities = ActivityRepository()
registrations = WalletRegistrationRepository()
promotions = PromotionRepository()
wallet = WalletPassService()
google_wallet = GoogleWalletService()


class WalletPushRegistration(BaseModel):
    pushToken: str = Field(min_length=32, max_length=256)


class WalletLogEntries(BaseModel):
    logs: list[str] = Field(default_factory=list, max_length=50)


class PromotionFilters(BaseModel):
    min_stamps: int = Field(default=0, ge=0, le=10)
    min_lifetime_visits: int = Field(default=0, ge=0, le=100000)
    min_recent_purchases: int = Field(default=0, ge=0, le=1000)
    recent_days: int = Field(default=30, ge=1, le=365)
    inactive_days: int | None = Field(default=None, ge=1, le=730)
    favorite_drink: str = Field(default="", max_length=50)


class PromotionPreviewRequest(BaseModel):
    filters: PromotionFilters = Field(default_factory=PromotionFilters)


class PromotionCreateRequest(PromotionPreviewRequest):
    title: str = Field(min_length=3, max_length=60)
    body: str = Field(min_length=5, max_length=240)
    discount: str = Field(min_length=2, max_length=40)
    scheduled_for: datetime
    ends_at: datetime


def request_base_url(request: Request) -> str:
    return trusted_base_url(request, settings)


def web_asset_urls(base_url: str) -> dict[str, str]:
    base = base_url.rstrip("/")
    return {"hero": f"{base}/assets/kafenika/hero.webp", "mark": f"{base}/assets/kafenika/wordmark-v2.png"}




@app.middleware("http")
async def secure_transport_and_headers(request: Request, call_next):
    hostname = (request.url.hostname or "").lower()
    if hostname == "www.kafenikacoffee.com" and settings.public_base_url == "https://kafenikacoffee.com":
        target = settings.public_base_url + request.url.path
        if request.url.query:
            target += "?" + request.url.query
        return RedirectResponse(target, status_code=308)
    if hostname not in {"test", "testserver", "localhost", "127.0.0.1"} and request.scope.get("scheme") != "https":
        secure_url = request_base_url(request).split("?", 1)[0].rstrip("/") + request.url.path
        if request.url.query:
            secure_url += "?" + request.url.query
        return RedirectResponse(str(secure_url), status_code=308)
    if is_production_runtime() and request.method == "POST" and request.url.path in {"/api/customers", "/api/staff/login"}:
        identity = request.scope.get("aws.event", {}).get("requestContext", {}).get("identity", {})
        source_ip = identity.get("sourceIp") or (request.client.host if request.client else "unknown")
        window = int(time.time()) // 900
        hashed = hmac.new(get_staff_key().encode(), f"{request.url.path}:{source_ip}:{window}".encode(), hashlib.sha256).hexdigest()
        if not repo.allow_request(hashed, expires_at=(window + 2) * 900, limit=20):
            return JSONResponse({"detail": "Demasiados intentos. Intenta de nuevo en unos minutos."}, status_code=429,
                                headers={"Retry-After": str((window + 1) * 900 - int(time.time())), "Cache-Control": "no-store"})
    return await call_next(request)


# Last installed middleware is outermost: limits and security headers also
# apply to HTTPS redirects, before any route or form parser executes.
install_security(app)


def normalized_customer_number(value: str) -> str:
    number = value.strip().upper().removeprefix("KC-").removeprefix("BC-")
    if not number.isascii() or not number.isdigit() or len(number) > 12:
        raise HTTPException(status_code=422, detail="Escribe un número de cliente válido, por ejemplo KC-001.")
    return f"{int(number):03d}"


def customer_payload(customer: dict) -> dict[str, str | int]:
    base = str(customer["api_base_url"]).rstrip("/")
    number = str(customer["customer_number"])
    payload: dict[str, str | int] = {
        "customer_number": number, "name": str(customer["name"]),
        "favorite_drink": str(customer.get("favorite_drink", "")),
        "stamps": int(customer.get("stamps", 0)),
        "lifetime_stamps": int(customer.get("lifetime_stamps", 0)),
        "visits_registered": int(customer.get("visits_registered", customer.get("lifetime_stamps", 0))),
        "minimum_purchase_cents": settings.minimum_purchase_cents,
        "rewards_available": int(customer.get("rewards_available", 0)),
        "birthday_rewards_available": int(customer.get("birthday_rewards_available", 0)),
        "status": str(customer.get("status", "active")), "api_base_url": base,
        "scan_url": f"{base}/scan/{number}/{customer['scan_token']}",
        "wallet_auth_token": str(customer["wallet_auth_token"]),
        "cafe_name": settings.cafe_name, "cafe_city": settings.cafe_city,
        "cafe_contact_email": settings.cafe_contact_email,
        "cafe_address": settings.cafe_address, "cafe_instagram": settings.cafe_instagram,
        "birth_date": str(customer.get("birth_date", "")),
    }
    for field in ("promotion_id", "promotion_title", "promotion_body", "promotion_discount",
                  "promotion_starts_at", "promotion_ends_at"):
        if customer.get(field):
            payload[field] = str(customer[field])
    if settings.cafe_latitude is not None and settings.cafe_longitude is not None:
        payload.update(cafe_latitude=str(settings.cafe_latitude), cafe_longitude=str(settings.cafe_longitude))
    return payload


def activity_summary(item: dict) -> dict[str, str | int | None]:
    return {
        "customer_number": str(item.get("customer_number", "")),
        "action": str(item.get("action", "")),
        "created_at": str(item.get("created_at", "")),
        "status": str(item.get("status") or "legacy"),
        "previous_stamps": int(item["previous_stamps"]) if "previous_stamps" in item else None,
        "new_stamps": int(item["new_stamps"]) if "new_stamps" in item else None,
        "previous_rewards": int(item["previous_rewards"]) if "previous_rewards" in item else None,
        "new_rewards": int(item["new_rewards"]) if "new_rewards" in item else None,
        **({"purchase_id": str(item["purchase_id"]),
             "ticket": str(item.get("purchase_after", {}).get("ticket", "")),
             "total_cents": int(item.get("purchase_after", {}).get("total_cents", 0))} if item.get("purchase_id") else {}),
        **{key: item[key] for key in ("changed_fields", "previous_status", "new_status", "actor_type", "request_id") if key in item},
    }


def require_customer(number: str, token: str, token_field: str = "access_token") -> dict:
    customer = repo.get(normalized_customer_number(number))
    if not customer or customer.get("generation_status") != "ready" or not hmac.compare_digest(str(customer.get(token_field, "")), token):
        raise HTTPException(status_code=404, detail="No se encontró la tarjeta.")
    return customer


def customer_from_serial(pass_type_identifier: str, serial_number: str) -> dict:
    secret = get_wallet_secret()
    if not hmac.compare_digest(str(secret["pass_type_identifier"]), pass_type_identifier) or not serial_number.startswith(SERIAL_PREFIX):
        raise HTTPException(status_code=404, detail="Pass not found")
    customer = repo.get(serial_number.removeprefix(SERIAL_PREFIX))
    if not customer or customer.get("generation_status") != "ready":
        raise HTTPException(status_code=404, detail="Pass not found")
    return customer


def require_wallet_authorization(customer: dict, authorization: str) -> None:
    if not hmac.compare_digest(f"ApplePass {customer['wallet_auth_token']}", authorization):
        raise HTTPException(status_code=401, detail="Unauthorized")


def modified_at(customer: dict) -> datetime | None:
    value = customer.get("updated_at") or customer.get("issued_at") or customer.get("created_at")
    try:
        parsed = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


@app.get("/health")
async def health() -> dict[str, object]:
    return {"ok": True, "service": "coffee-rewards", "reward_target": REWARD_TARGET}


@app.get("/assets/bruma-cafe-hero.png", include_in_schema=False)
async def hero_asset() -> Response:
    return Response((Path(__file__).parent / "assets" / "kafenika" / "hero.webp").read_bytes(), media_type="image/webp",
                    headers={"Cache-Control": "public, max-age=86400"})


@app.get("/assets/bruma-mark.png", include_in_schema=False)
async def brand_asset() -> Response:
    return Response((Path(__file__).parent / "assets" / "kafenika" / "wallet-production" / "google-wallet-logo.png").read_bytes(), media_type="image/png",
                    headers={"Cache-Control": "public, max-age=86400"})


@app.get("/assets/google-wallet-logo.png", include_in_schema=False)
async def google_wallet_logo_asset() -> Response:
    return Response((Path(__file__).parent / "assets" / "kafenika" / "wallet-production" / "google-wallet-logo.png").read_bytes(), media_type="image/png",
                    headers={"Cache-Control": "public, max-age=86400"})


@app.get("/assets/google-wallet/hero-v1.png", include_in_schema=False)
async def google_wallet_hero_asset() -> Response:
    source = Path(__file__).parent / "assets" / "kafenika" / "wallet-production" / "google-wallet-hero.png"
    return Response(source.read_bytes(), media_type="image/png",
                    headers={"Cache-Control": "public, max-age=31536000, immutable"})


@app.get("/assets/google-wallet/add-button-es-419.png", include_in_schema=False)
async def google_wallet_button_asset() -> Response:
    source = Path(__file__).parent / "assets" / "google-wallet" / "add-to-google-wallet-es-419.png"
    return Response(source.read_bytes(), media_type="image/png",
                    headers={"Cache-Control": "public, max-age=31536000, immutable"})


@app.get("/assets/google-wallet/add-badge-es-419-v1.png", include_in_schema=False)
async def google_wallet_badge_asset() -> Response:
    source = Path(__file__).parent / "assets" / "google-wallet" / "add-to-google-wallet-badge-es-419-v1.png"
    return Response(source.read_bytes(), media_type="image/png",
                    headers={"Cache-Control": "public, max-age=31536000, immutable"})


@app.get("/assets/google-wallet/stamps-v1/{count}.png", include_in_schema=False)
async def google_wallet_stamps_asset(count: int) -> Response:
    if not 0 <= count <= REWARD_TARGET:
        raise HTTPException(status_code=404, detail="Imagen no encontrada.")
    source = Path(__file__).parent / "assets" / "kafenika" / "wallet-production" / "stamps-v1" / f"strip-{count}@3x.png"
    return Response(source.read_bytes(), media_type="image/png",
                    headers={"Cache-Control": "public, max-age=31536000, immutable"})


@app.get("/assets/google-wallet/stamps-v2/{count}.png", include_in_schema=False)
async def google_wallet_stamps_v2_asset(count: int) -> Response:
    if not 0 <= count <= REWARD_TARGET:
        raise HTTPException(status_code=404, detail="Imagen no encontrada.")
    source = Path(__file__).parent / "assets" / "kafenika" / "wallet-production" / "stamps-v2" / f"google-{count}.png"
    return Response(source.read_bytes(), media_type="image/png",
                    headers={"Cache-Control": "public, max-age=31536000, immutable"})


@app.get("/assets/google-wallet/logo-v2.png", include_in_schema=False)
async def google_wallet_logo_v2_asset() -> Response:
    source = Path(__file__).parent / "assets" / "kafenika" / "wallet-production" / "stamps-v2" / "google-wallet-logo.png"
    return Response(source.read_bytes(), media_type="image/png",
                    headers={"Cache-Control": "public, max-age=31536000, immutable"})


@app.get("/assets/kafenika/{filename}", include_in_schema=False)
async def kafenika_asset(filename: str) -> Response:
    suffix = Path(filename).suffix.lower()
    if suffix not in {".png", ".webp", ".jpg", ".jpeg", ".css", ".svg", ".woff2", ".ico"} or Path(filename).name != filename:
        raise HTTPException(status_code=404, detail="Imagen no encontrada.")
    source = Path(__file__).parent / "assets" / "kafenika" / filename
    if not source.is_file():
        raise HTTPException(status_code=404, detail="Imagen no encontrada.")
    return Response(source.read_bytes(), media_type=mimetypes.guess_type(filename)[0],
                    headers={"Cache-Control": "public, max-age=86400"})


@app.get("/favicon.ico", include_in_schema=False)
async def favicon() -> Response:
    return await kafenika_asset("icon.png")


@app.get("/assets/jsQR.js", include_in_schema=False)
async def qr_reader_asset() -> Response:
    source = Path(__file__).parent / "assets" / "vendor" / "jsQR-1.4.0.js"
    return Response(source.read_bytes(), media_type="application/javascript",
                    headers={"Cache-Control": "public, max-age=31536000, immutable"})


@app.get("/", response_class=HTMLResponse)
async def registration(request: Request) -> HTMLResponse:
    base = request_base_url(request)
    return HTMLResponse(enrollment_page(cafe_name=settings.cafe_name, cafe_city=settings.cafe_city,
                                        base_url=base, assets=web_asset_urls(base), minimum_cents=settings.minimum_purchase_cents))


@app.get("/demo/onboarding", response_class=HTMLResponse)
async def demo_onboarding(request: Request) -> HTMLResponse:
    base = request_base_url(request)
    if not valid_staff_session(request):
        return HTMLResponse(login_page("/demo/onboarding", base, settings.cafe_name),
                            headers={"Cache-Control": "no-store"})
    return HTMLResponse(enrollment_page(cafe_name=settings.cafe_name, cafe_city=settings.cafe_city,
                        base_url=base, assets=web_asset_urls(base), demo=True, form_csrf=csrf_token(request), minimum_cents=settings.minimum_purchase_cents),
                        headers={"Cache-Control": "no-store"})


@app.get("/privacidad", response_class=HTMLResponse)
async def privacy_notice(request: Request) -> HTMLResponse:
    from .templates import _shell
    base = request_base_url(request)
    body = f"""<main class="section"><h1>Aviso de privacidad</h1>
    <p>Versión del 22 de diciembre de 2026.</p>
    <p>Kafenika Coffee Rehab, con domicilio en {escape(settings.cafe_address)}, trata los datos que compartes al registrarte en su programa de lealtad.</p>
    <h2>Datos y finalidades</h2><p>Usamos tu nombre, teléfono, correo, cumpleaños, bebida favorita, identificación del programa y movimientos, incluidos los tickets, artículos, importes y visitas asociados a tu tarjeta, para administrar tu cuenta, evitar duplicados, acreditar sellos, canjear recompensas, recuperar el acceso y mantener actualizada tu tarjeta digital. Con tu autorización opcional, usamos tu información para seleccionar y enviar promociones.</p>
    <h2>Servicios tecnológicos</h2><p>Pase Vivo, los servicios de infraestructura de Amazon Web Services y las plataformas de Apple y Google intervienen en la operación del servicio. La información necesaria para emitir y actualizar tu tarjeta se comparte con el proveedor de Wallet que elijas.</p>
    <h2>Tus derechos y preferencias</h2><p>Solicita acceso, rectificación, cancelación u oposición al tratamiento, revocación del consentimiento o baja de promociones directamente al personal en la cafetería. Para iniciar el contacto también puedes usar <a href="{escape(settings.cafe_instagram, quote=True)}">Instagram de Kafenika</a>. El personal verificará tu identidad de forma segura. Evita enviar credenciales o datos personales por mensajes públicos.</p>
    <p>El aviso actualizado podrá consultarse en esta página.</p><a class="btn" href="{escape(base, quote=True)}/">Regresar al registro</a></main>"""
    return HTMLResponse(_shell("Aviso de privacidad", settings.cafe_name, base, body), headers={"Cache-Control": "no-store"})


@app.get("/menu", response_class=HTMLResponse)
async def public_menu(request: Request) -> HTMLResponse:
    return HTMLResponse(menu_page(settings.cafe_name, request_base_url(request)))


@app.get("/clientes", response_class=HTMLResponse)
async def customers_admin(request: Request) -> HTMLResponse:
    return HTMLResponse(admin_page(settings.cafe_name, request_base_url(request)),
                        headers={"Cache-Control": "no-store", "Pragma": "no-cache"})


@app.get("/promociones", response_class=HTMLResponse)
async def promotions_admin(request: Request) -> HTMLResponse:
    return HTMLResponse(promotions_page(settings.cafe_name, request_base_url(request)),
                        headers={"Cache-Control": "no-store", "Pragma": "no-cache"})


@app.post("/api/customers")
@app.post("/demo/onboarding")
async def register_customer(request: Request, name: str = Form(min_length=1, max_length=80),
                      phone: str = Form(min_length=1, max_length=30),
                      email: str = Form(min_length=1, max_length=254),
                      birth_date: str = Form(default="", max_length=10),
                      favorite_drink: str = Form(default="", max_length=50),
                      consent: str = Form(default="", max_length=10),
                      promotions_consent: str = Form(default="", max_length=10),
                      form_csrf: str = Form(default="", max_length=128)) -> Response:
    demo = request.url.path == "/demo/onboarding"
    if demo and (not valid_staff_session(request) or not valid_csrf(request, form_csrf)):
        raise HTTPException(status_code=403, detail="Inicia sesión como personal para crear una tarjeta de demostración.")
    if not demo and not settings.enrollment_enabled:
        raise HTTPException(status_code=503, detail="El registro estará disponible cuando el programa de lealtad inicie operaciones.")
    clean_name = " ".join(name.split()); favorite = " ".join(favorite_drink.split())
    values = {"name": clean_name, "phone": phone, "email": email,
              "birth_date": birth_date, "favorite_drink": favorite, "consent": consent, "promotions_consent": promotions_consent}
    try:
        contact = contact_fields(phone, email, birth_date)
        if consent != "yes":
            raise ValueError("Debes aceptar el aviso de privacidad para registrarte.")
        if not clean_name:
            raise ValueError("Escribe tu nombre completo.")
    except ValueError as exc:
        return HTMLResponse(enrollment_page(cafe_name=settings.cafe_name, cafe_city=settings.cafe_city,
                            base_url=request_base_url(request), assets=web_asset_urls(request_base_url(request)),
                            error=str(exc), values=values, demo=demo, form_csrf=csrf_token(request) if demo else "", minimum_cents=settings.minimum_purchase_cents), status_code=422)
    access_token, scan_token, auth_token = secrets.token_urlsafe(24), secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    try:
        customer = repo.reserve(name=clean_name, favorite_drink=favorite, access_token=access_token,
                                scan_token=scan_token, wallet_auth_token=auth_token,
                                api_base_url=request_base_url(request), privacy_version="2026-12-22",
                                promotions_consent=promotions_consent == "yes" and not demo, demo=demo, **contact)
    except PhoneAlreadyRegisteredError:
        return HTMLResponse(enrollment_page(
            cafe_name=settings.cafe_name,
            cafe_city=settings.cafe_city,
            base_url=request_base_url(request),
            assets=web_asset_urls(request_base_url(request)),
            error="Ya hay una cuenta asociada a este número de celular.",
            values=values, demo=demo, form_csrf=csrf_token(request) if demo else "", minimum_cents=settings.minimum_purchase_cents,
        ), status_code=409)
    number = str(customer["customer_number"])
    try:
        pass_key = wallet.generate_and_store(customer_payload(customer))
        ready = repo.complete(number, pass_key)
    except Exception as exc:
        repo.mark_failed(number)
        logger.warning("Unable to create reward pass", extra={"customer_number": number})
        raise HTTPException(status_code=500, detail="No fue posible crear tu tarjeta. Intenta de nuevo.") from exc
    try:
        grant_birthday_reward(ready, cafe_today())
    except Exception:
        logger.warning("Unable to grant birthday reward during registration", extra={"customer_number": number})
    return RedirectResponse(url=f"{request_base_url(request)}/customer/{number}/{access_token}", status_code=303)


@app.get("/customer/{customer_number}/{access_token}", response_class=HTMLResponse)
async def view_customer(request: Request, customer_number: str, access_token: str) -> HTMLResponse:
    customer = require_customer(customer_number, access_token)
    base = request_base_url(request)
    return HTMLResponse(customer_page(
        customer,
        settings.cafe_name,
        base,
        f"{base}/wallet/{customer['customer_number']}/{access_token}",
        f"{base}/google-wallet/{customer['customer_number']}/{access_token}" if google_wallet.enabled else "",
        history=activities.for_customer(str(customer["customer_number"]), 30),
    ), headers={"Cache-Control": "no-store"})


@app.get("/customer/{customer_number}/{access_token}/qr.svg")
async def customer_qr(customer_number: str, access_token: str) -> Response:
    import qrcode
    from qrcode.image.svg import SvgPathImage
    customer = require_customer(customer_number, access_token)
    buffer = io.BytesIO()
    qrcode.make(customer_payload(customer)["scan_url"], image_factory=SvgPathImage).save(buffer)
    return Response(buffer.getvalue(), media_type="image/svg+xml", headers={"Cache-Control": "no-store"})


@app.post("/wallet/{customer_number}/{access_token}")
async def add_to_wallet(request: Request, customer_number: str, access_token: str) -> RedirectResponse:
    customer = require_customer(customer_number, access_token)
    download_url = f"{request_base_url(request)}/wallet/{customer['customer_number']}/{access_token}/kafenika.pkpass"
    return RedirectResponse(download_url, status_code=303, headers={"Cache-Control": "no-store"})


@app.get("/wallet/{customer_number}/{access_token}/kafenika.pkpass")
async def download_apple_pass(customer_number: str, access_token: str) -> Response:
    customer = require_customer(customer_number, access_token)
    content = wallet.build_pkpass(customer_payload(customer))
    return Response(content, media_type="application/vnd.apple.pkpass", headers={
        "Content-Disposition": f'inline; filename="kafenika-{customer["customer_number"]}.pkpass"',
        "Cache-Control": "no-store",
    })


@app.get("/google-wallet/{customer_number}/{access_token}")
async def add_to_google_wallet(customer_number: str, access_token: str) -> RedirectResponse:
    if not google_wallet.enabled:
        raise HTTPException(status_code=404, detail="Google Wallet no está configurado.")
    customer = require_customer(customer_number, access_token)
    try:
        save_url = google_wallet.provision(customer_payload(customer))
    except Exception as exc:
        logger.warning("Unable to create Google Wallet pass", extra={"customer_number": customer_number})
        raise HTTPException(
            status_code=502,
            detail="No fue posible conectar con Google Wallet. Intenta de nuevo.",
        ) from exc
    return RedirectResponse(save_url, status_code=302, headers={"Cache-Control": "no-store"})


@app.get("/scan/{customer_number}/{scan_token}", response_class=HTMLResponse)
async def scan_customer(request: Request, customer_number: str, scan_token: str) -> HTMLResponse:
    customer = require_customer(customer_number, scan_token, "scan_token")
    if not valid_staff_session(request):
        return HTMLResponse(public_scan_page(customer, settings.cafe_name, request_base_url(request)),
                            headers={"Cache-Control": "no-store"})
    try:
        birthday_customer, _ = grant_birthday_reward(customer, cafe_today())
        if birthday_customer:
            customer = birthday_customer
    except Exception:
        logger.warning("Unable to grant birthday reward while scanning",
                         extra={"customer_number": customer["customer_number"]})
    return HTMLResponse(scan_page(customer, settings.cafe_name, request_base_url(request), scan_token, minimum_cents=settings.minimum_purchase_cents), headers={"Cache-Control": "no-store"})


def refresh_apple_wallet(customer: dict) -> int:
    wallet.generate_and_store(customer_payload(customer))
    secret = get_wallet_secret()
    serial = WalletPassService.serial_number(str(customer["customer_number"]))
    notified = 0
    for registration in registrations.for_pass(secret["pass_type_identifier"], serial):
        status = wallet.send_update_notification(str(registration["push_token"]))
        if status == 200:
            notified += 1
        elif status == 410:
            registrations.unregister(str(registration["device_library_id"]), secret["pass_type_identifier"], serial)
        else:
            raise ApplePushError(status)
    return notified


def refresh_wallet_channels(customer: dict, *, google_message: dict | None = None) -> tuple[int, bool]:
    return refresh_apple_wallet(customer), refresh_google_wallet(customer, message=google_message)


def classify_wallet_error(exc: Exception) -> tuple[str, bool, int]:
    status = getattr(exc, "status_code", None)
    delay = int(getattr(exc, "retry_after", 0) or 0)
    if isinstance(exc, (httpx.TimeoutException, TimeoutError)):
        return "provider_timeout", True, delay
    if isinstance(exc, httpx.TransportError):
        return "provider_connection", True, delay
    if status:
        return f"provider_http_{int(status)}", int(status) in {408, 429} or int(status) >= 500, delay
    if isinstance(exc, ClientError):
        code = exc.response.get("Error", {}).get("Code", "")
        retryable = code in {"ThrottlingException", "ProvisionedThroughputExceededException", "RequestLimitExceeded", "InternalServerError", "ServiceUnavailable", "SlowDown", "RequestTimeout"}
        return "aws_transient" if retryable else "aws_configuration", retryable, delay
    if isinstance(exc, (ValueError, KeyError)):
        return "invalid_configuration", False, 0
    return "wallet_unavailable", True, 0


def wallet_message_for(job: dict, customer: dict) -> dict | None:
    ledger = activities.get(str(job["job_id"])) or {}
    action = str(ledger.get("action", ""))
    if action == "purchase_correction" and int(ledger.get("purchase_after", {}).get("awarded_stamps", 0)) > int(ledger.get("purchase_before", {}).get("awarded_stamps", 0)):
        action = "stamp"
    if action in {"stamp", "redeem", "birthday_reward"}:
        previous = {"stamps": int(ledger.get("previous_stamps", 0)),
                    "rewards_available": int(ledger.get("previous_rewards", 0)),
                    "birthday_rewards_available": int(ledger.get("previous_birthday_rewards", 0))}
        after = {"stamps": int(ledger.get("new_stamps", 0)),
                 "rewards_available": int(ledger.get("new_rewards", 0)),
                 "birthday_rewards_available": int(ledger.get("new_birthday_rewards", 0))}
        return GoogleWalletService.activity_message(previous, after, action, str(job["job_id"]))
    if action == "promotion_set" and customer.get("status") == "active":
        campaign = promotions.get(str(ledger.get("campaign_id", "")))
        if campaign and int(campaign.get("ends_epoch", 0)) > int(time.time()):
            return promotion_message(campaign, customer)
    return None


def process_wallet_event(event_id: str) -> dict:
    """Run an existing outbox item. Failures never undo the committed mutation."""
    original = activities.get("job#" + event_id) or {}
    if not original or original.get("status") == "completed":
        return original
    owner = uuid.uuid4().hex
    number = str(original["customer_number"])
    try:
        if not activities.acquire_customer_lease(number, owner):
            return original
        try:
            job = activities.claim_job(event_id, owner)
            if not job:
                return activities.get("job#" + event_id) or original
            customer = repo.get(number)
            if not customer or customer.get("generation_status") != "ready":
                activities.fail_job(event_id, owner, error_code="customer_unavailable", retryable=False)
                return activities.get("job#" + event_id) or original
            errors = []
            if not job.get("apple_completed"):
                try:
                    count = refresh_apple_wallet(customer)
                    if not activities.checkpoint_job(event_id, owner, apple_completed=True, apple_devices=count):
                        return activities.get("job#" + event_id) or original
                except Exception as exc:
                    errors.append(classify_wallet_error(exc))
            if not job.get("google_completed"):
                try:
                    sent = refresh_google_wallet(customer, message=wallet_message_for(job, customer))
                    if not activities.checkpoint_job(event_id, owner, google_completed=True, google_sent=sent):
                        return activities.get("job#" + event_id) or original
                except Exception as exc:
                    errors.append(classify_wallet_error(exc))
            if errors:
                code, retryable, delay = next((e for e in errors if not e[1]), errors[0])
                activities.fail_job(event_id, owner, error_code=code, retryable=retryable,
                                    retry_after=max(e[2] for e in errors))
            else:
                activities.complete_job(event_id, owner)
            return activities.get("job#" + event_id) or original
        finally:
            activities.release_customer_lease(number, owner)
    except Exception:
        # A failed acknowledgement leaves a processing lease which the scheduler
        # reclaims. The original durable job is already committed with the ledger.
        logger.warning("Wallet job remains pending", extra={"customer_number": number})
        return original


def run_wallet_jobs(*, limit: int = 20, deadline: float | None = None) -> dict[str, int]:
    deadline = deadline or time.monotonic() + 80
    completed = pending = 0
    for job in activities.list_jobs(limit=limit):
        if time.monotonic() >= deadline:
            break
        result = process_wallet_event(str(job["job_id"]))
        if result.get("status") == "completed":
            completed += 1
        else:
            pending += 1
    return {"completed": completed, "pending": pending}


def refresh_wallet(customer: dict, *, google_message: dict | None = None) -> int:
    event_id = f"refresh-{customer['customer_number']}-{customer['updated_tag']}"
    activities.enqueue_wallet(str(customer["customer_number"]), event_id)
    return int(process_wallet_event(event_id).get("apple_devices", 0))


def refresh_all_wallet_locations() -> dict[str, int]:
    customers = repo.list_customers()
    refreshed = notified = failed = 0
    event_ids = []
    # Persist the full requested batch before waiting for either provider.
    for customer in customers:
        try:
            event_id = f"refresh-{customer['customer_number']}-{customer['updated_tag']}"
            activities.enqueue_wallet(str(customer["customer_number"]), event_id)
            event_ids.append(event_id)
        except Exception:
            failed += 1
            logger.warning("Wallet location refresh enqueue failed")
    deadline = time.monotonic() + 80
    for event_id in event_ids:
        if time.monotonic() >= deadline:
            break
        process_wallet_event(event_id)
    for event_id in event_ids:
        job = activities.get("job#" + event_id) or {}
        refreshed += job.get("status") == "completed"
        failed += job.get("status") == "failed"
        notified += int(job.get("apple_devices", 0))
    return {
        "customers": len(customers),
        "refreshed": refreshed,
        "apple_devices": notified,
        "failed": failed,
        "pending": len(customers) - refreshed - failed,
    }


def refresh_google_wallet(customer: dict, *, message: dict | None = None) -> bool:
    if not google_wallet.enabled:
        return False
    return google_wallet.update_if_created(customer_payload(customer), message=message)


def _aware_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise HTTPException(status_code=422, detail="La fecha debe incluir zona horaria.")
    return value.astimezone(timezone.utc)


def promotion_audience(filters: dict) -> list[dict]:
    return audience([customer for customer in repo.list_customers() if customer.get("promotions_consent") and not customer.get("demo")],
                    activities.list_all(), filters, purchase_records=activities.list_purchases())


def campaign_summary(campaign: dict) -> dict:
    filters = campaign.get("filters", {})
    return {
        "id": str(campaign["id"]), "title": str(campaign["title"]),
        "body": str(campaign["body"]), "discount": str(campaign["discount"]),
        "scheduled_for": str(campaign["scheduled_for"]), "ends_at": str(campaign["ends_at"]),
        "status": str(campaign.get("status", "scheduled")),
        "audience_count": int(campaign.get("audience_count", 0)),
        "google_count": int(campaign.get("google_count", 0)),
        "apple_device_count": int(campaign.get("apple_device_count", 0)),
        "failed_count": int(campaign.get("failed_count", 0)),
        "filters": {
            "min_stamps": int(filters.get("min_stamps", 0)),
            "min_lifetime_visits": int(filters.get("min_lifetime_visits", 0)),
            "min_recent_purchases": int(filters.get("min_recent_purchases", 0)),
            "recent_days": int(filters.get("recent_days", 30)),
            "inactive_days": int(filters["inactive_days"]) if filters.get("inactive_days") else None,
            "favorite_drink": str(filters.get("favorite_drink", "")),
        },
        "created_at": str(campaign.get("created_at", "")),
        "sent_at": str(campaign.get("sent_at", "")),
    }


def promotion_message(campaign: dict, customer: dict) -> dict:
    body = personalized_text(str(campaign["body"]), customer, str(campaign["discount"]))
    return {
        "id": "promo_" + hashlib.sha256(str(campaign["id"]).encode()).hexdigest()[:32],
        "header": personalized_text(str(campaign["title"]), customer, str(campaign["discount"])),
        "body": body,
        "messageType": "TEXT_AND_NOTIFY",
        "displayInterval": {
            "start": {"date": str(campaign["scheduled_for"])},
            "end": {"date": str(campaign["ends_at"])},
        },
    }


def execute_promotion(campaign_id: str, *, deadline: float | None = None) -> dict[str, int]:
    deadline = deadline or time.monotonic() + 80
    campaign = promotions.claim_campaign(campaign_id)
    if not campaign:
        return {"audience": 0, "google": 0, "apple": 0, "failed": 0}
    if "recipient_numbers" not in campaign:
        numbers = [str(c["customer_number"]) for c in promotion_audience(dict(campaign.get("filters", {})))]
        campaign = promotions.save_recipients(campaign, numbers)
        eligible_now = set(numbers)
    else:
        eligible_now = {str(c["customer_number"]) for c in promotion_audience({})}
    numbers = campaign["recipient_numbers"]
    for number in numbers:
        if time.monotonic() >= deadline or int(campaign["ends_epoch"]) <= int(time.time()):
            break
        delivery = promotions.claim_delivery(campaign_id, str(number))
        if not delivery:
            continue
        event_id = f"promotion-{campaign_id}-{number}"
        try:
            current = repo.get(str(number))
            if (not current or current.get("status") != "active" or not current.get("promotions_consent")
                    or current.get("demo") or str(number) not in eligible_now):
                promotions.finish_delivery(delivery, status="skipped", error_code="customer_inactive")
                continue
            if not activities.get(event_id):
                personalized = {**campaign,
                    "title": personalized_text(str(campaign["title"]), current, str(campaign["discount"])),
                    "body": personalized_text(str(campaign["body"]), current, str(campaign["discount"]))}
                repo.set_promotion_atomic(current, personalized, event_id=event_id, activities=activities)
            result = process_wallet_event(event_id)
            state = result.get("status")
            promotions.finish_delivery(delivery,
                status="sent" if state == "completed" else "failed" if state == "failed" else "retryable",
                google_sent=bool(result.get("google_sent")), apple_devices=int(result.get("apple_devices", 0)),
                error_code="" if state == "completed" else "wallet_failed" if state == "failed" else "wallet_pending")
        except (ClientError, EventCollisionError, EventAlreadyPendingError):
            promotions.finish_delivery(delivery, status="retryable", error_code="customer_conflict")
        except Exception:
            promotions.finish_delivery(delivery, status="retryable", error_code="preparation_failed")
            logger.warning("Promotion recipient pending", extra={"campaign_id": campaign_id})
    deliveries = promotions.deliveries_for(campaign_id)
    terminal = [d for d in deliveries if d.get("status") in {"sent", "failed", "skipped"}]
    google_count = sum(bool(d.get("google_sent")) for d in deliveries)
    apple_count = sum(int(d.get("apple_devices", 0)) for d in deliveries)
    failed_count = sum(d.get("status") == "failed" for d in deliveries)
    processed_count = sum(d.get("status") == "sent" for d in deliveries)
    delivered_count = sum(d.get("status") == "sent" and (d.get("google_sent") or int(d.get("apple_devices", 0)) > 0) for d in deliveries)
    status = "retryable" if len(terminal) < len(numbers) else "partial" if failed_count else "sent"
    promotions.finish_campaign(campaign, status=status, audience_count=len(numbers),
        google_count=google_count, apple_device_count=apple_count, failed_count=failed_count,
        delivered_count=delivered_count, processed_count=processed_count)
    return {"audience": len(numbers), "google": google_count, "apple": apple_count, "failed": failed_count}


def expire_promotion(campaign: dict, *, deadline: float | None = None) -> int:
    claimed = promotions.claim_campaign(str(campaign["id"]), expiry=True)
    if not claimed:
        return 0
    deadline = deadline or time.monotonic() + 80
    refreshed, pending = 0, False
    numbers = set(promotions.delivery_customer_numbers(str(claimed["id"])))
    for number in numbers:
        if time.monotonic() >= deadline:
            pending = True
            break
        # A concurrent stamp/profile change is retried with a fresh snapshot.
        for _ in range(3):
            customer = repo.get(number)
            if not customer or customer.get("promotion_id") != claimed["id"]:
                break
            try:
                updated = repo.clear_promotion_atomic(customer, str(claimed["id"]),
                    event_id=f"expiry-{claimed['id']}-{number}", activities=activities)
                if updated:
                    refreshed += 1
                    process_wallet_event(f"expiry-{claimed['id']}-{number}")
                    break
            except ClientError as exc:
                if exc.response.get("Error", {}).get("Code") not in {"ConditionalCheckFailedException", "TransactionCanceledException"}:
                    raise
        else:
            pending = True
    promotions.finish_campaign(claimed, status="retryable" if pending else "expired")
    return refreshed


def run_due_promotions(*, deadline: float | None = None) -> dict[str, int]:
    deadline = deadline or time.monotonic() + 80
    now_epoch = int(time.time())
    sent = expired = failed = 0
    # Expiration first prevents a recovered backlog sending expired offers.
    for campaign in promotions.expiring(now_epoch):
        if time.monotonic() >= deadline:
            break
        try:
            expire_promotion(campaign, deadline=deadline)
            expired += 1
        except Exception:
            failed += 1
            logger.warning("Promotion expiry pending", extra={"campaign_id": campaign.get("id")})
    for campaign in promotions.due(now_epoch):
        if time.monotonic() >= deadline:
            break
        try:
            execute_promotion(str(campaign["id"]), deadline=deadline)
            sent += 1
        except Exception:
            failed += 1
            logger.warning("Scheduled promotion pending", extra={"campaign_id": campaign.get("id")})
    return {"sent": sent, "expired": expired, "failed": failed}


def invoke_promotion_async(campaign_id: str) -> None:
    function_name = os.getenv("AWS_LAMBDA_FUNCTION_NAME", "")
    if not function_name:
        return
    boto3.client("lambda", region_name=settings.aws_region).invoke(
        FunctionName=function_name, InvocationType="Event",
        Payload=json.dumps({"source": "coffee-rewards.promotion-dispatch", "campaign_id": campaign_id}).encode(),
    )


def grant_birthday_reward(customer: dict, day: date, *, sync_wallet: bool = True) -> tuple[dict | None, int]:
    if not settings.birthday_rewards_enabled or customer.get("status") != "active" or not is_birthday_on(str(customer.get("birth_date", "")), day):
        return None, 0
    event_id = f"birthday-{day.year}-{customer['customer_number']}"
    if int(customer.get("last_birthday_reward_year", 0)) == day.year or activities.get(event_id):
        return None, 0
    updated = repo.grant_birthday_reward_atomic(customer, day.year, event_id, activities)
    if not updated:
        return None, 0
    result = process_wallet_event(event_id) if sync_wallet else {}
    return updated, int(result.get("apple_devices", 0))



def grant_due_birthday_rewards(day: date | None = None, *, sync_wallet: bool = True) -> dict[str, int]:
    today = day or cafe_today()
    scanned = awarded = notified = failed = 0
    for customer in repo.list_customers():
        scanned += 1
        try:
            updated, device_count = grant_birthday_reward(customer, today, sync_wallet=sync_wallet)
            if updated:
                awarded += 1
                notified += device_count
                logger.info("Birthday reward granted", extra={"customer_number": customer["customer_number"]})
        except Exception:
            failed += 1
            logger.warning("Birthday reward failed", extra={"customer_number": customer.get("customer_number")})
    return {"scanned": scanned, "awarded": awarded, "notified": notified, "failed": failed}


def reward_action(request: Request, customer_number: str, scan_token: str, action: str,
                  staff_key: str, event_id: str) -> Response:
    customer = require_customer(customer_number, scan_token, "scan_token")
    if not staff_authorized(request, staff_key):
        raise HTTPException(status_code=403, detail="La clave del personal no es válida.")
    if action != "redeem":
        raise HTTPException(status_code=409, detail="Los sellos se otorgan al registrar un consumo.")
    if customer.get("status") != "active":
        raise HTTPException(status_code=409, detail="La tarjeta está bloqueada.")
    existing = activities.get(event_id)
    if existing:
        if existing.get("action") != action or existing.get("customer_number") != customer["customer_number"]:
            raise HTTPException(status_code=409, detail="El identificador pertenece a otro movimiento.")
        if existing.get("status") != "completed":
            raise HTTPException(status_code=409, detail="Este movimiento histórico requiere revisión del personal.")
        if request.headers.get("accept") == "application/json":
            return JSONResponse({"customer": customer_summary(customer), "replayed": True,
                                 "message": "Este movimiento ya había sido procesado."},
                                headers={"Cache-Control": "no-store"})
        return HTMLResponse(scan_page(customer, settings.cafe_name, request_base_url(request), scan_token,
                            "Este movimiento ya había sido procesado; no se volvió a aplicar.", minimum_cents=settings.minimum_purchase_cents),
                            headers={"Cache-Control": "no-store"})
    stamps, rewards, lifetime = int(customer["stamps"]), int(customer["rewards_available"]), int(customer["lifetime_stamps"])
    birthday_rewards = int(customer.get("birthday_rewards_available", 0))
    if rewards < 1:
        raise HTTPException(status_code=409, detail="Este cliente no tiene bebidas gratis disponibles.")
    rewards -= 1
    if birthday_rewards > 0:
        birthday_rewards -= 1
        message = "Bebida gratis de cumpleaños canjeada."
    else:
        message = "Bebida gratis canjeada."
    try:
        updated = repo.apply_reward_change_atomic(customer, stamps=stamps, rewards=rewards,
            lifetime_stamps=lifetime, action=action, birthday_rewards=birthday_rewards,
            event_id=event_id, activities=activities)
    except (EventCollisionError, EventAlreadyPendingError) as exc:
        raise HTTPException(status_code=409, detail="El identificador del movimiento está en conflicto.") from exc
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") in {"ConditionalCheckFailedException", "TransactionCanceledException"}:
            raise HTTPException(status_code=409, detail="La tarjeta cambió; vuelve a escanearla.") from exc
        raise
    result = process_wallet_event(event_id)
    if result.get("status") == "completed":
        message += " Wallet sincronizado."
    else:
        message += " El movimiento quedó guardado; Wallet tiene una actualización pendiente en Operaciones."
    if request.headers.get("accept") == "application/json":
        response = JSONResponse({"customer": customer_summary(updated), "message": message,
                                 "wallet_status": str(result.get("status", "pending"))},
                                headers={"Cache-Control": "no-store"})
        set_staff_session(response, request)
        return response
    base = request_base_url(request)
    response = HTMLResponse(scan_page(updated, settings.cafe_name, base,
                                      str(updated["scan_token"]), message, minimum_cents=settings.minimum_purchase_cents),
                            headers={"Cache-Control": "no-store"})
    set_staff_session(response, request)
    return response


@app.post("/api/scan/{customer_number}/{scan_token}/stamp")
async def add_stamp(request: Request, customer_number: str, scan_token: str,
              staff_key: str = Form(default="", max_length=256),
              event_id: str = Form(min_length=12, max_length=100, pattern=r"^[A-Za-z0-9_-]+$"),
              csrf_token: str = Form(default="", max_length=128)) -> Response:
    request.state.csrf_token = csrf_token
    require_customer(customer_number, scan_token, "scan_token")
    if not staff_authorized(request, staff_key):
        raise HTTPException(status_code=403, detail="La clave del personal no es válida.")
    raise HTTPException(status_code=409, detail="Registra los productos del ticket para otorgar un sello.")


def get_purchase(purchase_id: str) -> dict:
    item = activities.get(purchase_id)
    if not item or item.get("record_type") != "purchase":
        raise HTTPException(status_code=404, detail="No se encontró el ticket.")
    return item


def purchase_response(purchase: dict, customer: dict, event_id: str, *, replayed: bool = False) -> JSONResponse:
    job = activities.get("job#" + event_id)
    if job and job.get("status") != "completed":
        job = process_wallet_event(event_id)
    if replayed:
        message = "Este movimiento ya estaba registrado."
    elif purchase.get("revision", 1) > 1:
        ledger = activities.get(event_id) or {}
        previous_award = int(ledger.get("purchase_before", {}).get("awarded_stamps", 0))
        message = ("Ajuste guardado. El ticket ahora alcanza el mínimo y se agregó un sello."
                   if int(purchase.get("awarded_stamps", 0)) > previous_award
                   else "Ajuste guardado. Se conservan los sellos previamente otorgados.")
    elif purchase.get("awarded_stamps"):
        ledger = activities.get(event_id) or {}
        message = ("¡Décimo sello! Consumo registrado y bebida gratis liberada."
                   if int(ledger.get("new_rewards", 0)) > int(ledger.get("previous_rewards", 0))
                   else "Consumo registrado. Se agregó un sello.")
    else:
        message = "Consumo y visita registrados sin sello."
    return JSONResponse({"purchase": purchase_summary(purchase), "customer": customer_summary(customer),
                         "message": message, "replayed": replayed,
                         "wallet_status": job.get("status", "pending") if job else "not_required"},
                        headers={"Cache-Control": "no-store"})


def commit_purchase(payload: PurchaseInput, customer: dict, prior: dict | None = None) -> JSONResponse:
    number = str(customer["customer_number"])
    event_id = "purchase-event#" + hashlib.sha256(payload.event_id.encode()).hexdigest()
    request_hash = hashlib.sha256(json.dumps(payload.model_dump(mode="json"), sort_keys=True,
                                             separators=(",", ":")).encode()).hexdigest()
    purchase_id = str(prior["event_id"]) if prior else "purchase#" + hashlib.sha256(payload.event_id.encode()).hexdigest()

    def replay() -> JSONResponse | None:
        existing = activities.get(event_id)
        if not existing:
            return None
        if (existing.get("purchase_id") != purchase_id or existing.get("request_hash") != request_hash
                or str(existing.get("customer_number")) != number or existing.get("status") != "completed"):
            raise HTTPException(status_code=409, detail="Este identificador ya pertenece a otro movimiento.")
        return purchase_response(get_purchase(purchase_id), repo.get(number) or customer, event_id, replayed=True)

    if previous_response := replay():
        return previous_response
    if prior and int(prior["revision"]) != payload.expected_revision:
        raise HTTPException(status_code=409, detail="El ticket cambió; recarga el historial antes de corregirlo.")
    if not prior and customer.get("status") != "active":
        raise HTTPException(status_code=409, detail="La tarjeta está bloqueada.")

    try:
        purchase = build_purchase(payload, number, settings.minimum_purchase_cents, prior_purchase=prior)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    action = "purchase_correction" if prior else ("stamp" if purchase["awarded_stamps"] else "visit")
    before_awarded = int(prior.get("awarded_stamps", 0)) if prior else 0
    audit_fields = {"request_hash": request_hash, "purchase_id": purchase_id,
                    "purchase_before": prior or {}, "purchase_after": purchase,
                    "correction_reason": getattr(payload, "reason", ""), "actor_type": "staff"}
    updated = None
    for _ in range(5):
        if prior and int(get_purchase(purchase_id)["revision"]) != int(prior["revision"]):
            if previous_response := replay():
                return previous_response
            raise HTTPException(status_code=409, detail="El ticket cambió; recarga el historial antes de corregirlo.")
        fields = purchase_balance(customer, purchase, prior_purchase=prior)
        fields["last_activity"] = action
        wallet_job = (int(purchase["awarded_stamps"]) != before_awarded
                      or int(fields["visits_registered"]) != int(customer.get("visits_registered", customer.get("lifetime_stamps", 0))))
        try:
            updated = repo.commit_purchase(customer, purchase=purchase, prior_purchase=prior, fields=fields,
                                            event_id=event_id, action=action, activities=activities,
                                            audit_fields=audit_fields, wallet_job=wallet_job)
            break
        except (EventCollisionError, EventAlreadyPendingError) as exc:
            if previous_response := replay():
                return previous_response
            raise HTTPException(status_code=409, detail="El movimiento está en conflicto con otro ticket.") from exc
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") not in {"ConditionalCheckFailedException", "TransactionCanceledException"}:
                raise
            if previous_response := replay():
                return previous_response
            customer = repo.get(number) or customer
            if not prior and customer.get("status") != "active":
                raise HTTPException(status_code=409, detail="La tarjeta está bloqueada.") from exc
    if updated is None:
        raise HTTPException(status_code=409, detail="El ticket o la tarjeta cambió. Vuelve a intentarlo.")
    return purchase_response(get_purchase(purchase_id), updated, event_id)


@app.post("/api/scan/{customer_number}/{scan_token}/purchases")
async def register_purchase(request: Request, customer_number: str, scan_token: str, payload: PurchaseInput,
                            x_staff_key: str = Header(default="")) -> JSONResponse:
    if not staff_authorized(request, x_staff_key):
        raise HTTPException(status_code=403, detail="Se requiere una sesión del personal.")
    customer = require_customer(customer_number, scan_token, "scan_token")
    return commit_purchase(payload, customer)


@app.get("/api/purchases")
async def list_purchases(request: Request, customer_number: str = "", x_staff_key: str = Header(default="")) -> JSONResponse:
    if not staff_authorized(request, x_staff_key):
        raise HTTPException(status_code=403, detail="Se requiere una sesión del personal.")
    number = normalized_customer_number(customer_number) if customer_number else None
    purchases = activities.list_purchases(number)
    active = [purchase for purchase in purchases if purchase.get("status") == "active"]
    return JSONResponse({"purchases": [purchase_summary(p) for p in purchases], "minimum_cents": settings.minimum_purchase_cents,
                         "summary": {"visits": len(active), "qualifying": sum(bool(p.get("qualifies")) for p in active),
                                     "total_spend_cents": sum(int(p["total_cents"]) for p in active)}},
                        headers={"Cache-Control": "no-store"})


@app.get("/api/purchases/{purchase_id}/history")
async def purchase_history(request: Request, purchase_id: str, x_staff_key: str = Header(default="")) -> JSONResponse:
    if not staff_authorized(request, x_staff_key):
        raise HTTPException(status_code=403, detail="Se requiere una sesión del personal.")
    get_purchase(purchase_id)
    history = []
    for entry in activities.purchase_history(purchase_id):
        if entry.get("purchase_id") == purchase_id and entry.get("purchase_after"):
            history.append({"event_id": entry["event_id"], "action": entry["action"], "created_at": entry["created_at"],
                            "correction_reason": entry.get("correction_reason", ""),
                            "purchase_before": purchase_summary(entry["purchase_before"]) if entry.get("purchase_before") else None,
                            "purchase_after": purchase_summary(entry["purchase_after"])})
    history.sort(key=lambda item: item["purchase_after"]["revision"])
    return JSONResponse({"history": history}, headers={"Cache-Control": "no-store"})


@app.patch("/api/purchases/{purchase_id}")
async def correct_purchase(request: Request, purchase_id: str, payload: CorrectionInput,
                           x_staff_key: str = Header(default="")) -> JSONResponse:
    if not staff_authorized(request, x_staff_key):
        raise HTTPException(status_code=403, detail="Se requiere una sesión del personal.")
    prior = get_purchase(purchase_id)
    customer = repo.get(str(prior["customer_number"]))
    if not customer or customer.get("generation_status") != "ready":
        raise HTTPException(status_code=404, detail="No se encontró el cliente del ticket.")
    return commit_purchase(payload, customer, prior)


@app.post("/api/scan/{customer_number}/{scan_token}/redeem")
async def redeem_reward(request: Request, customer_number: str, scan_token: str,
                  staff_key: str = Form(default="", max_length=256),
                  event_id: str = Form(min_length=12, max_length=100, pattern=r"^[A-Za-z0-9_-]+$"),
              csrf_token: str = Form(default="", max_length=128)) -> Response:
    request.state.csrf_token = csrf_token
    return reward_action(request, customer_number, scan_token, "redeem", staff_key, event_id)


@app.get("/api/customers")
async def list_customers(request: Request, x_staff_key: str = Header(default="")) -> JSONResponse:
    if not staff_authorized(request, x_staff_key):
        raise HTTPException(status_code=403, detail="La clave del personal no es válida.")
    customers = [customer_summary(c) | {"staff_scan_url": f"{request_base_url(request)}/staff/customers/{c['customer_number']}/scan"} for c in repo.list_customers()]
    customers.sort(key=lambda c: int(c["customer_number"]))
    summary = {"total": len(customers), "active": sum(c["status"] == "active" for c in customers),
               "stamps": sum(c["lifetime_stamps"] for c in customers),
               "rewards": sum(c["rewards_available"] for c in customers)}
    history = [activity_summary(item) for item in activities.list_recent(500)]
    response = JSONResponse({"summary": summary, "customers": customers, "activity": history},
                            headers={"Cache-Control": "no-store"})
    set_staff_session(response, request)
    return response


@app.post("/api/promotions/preview")
async def preview_promotion(request: Request, payload: PromotionPreviewRequest,
                            x_staff_key: str = Header(default="")) -> JSONResponse:
    if not staff_authorized(request, x_staff_key):
        raise HTTPException(status_code=403, detail="La clave del personal no es válida.")
    matches = promotion_audience(payload.filters.model_dump())
    recipients = [{
        "customer_number": str(customer["customer_number"]),
        "name": str(customer["name"]), "stamps": int(customer.get("stamps", 0)),
        "lifetime_stamps": int(customer.get("lifetime_stamps", 0)),
        "recent_purchases": int(customer.get("recent_purchases", 0)),
        "last_purchase": customer.get("last_purchase"),
        "favorite_drink": str(customer.get("favorite_drink", "")),
    } for customer in matches]
    response = JSONResponse({"count": len(recipients), "recipients": recipients},
                            headers={"Cache-Control": "no-store"})
    set_staff_session(response, request)
    return response


@app.get("/api/promotions")
async def list_promotions(request: Request, x_staff_key: str = Header(default="")) -> JSONResponse:
    if not staff_authorized(request, x_staff_key):
        raise HTTPException(status_code=403, detail="La clave del personal no es válida.")
    response = JSONResponse({"campaigns": [campaign_summary(item) for item in promotions.list_campaigns()]},
                            headers={"Cache-Control": "no-store"})
    set_staff_session(response, request)
    return response


def promotion_fields(payload: PromotionCreateRequest) -> tuple[dict, datetime]:
    scheduled = _aware_utc(payload.scheduled_for)
    ends = _aware_utc(payload.ends_at)
    now = datetime.now(timezone.utc)
    if scheduled < now.replace(microsecond=0) and (now - scheduled).total_seconds() > 300:
        raise HTTPException(status_code=422, detail="La fecha de envío ya pasó.")
    if ends <= scheduled:
        raise HTTPException(status_code=422, detail="La promoción debe terminar después del envío.")
    if (ends - scheduled).days > 365:
        raise HTTPException(status_code=422, detail="La promoción no puede durar más de un año.")
    clean_filters = payload.filters.model_dump()
    matches = promotion_audience(clean_filters)
    if len(matches) > 1000:
        raise HTTPException(status_code=422, detail="Segmenta la campaña a un máximo de 1000 clientes por envío.")
    fields = {
        "title": " ".join(payload.title.split()), "body": " ".join(payload.body.split()),
        "discount": " ".join(payload.discount.split()), "filters": clean_filters,
        "scheduled_for": scheduled.isoformat(), "scheduled_epoch": Decimal(int(scheduled.timestamp())),
        "ends_at": ends.isoformat(), "ends_epoch": Decimal(int(ends.timestamp())),
        "recipient_numbers": [str(c["customer_number"]) for c in matches],
        "audience_count": Decimal(len(matches)),
    }
    return fields, scheduled


def dispatch_if_due(campaign_id: str, scheduled: datetime) -> None:
    if scheduled <= datetime.now(timezone.utc):
        try:
            invoke_promotion_async(campaign_id)
        except Exception:
            logger.warning("Immediate promotion dispatch failed; scheduler will retry",
                             extra={"campaign_id": campaign_id})

@app.post("/api/promotions")
async def create_promotion(request: Request, payload: PromotionCreateRequest,
                           x_staff_key: str = Header(default="")) -> JSONResponse:
    if not staff_authorized(request, x_staff_key):
        raise HTTPException(status_code=403, detail="La clave del personal no es válida.")
    fields, scheduled = promotion_fields(payload)
    campaign_id = uuid.uuid4().hex
    campaign = {**fields, "id": campaign_id, "record_type": "campaign", "status": "scheduled",
                "google_count": Decimal(0), "apple_device_count": Decimal(0), "failed_count": Decimal(0),
                "created_at": datetime.now(timezone.utc).isoformat()}
    promotions.create(campaign)
    dispatch_if_due(campaign_id, scheduled)
    response = JSONResponse({"campaign": campaign_summary(campaign)}, status_code=201,
                            headers={"Cache-Control": "no-store"})
    set_staff_session(response, request)
    return response


@app.patch("/api/promotions/{campaign_id}")
async def edit_promotion(request: Request, campaign_id: str, payload: PromotionCreateRequest,
                         x_staff_key: str = Header(default="")) -> JSONResponse:
    if not staff_authorized(request, x_staff_key):
        raise HTTPException(status_code=403, detail="La clave del personal no es válida.")
    fields, scheduled = promotion_fields(payload)
    campaign = promotions.edit_scheduled(campaign_id, fields)
    if campaign is None:
        raise HTTPException(status_code=409, detail="La campaña ya no puede editarse; actualiza el listado.")
    dispatch_if_due(campaign_id, scheduled)
    response = JSONResponse({"campaign": campaign_summary(campaign)}, headers={"Cache-Control": "no-store"})
    set_staff_session(response, request)
    return response


@app.get("/api/customers/{customer_number}/details")
async def customer_details(request: Request, customer_number: str,
                           x_staff_key: str = Header(default="")) -> JSONResponse:
    if not staff_authorized(request, x_staff_key):
        raise HTTPException(status_code=403, detail="La clave del personal no es válida.")
    number = normalized_customer_number(customer_number)
    customer = repo.get(number)
    if not customer or customer.get("generation_status") != "ready":
        raise HTTPException(status_code=404, detail="No se encontró el cliente.")
    history = [activity_summary(item) for item in activities.for_customer(number, 500)]
    response = JSONResponse({"customer": customer_summary(customer) | {"updated_tag": str(customer["updated_tag"])}, "activity": history},
                            headers={"Cache-Control": "no-store"})
    set_staff_session(response, request)
    return response


@app.post("/api/customers/{customer_number}/regenerate-pass-access")
async def regenerate_pass_access(request: Request, customer_number: str,
                                 x_staff_key: str = Header(default="")) -> JSONResponse:
    if not staff_authorized(request, x_staff_key):
        raise HTTPException(status_code=403, detail="La clave del personal no es válida.")
    number = normalized_customer_number(customer_number)
    customer = repo.get(number)
    if not customer or customer.get("generation_status") != "ready":
        raise HTTPException(status_code=404, detail="No se encontró el cliente.")
    try:
        event_id = "access-" + uuid.uuid4().hex
        updated = repo.regenerate_pass_access_atomic(customer, access_token=secrets.token_urlsafe(24),
                                                    event_id=event_id, activities=activities)
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            raise HTTPException(status_code=409, detail="El cliente cambió; vuelve a intentarlo.") from exc
        raise
    result = process_wallet_event(event_id)
    notified = int(result.get("apple_devices", 0))
    base = request_base_url(request)
    response = JSONResponse({
        "customer_url": f"{base}/customer/{number}/{updated['access_token']}",
        "staff_scan_url": f"{base}/staff/customers/{number}/scan",
        "wallet_devices_notified": notified,
        "wallet_status": result.get("status", "pending"),
    }, headers={"Cache-Control": "no-store"})
    set_staff_session(response, request)
    return response


def staff_customer(request: Request, customer_number: str) -> dict:
    if not staff_authorized(request, request.headers.get("X-Staff-Key", "")):
        raise HTTPException(status_code=403, detail="Se requiere una sesión del personal.")
    customer = repo.get(normalized_customer_number(customer_number))
    if not customer or customer.get("generation_status") != "ready":
        raise HTTPException(status_code=404, detail="No se encontró el cliente.")
    return customer


def check_customer_version(customer: dict, if_match: str) -> None:
    if not if_match:
        raise HTTPException(status_code=428, detail="Recarga el expediente antes de modificarlo.")
    if if_match.strip('"') != str(customer["updated_tag"]):
        raise HTTPException(status_code=409, detail="El cliente cambió; recarga el expediente.")


@app.get("/staff/customers/{customer_number}/scan", response_class=HTMLResponse)
async def staff_scan(request: Request, customer_number: str) -> HTMLResponse:
    if not valid_staff_session(request):
        path = f"/staff/customers/{normalized_customer_number(customer_number)}/scan"
        return HTMLResponse(login_page(path, request_base_url(request), settings.cafe_name))
    customer = staff_customer(request, customer_number)
    return HTMLResponse(scan_page(customer, settings.cafe_name, request_base_url(request), str(customer["scan_token"]), minimum_cents=settings.minimum_purchase_cents))


@app.patch("/api/customers/{customer_number}/profile")
async def edit_customer_profile(request: Request, customer_number: str, payload: ProfileUpdate,
                                if_match: str = Header(default="")) -> JSONResponse:
    customer = staff_customer(request, customer_number)
    check_customer_version(customer, if_match)
    event_id = "profile-" + uuid.uuid4().hex
    try:
        updated = repo.edit_atomic(customer, payload.model_dump(exclude_none=True), event_id=event_id, activities=activities,
                                   request_id=getattr(request.state, "request_id", uuid.uuid4().hex))
    except PhoneAlreadyRegisteredError as exc:
        raise HTTPException(status_code=409, detail="Ese teléfono ya pertenece a otro cliente.") from exc
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") in {"ConditionalCheckFailedException", "TransactionCanceledException"}:
            raise HTTPException(status_code=409, detail="El cliente cambió; recarga el expediente.") from exc
        raise
    result = process_wallet_event(event_id)
    return JSONResponse({"customer": customer_summary(updated) | {"updated_tag": str(updated["updated_tag"])},
                         "wallet_status": result.get("status", "pending")})


def change_customer_status(request: Request, customer_number: str, status: str, if_match: str) -> JSONResponse:
    customer = staff_customer(request, customer_number)
    check_customer_version(customer, if_match)
    if customer.get("status") == status:
        return JSONResponse({"customer": customer_summary(customer) | {"updated_tag": str(customer["updated_tag"])}})
    event_id = "status-" + uuid.uuid4().hex
    try:
        updated = repo.set_status_atomic(customer, status, event_id=event_id, activities=activities,
                                         request_id=getattr(request.state, "request_id", uuid.uuid4().hex))
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") in {"ConditionalCheckFailedException", "TransactionCanceledException"}:
            raise HTTPException(status_code=409, detail="El cliente cambió; recarga el expediente.") from exc
        raise
    result = process_wallet_event(event_id)
    return JSONResponse({"customer": customer_summary(updated) | {"updated_tag": str(updated["updated_tag"])},
                         "wallet_status": result.get("status", "pending")})


@app.post("/api/customers/{customer_number}/block")
async def block_customer(request: Request, customer_number: str, if_match: str = Header(default="")) -> JSONResponse:
    return change_customer_status(request, customer_number, "blocked", if_match)


@app.post("/api/customers/{customer_number}/reactivate")
async def reactivate_customer(request: Request, customer_number: str, if_match: str = Header(default="")) -> JSONResponse:
    return change_customer_status(request, customer_number, "active", if_match)


@app.get("/dashboard", response_class=HTMLResponse)
async def analytics_page(request: Request) -> HTMLResponse:
    base = request_base_url(request)
    return HTMLResponse(dashboard_page(settings.cafe_name, base) if valid_staff_session(request)
                        else login_page("/dashboard", base, settings.cafe_name),
                        headers={"Cache-Control": "no-store", "Pragma": "no-cache"})


@app.get("/consumos", response_class=HTMLResponse)
async def purchases_view(request: Request) -> HTMLResponse:
    base = request_base_url(request)
    return HTMLResponse(purchases_page(settings.cafe_name, base, minimum_cents=settings.minimum_purchase_cents)
                        if valid_staff_session(request) else login_page("/consumos", base, settings.cafe_name),
                        headers={"Cache-Control": "no-store"})


@app.get("/api/analytics")
async def analytics_data(request: Request) -> JSONResponse:
    if not staff_authorized(request, request.headers.get("X-Staff-Key", "")):
        raise HTTPException(status_code=403, detail="Se requiere una sesión del personal.")
    return JSONResponse(build_analytics(repo.list_customers(), activities.list_all(), promotions.list_campaigns(),
                                       timezone=settings.cafe_timezone, purchase_records=activities.list_purchases()))


@app.get("/operaciones", response_class=HTMLResponse)
async def operations_view(request: Request) -> HTMLResponse:
    base = request_base_url(request)
    return HTMLResponse(operations_page(settings.cafe_name, base) if valid_staff_session(request)
                        else login_page("/operaciones", base, settings.cafe_name),
                        headers={"Cache-Control": "no-store", "Pragma": "no-cache"})


def operation_summary(job: dict) -> dict:
    safe_errors = {"customer_unavailable", "wallet_unavailable", "provider_timeout", "provider_connection",
                   "aws_transient", "aws_configuration", "invalid_configuration", "max_attempts_exceeded"}
    safe_errors.update(f"provider_http_{status}" for status in range(400, 600))
    error = str(job.get("last_error_code", ""))
    return {"id": str(job["job_id"]), "type": str(job.get("job_type", "wallet_refresh")),
            "resource_id": str(job.get("customer_number", "")), "status": str(job.get("status", "pending")),
            "attempts": int(job.get("attempts", 0)), "created_at": str(job.get("created_at", "")),
            "last_attempt_at": str(job.get("last_attempt_at", "")), "next_retry_at": int(job.get("next_retry_at", 0)),
            "error_code": error if error in safe_errors else "wallet_unavailable" if error else ""}


@app.get("/api/operations")
async def operations_data(request: Request) -> JSONResponse:
    if not staff_authorized(request, request.headers.get("X-Staff-Key", "")):
        raise HTTPException(status_code=403, detail="Se requiere una sesión del personal.")
    records = activities.list_operations(limit=200)
    campaigns = promotions.list_campaigns()
    campaign_pending = sum(c.get("status") in {"scheduled", "processing", "retryable"} for c in campaigns)
    return JSONResponse({"summary": {"api": "OK COMPROBADO", "database": "LECTURA COMPROBADA",
                         "apple_wallet": "NO VERIFICADO", "google_wallet": "NO VERIFICADO",
                         "scheduler": "NO VERIFICADO", "pending": sum(j.get("status") == "pending" for j in records),
                         "retryable": sum(j.get("status") == "retryable" for j in records),
                         "processing": sum(j.get("status") == "processing" for j in records),
                         "campaigns": f"ÚLTIMO ESTADO CONOCIDO · {len(campaigns)} campañas; {campaign_pending} pendientes",
                         "failed": sum(j.get("status") == "failed" for j in records),
                         "scope": "Hasta 200 trabajos abiertos; los proveedores no se consultan al cargar."},
                         "jobs": [operation_summary(j) for j in records]})


@app.post("/api/operations/jobs/{job_id}/retry")
async def retry_operation(request: Request, job_id: str) -> JSONResponse:
    if not staff_authorized(request, request.headers.get("X-Staff-Key", "")):
        raise HTTPException(status_code=403, detail="Se requiere una sesión del personal.")
    job = activities.get("job#" + job_id)
    if not job or job.get("record_type") != "wallet_job" or job.get("job_type") != "wallet_refresh":
        raise HTTPException(status_code=404, detail="No se encontró una operación permitida.")
    if job.get("status") in {"failed", "retryable"}:
        activities.retry_job(job_id)
    result = process_wallet_event(job_id)
    return JSONResponse({"job": operation_summary(result or job)})


# Apple Wallet web-service contract. The existing Apple Developer certificate remains in use.
@app.post("/v1/devices/{device_library_id}/registrations/{pass_type_identifier}/{serial_number}")
async def register_wallet_device(device_library_id: str, pass_type_identifier: str, serial_number: str,
                           registration: WalletPushRegistration, authorization: str = Header(default="")) -> Response:
    customer = customer_from_serial(pass_type_identifier, serial_number); require_wallet_authorization(customer, authorization)
    created = registrations.register(device_library_id, pass_type_identifier, serial_number, registration.pushToken)
    return Response(status_code=201 if created else 200)


@app.delete("/v1/devices/{device_library_id}/registrations/{pass_type_identifier}/{serial_number}")
async def unregister_wallet_device(device_library_id: str, pass_type_identifier: str, serial_number: str,
                             authorization: str = Header(default="")) -> Response:
    customer = customer_from_serial(pass_type_identifier, serial_number); require_wallet_authorization(customer, authorization)
    registrations.unregister(device_library_id, pass_type_identifier, serial_number)
    return Response(status_code=200)


@app.get("/v1/devices/{device_library_id}/registrations/{pass_type_identifier}")
async def list_updated_wallet_passes(device_library_id: str, pass_type_identifier: str,
                               passesUpdatedSince: str = "0") -> Response:
    try: previous = int(passesUpdatedSince)
    except ValueError: previous = 0
    serials: list[str] = []; latest = previous
    for registration in registrations.for_device(device_library_id):
        if registration.get("pass_type_identifier") != pass_type_identifier: continue
        try: customer = customer_from_serial(pass_type_identifier, str(registration["serial_number"]))
        except HTTPException: continue
        tag = int(customer.get("updated_tag", 0)); latest = max(latest, tag)
        if tag > previous: serials.append(str(registration["serial_number"]))
    return JSONResponse({"serialNumbers": serials, "lastUpdated": str(latest)}) if serials else Response(status_code=204)


@app.get("/v1/passes/{pass_type_identifier}/{serial_number}")
async def updated_wallet_pass(pass_type_identifier: str, serial_number: str,
                        authorization: str = Header(default=""), if_modified_since: str = Header(default=""),
                        if_none_match: str = Header(default="")) -> Response:
    customer = customer_from_serial(pass_type_identifier, serial_number); require_wallet_authorization(customer, authorization)
    changed = modified_at(customer)
    etag = f'"{int(customer.get("updated_tag", 0))}"'
    if if_none_match and if_none_match == etag:
        return Response(status_code=304, headers={"ETag": etag, "Cache-Control": "no-store"})
    if not if_none_match and if_modified_since and changed:
        try:
            since = parsedate_to_datetime(if_modified_since)
            if since.tzinfo is None: since = since.replace(tzinfo=timezone.utc)
            # Equal HTTP seconds cannot distinguish two updates in that second.
            if changed.replace(microsecond=0) < since.astimezone(timezone.utc):
                return Response(status_code=304, headers={"ETag": etag})
        except (TypeError, ValueError): pass
    content = wallet.build_pkpass(customer_payload(customer)); headers = {"Cache-Control": "no-store", "ETag": etag}
    if changed: headers["Last-Modified"] = format_datetime(changed.replace(microsecond=0), usegmt=True)
    return Response(content, media_type="application/vnd.apple.pkpass", headers=headers)


@app.post("/v1/log")
async def wallet_logs(entries: WalletLogEntries) -> Response:
    # The Apple protocol has no authentication for diagnostics. Never retain
    # arbitrary device text: it can contain pass URLs, tokens or control chars.
    logger.info("Apple Wallet diagnostics received", extra={"entry_count": len(entries.logs)})
    return Response(status_code=200)


api_handler = Mangum(app, lifespan="off")


def handler(event: dict, context: object) -> object:
    if event.get("source") == "coffee-rewards.birthday-schedule":
        # Commit rewards without spending the batch deadline on provider calls.
        # Every committed reward already has a job for the minute scheduler.
        result = grant_due_birthday_rewards(sync_wallet=False)
        logger.info("Birthday reward run complete: %s", result)
        return result
    if event.get("source") == "coffee-rewards.promotion-schedule":
        deadline = time.monotonic() + 80
        # Reserve time for both existing outbox work and campaign progress.
        jobs_result = run_wallet_jobs(limit=10, deadline=time.monotonic() + 30)
        result = run_due_promotions(deadline=deadline)
        result["jobs"] = jobs_result
        stale_before = (datetime.now(timezone.utc) - timedelta(minutes=3)).isoformat()
        recovered = 0
        if time.monotonic() < deadline:
            for customer in repo.list_stale_processing(stale_before=stale_before, limit=20):
                if time.monotonic() >= deadline:
                    break
                if repo.recover_stale_processing(str(customer["customer_number"]), stale_before=stale_before):
                    recovered += 1
        result["recovered_registrations"] = recovered
        logger.info("Promotion schedule run complete: %s", result)
        return result
    if event.get("source") == "coffee-rewards.promotion-dispatch":
        result = execute_promotion(str(event.get("campaign_id", "")))
        logger.info("Promotion dispatch complete: %s", result)
        return result
    if event.get("source") == "coffee-rewards.wallet-location-refresh":
        result = refresh_all_wallet_locations()
        logger.info("Wallet location refresh complete: %s", result)
        return result
    return api_handler(event, context)
