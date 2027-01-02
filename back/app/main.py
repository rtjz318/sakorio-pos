import asyncio
import base64
from copy import copy
from contextlib import asynccontextmanager
import hashlib
import hmac
import json
import logging
import math
import os
import secrets
import time as _time
from calendar import monthrange
from datetime import date, timedelta, datetime, time, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

import requests
from zoneinfo import ZoneInfo
from io import BytesIO
from pathlib import Path
from typing import Annotated, Any, Dict, List, Tuple
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit
from uuid import uuid4

from PIL import Image, ImageOps
import redis
from fastapi import BackgroundTasks, Body, Depends, FastAPI, HTTPException, UploadFile, File, status, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response, StreamingResponse
from fastapi.security import OAuth2PasswordRequestForm
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel as _BaseModel, Field
from sqlalchemy import event
from sqlalchemy.exc import IntegrityError, InvalidRequestError, OperationalError, StatementError
from sqlmodel import Session, select

from . import models, security
from .db import check_db_connection, create_db_and_tables, get_session, engine
from .settings import settings
from .inventory_routes import router as inventory_router
from .pricing_routes import router as pricing_router
from .product_bulk_import_routes import router as product_bulk_import_router
from .tenant_subcategory_routes import router as tenant_subcategory_router
from .reports_routes import router as reports_router
from .receipt_refund_routes import refund_public, router as receipt_refund_router
from .receipt_refund_service import snapshot_refund_basis, verified_refunds_enabled
from .attendance_routes import router as attendance_router
from .tenant_lifecycle_routes import router as tenant_lifecycle_router
from .staff_contract_routes import router as staff_contract_router
from .staff_contract_template_routes import router as staff_contract_template_router
from .delivery_integration_routes import (
    router as delivery_integration_router,
    public_router as delivery_public_router,
)
from .social_routes import router as social_router
from .printing_routes import router as printing_router
from .printing_service import (
    MAX_RECEIPT_ITEMS, MORINAGA_TENANT_ID, enqueue_customer_receipt, enqueue_kitchen_receipts, is_morinaga,
    revise_unpaid_print_queue,
)
from .public_tenant_menu import sort_menu_drinks
from .lunch_menu_pricing import (
    LunchMode, lunch_active, lunch_category, lunch_menu_active, lunch_menu_price, lunch_mode, lunch_setting, singapore_day,
)
from .order_pricing import (
    calculate_order_totals,
    percentage_cents,
    snapshot_order_billing_rules,
)
from .work_session_serialization import serialize_work_session, work_session_net_duration_minutes
from .clock_qr_util import (
    clock_qr_tokens_equal,
    decrypt_clock_qr_token_from_storage,
    encrypt_clock_qr_token_for_storage,
    generate_clock_qr_token,
    hash_clock_qr_token,
)
from .fiscal_invoice_service import fiscal_invoice_public_dict, issue_or_get_fiscal_invoice
from .inventory_service import deduct_inventory_for_order
from . import inventory_models
from .translation_service import TranslationService
from .messages import get_message
from .api_errors import api_error_payload
from .permissions import Permission, require_permission, require_role, has_permission, can_manage_all_schedules
from . import email_service as email_svc
from .reservation_email_template import MAX_BODY_LEN, MAX_SUBJECT_LEN
from . import whatsapp_service as whatsapp_svc
from .phone_utils import normalize_phone_to_e164
from .contact_validation import normalize_email_address, normalize_phone_e164
from .tenant_currency import (
    apply_tenant_currency_api_dict,
    normalize_tenant_currency_fields,
    sync_tenant_currency_symbol_from_code,
)
from .tenant_ui_modules import merge_tenant_ui_modules_patch, resolve_tenant_ui_modules
from .line_modifiers import (
    line_modifiers_equal,
    validate_and_normalize_line_modifiers,
)
from .product_customization import (
    choice_options_is_multi,
    customization_price_cents,
    customization_dicts_equal,
    validate_and_normalize_customization_answers,
)
from .kitchen_stations_util import (
    normalize_display_route,
    resolve_order_item_kds,
    validate_kitchen_station_belongs,
)
from .schedule_export_i18n import planned_vs_export_labels, schedule_export_labels
from .opening_hours_effective import (
    effective_weekly_json_preview,
    opening_service_windows_for_date as _opening_service_windows_for_date,
    opening_service_windows_for_range as _opening_service_windows_for_range,
)
from .websocket_bridge import (
    public_queue_token_fingerprint,
    register_websocket_routes,
    start_websocket_bridge,
    stop_websocket_bridge,
)

from .rate_limits import (
    _rate_limit_key,
    _rate_limit_key_payment_order,
    _rate_limit_key_user,
    current_order_reader_key,
    table_menu_key,
    limiter,
    public_menu_ip_limit,
    rate_limit_redis_url,
    register_rate_limit_exception_handler,
    throttle_checkout_creation,
    throttle_password_login,
)

# Minimum advance booking for public (unauthenticated) reservations
RESERVATION_PUBLIC_MIN_LEAD_MINUTES = 10
QUEUE_STALE_MINUTES = 12 * 60

# Configure logging
logging.basicConfig(
    level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)


def _enforce_reservation_delay_notice_rate_limit(request: Request, reservation_id: int) -> None:
    """Limit delay-notice submissions per IP per reservation (rolling 1h window)."""
    if not settings.rate_limit_enabled:
        return
    limit = settings.rate_limit_reservation_delay_per_hour
    if limit <= 0:
        return
    key = f"rl:delay_notice:{reservation_id}:{_rate_limit_key(request)}"
    try:
        r = redis.Redis.from_url(
            rate_limit_redis_url(),
            decode_responses=True,
            socket_connect_timeout=1.0,
            socket_timeout=1.0,
        )
        n = r.incr(key)
        if n == 1:
            r.expire(key, 3600)
        if n > limit:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many delay notices. Please try again later.",
            )
    except HTTPException:
        raise
    except redis.RedisError as e:
        logger.warning("Reservation delay-notice rate limit Redis error (allowing request): %s", e)


def _mask_secret_value(value: str | None) -> str | None:
    if not value:
        return value
    return f"{value[:7]}...{value[-4:]}" if len(value) > 11 else "***"


def _mask_tenant_secret_fields(tenant_dict: dict) -> None:
    """Mask tenant secrets before returning settings-like responses."""
    for field in (
        "hitpay_api_key",
        "hitpay_webhook_salt",
        "fiscal_aeat_api_secret",
    ):
        if tenant_dict.get(field):
            tenant_dict[field] = _mask_secret_value(tenant_dict[field])
    if tenant_dict.get("smtp_password"):
        tenant_dict["smtp_password"] = "********"


def _get_requested_language(
    request: Request,
    lang: str | None = Query(None, description="Language code (e.g. en, es, zh-CN)"),
    accept_language_query: str | None = Query(
        None,
        alias="accept-language",
        description="Legacy: same format as Accept-Language, passed as a query param",
    ),
) -> str:
    """
    Determine the requested language: ?lang=, then HTTP Accept-Language, then ?accept-language=.
    Returns normalized language code or 'en' as fallback.
    """
    from .language_service import normalize_language_code

    def _first_supported_from_accept_language(value: str) -> str | None:
        for part in value.split(","):
            lang_part = part.strip().split(";")[0].strip()
            if not lang_part:
                continue
            normalized = normalize_language_code(lang_part)
            if normalized:
                return normalized
        return None

    if lang:
        normalized = normalize_language_code(lang)
        if normalized:
            return normalized

    header = request.headers.get("accept-language")
    if header:
        parsed = _first_supported_from_accept_language(header)
        if parsed:
            return parsed

    if accept_language_query:
        parsed = _first_supported_from_accept_language(accept_language_query)
        if parsed:
            return parsed

    return "en"


# Backend always serves the spec at /openapi.json (HAProxy strips /api before forwarding).
# When behind a proxy at ROOT_PATH=/api, Swagger UI must fetch the spec from /api/openapi.json
# so the browser request goes through HAProxy correctly; we pass that via swagger_ui_parameters.
_swagger_ui_params = {"faviconUrl": "/favicon.ico"}
if settings.root_path:
    _swagger_ui_params["url"] = f"{settings.root_path.rstrip('/')}/openapi.json"


@asynccontextmanager
async def _app_lifespan(app: FastAPI):
    logger.info("Starting application...")
    create_db_and_tables()
    try:
        from .migrate import MigrationRunner
        from pathlib import Path

        migrations_dir = Path(__file__).parent.parent / "migrations"
        runner = MigrationRunner(migrations_dir)
        db_version = runner.run_migrations()
        logger.info(f"Database schema version: {db_version}")
    except Exception as e:
        logger.warning(f"Migration check failed: {e}", exc_info=True)
    from .reservation_reminder_heartbeat import reservation_reminder_heartbeat_loop

    stop_heartbeat = asyncio.Event()
    heartbeat_task = asyncio.create_task(
        reservation_reminder_heartbeat_loop(stop=stop_heartbeat)
    )
    app.state.reservation_reminder_stop = stop_heartbeat
    app.state.reservation_reminder_task = heartbeat_task
    logger.info("Reservation reminder heartbeat started (runs every 5 minutes)")

    from .social_publish_worker import social_publish_worker_loop

    stop_social = asyncio.Event()
    social_task = asyncio.create_task(social_publish_worker_loop(stop=stop_social))
    app.state.social_publish_stop = stop_social
    app.state.social_publish_task = social_task
    logger.info("Social publish worker started")
    start_websocket_bridge(app)
    review_task = asyncio.create_task(_hitpay_review_loop())
    payment_task = asyncio.create_task(_active_hitpay_loop())
    service_task = asyncio.create_task(_auto_serve_loop())

    yield

    review_task.cancel()
    payment_task.cancel()
    service_task.cancel()
    await asyncio.gather(review_task, payment_task, service_task, return_exceptions=True)
    await stop_websocket_bridge(app)

    stop_soc = getattr(app.state, "social_publish_stop", None)
    task_soc = getattr(app.state, "social_publish_task", None)
    if stop_soc:
        stop_soc.set()
    if task_soc and not task_soc.done():
        task_soc.cancel()
        try:
            await task_soc
        except asyncio.CancelledError:
            pass
    logger.info("Social publish worker stopped")

    stop = getattr(app.state, "reservation_reminder_stop", None)
    task = getattr(app.state, "reservation_reminder_task", None)
    if stop:
        stop.set()
    if task and not task.done():
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
    logger.info("Reservation reminder heartbeat stopped")


app = FastAPI(
    title="POS API",
    docs_url="/docs",
    redoc_url="/redoc",
    openapi_url="/openapi.json",
    root_path=settings.root_path,
    swagger_ui_parameters=_swagger_ui_params,
    lifespan=_app_lifespan,
)

# Parse CORS origins from environment (comma-separated)
cors_origins_list = [
    origin.strip() for origin in settings.cors_origins.split(",") if origin.strip()
]
allowed_hosts_list = [
    host.strip() for host in settings.allowed_hosts.split(",") if host.strip()
]
# Add wildcard for public menu access if not already present
# if "*" not in cors_origins_list:
#     cors_origins_list.append("*")

if settings.is_production and allowed_hosts_list:
    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=allowed_hosts_list,
    )

app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

register_rate_limit_exception_handler(app)
register_websocket_routes(app)


@app.middleware("http")
async def security_headers_middleware(request: Request, call_next):
    """Apply baseline browser hardening headers to API responses."""
    response = await call_next(request)
    if not settings.security_headers_enabled:
        return response

    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault(
        "Permissions-Policy",
        "camera=(), microphone=(), geolocation=(), payment=()",
    )
    response.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
    if settings.is_production:
        response.headers.setdefault(
            "Strict-Transport-Security",
            "max-age=31536000; includeSubDomains",
        )
    return response


def _is_connection_or_pool_operational_failure(exc: BaseException) -> bool:
    """True when the failure is DB connectivity / server crash (503), not bad SQL or constraints."""
    if isinstance(exc, OperationalError):
        return True
    if isinstance(exc, StatementError):
        orig = getattr(exc, "orig", None)
        if isinstance(orig, OperationalError):
            return True
        # Psycopg (and other drivers) sometimes surface as the wrapped orig only
        if orig is not None:
            tn = type(orig).__name__
            if tn == "OperationalError" or "OperationalError" in tn:
                return True
    return False


@app.exception_handler(OperationalError)
async def database_operational_error_handler(request: Request, exc: OperationalError):
    logger.error("Database operational error on %s %s: %s", request.method, request.url.path, exc)
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={"detail": "Database temporarily unavailable. Try again shortly."},
    )


@app.exception_handler(StatementError)
async def database_statement_error_handler(request: Request, exc: StatementError):
    if _is_connection_or_pool_operational_failure(exc):
        logger.error(
            "Database statement/connection error on %s %s: %s",
            request.method,
            request.url.path,
            exc,
        )
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"detail": "Database temporarily unavailable. Try again shortly."},
        )
    raise exc


def _resolve_uploads_dir() -> Path:
    """Return the filesystem directory used for runtime uploads.

    Local/dev Docker mounts `back/uploads` into `/app/uploads`, so the historical
    path beside the backend package is still the default. Render native Python
    services with root directory `back` check code out under
    `/opt/render/project/src/back`; a disk mounted at `/opt/render/project/src/uploads`
    is therefore a sibling of `back`, not inside it. Prefer that mounted disk when
    it exists so product images survive deploys/restarts.
    """

    configured = os.getenv("UPLOADS_DIR")
    if configured:
        return Path(configured).expanduser()

    render_disk = Path("/opt/render/project/src/uploads")
    if render_disk.is_dir():
        return render_disk

    return Path(__file__).parent.parent / "uploads"


# Uploads directory for product images and tenant media
UPLOADS_DIR = _resolve_uploads_dir()
UPLOADS_DIR.mkdir(exist_ok=True)
ALLOWED_IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp", "image/avif"}
MAX_IMAGE_SIZE = 5 * 1024 * 1024  # 5MB (optimized after upload via optimize_image)

# Image optimization settings
MAX_IMAGE_WIDTH = 1920  # Maximum width in pixels
MAX_IMAGE_HEIGHT = 1920  # Maximum height in pixels
JPEG_QUALITY = 85  # JPEG quality (1-100, 85 is a good balance)
PNG_OPTIMIZE = True  # Enable PNG optimization
WEBP_QUALITY = 85  # WebP quality (1-100)
AVIF_QUALITY = 85  # AVIF quality (1-100)

# Static files directory for favicon and other assets
STATIC_DIR = Path(__file__).parent.parent
STATIC_DIR.mkdir(exist_ok=True)

# Serve tenant logos via explicit route so path resolution is reliable (StaticFiles 404 in some setups)
@app.get("/uploads/{tenant_id}/logo/{filename}", include_in_schema=False)
def serve_tenant_logo(tenant_id: int, filename: str):
    """Serve a tenant logo file. Filename must be a single path component (no slashes)."""
    if "/" in filename or "\\" in filename or filename.startswith("."):
        raise HTTPException(status_code=404, detail="Invalid filename")
    path = UPLOADS_DIR / str(tenant_id) / "logo" / filename
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Logo not found")
    media_type = "image/svg+xml" if filename.lower().endswith(".svg") else None
    return FileResponse(path, media_type=media_type)


@app.get("/uploads/{tenant_id}/header/{filename}", include_in_schema=False)
def serve_tenant_header_background(tenant_id: int, filename: str):
    """Serve tenant header background image. Filename must be a single path component (no slashes)."""
    if "/" in filename or "\\" in filename or filename.startswith("."):
        raise HTTPException(status_code=404, detail="Invalid filename")
    path = UPLOADS_DIR / str(tenant_id) / "header" / filename
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Header image not found")
    media_type = "image/svg+xml" if filename.lower().endswith(".svg") else None
    return FileResponse(path, media_type=media_type)


# Serve provider product images via explicit route (StaticFiles often 404s on nested paths behind a proxy)
@app.get("/uploads/providers/{provider_token}/products/{filename}", include_in_schema=False)
def serve_provider_product_image(provider_token: str, filename: str):
    """Serve a provider product image. Filename must be a single path component (no slashes)."""
    if "/" in filename or "\\" in filename or filename.startswith("."):
        raise HTTPException(status_code=404, detail="Invalid filename")
    path = UPLOADS_DIR / "providers" / provider_token / "products" / filename
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Image not found")
    return FileResponse(path)


# Serve tenant product images (StaticFiles often 404s on nested paths behind a proxy)
@app.get("/uploads/{tenant_id}/products/{filename}", include_in_schema=False)
def serve_tenant_product_image(tenant_id: int, filename: str):
    """Serve a tenant product image. Filename must be a single path component (no slashes)."""
    if "/" in filename or "\\" in filename or filename.startswith("."):
        raise HTTPException(status_code=404, detail="Invalid filename")
    path = UPLOADS_DIR / str(tenant_id) / "products" / filename
    if tenant_id == 3 and not path.is_file() and filename.startswith(("morinaga-drinks-", "morinaga-noodles-")):
        # Deployment-packaged catalog photos, separate from the runtime upload volume.
        path = Path(__file__).parent / "catalog_images" / "morinaga" / filename
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Image not found")
    media_type = {".webp": "image/webp", ".avif": "image/avif"}.get(path.suffix.lower())
    return FileResponse(path, media_type=media_type)


@app.get("/uploads/{tenant_id}/contracts/{filename}", include_in_schema=False)
def deny_public_staff_contract_uploads(tenant_id: int, filename: str):
    """
    Staff contract PDFs must only be served via authenticated GET /staff-contracts/{id}/document.
    Without this route, the /uploads StaticFiles mount would expose uploads/{tenant_id}/contracts/*.
    """
    if "/" in filename or "\\" in filename or filename.startswith("."):
        raise HTTPException(status_code=404, detail="Invalid filename")
    raise HTTPException(
        status_code=403,
        detail="Staff contract files are not available at this URL",
    )


# Mount static files for serving images (fallback for any other uploads paths)
app.mount("/uploads", StaticFiles(directory=str(UPLOADS_DIR)), name="uploads")

# Register Inventory API router
app.include_router(inventory_router, prefix="/inventory", tags=["Inventory"])
app.include_router(pricing_router, prefix="/pricing", tags=["Pricing"])
app.include_router(
    product_bulk_import_router,
    prefix="/products/bulk-import",
    tags=["Products"],
)
app.include_router(
    tenant_subcategory_router,
    prefix="/tenant/subcategories",
    tags=["Products"],
)
# Reports (sales / revenue analysis)
app.include_router(reports_router, prefix="/reports", tags=["Reports"])
app.include_router(receipt_refund_router)
app.include_router(attendance_router, prefix="/reports", tags=["Reports"])
# Owner-only data export & tenant purge (GitHub #96)
app.include_router(tenant_lifecycle_router, prefix="/tenant", tags=["Tenant lifecycle"])
app.include_router(staff_contract_router, prefix="/staff-contracts", tags=["Staff contracts"])
app.include_router(delivery_integration_router, prefix="/tenant", tags=["Delivery integrations"])
app.include_router(delivery_public_router, tags=["Delivery integrations"])
app.include_router(social_router, prefix="/tenant", tags=["Marketing — social"])
app.include_router(printing_router, tags=["Printing"])
app.include_router(
    staff_contract_template_router,
    prefix="/staff-contract-templates",
    tags=["Staff contract templates"],
)


# ============ IMAGE OPTIMIZATION ============


def get_file_size(file_path: Path) -> int | None:
    """Get file size in bytes. Returns None if file doesn't exist."""
    try:
        if file_path.exists():
            return file_path.stat().st_size
    except Exception:
        pass
    return None


def format_file_size(size_bytes: int | None) -> str:
    """Format file size in human-readable format."""
    if size_bytes is None:
        return "Unknown"
    if size_bytes < 1024:
        return f"{size_bytes} B"
    elif size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f} KB"
    else:
        return f"{size_bytes / (1024 * 1024):.1f} MB"


def optimize_image(image_data: bytes, content_type: str) -> bytes:
    """
    Optimize image locally using Pillow.
    - Resizes if too large
    - Compresses JPEG/WebP with quality settings
    - Optimizes PNG files
    Returns optimized image data.
    """
    try:
        # Open image from bytes
        image = Image.open(BytesIO(image_data))
        original_format = image.format
        original_size = len(image_data)

        # Convert RGBA to RGB for JPEG (JPEG doesn't support transparency)
        if (
            content_type == "image/jpeg" or original_format == "JPEG"
        ) and image.mode in ("RGBA", "LA", "P"):
            # Create white background
            background = Image.new("RGB", image.size, (255, 255, 255))
            if image.mode == "P":
                image = image.convert("RGBA")
            background.paste(
                image, mask=image.split()[-1] if image.mode == "RGBA" else None
            )
            image = background
        elif image.mode not in ("RGB", "L"):
            image = image.convert("RGB")

        # Resize if image is too large
        width, height = image.size
        if width > MAX_IMAGE_WIDTH or height > MAX_IMAGE_HEIGHT:
            # Calculate new dimensions maintaining aspect ratio
            ratio = min(MAX_IMAGE_WIDTH / width, MAX_IMAGE_HEIGHT / height)
            new_width = int(width * ratio)
            new_height = int(height * ratio)
            image = image.resize((new_width, new_height), Image.Resampling.LANCZOS)
            logger.info(f"Image resized: {width}x{height} -> {new_width}x{new_height}")

        # Save optimized image to bytes
        output = BytesIO()

        if content_type == "image/jpeg" or original_format == "JPEG":
            image.save(output, format="JPEG", quality=JPEG_QUALITY, optimize=True)
        elif content_type == "image/webp" or original_format == "WEBP":
            image.save(output, format="WEBP", quality=WEBP_QUALITY, method=6)
        elif content_type == "image/png" or original_format == "PNG":
            # PNG optimization
            image.save(output, format="PNG", optimize=PNG_OPTIMIZE)
        elif content_type == "image/avif" or original_format == "AVIF":
            image.save(output, format="AVIF", quality=AVIF_QUALITY)
        else:
            # Default to JPEG
            image.save(output, format="JPEG", quality=JPEG_QUALITY, optimize=True)

        optimized_data = output.getvalue()
        optimized_size = len(optimized_data)
        reduction = ((original_size - optimized_size) / original_size) * 100

        logger.info(
            f"Image optimized: {original_size / 1024:.1f}KB -> "
            f"{optimized_size / 1024:.1f}KB ({reduction:.1f}% reduction)"
        )

        return optimized_data

    except Exception as e:
        logger.warning(f"Error optimizing image: {e}, using original image")
        return image_data


# Serve favicon for API docs (blue icon to distinguish from frontend)
@app.get("/favicon.ico", include_in_schema=False)
@app.head("/favicon.ico", include_in_schema=False)
async def favicon():
    from fastapi.responses import FileResponse, Response

    favicon_path = STATIC_DIR / "favicon.svg"
    if favicon_path.exists():
        response = FileResponse(
            str(favicon_path),
            media_type="image/svg+xml",
            headers={
                "Cache-Control": "public, max-age=3600",
                "X-Favicon-Source": "backend",
            },
        )
        return response
    raise HTTPException(status_code=404)


# Redis client for pub/sub
redis_client: redis.Redis | None = None


def get_redis() -> redis.Redis | None:
    global redis_client
    if redis_client is None:
        redis_url = os.getenv("REDIS_URL", "redis://localhost:6379")
        try:
            redis_client = redis.from_url(redis_url)
            redis_client.ping()
        except Exception:
            redis_client = None
    return redis_client


def publish_order_update(tenant_id: int, order_data: dict, table_id: int | None = None) -> None:
    """Publish order update to Redis for WebSocket bridge.
    
    Publishes to both:
    - orders:tenant:{tenant_id} - for restaurant owners (all tenant orders)
    - orders:table:{table_id} - for customers (table-specific orders, if table_id provided)
    """
    r = get_redis()
    if r:
        try:
            # Always publish to tenant channel for restaurant owners
            r.publish(f"orders:tenant:{tenant_id}", json.dumps(order_data))
            
            # Also publish to table channel if table_id is provided (for customers)
            if table_id is not None:
                r.publish(f"orders:table:{table_id}", json.dumps(order_data))
        except Exception:
            pass  # Fail silently if Redis unavailable


def publish_service_setting(
    tenant_id: int,
    session: Session,
    event_type: str,
    enabled: bool,
) -> None:
    """Notify staff and open table QR pages of a saved POS switch."""
    r = get_redis()
    if not r:
        return
    payload = json.dumps(
        {
            "type": event_type,
            "enabled": enabled,
        }
    )
    try:
        r.publish(f"orders:tenant:{tenant_id}", payload)
        table_ids = session.exec(select(models.Table.id).where(models.Table.tenant_id == tenant_id))
        for table_id in table_ids:
            r.publish(f"orders:table:{table_id}", payload)
    except Exception:
        pass  # The saved setting remains authoritative if Redis is unavailable.


def publish_reservation_update(tenant_id: int, reservation_data: dict) -> None:
    """Publish reservation update to Redis for WebSocket bridge.
    Channel: reservations:tenant:{tenant_id} (for restaurant owners).
    """
    r = get_redis()
    if r:
        try:
            r.publish(f"reservations:tenant:{tenant_id}", json.dumps(reservation_data))
        except Exception:
            pass  # Fail silently if Redis unavailable


def publish_queue_update(
    tenant_id: int,
    queue_data: dict,
    queue_entry: models.GuestQueueEntry | None = None,
) -> None:
    """Publish staff invalidation plus a PII-free private customer queue event."""
    r = get_redis()
    if r:
        try:
            r.publish(f"queue:tenant:{tenant_id}", json.dumps(queue_data))
            if queue_entry and queue_entry.public_token:
                terminal_statuses = {
                    models.GuestQueueStatus.completed,
                    models.GuestQueueStatus.converted_to_reservation,
                    models.GuestQueueStatus.cancelled,
                    models.GuestQueueStatus.no_show,
                    models.GuestQueueStatus.expired,
                }
                private_event = {
                    "type": queue_data.get("type", "queue_updated"),
                    "status_version": queue_entry.status_version,
                    "terminal": queue_entry.status in terminal_statuses,
                }
                fingerprint = public_queue_token_fingerprint(queue_entry.public_token)
                r.publish(f"queue:public:{fingerprint}", json.dumps(private_event))
        except Exception:
            pass


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


def _changelog_path() -> Path | None:
    """Resolve CHANGELOG.md: back dir (Docker mount) or project root (local)."""
    base = Path(__file__).resolve().parent.parent  # back/
    for candidate in (base / "CHANGELOG.md", base.parent / "CHANGELOG.md"):
        if candidate.is_file():
            return candidate
    return None


@app.get("/changelog", response_class=PlainTextResponse)
def get_changelog(
    current_user: Annotated[models.User, Depends(security.get_current_user)],
) -> str:
    """Return the project CHANGELOG.md as plain text. Requires authentication."""
    path = _changelog_path()
    if not path:
        raise HTTPException(status_code=404, detail="Changelog not found")
    return path.read_text(encoding="utf-8")


@app.get("/health/db")
def health_db(session: Session = Depends(get_session)) -> dict:
    """Check database connection and version."""
    try:
        check_db_connection()

        # Get database schema version
        try:
            from .migrate import MigrationRunner
            from pathlib import Path

            migrations_dir = Path(__file__).parent.parent / "migrations"
            runner = MigrationRunner(migrations_dir)
            db_version = runner.get_current_version(session)
        except Exception:
            db_version = None

        return {"status": "ok", "database": "connected", "schema_version": db_version}
    except Exception as e:
        raise HTTPException(status_code=503, detail=f"Database error: {e}")


# ============ PUBLIC TENANTS (no auth) ============


class TenantSummary(_BaseModel):
    """Public tenant info for landing page / tenant picker / book page."""

    id: int
    name: str
    is_demo: bool = False
    logo_filename: str | None = None
    header_background_filename: str | None = None
    description: str | None = None
    phone: str | None = None
    email: str | None = None
    whatsapp: str | None = None
    address: str | None = None
    opening_hours: str | None = None
    public_background_color: str | None = None
    take_away_table_token: str | None = None  # Token for take-away/home ordering if a table is configured
    # Reservation rules (for book page and reservation view)
    reservation_prepayment_cents: int | None = None
    reservation_prepayment_text: str | None = None
    reservation_cancellation_policy: str | None = None
    reservation_arrival_tolerance_minutes: int | None = None
    reservation_dress_code: str | None = None
    public_google_review_url: str | None = None
    public_google_maps_url: str | None = None
    public_openstreetmap_url: str | None = None
    # Restaurant website (http(s) only; normalized)
    website: str | None = None
    # Effective legal links: tenant URL if set, else PUBLIC_* from server config
    terms_of_service_url: str | None = None
    privacy_policy_url: str | None = None
    # IANA timezone (e.g. Asia/Singapore) for public book page date/time UX
    timezone: str | None = None
    # Optional cap on guests per slot (for UI max party hint)
    reservation_max_guests_per_slot: int | None = None


TAKE_AWAY_TABLE_NAMES = ("take away", "home ordering", "takeaway", "take-away")


def _is_take_away_table(table) -> bool:
    """True if table name indicates take-away/home ordering."""
    if not table or not getattr(table, "name", None):
        return False
    return (table.name or "").strip().lower() in TAKE_AWAY_TABLE_NAMES


# Staff menu link: time-limited signed token so staff can open the public menu.
STAFF_MENU_TOKEN_EXPIRY = 3600  # 1 hour
PUBLIC_TABLE_QR_PURPOSE = "table-order-qr-v1"
PUBLIC_TABLE_SESSION_MAX_HOURS = 24


def _sign_staff_menu_token(table_token: str) -> str:
    """Produce a signed token for staff to open the menu for this table."""
    expiry = int(_time.time()) + STAFF_MENU_TOKEN_EXPIRY
    payload = f"{table_token}:{expiry}"
    sig = hmac.new(
        settings.secret_key.encode("utf-8"),
        payload.encode("utf-8"),
        hashlib.sha256,
    ).digest()
    return base64.urlsafe_b64encode(f"{payload}".encode("utf-8") + b"." + sig).decode("ascii").rstrip("=")


def _verify_staff_menu_token(table_token: str, token: str) -> bool:
    """Verify staff_access token for this table_token; returns True if valid and not expired."""
    if not token or not table_token:
        return False
    try:
        # Restore padding if stripped
        padded = token + "=" * (4 - len(token) % 4) if len(token) % 4 else token
        raw = base64.urlsafe_b64decode(padded)
        # SHA-256 HMACs are 32 raw bytes and may themselves contain a dot byte.
        # Splitting with rpartition() therefore rejected otherwise valid tokens
        # intermittently. Read the fixed-width signature from the end instead.
        if len(raw) <= 33 or raw[-33:-32] != b".":
            return False
        payload_b = raw[:-33]
        sig_b = raw[-32:]
        if not payload_b:
            return False
        payload = payload_b.decode("utf-8")
        tt, exp_str = payload.split(":", 1)
        if tt != table_token:
            return False
        if int(exp_str) < _time.time():
            return False
        expected = hmac.new(
            settings.secret_key.encode("utf-8"),
            payload.encode("utf-8"),
            hashlib.sha256,
        ).digest()
        return hmac.compare_digest(sig_b, expected)
    except Exception:
        return False


def _sign_public_table_qr_access(table_token: str) -> str:
    """Return the permanent bearer credential embedded in a printed table QR."""
    payload = f"{PUBLIC_TABLE_QR_PURPOSE}:{table_token}"
    signature = hmac.new(
        settings.secret_key.encode("utf-8"),
        payload.encode("utf-8"),
        hashlib.sha256,
    ).digest()
    return base64.urlsafe_b64encode(signature).decode("ascii").rstrip("=")


def _verify_public_table_qr_access(table_token: str, token: str) -> bool:
    """Verify that a QR bearer credential belongs to the supplied table token."""
    if not token or not table_token:
        return False
    try:
        padded = token + "=" * ((4 - len(token) % 4) % 4)
        supplied = base64.urlsafe_b64decode(padded)
        payload = f"{PUBLIC_TABLE_QR_PURPOSE}:{table_token}"
        expected = hmac.new(
            settings.secret_key.encode("utf-8"),
            payload.encode("utf-8"),
            hashlib.sha256,
        ).digest()
        return hmac.compare_digest(supplied, expected)
    except Exception:
        return False


def _has_valid_table_access(
    table_token: str,
    *,
    staff_access: str | None = None,
    qr_access: str | None = None,
) -> bool:
    """Return true for either supported credential on a permanent table link."""
    return bool(
        (staff_access and _verify_staff_menu_token(table_token, staff_access))
        or (qr_access and _verify_public_table_qr_access(table_token, qr_access))
    )


def _take_away_table_token(session: Session, tenant_id: int) -> str | None:
    """Return token of the first active table named 'Take away' or 'Home ordering' (case-insensitive) for tenant."""
    tables = session.exec(
        select(models.Table).where(models.Table.tenant_id == tenant_id).where(models.Table.is_active == True)
    ).all()
    for t in tables:
        if _is_take_away_table(t):
            return t.token
    return None


def _config_public_http_url(raw: str | None) -> str | None:
    """Normalize optional legal URL from app settings (env)."""
    if not raw or not isinstance(raw, str):
        return None
    s = raw.replace("\x00", "").strip()
    return _normalize_public_http_url(s) if s else None


def _public_url_from_app_base(suffix: str) -> str | None:
    """If PUBLIC_APP_BASE_URL is a valid http(s) URL, return it joined with suffix (e.g. /terms)."""
    raw = settings.public_app_base_url
    if not raw or not isinstance(raw, str):
        return None
    base = _normalize_public_http_url(raw.replace("\x00", "").strip())
    if not base:
        return None
    path = suffix if suffix.startswith("/") else f"/{suffix}"
    return base.rstrip("/") + path


def _global_terms_url() -> str | None:
    explicit = _config_public_http_url(settings.public_terms_of_service_url)
    if explicit:
        return explicit
    return _public_url_from_app_base("/terms")


def _global_privacy_url() -> str | None:
    explicit = _config_public_http_url(settings.public_privacy_policy_url)
    if explicit:
        return explicit
    return _public_url_from_app_base("/privacy")


def _legal_urls_effective(tenant: models.Tenant) -> tuple[str | None, str | None]:
    g_tos = _global_terms_url()
    g_priv = _global_privacy_url()
    t_tos = _normalize_public_http_url(tenant.public_terms_of_service_url)
    t_priv = _normalize_public_http_url(tenant.public_privacy_policy_url)
    return (t_tos or g_tos, t_priv or g_priv)


def _tenant_to_summary(t: models.Tenant, session: Session) -> TenantSummary:
    take_away_token = _take_away_table_token(session, t.id)
    tos, priv = _legal_urls_effective(t)
    return TenantSummary(
        id=t.id,
        name=t.name,
        is_demo=bool(t.is_demo),
        logo_filename=t.logo_filename,
        header_background_filename=t.header_background_filename,
        description=t.description,
        phone=t.phone,
        email=t.email,
        whatsapp=t.whatsapp,
        address=t.address,
        opening_hours=t.opening_hours,
        public_background_color=t.public_background_color,
        take_away_table_token=take_away_token,
        reservation_prepayment_cents=t.reservation_prepayment_cents,
        reservation_prepayment_text=t.reservation_prepayment_text,
        reservation_cancellation_policy=t.reservation_cancellation_policy,
        reservation_arrival_tolerance_minutes=t.reservation_arrival_tolerance_minutes,
        reservation_dress_code=t.reservation_dress_code,
        public_google_review_url=t.public_google_review_url,
        public_google_maps_url=t.public_google_maps_url,
        public_openstreetmap_url=t.public_openstreetmap_url,
        website=_normalize_public_http_url(t.website),
        terms_of_service_url=tos,
        privacy_policy_url=priv,
        timezone=t.timezone,
        reservation_max_guests_per_slot=t.reservation_max_guests_per_slot,
    )


def _normalize_public_http_url(raw: str | None) -> str | None:
    """Allow only http(s) URLs for public tenant links (review, maps); bounded length."""
    if raw is None:
        return None
    if not isinstance(raw, str):
        return None
    s = raw.replace("\x00", "").strip()
    if not s:
        return None
    if len(s) > 2048:
        s = s[:2048]
    low = s.lower()
    if not (low.startswith("https://") or low.startswith("http://")):
        return None
    return s


@app.get("/public/tenants", response_model=list[TenantSummary])
@public_menu_ip_limit()
def list_public_tenants(
    request: Request,
    response: Response,
    session: Session = Depends(get_session),
) -> list:
    """List customer-facing tenants for the public restaurant picker."""
    tenants = session.exec(
        select(models.Tenant)
        .where(models.Tenant.is_publicly_listed.is_(True))
        .order_by(models.Tenant.name)
    ).all()
    return [_tenant_to_summary(t, session) for t in tenants]


@app.get("/public/legal-urls")
@public_menu_ip_limit()
def get_public_legal_urls(
    request: Request,
    response: Response,
) -> dict[str, str | None]:
    """Product-wide terms and privacy URLs from server config (for landing/auth when no tenant context)."""
    return {
        "terms_of_service_url": _global_terms_url(),
        "privacy_policy_url": _global_privacy_url(),
    }


@app.get("/public/tenants/{tenant_id}")
@public_menu_ip_limit()
def get_public_tenant(
    request: Request,
    response: Response,
    tenant_id: int,
    session: Session = Depends(get_session),
    lang: str = Depends(_get_requested_language),
) -> JSONResponse:
    """Get one tenant's public info for book page (name, logo, phone, email, whatsapp, opening_hours). Public, no authentication."""
    tenant = session.get(models.Tenant, tenant_id)
    if not tenant:
        raise HTTPException(status_code=404, detail=api_error_payload("tenant_not_found", lang))
    summary = _tenant_to_summary(tenant, session)
    # Return explicit JSON so whatsapp is always present (same tenant as /tenant/settings)
    body = {
        "id": summary.id,
        "name": summary.name,
        "logo_filename": summary.logo_filename,
        "header_background_filename": summary.header_background_filename,
        "description": summary.description,
        "phone": summary.phone,
        "email": summary.email,
        "whatsapp": summary.whatsapp,
        "address": summary.address,
        "opening_hours": summary.opening_hours,
        "public_background_color": summary.public_background_color,
        "take_away_table_token": summary.take_away_table_token,
        "reservation_prepayment_cents": summary.reservation_prepayment_cents,
        "reservation_prepayment_text": summary.reservation_prepayment_text,
        "reservation_cancellation_policy": summary.reservation_cancellation_policy,
        "reservation_arrival_tolerance_minutes": summary.reservation_arrival_tolerance_minutes,
        "reservation_dress_code": summary.reservation_dress_code,
        "public_google_review_url": summary.public_google_review_url,
        "public_google_maps_url": summary.public_google_maps_url,
        "public_openstreetmap_url": summary.public_openstreetmap_url,
        "website": summary.website,
        "terms_of_service_url": summary.terms_of_service_url,
        "privacy_policy_url": summary.privacy_policy_url,
        "timezone": summary.timezone,
        "reservation_max_guests_per_slot": summary.reservation_max_guests_per_slot,
    }
    return JSONResponse(content=body)


def _queue_entry_requested_at_utc(entry: models.GuestQueueEntry) -> datetime | None:
    requested_at = entry.requested_at
    if requested_at is None:
        return None
    if requested_at.tzinfo is None:
        return requested_at.replace(tzinfo=timezone.utc)
    return requested_at.astimezone(timezone.utc)


def _is_stale_queue_entry(entry: models.GuestQueueEntry) -> bool:
    if entry.status not in {
        models.GuestQueueStatus.waiting,
        models.GuestQueueStatus.notified,
        models.GuestQueueStatus.seated,
    }:
        return False
    requested_at = _queue_entry_requested_at_utc(entry)
    if requested_at is None:
        return False
    stale_cutoff = datetime.now(timezone.utc) - timedelta(minutes=QUEUE_STALE_MINUTES)
    return requested_at <= stale_cutoff


def _guest_queue_service_date(tenant: models.Tenant) -> date:
    """Return the restaurant's current local service date for queue allocation/filtering."""

    return datetime.now(timezone.utc).astimezone(_tenant_timezone(tenant)).date()


@app.get("/public/tenants/{tenant_id}/queue")
@public_menu_ip_limit()
def get_public_queue_info(
    request: Request,
    response: Response,
    tenant_id: int,
    session: Session = Depends(get_session),
) -> dict:
    tenant = session.get(models.Tenant, tenant_id)
    if not tenant:
        raise HTTPException(status_code=404, detail="Restaurant not found")

    service_date = _guest_queue_service_date(tenant)
    active_statuses = [models.GuestQueueStatus.waiting, models.GuestQueueStatus.notified]
    active_rows = session.exec(
        select(models.GuestQueueEntry).where(
            models.GuestQueueEntry.tenant_id == tenant_id,
            models.GuestQueueEntry.service_date == service_date,
            models.GuestQueueEntry.status.in_(active_statuses),
        )
    ).all()
    active_rows = [row for row in active_rows if not _is_stale_queue_entry(row)]
    floors = session.exec(
        select(models.Floor)
        .where(models.Floor.tenant_id == tenant_id, models.Floor.is_active.is_(True))
        .order_by(models.Floor.sort_order.asc(), models.Floor.name.asc())
    ).all()
    quoted_waits = [row.quoted_wait_minutes for row in active_rows if row.quoted_wait_minutes is not None]
    return {
        "tenant_id": tenant.id,
        "tenant_name": tenant.name,
        "active_entries": len(active_rows),
        "waiting_guests": sum(row.party_size for row in active_rows),
        "estimated_wait_minutes": max(quoted_waits) if quoted_waits else None,
        "floors": [{"id": floor.id, "name": floor.name} for floor in floors],
    }


@app.post("/public/tenants/{tenant_id}/queue")
@public_menu_ip_limit()
def join_public_queue(
    request: Request,
    response: Response,
    tenant_id: int,
    body: models.PublicGuestQueueCreate,
    session: Session = Depends(get_session),
) -> dict:
    tenant = session.get(models.Tenant, tenant_id)
    if not tenant:
        raise HTTPException(status_code=404, detail="Restaurant not found")

    try:
        phone = normalize_phone_e164(body.customer_phone, settings.default_phone_country)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Enter a valid mobile number") from exc

    if body.preferred_floor_id is not None:
        floor = session.exec(
            select(models.Floor).where(
                models.Floor.id == body.preferred_floor_id,
                models.Floor.tenant_id == tenant_id,
                models.Floor.is_active.is_(True),
            )
        ).first()
        if not floor:
            raise HTTPException(status_code=404, detail="Preferred seating area not found")

    service_date = _guest_queue_service_date(tenant)
    active_statuses = [models.GuestQueueStatus.waiting, models.GuestQueueStatus.notified]
    existing = session.exec(
        select(models.GuestQueueEntry)
        .where(
            models.GuestQueueEntry.tenant_id == tenant_id,
            models.GuestQueueEntry.service_date == service_date,
            models.GuestQueueEntry.customer_phone == phone,
            models.GuestQueueEntry.status.in_(active_statuses),
        )
        .order_by(models.GuestQueueEntry.requested_at.desc())
    ).first()
    if existing:
        return _public_queue_entry_to_dict(existing, session)

    queue_entry = models.GuestQueueEntry(
        tenant_id=tenant_id,
        service_date=service_date,
        customer_name=body.customer_name.replace("\x00", "").strip(),
        customer_phone=phone,
        party_size=body.party_size,
        preferred_floor_id=body.preferred_floor_id,
        notes=body.notes.replace("\x00", "").strip() if body.notes else None,
        source=models.GuestQueueSource.web_waitlist,
        arrived_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
    )
    session.add(queue_entry)
    session.commit()
    session.refresh(queue_entry)
    public_out = _public_queue_entry_to_dict(queue_entry, session)
    publish_queue_update(
        tenant_id,
        {"type": "queue_created", "queue_entry": _queue_entry_to_dict(queue_entry, session)},
        queue_entry,
    )
    return public_out


class PublicQueueTokenRequest(_BaseModel):
    token: str = Field(min_length=16, max_length=64)


def _public_queue_entry_by_token(public_token: str, session: Session) -> models.GuestQueueEntry:
    queue_entry = session.exec(
        select(models.GuestQueueEntry).where(models.GuestQueueEntry.public_token == public_token)
    ).first()
    if not queue_entry:
        raise HTTPException(status_code=404, detail="Queue entry not found")
    return queue_entry


def _cancel_public_queue(queue_entry: models.GuestQueueEntry, session: Session) -> dict:
    if queue_entry.status not in {models.GuestQueueStatus.waiting, models.GuestQueueStatus.notified}:
        return _public_queue_entry_to_dict(queue_entry, session)

    now_utc = datetime.now(timezone.utc)
    queue_entry.status = models.GuestQueueStatus.cancelled
    queue_entry.cancel_reason = "Cancelled by guest"
    queue_entry.completed_at = now_utc
    queue_entry.updated_at = now_utc
    session.add(queue_entry)
    session.commit()
    session.refresh(queue_entry)
    publish_queue_update(
        queue_entry.tenant_id,
        {"type": "queue_status", "queue_entry": _queue_entry_to_dict(queue_entry, session)},
        queue_entry,
    )
    return _public_queue_entry_to_dict(queue_entry, session)


@app.post("/public/queue/status")
@public_menu_ip_limit()
def post_public_queue_status(
    request: Request,
    response: Response,
    body: PublicQueueTokenRequest,
    session: Session = Depends(get_session),
) -> dict:
    """Preferred token-safe status endpoint; the capability stays in the request body."""

    return _public_queue_entry_to_dict(_public_queue_entry_by_token(body.token, session), session)


@app.post("/public/queue/cancel")
@public_menu_ip_limit()
def post_cancel_public_queue_entry(
    request: Request,
    response: Response,
    body: PublicQueueTokenRequest,
    session: Session = Depends(get_session),
) -> dict:
    return _cancel_public_queue(_public_queue_entry_by_token(body.token, session), session)


@app.get("/public/queue/{public_token}")
@public_menu_ip_limit()
def get_public_queue_status(
    request: Request,
    response: Response,
    public_token: str,
    session: Session = Depends(get_session),
) -> dict:
    """Compatibility endpoint for previously issued links. New clients use POST /status."""

    return _public_queue_entry_to_dict(_public_queue_entry_by_token(public_token, session), session)


@app.post("/public/queue/{public_token}/cancel")
@public_menu_ip_limit()
def cancel_public_queue_entry(
    request: Request,
    response: Response,
    public_token: str,
    session: Session = Depends(get_session),
) -> dict:
    return _cancel_public_queue(_public_queue_entry_by_token(public_token, session), session)


@app.get(
    "/public/tenants/{tenant_id}/menu",
    summary="Public tenant menu for marketing websites",
    tags=["Public"],
)
@public_menu_ip_limit()
def get_public_tenant_menu(
    request: Request,
    response: Response,
    tenant_id: int,
    session: Session = Depends(get_session),
    lang: str = Depends(_get_requested_language),
) -> dict:
    """
    Read-only grouped menu for a tenant (no auth).

    Used by external marketing sites. Reuses product visibility rules from
    ``GET /menu/{table_token}`` (active catalog items, availability window).
    """
    from .public_tenant_menu import build_public_tenant_menu

    body = build_public_tenant_menu(session, tenant_id, lang)
    if body is None:
        raise HTTPException(status_code=404, detail=api_error_payload("tenant_not_found", lang))
    if lunch_setting(session.get(models.Tenant, tenant_id)) is not None:
        response.headers["Cache-Control"] = "no-store"
    return body


@app.get("/public/tenants/{tenant_id}/reservation-book-zones")
@public_menu_ip_limit()
def get_public_reservation_book_zones(
    request: Request,
    response: Response,
    tenant_id: int,
    session: Session = Depends(get_session),
    lang: str = Depends(_get_requested_language),
) -> dict:
    """Public: active floors/zones that have at least one table (for /book location selector)."""
    tenant = session.get(models.Tenant, tenant_id)
    if not tenant:
        raise HTTPException(status_code=404, detail=api_error_payload("tenant_not_found", lang))
    floors = _bookable_floors_for_public(session, tenant_id)
    return {
        "floors": [
            {
                "id": f.id,
                "name": f.name,
                "sort_order": f.sort_order,
                "seating_zone": _normalize_floor_seating_zone_value(getattr(f, "seating_zone", None)),
            }
            for f in floors
            if f.id is not None
        ]
    }


@app.get("/public/table-lookup")
@limiter.limit(
    f"{getattr(settings, 'rate_limit_public_menu_per_minute', 30)}/minute",
    key_func=_rate_limit_key,
)
def public_table_lookup(
    request: Request,
    response: Response,
    q: str = Query(
        ...,
        min_length=1,
        max_length=80,
        description="Menu URL token (from QR) or printed table name, e.g. T01",
    ),
    session: Session = Depends(get_session),
) -> dict:
    """Resolve printed table name or full token to the table's menu token (GitHub #38). Public, no auth."""
    from sqlalchemy import func

    raw = str(q).replace("\x00", "").strip()
    if not raw:
        raise HTTPException(status_code=400, detail="Query required")

    by_token = session.exec(select(models.Table).where(models.Table.token == raw)).first()
    if by_token:
        return {"table_token": by_token.token, "ambiguous": False, "choices": []}

    key = raw.casefold()
    stmt = (
        select(models.Table, models.Tenant)
        .join(models.Tenant, models.Table.tenant_id == models.Tenant.id)
        .where(func.lower(func.trim(models.Table.name)) == key)
    )
    rows = list(session.exec(stmt).all())
    if not rows:
        raise HTTPException(status_code=404, detail="Table not found")
    if len(rows) == 1:
        table, _tenant = rows[0]
        return {"table_token": table.token, "ambiguous": False, "choices": []}

    choices = [
        {
            "table_token": table.token,
            "tenant_id": tenant.id,
            "tenant_name": tenant.name,
            "table_name": table.name,
        }
        for table, tenant in rows
    ]
    choices.sort(key=lambda c: (c["tenant_name"].casefold(), c["table_name"].casefold()))
    return {"table_token": None, "ambiguous": True, "choices": choices}


@app.post("/public/tenants/{tenant_id}/guest-feedback")
@limiter.limit(
    f"{getattr(settings, 'rate_limit_guest_feedback_per_hour', 15)}/hour",
    key_func=_rate_limit_key,
)
def submit_public_guest_feedback(
    request: Request,
    response: Response,
    tenant_id: int,
    body: models.GuestFeedbackCreate,
    session: Session = Depends(get_session),
    lang: str = Depends(_get_requested_language),
) -> dict:
    """Anonymous guest feedback (rating + optional comment and contact). Optional reservation_token must match this tenant."""
    tenant = session.get(models.Tenant, tenant_id)
    if not tenant:
        raise HTTPException(status_code=404, detail=api_error_payload("tenant_not_found", lang))

    comment = None
    if body.comment is not None and str(body.comment).strip():
        comment = str(body.comment).replace("\x00", "").strip()[:4000]

    cname = None
    if body.contact_name is not None and str(body.contact_name).strip():
        cname = str(body.contact_name).replace("\x00", "").strip()[:200]

    cemail = None
    if body.contact_email is not None and str(body.contact_email).strip():
        try:
            cemail = normalize_email_address(body.contact_email)
        except ValueError:
            raise HTTPException(status_code=400, detail=api_error_payload("invalid_email", lang))

    cphone = None
    if body.contact_phone is not None and str(body.contact_phone).strip():
        try:
            cphone = normalize_phone_e164(body.contact_phone, settings.default_phone_country)
        except ValueError:
            raise HTTPException(status_code=400, detail=api_error_payload("invalid_phone", lang))

    reservation_id = None
    if body.reservation_token is not None and str(body.reservation_token).strip():
        tok = str(body.reservation_token).strip()[:128]
        res = session.exec(
            select(models.Reservation).where(
                models.Reservation.tenant_id == tenant_id,
                models.Reservation.token == tok,
            )
        ).first()
        if not res:
            raise HTTPException(status_code=400, detail=api_error_payload("invalid_reservation_token", lang))
        reservation_id = res.id

    client_ip = _client_ip_from_request(request)
    user_agent = (request.headers.get("user-agent") or "")[:512]

    row = models.GuestFeedback(
        tenant_id=tenant_id,
        rating=body.rating,
        comment=comment,
        contact_name=cname,
        contact_email=cemail,
        contact_phone=cphone,
        reservation_id=reservation_id,
        client_ip=client_ip,
        client_user_agent=user_agent or None,
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return {"ok": True, "id": row.id}


def _guest_feedback_to_dict(session: Session, gf: models.GuestFeedback) -> dict:
    out: dict = {
        "id": gf.id,
        "created_at": gf.created_at.isoformat() if gf.created_at else None,
        "rating": gf.rating,
        "comment": gf.comment,
        "contact_name": gf.contact_name,
        "contact_email": gf.contact_email,
        "contact_phone": gf.contact_phone,
        "reservation_id": gf.reservation_id,
        "client_ip": gf.client_ip,
        "client_user_agent": gf.client_user_agent,
    }
    if gf.reservation_id:
        r = session.get(models.Reservation, gf.reservation_id)
        if r and r.tenant_id == gf.tenant_id:
            out["reservation_date"] = str(r.reservation_date)
            out["reservation_time"] = str(r.reservation_time)
            out["reservation_customer_name"] = r.customer_name
    return out


@app.get("/tenant/guest-feedback")
@limiter.limit(
    f"{getattr(settings, 'rate_limit_admin_per_minute', 30)}/minute",
    key_func=_rate_limit_key_user,
)
def list_tenant_guest_feedback(
    request: Request,
    response: Response,
    current_user: Annotated[models.User, Depends(require_permission(Permission.RESERVATION_READ))],
    session: Session = Depends(get_session),
    limit: int = Query(200, ge=1, le=500),
) -> list[dict]:
    """List guest feedback for the current tenant (newest first)."""
    rows = session.exec(
        select(models.GuestFeedback)
        .where(models.GuestFeedback.tenant_id == current_user.tenant_id)
        .order_by(models.GuestFeedback.created_at.desc())
        .limit(limit)
    ).all()
    return [_guest_feedback_to_dict(session, gf) for gf in rows]


# ============ AUTH ============


@app.post("/register")
@limiter.limit(f"{getattr(settings, 'rate_limit_register_per_hour', 3)}/hour")
def register(
    request: Request,
    tenant_name: str,
    email: str,
    password: str,
    full_name: str | None = None,
    lang: str = Depends(_get_requested_language),
    session: Session = Depends(get_session),
) -> JSONResponse:
    try:
        email = normalize_email_address(email)
    except ValueError:
        raise HTTPException(status_code=400, detail=api_error_payload("invalid_email", lang))
    existing_user = session.exec(
        select(models.User).where(models.User.email == email)
    ).first()
    if existing_user:
        raise HTTPException(
            status_code=400, detail=api_error_payload("email_already_registered", lang)
        )

    # Virgin deployment: if exactly one tenant exists and has no users, first registrant becomes its owner
    tenant_count = session.exec(select(models.Tenant)).all()
    user_count = session.exec(select(models.User)).all()
    if len(user_count) == 0 and len(tenant_count) == 1:
        tenant = tenant_count[0]
    else:
        tenant = models.Tenant(name=tenant_name)
        session.add(tenant)
        session.commit()
        session.refresh(tenant)

    hashed_password = security.get_password_hash(password)
    user = models.User(
        email=email,
        hashed_password=hashed_password,
        full_name=full_name,
        tenant_id=tenant.id,
        role=models.UserRole.owner,  # First user of a tenant is always the owner
    )
    session.add(user)
    session.commit()

    # JSONResponse so slowapi can inject rate-limit headers (sync + headers_enabled)
    return JSONResponse(
        content={"status": "created", "tenant_id": tenant.id, "email": email},
        status_code=status.HTTP_201_CREATED,
    )


@app.post("/register/provider")
@limiter.limit(f"{getattr(settings, 'rate_limit_register_per_hour', 3)}/hour")
def register_provider(
    request: Request,
    body: models.ProviderRegister,
    lang: str = Depends(_get_requested_language),
    session: Session = Depends(get_session),
) -> JSONResponse:
    """Provider self-registration: creates Provider and first provider user."""
    try:
        norm_email = normalize_email_address(body.email)
    except ValueError:
        raise HTTPException(status_code=400, detail=api_error_payload("invalid_email", lang))
    norm_phone = body.phone
    if norm_phone and str(norm_phone).strip():
        try:
            norm_phone = normalize_phone_e164(norm_phone, settings.default_phone_country)
        except ValueError:
            raise HTTPException(status_code=400, detail=api_error_payload("invalid_phone", lang))
    existing = session.exec(
        select(models.User).where(models.User.email == norm_email)
    ).first()
    if existing:
        raise HTTPException(
            status_code=400,
            detail=api_error_payload("email_already_registered", lang),
        )
    existing_provider = session.exec(
        select(models.Provider).where(models.Provider.name == body.provider_name)
    ).first()
    if existing_provider:
        raise HTTPException(
            status_code=400,
            detail="Provider name already registered",
        )
    provider = models.Provider(
        name=body.provider_name,
        is_active=True,
        full_company_name=body.full_company_name,
        address=body.address,
        tax_number=body.tax_number,
        phone=norm_phone,
        email=norm_email,
        bank_iban=body.bank_iban,
        bank_bic=body.bank_bic,
        bank_name=body.bank_name,
        bank_account_holder=body.bank_account_holder,
    )
    session.add(provider)
    session.commit()
    session.refresh(provider)
    hashed_password = security.get_password_hash(body.password)
    user = models.User(
        email=norm_email,
        hashed_password=hashed_password,
        full_name=body.full_name,
        tenant_id=None,
        provider_id=provider.id,
        role=models.UserRole.provider,
    )
    session.add(user)
    session.commit()
    return JSONResponse(
        content={"status": "created", "provider_id": provider.id, "email": norm_email},
        status_code=status.HTTP_201_CREATED,
    )


def _token_data_for_user(user: models.User) -> dict:
    """Build JWT payload for user (tenant or provider)."""
    return {
        "sub": user.email,
        "tenant_id": user.tenant_id,
        "provider_id": getattr(user, "provider_id", None),
        "token_version": user.token_version,
    }


@app.post("/token")
@limiter.limit(f"{settings.rate_limit_global_per_minute}/minute")
def login_for_access_token(
    request: Request,
    form_data: Annotated[OAuth2PasswordRequestForm, Depends()],
    tenant_id: int | None = Query(None, description="Optional tenant id from tenant picker"),
    scope: str | None = Query(
        None,
        description="Login scope: tenant, management, provider, or courier",
    ),
    lang: str = Depends(_get_requested_language),
    session: Session = Depends(get_session),
) -> dict:
    valid_scopes = {None, "tenant", "management", "provider", "courier"}
    if scope not in valid_scopes:
        raise HTTPException(status_code=400, detail="Invalid login scope")
    if scope == "management" and tenant_id is None:
        raise HTTPException(status_code=400, detail="Management login requires tenant_id")

    throttle_password_login(request, form_data.username)
    statement = select(models.User).where(models.User.email == form_data.username)
    if scope == "provider":
        statement = statement.where(
            models.User.provider_id.is_not(None),
            models.User.tenant_id.is_(None),
        )
    elif scope == "courier":
        statement = statement.where(
            models.User.role == models.UserRole.courier,
            models.User.tenant_id.is_not(None),
        )
    else:
        if tenant_id is not None:
            statement = statement.where(models.User.tenant_id == tenant_id)
        if scope == "management":
            statement = statement.where(
                models.User.role.in_([models.UserRole.owner, models.UserRole.admin])
            )
    user = session.exec(statement).first()

    if not user or not security.verify_password(
        form_data.password, user.hashed_password
    ):
        throttle_password_login(request, form_data.username, failed=True)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=api_error_payload("incorrect_username_or_password", lang),
            headers={"WWW-Authenticate": "Bearer"},
        )

    # If OTP is enabled, require second factor; do not issue tokens yet
    if getattr(user, "otp_enabled", False) and getattr(user, "otp_secret", None):
        token_data = _token_data_for_user(user)
        temp_token = security.create_otp_pending_token(token_data)
        return JSONResponse(
            status_code=status.HTTP_403_FORBIDDEN,
            content={
                "detail": api_error_payload("otp_required", lang),
                "require_otp": True,
                "temp_token": temp_token,
            },
        )

    token_data = _token_data_for_user(user)

    access_token = security.create_access_token(
        data=token_data,
        expires_delta=security.timedelta(minutes=settings.access_token_expire_minutes),
    )
    
    refresh_token = security.create_refresh_token(
        data=token_data,
        expires_delta=security.timedelta(days=settings.refresh_token_expire_days),
    )

    response = JSONResponse(content={"status": "success", "message": "Logged in"})
    
    # Set access token (short-lived, for all paths)
    response.set_cookie(
        key="access_token",
        value=access_token,
        httponly=True,
        secure=settings.is_production,  # Only enforce HTTPS in production
        samesite="lax",
        path="/",  # Ensure cookie is sent with all API requests
        max_age=settings.access_token_expire_minutes * 60,
    )
    
    # Set refresh token (long-lived)
    response.set_cookie(
        key="refresh_token",
        value=refresh_token,
        httponly=True,
        secure=settings.is_production,
        samesite="lax",
        path="/",  # Send to all paths so it works with proxy prefixes like /api/refresh
        max_age=settings.refresh_token_expire_days * 24 * 60 * 60,
    )
    
    return response


class OTPVerifyBody(_BaseModel):
    """Body for POST /token/otp: exchange temp token + OTP code for real tokens."""
    temp_token: str
    code: str


@app.post("/token/otp")
@limiter.limit(f"{getattr(settings, 'rate_limit_login_per_15min', 5)}/15 minutes")
def login_with_otp(
    request: Request,
    body: OTPVerifyBody,
    session: Session = Depends(get_session),
    lang: str = Depends(_get_requested_language),
) -> JSONResponse:
    """After password login returned require_otp, submit OTP code to get access and refresh tokens."""
    try:
        payload = security.decode_otp_pending_token(body.temp_token)
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=api_error_payload("otp_session_expired", lang),
        )
    email = payload.get("sub")
    tenant_id = payload.get("tenant_id")
    provider_id = payload.get("provider_id")
    if not email:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=api_error_payload("otp_token_invalid", lang),
        )
    statement = select(models.User).where(models.User.email == email)
    if tenant_id is not None:
        statement = statement.where(models.User.tenant_id == tenant_id)
    elif provider_id is not None:
        statement = statement.where(models.User.provider_id == provider_id)
    else:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=api_error_payload("otp_token_invalid", lang),
        )
    user = session.exec(statement).first()
    if not user or not getattr(user, "otp_secret", None) or not getattr(user, "otp_enabled", False):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=api_error_payload("otp_session_invalid", lang),
        )
    import pyotp
    totp = pyotp.TOTP(user.otp_secret)
    if not totp.verify(body.code, valid_window=1):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=api_error_payload("invalid_otp_code", lang),
        )
    token_data = _token_data_for_user(user)
    access_token = security.create_access_token(
        data=token_data,
        expires_delta=security.timedelta(minutes=settings.access_token_expire_minutes),
    )
    refresh_token = security.create_refresh_token(
        data=token_data,
        expires_delta=security.timedelta(days=settings.refresh_token_expire_days),
    )
    response = JSONResponse(content={"status": "success", "message": "Logged in"})
    response.set_cookie(
        key="access_token",
        value=access_token,
        httponly=True,
        secure=settings.is_production,
        samesite="lax",
        path="/",
        max_age=settings.access_token_expire_minutes * 60,
    )
    response.set_cookie(
        key="refresh_token",
        value=refresh_token,
        httponly=True,
        secure=settings.is_production,
        samesite="lax",
        path="/",
        max_age=settings.refresh_token_expire_days * 24 * 60 * 60,
    )
    return response


@app.post("/logout")
def logout():
    response = JSONResponse(
        content={"status": "success", "message": "Logged out"},
        headers={"Cache-Control": "no-store, max-age=0", "Pragma": "no-cache"},
    )
    # Clear both access and refresh tokens
    response.delete_cookie(
        key="access_token",
        path="/",
        secure=settings.is_production,
        httponly=True,
        samesite="lax",
    )
    response.delete_cookie(
        key="refresh_token",
        path="/",
        secure=settings.is_production,
        httponly=True,
        samesite="lax",
    )
    return response


def _password_reset_token_hash(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _resolve_user_for_password_reset(
    session: Session,
    email: str,
    tenant_id: int | None,
    scope: str | None,
) -> models.User | None:
    statement = select(models.User).where(models.User.email == email)
    if scope == "provider":
        statement = statement.where(
            models.User.provider_id.is_not(None),
            models.User.tenant_id.is_(None),
        )
    elif tenant_id is not None:
        statement = statement.where(models.User.tenant_id == tenant_id)
    return session.exec(statement).first()


class PasswordResetRequestBody(_BaseModel):
    email: str
    tenant_id: int | None = None
    scope: str | None = None


class PasswordResetConfirmBody(_BaseModel):
    token: str = Field(..., min_length=16, max_length=256)
    new_password: str = Field(..., min_length=8, max_length=256)


@app.post("/password-reset/request")
@limiter.limit(f"{getattr(settings, 'rate_limit_password_reset_per_hour', 5)}/hour")
async def password_reset_request(
    request: Request,
    body: PasswordResetRequestBody,
    lang: str = Depends(_get_requested_language),
    session: Session = Depends(get_session),
) -> JSONResponse:
    """Request a password reset email. Response is always generic (no email enumeration)."""
    if body.scope is not None and body.scope != "provider":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Invalid scope",
        )
    try:
        email = normalize_email_address(body.email)
    except ValueError:
        raise HTTPException(status_code=400, detail=api_error_payload("invalid_email", lang))
    base = (settings.public_app_base_url or "").strip().rstrip("/")
    if not base:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=api_error_payload("password_reset_not_configured", lang),
        )
    user = _resolve_user_for_password_reset(session, email, body.tenant_id, body.scope)
    msg = get_message("password_reset_sent", lang)
    if not user:
        return JSONResponse({"status": "ok", "message": msg})
    pending = session.exec(
        select(models.PasswordResetToken).where(
            models.PasswordResetToken.user_id == user.id,
            models.PasswordResetToken.used_at.is_(None),
        )
    ).all()
    for pr in pending:
        session.delete(pr)
    raw = secrets.token_urlsafe(32)
    th = _password_reset_token_hash(raw)
    exp = datetime.now(timezone.utc) + timedelta(
        minutes=settings.password_reset_token_expire_minutes
    )
    prt = models.PasswordResetToken(user_id=user.id, token_hash=th, expires_at=exp)
    session.add(prt)
    session.flush()
    reset_url = f"{base}/reset-password?token={quote(raw, safe='')}"
    tenant_for_smtp = None
    if user.tenant_id is not None:
        tenant_for_smtp = session.get(models.Tenant, user.tenant_id)
    sent = await email_svc.send_password_reset_email(
        user.email, reset_url, tenant=tenant_for_smtp, lang=lang
    )
    if not sent:
        logger.warning(
            "password reset: email was not sent (check SMTP / tenant email settings); user_id=%s",
            user.id,
        )
        session.delete(prt)
    session.commit()
    return JSONResponse({"status": "ok", "message": msg})


@app.post("/password-reset/confirm")
@limiter.limit(f"{getattr(settings, 'rate_limit_password_reset_per_hour', 5)}/hour")
def password_reset_confirm(
    request: Request,
    body: PasswordResetConfirmBody,
    lang: str = Depends(_get_requested_language),
    session: Session = Depends(get_session),
) -> dict:
    """Set a new password using a one-time token from the reset email."""
    raw = (body.token or "").strip()
    th = _password_reset_token_hash(raw)
    row = session.exec(
        select(models.PasswordResetToken).where(
            models.PasswordResetToken.token_hash == th
        )
    ).first()
    now = datetime.now(timezone.utc)
    if row is None or row.used_at is not None or row.expires_at < now:
        raise HTTPException(
            status_code=400,
            detail=api_error_payload("password_reset_invalid", lang),
        )
    user = session.get(models.User, row.user_id)
    if user is None:
        raise HTTPException(
            status_code=400,
            detail=api_error_payload("password_reset_invalid", lang),
        )
    row.used_at = now
    user.hashed_password = security.get_password_hash(body.new_password)
    user.token_version = (user.token_version or 0) + 1
    session.add(row)
    session.add(user)
    session.commit()
    return {"status": "ok"}


@app.post("/refresh")
def refresh_access_token(
    request: Request,
    session: Session = Depends(get_session),
) -> JSONResponse:
    """
    Exchange a valid refresh token for a new access token.
    The refresh token remains valid until it expires or is revoked.
    """
    refresh_token = request.cookies.get("refresh_token")
    
    if not refresh_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="No refresh token provided",
        )
    
    # Validate refresh token and get user
    user = security.validate_refresh_token(refresh_token, session)
    token_data = _token_data_for_user(user)
    
    access_token = security.create_access_token(
        data=token_data,
        expires_delta=security.timedelta(minutes=settings.access_token_expire_minutes),
    )
    
    response = JSONResponse(content={"status": "success", "message": "Token refreshed"})
    response.set_cookie(
        key="access_token",
        value=access_token,
        httponly=True,
        secure=settings.is_production,
        samesite="lax",
        path="/",
        max_age=settings.access_token_expire_minutes * 60,
    )
    
    return response


@app.get("/ws-token")
def get_ws_token(
    request: Request,
    current_user: Annotated[models.User, Depends(security.get_current_user)],
) -> dict:
    """Return the current access token for WebSocket auth (query param). Cookie may not be sent on WS upgrade from some origins."""
    token = request.cookies.get("access_token")
    if not token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="No access token")
    return {"access_token": token}


@app.get("/users/me", response_model=models.UserResponse | None)
def read_users_me(
    current_user: Annotated[models.User | None, Depends(security.get_current_user_optional)],
) -> dict | None:
    """Current user when a valid session cookie is present; **200 with JSON `null`** when anonymous (no 401 noise for SPA bootstrap)."""
    return _staff_profile_dict(current_user) if current_user else None


def _staff_profile_dict(user: models.User) -> dict:
    return {
        "id": user.id,
        "email": user.email,
        "full_name": user.full_name,
        "role": user.role,
        "tenant_id": user.tenant_id,
        "provider_id": user.provider_id,
        "employee_number": user.employee_number,
        "job_title": user.job_title,
        "phone": user.phone,
        "employment_start_date": user.employment_start_date,
        "profile_completed_at": user.profile_completed_at,
    }


def _payroll_staff_profile_dict(user: models.User) -> dict:
    """Compensation-bearing profile; call only from payroll-authorised endpoints."""
    return {
        **_staff_profile_dict(user),
        "hourly_rate_cents": user.hourly_rate_cents or 0,
    }


@app.get("/users/me/staff-profile")
def get_my_staff_profile(
    current_user: Annotated[models.User, Depends(security.get_current_user)],
) -> dict:
    _require_tenant_staff_for_work_session(current_user)
    return _staff_profile_dict(current_user)


@app.patch("/users/me/staff-profile")
def update_my_staff_profile(
    body: models.StaffProfileUpdate,
    current_user: Annotated[models.User, Depends(security.get_current_user)],
    session: Session = Depends(get_session),
) -> dict:
    _require_tenant_staff_for_work_session(current_user)
    user = session.get(models.User, current_user.id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    user.full_name = body.full_name.strip()
    user.phone = (body.phone or "").strip() or None
    user.job_title = (body.job_title or "").strip() or None
    user.profile_completed_at = datetime.now(timezone.utc)
    session.add(user)
    session.commit()
    session.refresh(user)
    return _staff_profile_dict(user)


# ============ USER OTP (optional two-factor) ============


@app.get("/users/me/otp/status")
def get_otp_status(
    current_user: Annotated[models.User, Depends(security.get_current_user)],
) -> dict:
    """Return whether OTP is enabled for the current user (no secret)."""
    return {"otp_enabled": getattr(current_user, "otp_enabled", False)}


class OTPConfirmBody(_BaseModel):
    code: str


@app.post("/users/me/otp/setup")
def otp_setup(
    current_user: Annotated[models.User, Depends(security.get_current_user)],
    session: Session = Depends(get_session),
) -> dict:
    """Generate a new OTP secret and return provisioning URI and secret for QR. OTP is not enabled until confirm is called."""
    import pyotp
    secret = pyotp.random_base32()
    totp = pyotp.TOTP(secret)
    issuer = "POS"
    label = current_user.email or "user"
    provisioning_uri = totp.provisioning_uri(name=label, issuer_name=issuer)
    # Store secret but do not enable OTP until user confirms with a code
    user = session.get(models.User, current_user.id)
    if user:
        user.otp_secret = secret
        user.otp_enabled = False
        session.add(user)
        session.commit()
    return {"secret": secret, "provisioning_uri": provisioning_uri}


@app.post("/users/me/otp/confirm")
def otp_confirm(
    body: OTPConfirmBody,
    current_user: Annotated[models.User, Depends(security.get_current_user)],
    session: Session = Depends(get_session),
) -> dict:
    """Verify the OTP code and enable OTP for this user."""
    import pyotp
    user = session.get(models.User, current_user.id)
    if not user or not getattr(user, "otp_secret", None):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Run setup first")
    totp = pyotp.TOTP(user.otp_secret)
    if not totp.verify(body.code, valid_window=1):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid or expired code")
    user.otp_enabled = True
    session.add(user)
    session.commit()
    return {"status": "ok", "otp_enabled": True}


@app.post("/users/me/otp/disable")
def otp_disable(
    body: OTPConfirmBody,
    current_user: Annotated[models.User, Depends(security.get_current_user)],
    session: Session = Depends(get_session),
) -> dict:
    """Verify the OTP code and disable OTP for this user."""
    import pyotp
    user = session.get(models.User, current_user.id)
    if not user or not getattr(user, "otp_secret", None):
        return {"status": "ok", "otp_enabled": False}
    totp = pyotp.TOTP(user.otp_secret)
    if not totp.verify(body.code, valid_window=1):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid or expired code")
    user.otp_secret = None
    user.otp_enabled = False
    session.add(user)
    session.commit()
    return {"status": "ok", "otp_enabled": False}


# ============ STAFF WORK SESSION (clock in / out) ============


class WorkSessionClockBody(_BaseModel):
    """Optional planned shift and fresh camera proof, plus venue QR/GPS when configured."""

    clock_qr: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    shift_id: int | None = None
    photo_data_url: str | None = None
    photo_captured_at: datetime | None = None
    client_request_id: str | None = Field(default=None, min_length=8, max_length=96)


_CLOCK_PHOTO_MAX_INPUT_BYTES = 1_500_000
_CLOCK_PHOTO_MAX_DIMENSION = 640
_CLOCK_PHOTO_MAX_PIXELS = 12_000_000
_CLOCK_PHOTO_MAX_AGE_SECONDS = 180


def _tenant_timezone(tenant: models.Tenant) -> ZoneInfo:
    try:
        return ZoneInfo((tenant.timezone or "UTC").strip() or "UTC")
    except Exception:
        return ZoneInfo("UTC")


def _shift_bounds(shift: models.Shift, tenant: models.Tenant) -> tuple[datetime, datetime]:
    tz = _tenant_timezone(tenant)
    start = datetime.combine(shift.shift_date, shift.start_time, tzinfo=tz)
    end = datetime.combine(shift.shift_date, shift.end_time, tzinfo=tz)
    if end <= start:
        end += timedelta(days=1)
    return start, end


def _resolve_optional_scheduled_shift(
    session: Session,
    tenant: models.Tenant,
    user: models.User,
    payload: WorkSessionClockBody,
    *,
    now_utc: datetime,
    open_session: models.WorkSession | None = None,
) -> models.Shift | None:
    if payload.shift_id is None:
        if open_session is not None and open_session.shift_id is not None:
            return session.get(models.Shift, open_session.shift_id)
        return None
    shift = session.get(models.Shift, payload.shift_id)
    if not shift or shift.tenant_id != user.tenant_id or shift.user_id != user.id:
        raise HTTPException(status_code=404, detail="Scheduled shift not found for this employee")
    if open_session is not None and open_session.shift_id != shift.id:
        raise HTTPException(status_code=400, detail="Clock out from the shift used to clock in")
    start, end = _shift_bounds(shift, tenant)
    local_now = now_utc.astimezone(_tenant_timezone(tenant))
    if local_now < start - timedelta(hours=6) or local_now > end + timedelta(hours=12):
        raise HTTPException(status_code=400, detail="This shift is not currently available for attendance")
    if open_session is None:
        prior = session.exec(
            select(models.WorkSession).where(
                models.WorkSession.user_id == user.id,
                models.WorkSession.shift_id == shift.id,
            )
        ).first()
        if prior:
            raise HTTPException(status_code=409, detail="Attendance has already been recorded for this shift")
    return shift


def _decode_clock_photo(
    payload: WorkSessionClockBody,
    *,
    now_utc: datetime,
) -> tuple[bytes, datetime]:
    captured = payload.photo_captured_at
    if captured is None or captured.tzinfo is None:
        raise HTTPException(status_code=400, detail="A real-time camera capture is required")
    captured_utc = captured.astimezone(timezone.utc)
    age = abs((now_utc - captured_utc).total_seconds())
    if age > _CLOCK_PHOTO_MAX_AGE_SECONDS:
        raise HTTPException(status_code=400, detail="Camera proof expired; take a new photo")
    data_url = (payload.photo_data_url or "").strip()
    if not data_url.startswith(("data:image/jpeg;base64,", "data:image/webp;base64,")):
        raise HTTPException(status_code=400, detail="Camera proof must be a JPEG or WebP capture")
    encoded = data_url.split(",", 1)[1]
    try:
        raw = base64.b64decode(encoded, validate=True)
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Invalid camera proof") from exc
    if not raw or len(raw) > _CLOCK_PHOTO_MAX_INPUT_BYTES:
        raise HTTPException(status_code=400, detail="Camera proof is empty or too large")
    try:
        with Image.open(BytesIO(raw)) as source:
            source.load()
            if source.width * source.height > _CLOCK_PHOTO_MAX_PIXELS:
                raise ValueError("image dimensions too large")
            image = ImageOps.exif_transpose(source).convert("RGB")
            image.thumbnail((_CLOCK_PHOTO_MAX_DIMENSION, _CLOCK_PHOTO_MAX_DIMENSION))
            output = BytesIO()
            image.save(output, format="JPEG", quality=65, optimize=True)
            compressed = output.getvalue()
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Camera proof could not be processed") from exc
    return compressed, captured_utc


def _store_work_session_photo(
    session: Session,
    ws: models.WorkSession,
    payload: WorkSessionClockBody,
    *,
    proof_type: str,
    now_utc: datetime,
    decoded: tuple[bytes, datetime] | None = None,
) -> None:
    image_data, captured_at = decoded or _decode_clock_photo(payload, now_utc=now_utc)
    session.add(
        models.WorkSessionPhoto(
            tenant_id=ws.tenant_id,
            work_session_id=ws.id,
            user_id=ws.user_id,
            proof_type=proof_type,
            captured_at=captured_at,
            content_type="image/jpeg",
            image_data=image_data,
        )
    )


def _tenant_requires_clock_qr(tenant: models.Tenant) -> bool:
    return bool((tenant.clock_qr_token_hash or "").strip())


def _verify_clock_qr_token(tenant: models.Tenant, body: WorkSessionClockBody | None) -> None:
    if not _tenant_requires_clock_qr(tenant):
        return
    token = (body.clock_qr if body else None) or None
    if not clock_qr_tokens_equal(tenant.clock_qr_token_hash, token):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or missing venue QR token",
        )


def _verify_clock_location_if_required(
    tenant: models.Tenant,
    body: WorkSessionClockBody | None,
) -> None:
    if not tenant.clock_qr_location_verify:
        return
    if tenant.latitude is None or tenant.longitude is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Venue coordinates must be set in Settings to require GPS for clock actions",
        )
    lat = body.latitude if body else None
    lon = body.longitude if body else None
    if lat is None or lon is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Location permission required for clock at this venue",
        )
    distance = haversine_distance(
        float(tenant.latitude),
        float(tenant.longitude),
        float(lat),
        float(lon),
    )
    radius = float(tenant.location_radius_meters or 100)
    if distance > radius:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Clock action blocked: location is outside the venue radius",
        )


def _close_open_break_for_session(
    session: Session,
    ws: models.WorkSession,
    *,
    end_at: datetime,
) -> None:
    """End in-progress break row and clear break_started_at (e.g. before clock-out)."""
    if ws.break_started_at is None:
        return
    open_br = session.exec(
        select(models.WorkSessionBreak)
        .where(models.WorkSessionBreak.work_session_id == ws.id)
        .where(models.WorkSessionBreak.ended_at.is_(None))
    ).first()
    if open_br:
        open_br.ended_at = end_at
        session.add(open_br)
    ws.break_started_at = None
    session.add(ws)


def _require_tenant_staff_for_work_session(user: models.User) -> None:
    if user.tenant_id is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Work sessions are only for restaurant staff accounts",
        )
    if user.role == models.UserRole.provider:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Work sessions are only for restaurant staff accounts",
        )


def _work_session_user_name(user: models.User) -> str:
    return user.full_name or user.email or ""


def _resolve_work_session_target_user(
    current_user: models.User,
    target_user_id: int,
    session: Session,
) -> models.User:
    """Return a same-tenant staff user. Non-managers can only target themselves."""
    if current_user.id != target_user_id and not has_permission(current_user, Permission.USER_READ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Permission denied. Required: user:read",
        )
    if current_user.tenant_id is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Tenant required")
    target = session.exec(
        select(models.User).where(
            models.User.id == target_user_id,
            models.User.tenant_id == current_user.tenant_id,
        )
    ).first()
    if not target:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    _require_tenant_staff_for_work_session(target)
    return target


@app.get("/users/me/clock-qr-status")
def get_my_clock_qr_status(
    current_user: Annotated[models.User, Depends(security.get_current_user)],
    session: Session = Depends(get_session),
) -> dict:
    """Whether venue QR / GPS is required for clock actions (no secrets exposed)."""
    _require_tenant_staff_for_work_session(current_user)
    assert current_user.tenant_id is not None
    tenant = session.get(models.Tenant, current_user.tenant_id)
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")
    return {
        "clock_qr_required": _tenant_requires_clock_qr(tenant),
        "clock_qr_location_verify": bool(tenant.clock_qr_location_verify),
    }


@app.get("/users/me/shifts")
def list_my_shifts(
    current_user: Annotated[models.User, Depends(security.get_current_user)],
    session: Session = Depends(get_session),
    from_date: date = Query(...),
    to_date: date = Query(...),
) -> list[dict]:
    """Employee timetable without requiring manager schedule permissions."""
    _require_tenant_staff_for_work_session(current_user)
    if from_date > to_date:
        raise HTTPException(status_code=400, detail="from_date must be <= to_date")
    if (to_date - from_date).days > 62:
        raise HTTPException(status_code=400, detail="Date range cannot exceed 63 days")
    rows = session.exec(
        select(models.Shift)
        .where(models.Shift.tenant_id == current_user.tenant_id)
        .where(models.Shift.user_id == current_user.id)
        .where(models.Shift.shift_date >= from_date)
        .where(models.Shift.shift_date <= to_date)
        .order_by(models.Shift.shift_date, models.Shift.start_time)
    ).all()
    return [
        {
            "id": row.id,
            "tenant_id": row.tenant_id,
            "user_id": row.user_id,
            "user_name": _work_session_user_name(current_user),
            "user_role": current_user.role,
            "date": row.shift_date.isoformat(),
            "start_time": row.start_time.isoformat(),
            "end_time": row.end_time.isoformat(),
            "label": row.label,
            "created_at": row.created_at.isoformat(),
            "updated_at": row.updated_at.isoformat(),
        }
        for row in rows
    ]


@app.get("/users/me/work-session")
def get_my_open_work_session(
    current_user: Annotated[models.User, Depends(security.get_current_user)],
    session: Session = Depends(get_session),
) -> dict | None:
    """Current open clock-in for this user, or null if not on shift."""
    _require_tenant_staff_for_work_session(current_user)
    open_row = session.exec(
        select(models.WorkSession).where(
            models.WorkSession.user_id == current_user.id,
            models.WorkSession.ended_at.is_(None),
        )
    ).first()
    if not open_row:
        return None
    name = current_user.full_name or current_user.email or ""
    return serialize_work_session(open_row, name, session=session)


@app.post("/users/me/work-session/start")
def start_my_work_session(
    request: Request,
    current_user: Annotated[models.User, Depends(security.get_current_user)],
    session: Session = Depends(get_session),
    body: WorkSessionClockBody | None = Body(default=None),
) -> dict:
    """Clock in: start a work session. At most one open session per user."""
    _require_tenant_staff_for_work_session(current_user)
    assert current_user.tenant_id is not None
    payload = body or WorkSessionClockBody()
    tenant = session.get(models.Tenant, current_user.tenant_id)
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")
    _verify_clock_qr_token(tenant, payload)
    _verify_clock_location_if_required(tenant, payload)
    existing = session.exec(
        select(models.WorkSession).where(
            models.WorkSession.tenant_id == current_user.tenant_id,
            models.WorkSession.user_id == current_user.id,
            models.WorkSession.ended_at.is_(None),
        )
    ).first()
    if existing:
        name = current_user.full_name or current_user.email or ""
        if payload.client_request_id and existing.client_request_id == payload.client_request_id:
            return serialize_work_session(existing, name, session=session)
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Already clocked in; clock out first",
        )
    now = datetime.now(timezone.utc)
    clock_photo = _decode_clock_photo(payload, now_utc=now)
    shift = _resolve_optional_scheduled_shift(
        session,
        tenant,
        current_user,
        payload,
        now_utc=now,
    )

    ip = _client_ip_from_request(request)
    ws = models.WorkSession(
        tenant_id=current_user.tenant_id,
        user_id=current_user.id,
        shift_id=shift.id if shift else None,
        source="self_clock",
        client_request_id=payload.client_request_id,
        started_at=now,
        start_ip=ip,
    )
    session.add(ws)
    try:
        session.flush()
        _store_work_session_photo(
            session,
            ws,
            payload,
            proof_type="clock_in",
            now_utc=now,
            decoded=clock_photo,
        )
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Could not start session (already clocked in?)",
        )
    session.refresh(ws)
    name = current_user.full_name or current_user.email or ""
    return serialize_work_session(ws, name, session=session)


@app.post("/users/me/work-session/end")
def end_my_work_session(
    request: Request,
    current_user: Annotated[models.User, Depends(security.get_current_user)],
    session: Session = Depends(get_session),
    body: WorkSessionClockBody | None = Body(default=None),
) -> dict:
    """Clock out: close the current open work session."""
    _require_tenant_staff_for_work_session(current_user)
    assert current_user.tenant_id is not None
    payload = body or WorkSessionClockBody()
    tenant = session.get(models.Tenant, current_user.tenant_id)
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")
    _verify_clock_qr_token(tenant, payload)
    _verify_clock_location_if_required(tenant, payload)

    open_row = session.exec(
        select(models.WorkSession).where(
            models.WorkSession.user_id == current_user.id,
            models.WorkSession.ended_at.is_(None),
        )
    ).first()
    if not open_row:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No open work session to end",
        )
    now = datetime.now(timezone.utc)
    clock_photo = _decode_clock_photo(payload, now_utc=now)
    _resolve_optional_scheduled_shift(
        session,
        tenant,
        current_user,
        payload,
        now_utc=now,
        open_session=open_row,
    )
    _store_work_session_photo(
        session,
        open_row,
        payload,
        proof_type="clock_out",
        now_utc=now,
        decoded=clock_photo,
    )
    _close_open_break_for_session(session, open_row, end_at=now)
    open_row.ended_at = now
    open_row.end_ip = _client_ip_from_request(request)
    session.add(open_row)
    session.commit()
    session.refresh(open_row)
    name = current_user.full_name or current_user.email or ""
    return serialize_work_session(open_row, name, session=session)


@app.post("/users/me/work-session/break/start")
def start_my_work_session_break(
    request: Request,
    current_user: Annotated[models.User, Depends(security.get_current_user)],
    session: Session = Depends(get_session),
) -> dict:
    """Start a break (pause work timer). No venue QR required."""
    _require_tenant_staff_for_work_session(current_user)
    open_row = session.exec(
        select(models.WorkSession).where(
            models.WorkSession.user_id == current_user.id,
            models.WorkSession.ended_at.is_(None),
        )
    ).first()
    if not open_row:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No open work session to pause",
        )
    if open_row.break_started_at is not None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Already on break",
        )
    now = datetime.now(timezone.utc)
    br = models.WorkSessionBreak(
        tenant_id=open_row.tenant_id,
        work_session_id=open_row.id,
        started_at=now,
        ended_at=None,
    )
    open_row.break_started_at = now
    session.add(br)
    session.add(open_row)
    session.commit()
    session.refresh(open_row)
    name = current_user.full_name or current_user.email or ""
    return serialize_work_session(open_row, name, session=session)


@app.post("/users/me/work-session/break/end")
def end_my_work_session_break(
    request: Request,
    current_user: Annotated[models.User, Depends(security.get_current_user)],
    session: Session = Depends(get_session),
    body: WorkSessionClockBody | None = Body(default=None),
) -> dict:
    """End break (resume work timer). Requires venue QR when the tenant has clock QR enabled."""
    _require_tenant_staff_for_work_session(current_user)
    assert current_user.tenant_id is not None
    payload = body or WorkSessionClockBody()
    tenant = session.get(models.Tenant, current_user.tenant_id)
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")
    _verify_clock_qr_token(tenant, payload)
    _verify_clock_location_if_required(tenant, payload)

    open_row = session.exec(
        select(models.WorkSession).where(
            models.WorkSession.user_id == current_user.id,
            models.WorkSession.ended_at.is_(None),
        )
    ).first()
    if not open_row:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No open work session",
        )
    if open_row.break_started_at is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Not on break",
        )
    now = datetime.now(timezone.utc)
    open_br = session.exec(
        select(models.WorkSessionBreak)
        .where(models.WorkSessionBreak.work_session_id == open_row.id)
        .where(models.WorkSessionBreak.ended_at.is_(None))
    ).first()
    if open_br:
        open_br.ended_at = now
        session.add(open_br)
    open_row.break_started_at = None
    session.add(open_row)
    session.commit()
    session.refresh(open_row)
    name = current_user.full_name or current_user.email or ""
    return serialize_work_session(open_row, name, session=session)


@app.get("/users/me/work-sessions")
def list_my_work_sessions(
    current_user: Annotated[models.User, Depends(security.get_current_user)],
    session: Session = Depends(get_session),
    from_date: str = Query(..., description="Start date YYYY-MM-DD (UTC day)"),
    to_date: str = Query(..., description="End date YYYY-MM-DD (UTC day, inclusive)"),
) -> list[dict]:
    """List this user's completed and open sessions in a date range (by started_at, UTC calendar days)."""
    _require_tenant_staff_for_work_session(current_user)
    try:
        fd = datetime.strptime(from_date, "%Y-%m-%d").date()
        td = datetime.strptime(to_date, "%Y-%m-%d").date()
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid date format; use YYYY-MM-DD")
    if fd > td:
        raise HTTPException(status_code=400, detail="from_date must be <= to_date")
    start_utc = datetime.combine(fd, time.min, tzinfo=timezone.utc)
    end_exclusive = datetime.combine(td + timedelta(days=1), time.min, tzinfo=timezone.utc)
    rows = session.exec(
        select(models.WorkSession)
        .where(models.WorkSession.user_id == current_user.id)
        .where(models.WorkSession.started_at >= start_utc)
        .where(models.WorkSession.started_at < end_exclusive)
        .order_by(models.WorkSession.started_at.desc())
    ).all()
    name = current_user.full_name or current_user.email or ""
    return [serialize_work_session(r, name, session=session) for r in rows]


@app.get("/users/{user_id}/work-session")
def get_user_open_work_session(
    user_id: int,
    current_user: Annotated[models.User, Depends(security.get_current_user)],
    session: Session = Depends(get_session),
) -> dict | None:
    """Current open clock-in for a selected same-tenant staff user."""
    target_user = _resolve_work_session_target_user(current_user, user_id, session)
    open_row = session.exec(
        select(models.WorkSession).where(
            models.WorkSession.user_id == target_user.id,
            models.WorkSession.ended_at.is_(None),
        )
    ).first()
    if not open_row:
        return None
    return serialize_work_session(open_row, _work_session_user_name(target_user), session=session)


@app.post("/users/{user_id}/work-session/start")
def start_user_work_session(
    request: Request,
    user_id: int,
    current_user: Annotated[models.User, Depends(security.get_current_user)],
    session: Session = Depends(get_session),
    body: WorkSessionClockBody | None = Body(default=None),
) -> dict:
    """Clock in a selected same-tenant staff user from a shared dashboard session."""
    target_user = _resolve_work_session_target_user(current_user, user_id, session)
    assert target_user.tenant_id is not None
    payload = body or WorkSessionClockBody()
    tenant = session.get(models.Tenant, target_user.tenant_id)
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")
    _verify_clock_qr_token(tenant, payload)
    _verify_clock_location_if_required(tenant, payload)
    existing = session.exec(
        select(models.WorkSession).where(
            models.WorkSession.tenant_id == target_user.tenant_id,
            models.WorkSession.user_id == target_user.id,
            models.WorkSession.ended_at.is_(None),
        )
    ).first()
    if existing:
        if payload.client_request_id and existing.client_request_id == payload.client_request_id:
            return serialize_work_session(
                existing,
                _work_session_user_name(target_user),
                session=session,
            )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Already clocked in; clock out first",
        )
    now = datetime.now(timezone.utc)
    clock_photo = _decode_clock_photo(payload, now_utc=now)
    shift = _resolve_optional_scheduled_shift(
        session,
        tenant,
        target_user,
        payload,
        now_utc=now,
    )

    ws = models.WorkSession(
        tenant_id=target_user.tenant_id,
        user_id=target_user.id,
        shift_id=shift.id if shift else None,
        source="shared_kiosk",
        client_request_id=payload.client_request_id,
        started_at=now,
        start_ip=_client_ip_from_request(request),
    )
    session.add(ws)
    try:
        session.flush()
        _store_work_session_photo(
            session,
            ws,
            payload,
            proof_type="clock_in",
            now_utc=now,
            decoded=clock_photo,
        )
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Could not start session (already clocked in?)",
        )
    session.refresh(ws)
    return serialize_work_session(ws, _work_session_user_name(target_user), session=session)


@app.post("/users/{user_id}/work-session/end")
def end_user_work_session(
    request: Request,
    user_id: int,
    current_user: Annotated[models.User, Depends(security.get_current_user)],
    session: Session = Depends(get_session),
    body: WorkSessionClockBody | None = Body(default=None),
) -> dict:
    """Clock out a selected same-tenant staff user from a shared dashboard session."""
    target_user = _resolve_work_session_target_user(current_user, user_id, session)
    assert target_user.tenant_id is not None
    payload = body or WorkSessionClockBody()
    tenant = session.get(models.Tenant, target_user.tenant_id)
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")
    _verify_clock_qr_token(tenant, payload)
    _verify_clock_location_if_required(tenant, payload)

    open_row = session.exec(
        select(models.WorkSession).where(
            models.WorkSession.user_id == target_user.id,
            models.WorkSession.ended_at.is_(None),
        )
    ).first()
    if not open_row:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No open work session to end",
        )
    now = datetime.now(timezone.utc)
    _resolve_optional_scheduled_shift(
        session,
        tenant,
        target_user,
        payload,
        now_utc=now,
        open_session=open_row,
    )
    _store_work_session_photo(session, open_row, payload, proof_type="clock_out", now_utc=now)
    _close_open_break_for_session(session, open_row, end_at=now)
    open_row.ended_at = now
    open_row.end_ip = _client_ip_from_request(request)
    session.add(open_row)
    session.commit()
    session.refresh(open_row)
    return serialize_work_session(open_row, _work_session_user_name(target_user), session=session)


@app.get("/users/{user_id}/work-sessions")
def list_user_work_sessions(
    user_id: int,
    current_user: Annotated[models.User, Depends(security.get_current_user)],
    session: Session = Depends(get_session),
    from_date: str = Query(..., description="Start date YYYY-MM-DD (UTC day)"),
    to_date: str = Query(..., description="End date YYYY-MM-DD (UTC day, inclusive)"),
) -> list[dict]:
    """List a selected same-tenant staff user's sessions in a date range."""
    target_user = _resolve_work_session_target_user(current_user, user_id, session)
    try:
        fd = datetime.strptime(from_date, "%Y-%m-%d").date()
        td = datetime.strptime(to_date, "%Y-%m-%d").date()
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid date format; use YYYY-MM-DD")
    if fd > td:
        raise HTTPException(status_code=400, detail="from_date must be <= to_date")
    start_utc = datetime.combine(fd, time.min, tzinfo=timezone.utc)
    end_exclusive = datetime.combine(td + timedelta(days=1), time.min, tzinfo=timezone.utc)
    rows = session.exec(
        select(models.WorkSession)
        .where(models.WorkSession.user_id == target_user.id)
        .where(models.WorkSession.started_at >= start_utc)
        .where(models.WorkSession.started_at < end_exclusive)
        .order_by(models.WorkSession.started_at.desc())
    ).all()
    name = _work_session_user_name(target_user)
    return [serialize_work_session(r, name, session=session) for r in rows]


def _attendance_range_bounds(tenant: models.Tenant, from_date: date, to_date: date) -> tuple[datetime, datetime]:
    if from_date > to_date:
        raise HTTPException(status_code=400, detail="from_date must be <= to_date")
    if (to_date - from_date).days > 366:
        raise HTTPException(status_code=400, detail="Attendance range cannot exceed 367 days")
    tz = _tenant_timezone(tenant)
    local_start = datetime.combine(from_date, time.min, tzinfo=tz)
    local_end = datetime.combine(to_date + timedelta(days=1), time.min, tzinfo=tz)
    return local_start.astimezone(timezone.utc), local_end.astimezone(timezone.utc)


def _attendance_pay_summary(
    session: Session,
    tenant: models.Tenant,
    from_date: date,
    to_date: date,
    *,
    user_id: int | None = None,
    include_payroll: bool = False,
) -> list[dict]:
    start_utc, end_utc = _attendance_range_bounds(tenant, from_date, to_date)
    query = (
        select(models.WorkSession)
        .where(models.WorkSession.tenant_id == tenant.id)
        .where(models.WorkSession.started_at >= start_utc)
        .where(models.WorkSession.started_at < end_utc)
    )
    if user_id is not None:
        query = query.where(models.WorkSession.user_id == user_id)
    work_sessions = session.exec(query.order_by(models.WorkSession.started_at)).all()
    user_ids = {row.user_id for row in work_sessions}
    if user_id is not None:
        user_ids.add(user_id)
    users = {
        user.id: user
        for user in session.exec(
            select(models.User).where(
                models.User.tenant_id == tenant.id,
                models.User.id.in_(user_ids),
            )
        ).all()
    } if user_ids else {}
    if user_id is None:
        payroll_roles = {models.UserRole.owner, models.UserRole.admin}
        users = {uid: user for uid, user in users.items() if user.role not in payroll_roles}
    grouped: dict[int, dict] = {}
    for row in work_sessions:
        user = users.get(row.user_id)
        if not user:
            continue
        item = grouped.setdefault(
            row.user_id,
            {
                "user_id": row.user_id,
                "user_name": _work_session_user_name(user),
                "employee_number": user.employee_number,
                "job_title": user.job_title,
                "completed_sessions": 0,
                "open_sessions": 0,
                "worked_minutes": 0,
                "missing_clock_in_photos": 0,
                "missing_clock_out_photos": 0,
            },
        )
        if include_payroll:
            item.setdefault("hourly_rate_cents", int(user.hourly_rate_cents or 0))
            item.setdefault("estimated_pay_cents", 0)
        if row.ended_at is None:
            item["open_sessions"] += 1
            continue
        minutes = work_session_net_duration_minutes(row, session) or 0
        item["completed_sessions"] += 1
        item["worked_minutes"] += minutes
        if include_payroll:
            item["estimated_pay_cents"] += (
                minutes * item["hourly_rate_cents"] + 30
            ) // 60
        proof_types = {
            proof.proof_type
            for proof in session.exec(
                select(models.WorkSessionPhoto).where(models.WorkSessionPhoto.work_session_id == row.id)
            ).all()
        }
        item["missing_clock_in_photos"] += int("clock_in" not in proof_types)
        item["missing_clock_out_photos"] += int("clock_out" not in proof_types)
    if user_id is not None and user_id in users and user_id not in grouped:
        user = users[user_id]
        grouped[user_id] = {
            "user_id": user.id,
            "user_name": _work_session_user_name(user),
            "employee_number": user.employee_number,
            "job_title": user.job_title,
            "completed_sessions": 0,
            "open_sessions": 0,
            "worked_minutes": 0,
            "missing_clock_in_photos": 0,
            "missing_clock_out_photos": 0,
        }
        if include_payroll:
            grouped[user_id]["hourly_rate_cents"] = int(user.hourly_rate_cents or 0)
            grouped[user_id]["estimated_pay_cents"] = 0
    return sorted(grouped.values(), key=lambda item: (item["user_name"].lower(), item["user_id"]))


@app.get("/users/me/attendance-summary")
def get_my_attendance_summary(
    current_user: Annotated[models.User, Depends(security.get_current_user)],
    session: Session = Depends(get_session),
    from_date: date = Query(...),
    to_date: date = Query(...),
) -> dict:
    _require_tenant_staff_for_work_session(current_user)
    tenant = session.get(models.Tenant, current_user.tenant_id)
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")
    rows = _attendance_pay_summary(
        session,
        tenant,
        from_date,
        to_date,
        user_id=current_user.id,
        include_payroll=False,
    )
    return rows[0]


@app.get("/reports/attendance-pay-summary")
def get_attendance_pay_summary(
    current_user: Annotated[
        models.User,
        Depends(require_permission(Permission.REPORT_READ, Permission.PAYROLL_SUMMARY_READ)),
    ],
    session: Session = Depends(get_session),
    from_date: date = Query(...),
    to_date: date = Query(...),
    user_id: int | None = Query(default=None),
) -> list[dict]:
    if current_user.tenant_id is None:
        raise HTTPException(status_code=403, detail="Tenant required")
    tenant = session.get(models.Tenant, current_user.tenant_id)
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")
    if user_id is not None:
        _resolve_work_session_target_user(current_user, user_id, session)
    return _attendance_pay_summary(
        session,
        tenant,
        from_date,
        to_date,
        user_id=user_id,
        include_payroll=True,
    )


def _work_session_photo_response(
    session: Session,
    ws: models.WorkSession,
    proof_type: str,
) -> Response:
    if proof_type not in {"clock_in", "clock_out"}:
        raise HTTPException(status_code=404, detail="Attendance photo not found")
    photo = session.exec(
        select(models.WorkSessionPhoto).where(
            models.WorkSessionPhoto.work_session_id == ws.id,
            models.WorkSessionPhoto.proof_type == proof_type,
        )
    ).first()
    if not photo:
        raise HTTPException(status_code=404, detail="Attendance photo not found")
    return Response(
        content=photo.image_data,
        media_type=photo.content_type,
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )


@app.get("/users/me/work-sessions/{work_session_id}/photo/{proof_type}")
def get_my_work_session_photo(
    work_session_id: int,
    proof_type: str,
    current_user: Annotated[models.User, Depends(security.get_current_user)],
    session: Session = Depends(get_session),
) -> Response:
    ws = session.get(models.WorkSession, work_session_id)
    if not ws or ws.user_id != current_user.id or ws.tenant_id != current_user.tenant_id:
        raise HTTPException(status_code=404, detail="Attendance record not found")
    return _work_session_photo_response(session, ws, proof_type)


@app.get("/users/{user_id}/work-sessions/{work_session_id}/photo/{proof_type}")
def get_user_work_session_photo(
    user_id: int,
    work_session_id: int,
    proof_type: str,
    current_user: Annotated[models.User, Depends(require_permission(Permission.REPORT_READ))],
    session: Session = Depends(get_session),
) -> Response:
    target = _resolve_work_session_target_user(current_user, user_id, session)
    ws = session.get(models.WorkSession, work_session_id)
    if not ws or ws.user_id != target.id or ws.tenant_id != target.tenant_id:
        raise HTTPException(status_code=404, detail="Attendance record not found")
    return _work_session_photo_response(session, ws, proof_type)


# ============ USER MANAGEMENT ============


@app.get("/users")
def list_users(
    current_user: Annotated[
        models.User,
        Depends(require_permission(Permission.USER_READ, Permission.PAYROLL_RATE_READ)),
    ],
    session: Session = Depends(get_session),
) -> list[models.PayrollUserResponse]:
    """List all users in the tenant."""
    users = session.exec(
        select(models.User).where(models.User.tenant_id == current_user.tenant_id)
    ).all()
    return [
        models.PayrollUserResponse(**_payroll_staff_profile_dict(u))
        for u in users
    ]


@app.post("/users")
def create_user(
    user_data: models.UserCreate,
    current_user: Annotated[
        models.User,
        Depends(require_permission(Permission.USER_CREATE, Permission.PAYROLL_RATE_WRITE)),
    ],
    session: Session = Depends(get_session),
) -> models.PayrollUserResponse:
    """Create a new user in the tenant."""
    from .permissions import can_manage_user
    
    # Check if current user can create users with the specified role
    if not can_manage_user(current_user, user_data.role):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Cannot create user with role '{user_data.role.value}'"
        )
    
    try:
        norm_email = normalize_email_address(user_data.email)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid email address",
        )

    # Check if email already exists
    existing = session.exec(
        select(models.User).where(models.User.email == norm_email)
    ).first()
    if existing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Email already registered"
        )
    
    # Create the user
    new_user = models.User(
        email=norm_email,
        hashed_password=security.get_password_hash(user_data.password),
        full_name=user_data.full_name,
        role=user_data.role,
        tenant_id=current_user.tenant_id,
        job_title=(user_data.job_title or "").strip() or None,
        phone=(user_data.phone or "").strip() or None,
        hourly_rate_cents=user_data.hourly_rate_cents,
        employment_start_date=user_data.employment_start_date,
        profile_completed_at=(
            datetime.now(timezone.utc)
            if (user_data.full_name or "").strip() and (user_data.job_title or "").strip()
            else None
        ),
    )
    session.add(new_user)
    session.commit()
    session.refresh(new_user)
    
    return models.PayrollUserResponse(**_payroll_staff_profile_dict(new_user))


@app.put("/users/{user_id}")
def update_user(
    user_id: int,
    user_data: models.UserUpdate,
    current_user: Annotated[
        models.User,
        Depends(require_permission(Permission.USER_UPDATE, Permission.PAYROLL_RATE_READ)),
    ],
    session: Session = Depends(get_session),
    lang: str = Depends(_get_requested_language),
) -> models.PayrollUserResponse:
    """Update a user's details."""
    from .permissions import can_modify_user, can_manage_user
    
    # Get the target user
    target_user = session.exec(
        select(models.User).where(
            models.User.id == user_id,
            models.User.tenant_id == current_user.tenant_id
        )
    ).first()
    
    if not target_user:
        raise HTTPException(status_code=404, detail="User not found")
    
    # Check if current user can modify this user
    if not can_modify_user(current_user, target_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cannot modify this user"
        )
    
    # Check if trying to change role
    if user_data.role is not None and user_data.role != target_user.role:
        # Verify can assign this role
        if not can_manage_user(current_user, user_data.role):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Cannot assign role '{user_data.role.value}'"
            )
        
        # Prevent owner from demoting themselves
        if current_user.id == target_user.id and current_user.role == models.UserRole.owner:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot demote yourself from owner role"
            )
        
        target_user.role = user_data.role
    
    # Update other fields
    if user_data.email is not None:
        try:
            norm_email = normalize_email_address(user_data.email)
        except ValueError:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid email address",
            )
        # Check if email is already taken
        existing = session.exec(
            select(models.User).where(
                models.User.email == norm_email,
                models.User.id != user_id
            )
        ).first()
        if existing:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Email already in use"
            )
        target_user.email = norm_email
    
    if user_data.full_name is not None:
        target_user.full_name = user_data.full_name
    if user_data.job_title is not None:
        target_user.job_title = user_data.job_title.strip() or None
    if user_data.phone is not None:
        target_user.phone = user_data.phone.strip() or None
    if user_data.hourly_rate_cents is not None:
        if not has_permission(current_user, Permission.PAYROLL_RATE_WRITE):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Administrator access is required to change hourly rates",
            )
        target_user.hourly_rate_cents = user_data.hourly_rate_cents
    if user_data.employment_start_date is not None:
        target_user.employment_start_date = user_data.employment_start_date

    new_password = (
        user_data.password.strip() if user_data.password is not None else None
    )
    if new_password:
        actor_pw = (
            (user_data.actor_current_password or "").strip()
            if user_data.actor_current_password is not None
            else ""
        )
        if not actor_pw:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=api_error_payload("actor_current_password_required", lang),
            )
        if not security.verify_password(actor_pw, current_user.hashed_password):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=api_error_payload("incorrect_actor_password", lang),
            )
        target_user.hashed_password = security.get_password_hash(new_password)
        # Increment token version to invalidate existing tokens
        target_user.token_version += 1
    
    session.add(target_user)
    session.commit()
    session.refresh(target_user)
    
    return models.PayrollUserResponse(**_payroll_staff_profile_dict(target_user))


@app.delete("/users/{user_id}")
def delete_user(
    user_id: int,
    current_user: Annotated[models.User, Depends(require_permission(Permission.USER_DELETE))],
    session: Session = Depends(get_session),
) -> dict:
    """Delete a user (owner only)."""
    # Get the target user
    target_user = session.exec(
        select(models.User).where(
            models.User.id == user_id,
            models.User.tenant_id == current_user.tenant_id
        )
    ).first()
    
    if not target_user:
        raise HTTPException(status_code=404, detail="User not found")
    
    # Cannot delete yourself
    if target_user.id == current_user.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot delete yourself"
        )
    
    # Cannot delete another owner
    if target_user.role == models.UserRole.owner:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot delete an owner"
        )
    
    session.delete(target_user)
    session.commit()
    
    return {"message": "User deleted successfully"}


# ============ TRANSLATIONS ============


@app.get("/i18n/{entity_type}/{entity_id}")
def get_translations_for_entity(
    entity_type: str,
    entity_id: int,
    current_user: Annotated[models.User, Depends(require_permission(Permission.TRANSLATION_READ))],
    session: Session = Depends(get_session),
) -> dict:
    """Get all translations for a specific entity."""
    # Validate entity type and ensure user has access
    allowed_types = ["tenant", "product", "tenant_product", "product_catalog"]
    if entity_type not in allowed_types:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid entity type. Allowed: {', '.join(allowed_types)}",
        )

    # Check tenant ownership for tenant-scoped entities
    if entity_type in ["tenant", "product", "tenant_product"]:
        # For tenant entity, entity_id should match current tenant
        if entity_type == "tenant" and entity_id != current_user.tenant_id:
            raise HTTPException(status_code=403, detail="Access denied")
        # For products, check tenant ownership
        elif entity_type == "product":
            product = session.exec(
                select(models.Product).where(models.Product.id == entity_id)
            ).first()
            if not product or product.tenant_id != current_user.tenant_id:
                raise HTTPException(status_code=404, detail="Product not found")
        elif entity_type == "tenant_product":
            tp = session.exec(
                select(models.TenantProduct).where(models.TenantProduct.id == entity_id)
            ).first()
            if not tp or tp.tenant_id != current_user.tenant_id:
                raise HTTPException(status_code=404, detail="Product not found")

    # Get all translations for this entity
    translations = TranslationService.get_all_translations_for_entity(
        session, current_user.tenant_id, entity_type, entity_id
    )

    return {
        "entity_type": entity_type,
        "entity_id": entity_id,
        "translations": translations,
    }


@app.put("/i18n/{entity_type}/{entity_id}")
def update_translations_for_entity(
    entity_type: str,
    entity_id: int,
    translations: Dict[str, Dict[str, str]],  # {field: {lang: text}}
    current_user: Annotated[models.User, Depends(require_permission(Permission.TRANSLATION_WRITE))],
    session: Session = Depends(get_session),
) -> dict:
    """Update translations for a specific entity."""
    # Validate entity type
    allowed_types = ["tenant", "product", "tenant_product", "product_catalog"]
    if entity_type not in allowed_types:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid entity type. Allowed: {', '.join(allowed_types)}",
        )

    # Check tenant ownership for tenant-scoped entities
    if entity_type in ["tenant", "product", "tenant_product"]:
        if entity_type == "tenant" and entity_id != current_user.tenant_id:
            raise HTTPException(status_code=403, detail="Access denied")
        elif entity_type == "product":
            product = session.exec(
                select(models.Product).where(models.Product.id == entity_id)
            ).first()
            if not product or product.tenant_id != current_user.tenant_id:
                raise HTTPException(status_code=404, detail="Product not found")
        elif entity_type == "tenant_product":
            tp = session.exec(
                select(models.TenantProduct).where(models.TenantProduct.id == entity_id)
            ).first()
            if not tp or tp.tenant_id != current_user.tenant_id:
                raise HTTPException(status_code=404, detail="Product not found")

    # Update translations
    updated_fields = []
    for field, lang_translations in translations.items():
        for lang, text in lang_translations.items():
            # Skip empty strings (use None to delete)
            if text.strip() == "":
                continue

            TranslationService.set_translation(
                session,
                current_user.tenant_id,
                entity_type,
                entity_id,
                field,
                lang,
                text.strip(),
            )
            updated_fields.append(f"{field}.{lang}")

    session.commit()
    return {
        "message": f"Updated {len(updated_fields)} translations",
        "updated": updated_fields,
    }


# ============ TENANT SETTINGS ============


@app.get("/tenant/settings")
@limiter.limit(
    f"{getattr(settings, 'rate_limit_admin_per_minute', 30)}/minute",
    key_func=_rate_limit_key_user,
)
def get_tenant_settings(
    request: Request,
    response: Response,
    current_user: Annotated[models.User, Depends(require_permission(Permission.SETTINGS_READ))],
    session: Session = Depends(get_session),
) -> dict:
    """Get tenant/business profile settings."""
    tenant = session.exec(
        select(models.Tenant).where(models.Tenant.id == current_user.tenant_id)
    ).first()

    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")

    # Get logo file size if exists
    logo_size = None
    if tenant.logo_filename:
        logo_path = (
            UPLOADS_DIR / str(current_user.tenant_id) / "logo" / tenant.logo_filename
        )
        logo_size = get_file_size(logo_path)

    # Convert tenant to dict and add file size (ensure id is present for client logo URL)
    # Exclude relationship to avoid serialization issues (users list)
    tenant_dict = tenant.model_dump(exclude={"users"})
    tenant_dict["id"] = tenant.id
    tenant_dict["logo_size_bytes"] = logo_size
    tenant_dict["logo_size_formatted"] = format_file_size(logo_size)

    # Don't expose full secret key - only show last 4 characters for verification
    if tenant_dict.get("fiscal_aeat_api_secret"):
        sk = tenant_dict["fiscal_aeat_api_secret"]
        tenant_dict["fiscal_aeat_api_secret"] = (
            f"{sk[:7]}...{sk[-4:]}" if len(sk) > 11 else "***"
        )

    # Don't expose SMTP password; indicate if configured
    if tenant_dict.get("smtp_password"):
        tenant_dict["smtp_password"] = "********"
    _mask_tenant_secret_fields(tenant_dict)

    apply_tenant_currency_api_dict(tenant_dict)
    tenant_dict["ui_modules"] = resolve_tenant_ui_modules(tenant.ui_modules)

    tenant_dict.pop("clock_qr_token_hash", None)
    tenant_dict.pop("clock_qr_token_encrypted", None)
    tenant_dict["clock_qr_active"] = bool(tenant.clock_qr_token_hash)
    tenant_dict["clock_qr_downloadable"] = bool(
        tenant.clock_qr_token_hash and (tenant.clock_qr_token_encrypted or "").strip()
    )

    return tenant_dict


@app.get("/tenant/service-settings")
@limiter.limit(
    f"{getattr(settings, 'rate_limit_admin_per_minute', 30)}/minute",
    key_func=_rate_limit_key_user,
)
def get_tenant_service_settings(
    request: Request,
    response: Response,
    current_user: Annotated[models.User, Depends(require_permission(Permission.ORDER_READ))],
    session: Session = Depends(get_session),
) -> dict:
    """Get safe tenant settings required by staff service screens.

    Cashiers/waiters need operational display settings such as currency and enabled
    staff modules, but they must not receive admin/business settings or provider
    secrets from /tenant/settings.
    """
    tenant = session.exec(
        select(models.Tenant).where(models.Tenant.id == current_user.tenant_id)
    ).first()

    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")

    default_tax = session.get(models.Tax, tenant.default_tax_id) if tenant.default_tax_id else None
    tenant_dict = {
        "id": tenant.id,
        "name": tenant.name,
        "is_demo": bool(tenant.is_demo),
        "currency": tenant.currency,
        "currency_code": tenant.currency_code,
        "default_language": tenant.default_language,
        "timezone": tenant.timezone,
        "service_charge_percent": int(tenant.service_charge_percent or 0),
        "prices_include_tax": bool(tenant.prices_include_tax),
        "default_tax_rate_percent": (
            int(default_tax.rate_percent) if default_tax else 0
        ),
        "customer_online_payment_enabled": bool(tenant.customer_online_payment_enabled),
        **_lunch_service_settings(tenant),
        "tenant_hitpay_configured": bool(_tenant_hitpay_api_key(tenant)),
        "payment_before_prep": _paid_first_enabled(tenant),
        "ui_modules": resolve_tenant_ui_modules(tenant.ui_modules),
    }
    apply_tenant_currency_api_dict(tenant_dict)
    return tenant_dict


class ServiceToggle(_BaseModel):
    enabled: bool


def _lunch_service_settings(tenant: models.Tenant) -> dict:
    now = datetime.now(timezone.utc)
    mode = lunch_mode(tenant)
    return {
        "lunch_specials_enabled": None if mode is None else mode != "force_dinner",
        "lunch_mode": mode,
        "lunch_active": lunch_active(mode, now),
        "lunch_stir_fry_enabled": tenant.lunch_stir_fry_day == singapore_day(now) if is_morinaga(tenant) else None,
    }


class LunchModeUpdate(_BaseModel, extra="forbid"):
    mode: LunchMode


class LunchStirFryUpdate(_BaseModel, extra="forbid"):
    stir_fry: bool = Field(strict=True)


class LegacyLunchToggle(ServiceToggle, extra="forbid"):
    """Older tablets send only enabled: true for auto, false for dinner."""


@app.put("/tenant/service-settings/lunch-specials")
@limiter.limit(
    f"{getattr(settings, 'rate_limit_admin_per_minute', 30)}/minute",
    key_func=_rate_limit_key_user,
)
def update_lunch_specials(
    request: Request,
    response: Response,
    setting: LunchModeUpdate | LegacyLunchToggle | LunchStirFryUpdate,
    current_user: Annotated[models.User, Depends(require_permission(Permission.ORDER_MARK_PAID))],
    session: Session = Depends(get_session),
) -> dict:
    tenant = session.get(models.Tenant, current_user.tenant_id)
    if lunch_setting(tenant) is None:
        raise HTTPException(status_code=403, detail="Lunch specials are not available")
    if isinstance(setting, LunchStirFryUpdate):
        if not is_morinaga(tenant):
            raise HTTPException(status_code=403, detail="Lunch stir fry is not available")
        tenant.lunch_stir_fry_day = singapore_day(datetime.now(timezone.utc)) if setting.stir_fry else None
    else:
        mode = setting.mode if isinstance(setting, LunchModeUpdate) else (
            "auto" if setting.enabled else "force_dinner"
        )
        tenant.lunch_specials_enabled = mode != "force_dinner"
        tenant.force_lunch = mode == "force_lunch"
        tenant.lunch_override_until = None
    session.commit()
    publish_service_setting(tenant.id, session, "lunch_specials_changed", tenant.lunch_specials_enabled)
    if isinstance(setting, LegacyLunchToggle):
        return {"lunch_specials_enabled": setting.enabled}
    return _lunch_service_settings(tenant)


@app.put("/tenant/service-settings/customer-online-payment")
@limiter.limit(
    f"{getattr(settings, 'rate_limit_admin_per_minute', 30)}/minute",
    key_func=_rate_limit_key_user,
)
def update_customer_online_payment_setting(
    request: Request,
    response: Response,
    setting: ServiceToggle,
    current_user: Annotated[
        models.User,
        Depends(require_permission(Permission.ORDER_MARK_PAID)),
    ],
    session: Session = Depends(get_session),
) -> dict:
    """Allow cashier-capable staff to control customer QR self-payment."""
    tenant = session.get(models.Tenant, current_user.tenant_id)
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")

    tenant.customer_online_payment_enabled = setting.enabled
    session.add(tenant)
    session.commit()
    publish_service_setting(tenant.id, session, "customer_online_payment_changed", setting.enabled)
    return {
        "customer_online_payment_enabled": bool(tenant.customer_online_payment_enabled),
        "tenant_hitpay_configured": bool(_tenant_hitpay_api_key(tenant)),
    }


@app.put("/tenant/settings")
@limiter.limit(
    f"{getattr(settings, 'rate_limit_admin_per_minute', 30)}/minute",
    key_func=_rate_limit_key_user,
)
def update_tenant_settings(
    request: Request,
    response: Response,
    tenant_update: models.TenantUpdate,
    current_user: Annotated[models.User, Depends(require_permission(Permission.SETTINGS_UPDATE))],
    session: Session = Depends(get_session),
) -> dict:
    """Update tenant/business profile settings."""
    tenant = session.exec(
        select(models.Tenant).where(models.Tenant.id == current_user.tenant_id)
    ).first()

    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")

    # Update fields if provided (convert empty strings to None)
    if tenant_update.name is not None:
        tenant.name = (
            tenant_update.name.strip()
            if isinstance(tenant_update.name, str)
            else tenant_update.name
        )
    if tenant_update.business_type is not None:
        tenant.business_type = (
            tenant_update.business_type if tenant_update.business_type else None
        )
    if tenant_update.description is not None:
        tenant.description = (
            tenant_update.description.strip() if tenant_update.description else None
        )
    if tenant_update.phone is not None:
        tenant.phone = tenant_update.phone.strip() if tenant_update.phone else None
    if tenant_update.whatsapp is not None:
        tenant.whatsapp = (
            tenant_update.whatsapp.strip() if tenant_update.whatsapp else None
        )
    if tenant_update.email is not None:
        tenant.email = tenant_update.email.strip() if tenant_update.email else None
    if tenant_update.address is not None:
        tenant.address = (
            tenant_update.address.strip() if tenant_update.address else None
        )
    if tenant_update.website is not None:
        tenant.website = (
            tenant_update.website.strip() if tenant_update.website else None
        )
    if tenant_update.tax_id is not None:
        tenant.tax_id = (
            tenant_update.tax_id.strip() if tenant_update.tax_id else None
        )
    if tenant_update.cif is not None:
        tenant.cif = (
            tenant_update.cif.strip() if tenant_update.cif else None
        )
    if tenant_update.ccc is not None:
        tenant.ccc = (
            tenant_update.ccc.strip() if tenant_update.ccc else None
        )
    if tenant_update.opening_hours is not None:
        tenant.opening_hours = (
            tenant_update.opening_hours.strip() if tenant_update.opening_hours else None
        )
    if tenant_update.immediate_payment_required is not None:
        tenant.immediate_payment_required = tenant_update.immediate_payment_required
    if tenant_update.default_tax_id is not None:
        # Validate tax belongs to tenant
        if tenant_update.default_tax_id:
            tax = session.get(models.Tax, tenant_update.default_tax_id)
            if not tax or tax.tenant_id != current_user.tenant_id:
                raise HTTPException(status_code=400, detail="Invalid default tax")
        tenant.default_tax_id = tenant_update.default_tax_id or None
    if tenant_update.service_charge_percent is not None:
        tenant.service_charge_percent = tenant_update.service_charge_percent
    if tenant_update.prices_include_tax is not None:
        tenant.prices_include_tax = tenant_update.prices_include_tax

    tenant.currency_code = "SGD"
    tenant.currency = sync_tenant_currency_symbol_from_code("SGD") or "$"

    if tenant_update.default_language is not None:
        lang = (
            tenant_update.default_language.strip()
            if isinstance(tenant_update.default_language, str)
            else None
        )
        tenant.default_language = lang or None

    if tenant_update.timezone is not None:
        tz_val = (
            tenant_update.timezone.strip()
            if isinstance(tenant_update.timezone, str)
            else None
        )
        if tz_val:
            try:
                ZoneInfo(tz_val)
            except (KeyError, ValueError):
                raise HTTPException(
                    status_code=400,
                    detail=f"Invalid timezone: {tz_val}. Use IANA format (e.g. America/Mazatlan)",
                )
            tenant.timezone = tz_val
        else:
            tenant.timezone = None

    if tenant_update.country_code is not None:
        cc_raw = (
            tenant_update.country_code.strip().upper()
            if isinstance(tenant_update.country_code, str)
            else None
        )
        if cc_raw:
            if len(cc_raw) != 2 or not cc_raw.isalpha():
                raise HTTPException(
                    status_code=400,
                    detail="country_code must be a 2-letter ISO 3166-1 code (e.g. ES, IN)",
                )
            tenant.country_code = cc_raw
        else:
            tenant.country_code = None

    if tenant_update.hitpay_api_key is not None:
        if (
            isinstance(tenant_update.hitpay_api_key, str)
            and tenant_update.hitpay_api_key.strip()
        ):
            tenant.hitpay_api_key = tenant_update.hitpay_api_key.strip()
        # Empty = don't change.
    if tenant_update.hitpay_webhook_salt is not None:
        if (
            isinstance(tenant_update.hitpay_webhook_salt, str)
            and tenant_update.hitpay_webhook_salt.strip()
        ):
            tenant.hitpay_webhook_salt = tenant_update.hitpay_webhook_salt.strip()
        # Empty = don't change.
    if tenant_update.hitpay_mode is not None:
        mode = (
            tenant_update.hitpay_mode.strip().lower()
            if isinstance(tenant_update.hitpay_mode, str)
            else ""
        )
        if tenant.is_demo and mode == "live":
            raise HTTPException(
                status_code=400,
                detail="Demo tenants must use HitPay sandbox mode",
            )
        if mode in ("sandbox", "live"):
            tenant.hitpay_mode = mode
        elif mode == "":
            tenant.hitpay_mode = "sandbox"
        else:
            raise HTTPException(status_code=400, detail="hitpay_mode must be sandbox or live")
    if tenant_update.customer_online_payment_enabled is not None:
        tenant.customer_online_payment_enabled = tenant_update.customer_online_payment_enabled

    if tenant_update.fiscal_mode is not None:
        fm = tenant_update.fiscal_mode.strip().lower() if isinstance(tenant_update.fiscal_mode, str) else ""
        if fm in ("off", "test", "live"):
            tenant.fiscal_mode = fm
        elif fm == "":
            tenant.fiscal_mode = "off"
        else:
            raise HTTPException(status_code=400, detail="fiscal_mode must be off, test, or live")
    if tenant_update.fiscal_invoice_series is not None:
        s = tenant_update.fiscal_invoice_series.strip() if isinstance(tenant_update.fiscal_invoice_series, str) else ""
        if s:
            if len(s) > 32:
                raise HTTPException(status_code=400, detail="fiscal_invoice_series too long")
            tenant.fiscal_invoice_series = s
        else:
            tenant.fiscal_invoice_series = "VF"
    if tenant_update.fiscal_aeat_api_secret is not None:
        if isinstance(tenant_update.fiscal_aeat_api_secret, str) and tenant_update.fiscal_aeat_api_secret.strip():
            tenant.fiscal_aeat_api_secret = tenant_update.fiscal_aeat_api_secret.strip()[:512]
        # Empty = keep existing

    # Per-tenant SMTP / email (optional; fallback to global config)
    if tenant_update.smtp_host is not None:
        tenant.smtp_host = (
            tenant_update.smtp_host.strip()
            if isinstance(tenant_update.smtp_host, str) and tenant_update.smtp_host.strip()
            else None
        )
    if tenant_update.smtp_port is not None:
        tenant.smtp_port = tenant_update.smtp_port if tenant_update.smtp_port > 0 else None
    if tenant_update.smtp_use_tls is not None:
        tenant.smtp_use_tls = tenant_update.smtp_use_tls
    if tenant_update.smtp_user is not None:
        tenant.smtp_user = (
            tenant_update.smtp_user.strip()
            if isinstance(tenant_update.smtp_user, str) and tenant_update.smtp_user.strip()
            else None
        )
    if tenant_update.smtp_password is not None and isinstance(tenant_update.smtp_password, str):
        # Only update if non-empty (empty = keep existing)
        if tenant_update.smtp_password.strip():
            tenant.smtp_password = tenant_update.smtp_password.strip()
    if tenant_update.email_from is not None:
        tenant.email_from = (
            tenant_update.email_from.strip()
            if isinstance(tenant_update.email_from, str) and tenant_update.email_from.strip()
            else None
        )
    if tenant_update.email_from_name is not None:
        tenant.email_from_name = (
            tenant_update.email_from_name.strip()
            if isinstance(tenant_update.email_from_name, str)
            and tenant_update.email_from_name.strip()
            else None
        )

    if tenant_update.reservation_confirmation_email_subject is not None:
        raw = tenant_update.reservation_confirmation_email_subject
        if isinstance(raw, str):
            s = raw.replace("\x00", "").strip()
            tenant.reservation_confirmation_email_subject = s[:MAX_SUBJECT_LEN] if s else None
        else:
            tenant.reservation_confirmation_email_subject = None
    if tenant_update.reservation_confirmation_email_body is not None:
        raw = tenant_update.reservation_confirmation_email_body
        if isinstance(raw, str):
            s = raw.replace("\x00", "").strip()
            tenant.reservation_confirmation_email_body = s[:MAX_BODY_LEN] if s else None
        else:
            tenant.reservation_confirmation_email_body = None

    if tenant_update.public_background_color is not None:
        val = (
            tenant_update.public_background_color.strip()
            if isinstance(tenant_update.public_background_color, str)
            else None
        )
        if val:
            if not val.startswith("#"):
                val = "#" + val
            if len(val) <= 20 and all(c in "0123456789abcdefABCDEF#" for c in val):
                tenant.public_background_color = val
            else:
                tenant.public_background_color = None
        else:
            tenant.public_background_color = None

    if tenant_update.public_google_review_url is not None:
        tenant.public_google_review_url = _normalize_public_http_url(
            tenant_update.public_google_review_url
        )
    if tenant_update.public_google_maps_url is not None:
        tenant.public_google_maps_url = _normalize_public_http_url(
            tenant_update.public_google_maps_url
        )
    if tenant_update.public_openstreetmap_url is not None:
        tenant.public_openstreetmap_url = _normalize_public_http_url(
            tenant_update.public_openstreetmap_url
        )
    if tenant_update.public_terms_of_service_url is not None:
        tenant.public_terms_of_service_url = _normalize_public_http_url(
            tenant_update.public_terms_of_service_url
        )
    if tenant_update.public_privacy_policy_url is not None:
        tenant.public_privacy_policy_url = _normalize_public_http_url(
            tenant_update.public_privacy_policy_url
        )

    # Reservation options (pre-payment, policies, reminders)
    if tenant_update.reservation_prepayment_cents is not None:
        v = tenant_update.reservation_prepayment_cents
        tenant.reservation_prepayment_cents = v if v >= 0 else None
    if tenant_update.reservation_prepayment_text is not None:
        tenant.reservation_prepayment_text = (
            tenant_update.reservation_prepayment_text.strip()
            if isinstance(tenant_update.reservation_prepayment_text, str)
            and tenant_update.reservation_prepayment_text.strip()
            else None
        )
    if tenant_update.reservation_cancellation_policy is not None:
        tenant.reservation_cancellation_policy = (
            tenant_update.reservation_cancellation_policy.strip()
            if isinstance(tenant_update.reservation_cancellation_policy, str)
            and tenant_update.reservation_cancellation_policy.strip()
            else None
        )
    if tenant_update.reservation_arrival_tolerance_minutes is not None:
        v = tenant_update.reservation_arrival_tolerance_minutes
        tenant.reservation_arrival_tolerance_minutes = v if v >= 0 else None
    if tenant_update.reservation_average_table_turn_minutes is not None:
        v = tenant_update.reservation_average_table_turn_minutes
        if v <= 0:
            tenant.reservation_average_table_turn_minutes = None
        elif v > 24 * 60:
            raise HTTPException(
                status_code=400,
                detail="reservation_average_table_turn_minutes must be between 1 and 1440",
            )
        else:
            tenant.reservation_average_table_turn_minutes = v
    if tenant_update.reservation_slot_minutes is not None:
        v = tenant_update.reservation_slot_minutes
        if v <= 0:
            tenant.reservation_slot_minutes = None
        elif v < 5 or v > 120:
            raise HTTPException(
                status_code=400,
                detail="reservation_slot_minutes must be between 5 and 120, or 0 to use default (15)",
            )
        else:
            tenant.reservation_slot_minutes = int(v)
    if tenant_update.reservation_max_guests_per_slot is not None:
        v = tenant_update.reservation_max_guests_per_slot
        if v is None or v <= 0:
            tenant.reservation_max_guests_per_slot = None
        elif v > 500:
            raise HTTPException(
                status_code=400,
                detail="reservation_max_guests_per_slot must be between 1 and 500, or 0 to clear",
            )
        else:
            tenant.reservation_max_guests_per_slot = int(v)
    if tenant_update.reservation_walk_in_tables_reserved is not None:
        w = tenant_update.reservation_walk_in_tables_reserved
        tenant.reservation_walk_in_tables_reserved = max(0, int(w))
    if tenant_update.reservation_dress_code is not None:
        tenant.reservation_dress_code = (
            tenant_update.reservation_dress_code.strip()
            if isinstance(tenant_update.reservation_dress_code, str)
            and tenant_update.reservation_dress_code.strip()
            else None
        )
    if tenant_update.reservation_reminder_24h_enabled is not None:
        tenant.reservation_reminder_24h_enabled = tenant_update.reservation_reminder_24h_enabled
    if tenant_update.reservation_reminder_2h_enabled is not None:
        tenant.reservation_reminder_2h_enabled = tenant_update.reservation_reminder_2h_enabled

    if tenant_update.tip_preset_percents is not None:
        tenant.tip_preset_percents = _tip_presets_from_request(
            tenant_update.tip_preset_percents
        )
    if tenant_update.tip_tax_rate_percent is not None:
        tenant.tip_tax_rate_percent = max(
            0, min(100, int(tenant_update.tip_tax_rate_percent))
        )
    if tenant_update.tip_entry_mode is not None:
        m = (tenant_update.tip_entry_mode or "preset").strip().lower()
        if m not in ("preset", "overpayment"):
            raise HTTPException(
                status_code=400,
                detail="tip_entry_mode must be preset or overpayment",
            )
        tenant.tip_entry_mode = m

    # Kitchen/Bar display timer thresholds (minutes)
    if tenant_update.kitchen_display_timer_yellow_minutes is not None:
        tenant.kitchen_display_timer_yellow_minutes = max(0, tenant_update.kitchen_display_timer_yellow_minutes)
    if tenant_update.kitchen_display_timer_orange_minutes is not None:
        tenant.kitchen_display_timer_orange_minutes = max(0, tenant_update.kitchen_display_timer_orange_minutes)
    if tenant_update.kitchen_display_timer_red_minutes is not None:
        tenant.kitchen_display_timer_red_minutes = max(0, tenant_update.kitchen_display_timer_red_minutes)

    if tenant_update.ui_modules is not None:
        if not isinstance(tenant_update.ui_modules, dict):
            raise HTTPException(status_code=400, detail="ui_modules must be an object")
        tenant.ui_modules = merge_tenant_ui_modules_patch(
            tenant.ui_modules, tenant_update.ui_modules
        )

    # Venue GPS (clock QR location verify, public order location checks, etc.)
    if tenant_update.latitude is not None:
        lat = float(tenant_update.latitude)
        if not math.isfinite(lat) or lat < -90.0 or lat > 90.0:
            raise HTTPException(
                status_code=400,
                detail="latitude must be a finite number between -90 and 90",
            )
        tenant.latitude = lat
    if tenant_update.longitude is not None:
        lon = float(tenant_update.longitude)
        if not math.isfinite(lon) or lon < -180.0 or lon > 180.0:
            raise HTTPException(
                status_code=400,
                detail="longitude must be a finite number between -180 and 180",
            )
        tenant.longitude = lon
    if tenant_update.location_radius_meters is not None:
        r = tenant_update.location_radius_meters
        if r < 0:
            raise HTTPException(
                status_code=400,
                detail="location_radius_meters must be non-negative",
            )
        tenant.location_radius_meters = int(r)
    if tenant_update.location_check_enabled is not None:
        tenant.location_check_enabled = tenant_update.location_check_enabled

    if tenant_update.clock_qr_location_verify is not None:
        tenant.clock_qr_location_verify = tenant_update.clock_qr_location_verify

    session.add(tenant)
    session.commit()
    session.refresh(tenant)

    # Get logo file size if exists
    logo_size = None
    if tenant.logo_filename:
        logo_path = (
            UPLOADS_DIR / str(current_user.tenant_id) / "logo" / tenant.logo_filename
        )
        logo_size = get_file_size(logo_path)

    # Convert tenant to dict and add file size (ensure id for client logo URL)
    # Exclude relationship to avoid serialization issues (users list)
    tenant_dict = tenant.model_dump(exclude={"users"})
    tenant_dict["id"] = tenant.id
    tenant_dict["logo_size_bytes"] = logo_size
    tenant_dict["logo_size_formatted"] = format_file_size(logo_size)

    # Don't expose full secret key - only show last 4 characters for verification
    if tenant_dict.get("fiscal_aeat_api_secret"):
        sk = tenant_dict["fiscal_aeat_api_secret"]
        tenant_dict["fiscal_aeat_api_secret"] = (
            f"{sk[:7]}...{sk[-4:]}" if len(sk) > 11 else "***"
        )

    # Don't expose SMTP password; indicate if configured
    if tenant_dict.get("smtp_password"):
        tenant_dict["smtp_password"] = "********"
    _mask_tenant_secret_fields(tenant_dict)

    apply_tenant_currency_api_dict(tenant_dict)
    tenant_dict["ui_modules"] = resolve_tenant_ui_modules(tenant.ui_modules)

    tenant_dict.pop("clock_qr_token_hash", None)
    tenant_dict.pop("clock_qr_token_encrypted", None)
    tenant_dict["clock_qr_active"] = bool(tenant.clock_qr_token_hash)
    tenant_dict["clock_qr_downloadable"] = bool(
        tenant.clock_qr_token_hash and (tenant.clock_qr_token_encrypted or "").strip()
    )

    return tenant_dict


@app.post("/tenant/settings/clock-qr/regenerate")
def regenerate_tenant_clock_qr(
    current_user: Annotated[models.User, Depends(require_permission(Permission.SETTINGS_UPDATE))],
    session: Session = Depends(get_session),
) -> dict:
    """Generate a new venue clock QR token (plain token returned once)."""
    tenant = session.exec(
        select(models.Tenant).where(models.Tenant.id == current_user.tenant_id)
    ).first()
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")
    token = generate_clock_qr_token()
    tenant.clock_qr_token_hash = hash_clock_qr_token(token)
    tenant.clock_qr_token_encrypted = encrypt_clock_qr_token_for_storage(token)
    session.add(tenant)
    session.commit()
    return {"token": token, "clock_qr_active": True, "clock_qr_downloadable": True}


@app.get("/tenant/settings/clock-qr/token")
@limiter.limit(
    f"{getattr(settings, 'rate_limit_admin_per_minute', 30)}/minute",
    key_func=_rate_limit_key_user,
)
def get_tenant_clock_qr_token(
    request: Request,
    response: Response,
    current_user: Annotated[models.User, Depends(require_permission(Permission.SETTINGS_UPDATE))],
    session: Session = Depends(get_session),
) -> dict:
    """Return the venue clock QR plain token for printing (decrypted server-side; requires settings update)."""
    tenant = session.exec(
        select(models.Tenant).where(models.Tenant.id == current_user.tenant_id)
    ).first()
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")
    if not tenant.clock_qr_token_hash:
        raise HTTPException(status_code=404, detail="clock_qr_not_active")
    plain = decrypt_clock_qr_token_from_storage(tenant.clock_qr_token_encrypted)
    if not plain or not clock_qr_tokens_equal(tenant.clock_qr_token_hash, plain):
        raise HTTPException(
            status_code=409,
            detail="clock_qr_regenerate_required",
        )
    return {"token": plain, "clock_qr_active": True, "clock_qr_downloadable": True}


@app.delete("/tenant/settings/clock-qr")
def disable_tenant_clock_qr(
    current_user: Annotated[models.User, Depends(require_permission(Permission.SETTINGS_UPDATE))],
    session: Session = Depends(get_session),
) -> dict:
    """Disable venue QR requirement for clock actions."""
    tenant = session.exec(
        select(models.Tenant).where(models.Tenant.id == current_user.tenant_id)
    ).first()
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")
    tenant.clock_qr_token_hash = None
    tenant.clock_qr_token_encrypted = None
    session.add(tenant)
    session.commit()
    return {"status": "ok", "clock_qr_active": False, "clock_qr_downloadable": False}


def _validate_weekly_opening_hours_json(raw: str | None, *, required: bool) -> str | None:
    if raw is None or not str(raw).strip():
        if required:
            raise HTTPException(status_code=400, detail="opening_hours JSON is required")
        return None
    s = str(raw).strip()
    try:
        obj = json.loads(s)
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="opening_hours must be valid JSON") from None
    if not isinstance(obj, dict):
        raise HTTPException(status_code=400, detail="opening_hours must be a JSON object")
    return s


@app.get("/tenant/opening-hours/schedule")
@limiter.limit(
    f"{getattr(settings, 'rate_limit_admin_per_minute', 30)}/minute",
    key_func=_rate_limit_key_user,
)
def list_opening_hours_schedule(
    request: Request,
    response: Response,
    current_user: Annotated[models.User, Depends(require_permission(Permission.SETTINGS_READ))],
    session: Session = Depends(get_session),
) -> dict:
    """List baseline schedules and date overrides for the tenant (planned opening hours)."""
    tid = current_user.tenant_id
    baselines = session.exec(
        select(models.OpeningHoursBaselineSchedule)
        .where(models.OpeningHoursBaselineSchedule.tenant_id == tid)
        .order_by(models.OpeningHoursBaselineSchedule.effective_from.asc())
    ).all()
    overrides = session.exec(
        select(models.OpeningHoursDateOverride)
        .where(models.OpeningHoursDateOverride.tenant_id == tid)
        .order_by(models.OpeningHoursDateOverride.date_from.asc(), models.OpeningHoursDateOverride.id.asc())
    ).all()
    return {
        "baselines": [
            {
                "id": b.id,
                "effective_from": b.effective_from.isoformat(),
                "opening_hours": b.opening_hours,
                "note": b.note,
                "created_at": b.created_at.isoformat() if b.created_at else None,
            }
            for b in baselines
            if b.id is not None
        ],
        "overrides": [
            {
                "id": o.id,
                "date_from": o.date_from.isoformat(),
                "date_to": o.date_to.isoformat(),
                "closed": o.closed,
                "opening_hours": o.opening_hours,
                "note": o.note,
                "created_at": o.created_at.isoformat() if o.created_at else None,
            }
            for o in overrides
            if o.id is not None
        ],
    }


@app.post("/tenant/opening-hours/baselines")
@limiter.limit(
    f"{getattr(settings, 'rate_limit_admin_per_minute', 30)}/minute",
    key_func=_rate_limit_key_user,
)
def create_opening_hours_baseline(
    request: Request,
    response: Response,
    body: models.OpeningHoursBaselineCreate,
    current_user: Annotated[models.User, Depends(require_permission(Permission.SETTINGS_UPDATE))],
    session: Session = Depends(get_session),
) -> dict:
    """Schedule a weekly opening-hours pattern from effective_from onward."""
    oh = _validate_weekly_opening_hours_json(body.opening_hours, required=True)
    row = models.OpeningHoursBaselineSchedule(
        tenant_id=current_user.tenant_id,
        effective_from=body.effective_from,
        opening_hours=oh or "",
        note=(body.note or "").strip() or None,
    )
    session.add(row)
    try:
        session.commit()
        session.refresh(row)
    except IntegrityError:
        session.rollback()
        raise HTTPException(
            status_code=409,
            detail="A baseline for this effective_from date already exists.",
        ) from None
    return {"id": row.id}


@app.delete("/tenant/opening-hours/baselines/{baseline_id}")
@limiter.limit(
    f"{getattr(settings, 'rate_limit_admin_per_minute', 30)}/minute",
    key_func=_rate_limit_key_user,
)
def delete_opening_hours_baseline(
    baseline_id: int,
    request: Request,
    response: Response,
    current_user: Annotated[models.User, Depends(require_permission(Permission.SETTINGS_UPDATE))],
    session: Session = Depends(get_session),
) -> dict:
    """Remove a planned baseline schedule row."""
    row = session.exec(
        select(models.OpeningHoursBaselineSchedule).where(
            models.OpeningHoursBaselineSchedule.id == baseline_id,
            models.OpeningHoursBaselineSchedule.tenant_id == current_user.tenant_id,
        )
    ).first()
    if not row:
        raise HTTPException(status_code=404, detail="Baseline not found")
    session.delete(row)
    session.commit()
    return {"status": "ok"}


@app.post("/tenant/opening-hours/overrides")
@limiter.limit(
    f"{getattr(settings, 'rate_limit_admin_per_minute', 30)}/minute",
    key_func=_rate_limit_key_user,
)
def create_opening_hours_override(
    request: Request,
    response: Response,
    body: models.OpeningHoursOverrideCreate,
    current_user: Annotated[models.User, Depends(require_permission(Permission.SETTINGS_UPDATE))],
    session: Session = Depends(get_session),
) -> dict:
    """Date-range override (closed or alternate weekly-style hours)."""
    if body.date_to < body.date_from:
        raise HTTPException(status_code=400, detail="date_to must be on or after date_from")
    oh: str | None = None
    if body.closed:
        if body.opening_hours is not None and str(body.opening_hours).strip():
            raise HTTPException(status_code=400, detail="closed overrides must not include opening_hours")
    else:
        oh = _validate_weekly_opening_hours_json(body.opening_hours, required=True)
    row = models.OpeningHoursDateOverride(
        tenant_id=current_user.tenant_id,
        date_from=body.date_from,
        date_to=body.date_to,
        closed=bool(body.closed),
        opening_hours=None if body.closed else oh,
        note=(body.note or "").strip() or None,
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return {"id": row.id}


@app.delete("/tenant/opening-hours/overrides/{override_id}")
@limiter.limit(
    f"{getattr(settings, 'rate_limit_admin_per_minute', 30)}/minute",
    key_func=_rate_limit_key_user,
)
def delete_opening_hours_override(
    override_id: int,
    request: Request,
    response: Response,
    current_user: Annotated[models.User, Depends(require_permission(Permission.SETTINGS_UPDATE))],
    session: Session = Depends(get_session),
) -> dict:
    """Remove a date-range override."""
    row = session.exec(
        select(models.OpeningHoursDateOverride).where(
            models.OpeningHoursDateOverride.id == override_id,
            models.OpeningHoursDateOverride.tenant_id == current_user.tenant_id,
        )
    ).first()
    if not row:
        raise HTTPException(status_code=404, detail="Override not found")
    session.delete(row)
    session.commit()
    return {"status": "ok"}


@app.get("/tenant/opening-hours/effective-preview")
@limiter.limit(
    f"{getattr(settings, 'rate_limit_admin_per_minute', 30)}/minute",
    key_func=_rate_limit_key_user,
)
def preview_opening_hours_effective(
    request: Request,
    response: Response,
    current_user: Annotated[models.User, Depends(require_permission(Permission.SETTINGS_READ))],
    session: Session = Depends(get_session),
    on_date: str = Query(..., description="Calendar date YYYY-MM-DD"),
) -> dict:
    """Weekly JSON effective for tenant settings preview on a calendar date."""
    tenant = session.exec(
        select(models.Tenant).where(models.Tenant.id == current_user.tenant_id)
    ).first()
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")
    try:
        d = _parse_reservation_date(on_date.strip())
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    preview = effective_weekly_json_preview(session, tenant, d)
    return {"date": d.isoformat(), "opening_hours": preview}


# Kitchen/Bar display timer settings (read/update by anyone with order access)
@app.get("/tenant/kitchen-display-settings")
def get_kitchen_display_settings(
    current_user: Annotated[models.User, Depends(require_permission(Permission.ORDER_READ))],
    session: Session = Depends(get_session),
) -> dict:
    """Get kitchen/bar display timer thresholds (minutes). Used for wait-time card colors."""
    tenant = session.exec(
        select(models.Tenant).where(models.Tenant.id == current_user.tenant_id)
    ).first()
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")
    return {
        "yellow_minutes": tenant.kitchen_display_timer_yellow_minutes if tenant.kitchen_display_timer_yellow_minutes is not None else 5,
        "orange_minutes": tenant.kitchen_display_timer_orange_minutes if tenant.kitchen_display_timer_orange_minutes is not None else 10,
        "red_minutes": tenant.kitchen_display_timer_red_minutes if tenant.kitchen_display_timer_red_minutes is not None else 15,
    }


@app.put("/tenant/kitchen-display-settings")
def update_kitchen_display_settings(
    body: dict,
    current_user: Annotated[models.User, Depends(require_permission(Permission.ORDER_READ))],
    session: Session = Depends(get_session),
) -> dict:
    """Update kitchen/bar display timer thresholds (minutes)."""
    tenant = session.exec(
        select(models.Tenant).where(models.Tenant.id == current_user.tenant_id)
    ).first()
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")
    yellow = body.get("yellow_minutes")
    orange = body.get("orange_minutes")
    red = body.get("red_minutes")
    if yellow is not None:
        tenant.kitchen_display_timer_yellow_minutes = max(0, int(yellow))
    if orange is not None:
        tenant.kitchen_display_timer_orange_minutes = max(0, int(orange))
    if red is not None:
        tenant.kitchen_display_timer_red_minutes = max(0, int(red))
    session.add(tenant)
    session.commit()
    session.refresh(tenant)
    return {
        "yellow_minutes": tenant.kitchen_display_timer_yellow_minutes or 5,
        "orange_minutes": tenant.kitchen_display_timer_orange_minutes or 10,
        "red_minutes": tenant.kitchen_display_timer_red_minutes or 15,
    }


# Kitchen / bar prep stations (KDS filtering, product mapping)
@app.get("/tenant/kitchen-stations")
def list_kitchen_stations(
    current_user: Annotated[models.User, Depends(require_permission(Permission.ORDER_READ))],
    session: Session = Depends(get_session),
) -> list[dict]:
    rows = session.exec(
        select(models.KitchenStation)
        .where(models.KitchenStation.tenant_id == current_user.tenant_id)
        .order_by(models.KitchenStation.sort_order, models.KitchenStation.id)
    ).all()
    return [
        {
            "id": r.id,
            "tenant_id": r.tenant_id,
            "name": r.name,
            "sort_order": r.sort_order,
            "display_route": r.display_route,
        }
        for r in rows
    ]


@app.get("/tenant/kitchen-station-defaults")
def get_kitchen_station_defaults(
    current_user: Annotated[models.User, Depends(require_permission(Permission.SETTINGS_READ))],
    session: Session = Depends(get_session),
) -> dict:
    tenant = session.get(models.Tenant, current_user.tenant_id)
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")
    return {
        "default_kitchen_station_id": tenant.default_kitchen_station_id,
        "default_bar_station_id": tenant.default_bar_station_id,
    }


@app.put("/tenant/kitchen-station-defaults")
def update_kitchen_station_defaults(
    body: models.KitchenStationDefaultsUpdate,
    current_user: Annotated[models.User, Depends(require_permission(Permission.SETTINGS_UPDATE))],
    session: Session = Depends(get_session),
) -> dict:
    tenant = session.get(models.Tenant, current_user.tenant_id)
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")
    data = body.model_dump(exclude_unset=True)
    if "default_kitchen_station_id" in data:
        val = data["default_kitchen_station_id"]
        if val:
            try:
                validate_kitchen_station_belongs(session, int(val), current_user.tenant_id)
            except ValueError:
                raise HTTPException(status_code=400, detail="Invalid default kitchen station")
        tenant.default_kitchen_station_id = val
    if "default_bar_station_id" in data:
        val = data["default_bar_station_id"]
        if val:
            try:
                validate_kitchen_station_belongs(session, int(val), current_user.tenant_id)
            except ValueError:
                raise HTTPException(status_code=400, detail="Invalid default bar station")
        tenant.default_bar_station_id = val
    session.add(tenant)
    session.commit()
    session.refresh(tenant)
    return {
        "default_kitchen_station_id": tenant.default_kitchen_station_id,
        "default_bar_station_id": tenant.default_bar_station_id,
    }


@app.post("/tenant/kitchen-stations")
def create_kitchen_station(
    body: models.KitchenStationCreate,
    current_user: Annotated[models.User, Depends(require_permission(Permission.SETTINGS_UPDATE))],
    session: Session = Depends(get_session),
) -> dict:
    try:
        route = normalize_display_route(body.display_route)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    row = models.KitchenStation(
        tenant_id=current_user.tenant_id,
        name=body.name.strip() or "Station",
        sort_order=int(body.sort_order),
        display_route=route,
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return {
        "id": row.id,
        "tenant_id": row.tenant_id,
        "name": row.name,
        "sort_order": row.sort_order,
        "display_route": row.display_route,
    }


@app.put("/tenant/kitchen-stations/{station_id}")
def update_kitchen_station(
    station_id: int,
    body: models.KitchenStationUpdate,
    current_user: Annotated[models.User, Depends(require_permission(Permission.SETTINGS_UPDATE))],
    session: Session = Depends(get_session),
) -> dict:
    row = session.exec(
        select(models.KitchenStation).where(
            models.KitchenStation.id == station_id,
            models.KitchenStation.tenant_id == current_user.tenant_id,
        )
    ).first()
    if not row:
        raise HTTPException(status_code=404, detail="Station not found")
    if body.name is not None:
        row.name = body.name.strip() or row.name
    if body.sort_order is not None:
        row.sort_order = int(body.sort_order)
    if body.display_route is not None:
        try:
            row.display_route = normalize_display_route(body.display_route)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
    session.add(row)
    session.commit()
    session.refresh(row)
    return {
        "id": row.id,
        "tenant_id": row.tenant_id,
        "name": row.name,
        "sort_order": row.sort_order,
        "display_route": row.display_route,
    }


@app.delete("/tenant/kitchen-stations/{station_id}")
def delete_kitchen_station(
    station_id: int,
    current_user: Annotated[models.User, Depends(require_permission(Permission.SETTINGS_UPDATE))],
    session: Session = Depends(get_session),
) -> dict:
    row = session.exec(
        select(models.KitchenStation).where(
            models.KitchenStation.id == station_id,
            models.KitchenStation.tenant_id == current_user.tenant_id,
        )
    ).first()
    if not row:
        raise HTTPException(status_code=404, detail="Station not found")
    tenant = session.get(models.Tenant, current_user.tenant_id)
    if tenant:
        if tenant.default_kitchen_station_id == station_id:
            tenant.default_kitchen_station_id = None
            session.add(tenant)
        if tenant.default_bar_station_id == station_id:
            tenant.default_bar_station_id = None
            session.add(tenant)
    for p in session.exec(
        select(models.Product).where(
            models.Product.tenant_id == current_user.tenant_id,
            models.Product.kitchen_station_id == station_id,
        )
    ).all():
        p.kitchen_station_id = None
        session.add(p)
    session.delete(row)
    session.commit()
    return {"status": "deleted", "id": station_id}


# ============ TAXES / GST ============


@app.get("/taxes")
@limiter.limit(
    f"{getattr(settings, 'rate_limit_admin_per_minute', 30)}/minute",
    key_func=_rate_limit_key_user,
)
def list_taxes(
    request: Request,
    response: Response,
    current_user: Annotated[models.User, Depends(require_permission(Permission.SETTINGS_READ))],
    session: Session = Depends(get_session),
    current_only: bool = Query(True, description="If true, only return taxes valid today"),
) -> list[dict]:
    """List taxes for the current tenant. Optionally filter to those valid today."""
    # Auto-seed default tax rates when a tenant has none yet.
    # This prevents Settings dropdowns from rendering as an empty list.
    has_any = session.exec(
        select(models.Tax.id).where(models.Tax.tenant_id == current_user.tenant_id).limit(1)
    ).first()
    if not has_any:
        from app.seeds.seed_default_taxes import seed_default_taxes

        seed_default_taxes(tenant_id=current_user.tenant_id, set_default=True)

    query = select(models.Tax).where(models.Tax.tenant_id == current_user.tenant_id)
    if current_only:
        today = date.today()
        query = query.where(models.Tax.valid_from <= today).where(
            (models.Tax.valid_to.is_(None)) | (models.Tax.valid_to >= today)
        )
    taxes = session.exec(query.order_by(models.Tax.valid_from.desc())).all()
    return [
        {
            "id": t.id,
            "tenant_id": t.tenant_id,
            "name": t.name,
            "rate_percent": t.rate_percent,
            "valid_from": t.valid_from.isoformat() if t.valid_from else None,
            "valid_to": t.valid_to.isoformat() if t.valid_to else None,
            "created_at": t.created_at.isoformat() if t.created_at else None,
        }
        for t in taxes
    ]


@app.post("/taxes")
@limiter.limit(
    f"{getattr(settings, 'rate_limit_admin_per_minute', 30)}/minute",
    key_func=_rate_limit_key_user,
)
def create_tax(
    request: Request,
    response: Response,
    data: models.TaxCreate,
    current_user: Annotated[models.User, Depends(require_permission(Permission.SETTINGS_UPDATE))],
    session: Session = Depends(get_session),
) -> dict:
    """Create a tax rate for the tenant."""
    if data.valid_to is not None and data.valid_from > data.valid_to:
        raise HTTPException(status_code=400, detail="valid_from must be before valid_to")
    tax = models.Tax(
        tenant_id=current_user.tenant_id,
        name=data.name,
        rate_percent=data.rate_percent,
        valid_from=data.valid_from,
        valid_to=data.valid_to,
    )
    session.add(tax)
    session.commit()
    session.refresh(tax)
    return {
        "id": tax.id,
        "tenant_id": tax.tenant_id,
        "name": tax.name,
        "rate_percent": tax.rate_percent,
        "valid_from": tax.valid_from.isoformat(),
        "valid_to": tax.valid_to.isoformat() if tax.valid_to else None,
        "created_at": tax.created_at.isoformat() if tax.created_at else None,
    }


@app.put("/taxes/{tax_id}")
@limiter.limit(
    f"{getattr(settings, 'rate_limit_admin_per_minute', 30)}/minute",
    key_func=_rate_limit_key_user,
)
def update_tax(
    request: Request,
    response: Response,
    tax_id: int,
    data: models.TaxUpdate,
    current_user: Annotated[models.User, Depends(require_permission(Permission.SETTINGS_UPDATE))],
    session: Session = Depends(get_session),
) -> dict:
    """Update a tax (e.g. set valid_to when rate changes)."""
    tax = session.exec(
        select(models.Tax).where(
            models.Tax.id == tax_id,
            models.Tax.tenant_id == current_user.tenant_id,
        )
    ).first()
    if not tax:
        raise HTTPException(status_code=404, detail="Tax not found")
    if data.name is not None:
        tax.name = data.name
    if data.rate_percent is not None:
        tax.rate_percent = data.rate_percent
    if data.valid_from is not None:
        tax.valid_from = data.valid_from
    if data.valid_to is not None:
        tax.valid_to = data.valid_to
    if tax.valid_to is not None and tax.valid_from > tax.valid_to:
        raise HTTPException(status_code=400, detail="valid_from must be before valid_to")
    session.add(tax)
    session.commit()
    session.refresh(tax)
    return {
        "id": tax.id,
        "tenant_id": tax.tenant_id,
        "name": tax.name,
        "rate_percent": tax.rate_percent,
        "valid_from": tax.valid_from.isoformat(),
        "valid_to": tax.valid_to.isoformat() if tax.valid_to else None,
        "created_at": tax.created_at.isoformat() if tax.created_at else None,
    }


@app.delete("/taxes/{tax_id}")
@limiter.limit(
    f"{getattr(settings, 'rate_limit_admin_per_minute', 30)}/minute",
    key_func=_rate_limit_key_user,
)
def delete_tax(
    request: Request,
    response: Response,
    tax_id: int,
    current_user: Annotated[models.User, Depends(require_permission(Permission.SETTINGS_UPDATE))],
    session: Session = Depends(get_session),
) -> dict:
    """Delete a tax. Fails if it is the tenant default or used by products."""
    tax = session.exec(
        select(models.Tax).where(
            models.Tax.id == tax_id,
            models.Tax.tenant_id == current_user.tenant_id,
        )
    ).first()
    if not tax:
        raise HTTPException(status_code=404, detail="Tax not found")
    tenant = session.get(models.Tenant, current_user.tenant_id)
    if tenant and getattr(tenant, "default_tax_id", None) == tax_id:
        raise HTTPException(
            status_code=400,
            detail="Cannot delete the default tax. Set another tax as default first.",
        )
    session.delete(tax)
    session.commit()
    return {"status": "deleted", "id": tax_id}


def _infer_content_type_from_filename(filename: str | None) -> str | None:
    """Infer image content type from file extension when client does not send Content-Type."""
    if not filename:
        return None
    ext = Path(filename).suffix.lower()
    mapping = {
        ".svg": "image/svg+xml",
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".webp": "image/webp",
        ".avif": "image/avif",
    }
    return mapping.get(ext)


def _resolve_raster_image_content_type(file: UploadFile, contents: bytes) -> str | None:
    """Resolve Content-Type when the client omits it or sends application/octet-stream (GitHub #40)."""
    ct = file.content_type
    if ct in ALLOWED_IMAGE_TYPES:
        return ct
    inferred = _infer_content_type_from_filename(file.filename)
    if inferred in ALLOWED_IMAGE_TYPES:
        return inferred
    try:
        image = Image.open(BytesIO(contents))
        fmt = (image.format or "").upper()
        pil_to_mime = {
            "JPEG": "image/jpeg",
            "PNG": "image/png",
            "WEBP": "image/webp",
            "AVIF": "image/avif",
        }
        return pil_to_mime.get(fmt)
    except Exception:
        return None


def _delete_product_image_on_disk(image_filename: str | None, tenant_id: int) -> None:
    """Remove prior image file; handles tenant-owned files and catalog paths under providers/ (GitHub #40)."""
    if not image_filename:
        return
    fn = image_filename.replace("\\", "/").strip("/")
    uploads_root = UPLOADS_DIR.resolve()
    try:
        if fn.startswith("providers/"):
            path = (UPLOADS_DIR / fn).resolve()
        else:
            safe_name = Path(fn).name
            path = (UPLOADS_DIR / str(tenant_id) / "products" / safe_name).resolve()
        if path.is_relative_to(uploads_root) and path.is_file():
            path.unlink()
    except (OSError, ValueError):
        pass


@app.post("/tenant/logo")
@limiter.limit(
    f"{getattr(settings, 'rate_limit_upload_per_hour', 10)}/hour",
    key_func=_rate_limit_key_user,
)
async def upload_tenant_logo(
    request: Request,
    response: Response,
    file: Annotated[UploadFile, File()],
    current_user: Annotated[models.User, Depends(require_permission(Permission.SETTINGS_UPDATE))],
    session: Session = Depends(get_session),
) -> dict:
    """Upload a logo for the tenant/business."""
    tenant = session.exec(
        select(models.Tenant).where(models.Tenant.id == current_user.tenant_id)
    ).first()

    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")

    # Validate content type. Launch hardening keeps tenant logos raster-only:
    # raw SVG uploads can carry active content when opened directly.
    # Some clients do not send Content-Type for multipart file; infer from filename.
    allowed_logo_types = ALLOWED_IMAGE_TYPES
    content_type = file.content_type or _infer_content_type_from_filename(file.filename)
    if content_type not in allowed_logo_types:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid file type. Allowed: {', '.join(sorted(allowed_logo_types))}",
        )

    # Read file and check size
    contents = await file.read()
    if len(contents) > MAX_IMAGE_SIZE:
        raise HTTPException(
            status_code=400,
            detail=f"File too large. Max size: {MAX_IMAGE_SIZE // (1024 * 1024)}MB",
        )

    # Optimize raster image locally.
    contents = optimize_image(contents, content_type)

    # Create tenant logo directory
    tenant_dir = UPLOADS_DIR / str(current_user.tenant_id) / "logo"
    tenant_dir.mkdir(parents=True, exist_ok=True)

    # Delete old logo if exists
    if tenant.logo_filename:
        old_path = tenant_dir / tenant.logo_filename
        if old_path.exists():
            old_path.unlink()

    # Generate unique filename
    ext = Path(file.filename or "logo.jpg").suffix.lower()
    if ext not in [".jpg", ".jpeg", ".png", ".webp", ".avif"]:
        ext = ".jpg"
    new_filename = f"{uuid4()}{ext}"

    # Save file
    file_path = tenant_dir / new_filename
    file_path.write_bytes(contents)

    # Update tenant
    tenant.logo_filename = new_filename
    session.add(tenant)
    session.commit()
    session.refresh(tenant)

    # Get file size for response (ensure id for client logo URL)
    # Exclude relationship to avoid serialization issues (users list)
    logo_size = get_file_size(file_path)
    tenant_dict = tenant.model_dump(exclude={"users"})
    tenant_dict["id"] = tenant.id
    tenant_dict["logo_size_bytes"] = logo_size
    tenant_dict["logo_size_formatted"] = format_file_size(logo_size)

    # Don't expose full secret key - only show last 4 characters for verification
    # Don't expose SMTP password; indicate if configured
    if tenant_dict.get("smtp_password"):
        tenant_dict["smtp_password"] = "********"
    _mask_tenant_secret_fields(tenant_dict)

    return tenant_dict


@app.delete("/tenant/logo")
@limiter.limit(
    f"{getattr(settings, 'rate_limit_admin_per_minute', 30)}/minute",
    key_func=_rate_limit_key_user,
)
def delete_tenant_logo(
    request: Request,
    current_user: Annotated[models.User, Depends(require_permission(Permission.SETTINGS_UPDATE))],
    session: Session = Depends(get_session),
) -> dict:
    """Remove the tenant logo image."""
    tenant = session.exec(
        select(models.Tenant).where(models.Tenant.id == current_user.tenant_id)
    ).first()

    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")

    if tenant.logo_filename:
        tenant_dir = UPLOADS_DIR / str(current_user.tenant_id) / "logo"
        path = tenant_dir / tenant.logo_filename
        if path.exists():
            path.unlink()
        tenant.logo_filename = None
        session.add(tenant)
        session.commit()
        session.refresh(tenant)

    tenant_dict = tenant.model_dump(mode="json", exclude={"users"})
    tenant_dict["id"] = tenant.id
    tenant_dict["logo_size_bytes"] = None
    tenant_dict["logo_size_formatted"] = format_file_size(None)

    if tenant_dict.get("smtp_password"):
        tenant_dict["smtp_password"] = "********"
    _mask_tenant_secret_fields(tenant_dict)
    return JSONResponse(content=tenant_dict)


@app.post("/tenant/header-background")
@limiter.limit(
    f"{getattr(settings, 'rate_limit_upload_per_hour', 10)}/hour",
    key_func=_rate_limit_key_user,
)
async def upload_tenant_header_background(
    request: Request,
    file: Annotated[UploadFile, File()],
    current_user: Annotated[models.User, Depends(require_permission(Permission.SETTINGS_UPDATE))],
    session: Session = Depends(get_session),
) -> dict:
    """Upload a header background image for public-facing pages (book, menu, reservation view)."""
    tenant = session.exec(
        select(models.Tenant).where(models.Tenant.id == current_user.tenant_id)
    ).first()

    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")

    content_type = file.content_type or _infer_content_type_from_filename(file.filename)
    if content_type not in ALLOWED_IMAGE_TYPES:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid file type. Allowed: {', '.join(sorted(ALLOWED_IMAGE_TYPES))}",
        )

    contents = await file.read()
    if len(contents) > MAX_IMAGE_SIZE:
        raise HTTPException(
            status_code=400,
            detail=f"File too large. Max size: {MAX_IMAGE_SIZE // (1024 * 1024)}MB",
        )

    contents = optimize_image(contents, content_type)

    tenant_dir = UPLOADS_DIR / str(current_user.tenant_id) / "header"
    tenant_dir.mkdir(parents=True, exist_ok=True)

    if tenant.header_background_filename:
        old_path = tenant_dir / tenant.header_background_filename
        if old_path.exists():
            old_path.unlink()

    ext = Path(file.filename or "header.jpg").suffix.lower()
    if ext not in [".jpg", ".jpeg", ".png", ".webp", ".avif"]:
        ext = ".jpg"
    new_filename = f"{uuid4()}{ext}"

    file_path = tenant_dir / new_filename
    file_path.write_bytes(contents)

    tenant.header_background_filename = new_filename
    session.add(tenant)
    session.commit()
    session.refresh(tenant)

    tenant_dict = tenant.model_dump(mode="json", exclude={"users"})
    tenant_dict["id"] = tenant.id
    if tenant_dict.get("smtp_password"):
        tenant_dict["smtp_password"] = "********"
    _mask_tenant_secret_fields(tenant_dict)
    return JSONResponse(content=tenant_dict)


@app.delete("/tenant/header-background")
@limiter.limit(
    f"{getattr(settings, 'rate_limit_admin_per_minute', 30)}/minute",
    key_func=_rate_limit_key_user,
)
def delete_tenant_header_background(
    request: Request,
    current_user: Annotated[models.User, Depends(require_permission(Permission.SETTINGS_UPDATE))],
    session: Session = Depends(get_session),
) -> dict:
    """Remove the tenant header background image."""
    tenant = session.exec(
        select(models.Tenant).where(models.Tenant.id == current_user.tenant_id)
    ).first()

    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")

    if tenant.header_background_filename:
        tenant_dir = UPLOADS_DIR / str(current_user.tenant_id) / "header"
        path = tenant_dir / tenant.header_background_filename
        if path.exists():
            path.unlink()
        tenant.header_background_filename = None
        session.add(tenant)
        session.commit()
        session.refresh(tenant)

    tenant_dict = tenant.model_dump(mode="json", exclude={"users"})
    tenant_dict["id"] = tenant.id
    if tenant_dict.get("smtp_password"):
        tenant_dict["smtp_password"] = "********"
    _mask_tenant_secret_fields(tenant_dict)
    return JSONResponse(content=tenant_dict)


# ============ PRODUCTS ============


@app.get("/products")
def list_products(
    current_user: Annotated[models.User, Depends(require_permission(Permission.PRODUCT_READ))],
    session: Session = Depends(get_session),
) -> list[dict]:
    """List all products for the tenant.
    
    Returns all Product entries. Also:
    1. Creates Product entries for TenantProducts that don't have a linked Product entry
    2. Updates existing Product entries that are missing images but have a linked TenantProduct with provider_product
    """
    # Get all Product entries
    products = session.exec(
        select(models.Product).where(models.Product.tenant_id == current_user.tenant_id)
    ).all()
    
    # Get TenantProducts that don't have a linked Product entry
    tenant_products_without_product = session.exec(
        select(models.TenantProduct).where(
            models.TenantProduct.tenant_id == current_user.tenant_id,
            models.TenantProduct.product_id.is_(None)
        )
    ).all()
    
    # Create Product entries for TenantProducts that don't have one
    for tp in tenant_products_without_product:
        # Get catalog item for category/subcategory
        catalog_item = session.exec(
            select(models.ProductCatalog).where(models.ProductCatalog.id == tp.catalog_id)
        ).first()
        
        # Get image from TenantProduct or provider product
        image_filename = tp.image_filename
        if not image_filename and tp.provider_product_id:
            # Try to get image from provider product
            provider_product = session.exec(
                select(models.ProviderProduct).where(models.ProviderProduct.id == tp.provider_product_id)
            ).first()
            if provider_product and provider_product.image_filename:
                provider = session.exec(
                    select(models.Provider).where(models.Provider.id == provider_product.provider_id)
                ).first()
                if provider:
                    image_filename = f"providers/{provider.token}/products/{provider_product.image_filename}"

        sell_price = tp.price_cents
        if sell_price is None:
            sell_price = _price_cents_from_tenant_product_row(session, tp)
        if sell_price is None:
            continue

        # Create Product entry
        product = models.Product(
            tenant_id=tp.tenant_id,
            name=tp.name,
            price_cents=sell_price,
            description=catalog_item.description if catalog_item else None,
            image_filename=image_filename,
            ingredients=tp.ingredients,
            category=catalog_item.category if catalog_item else None,
            subcategory=catalog_item.subcategory if catalog_item else None,
        )
        session.add(product)
        session.flush()  # Flush to get the ID
        session.refresh(product)
        
        # Link TenantProduct to the new Product
        tp.product_id = product.id
        session.add(tp)
        
        products.append(product)
    
    # Update existing Product entries that are missing images or descriptions
    updated_count = 0
    for product in products:
        # Find linked TenantProduct
        tenant_product = session.exec(
            select(models.TenantProduct).where(
                models.TenantProduct.product_id == product.id,
                models.TenantProduct.tenant_id == current_user.tenant_id
            )
        ).first()

        if tenant_product:
            # Backfill description from catalog if missing
            if not product.description and tenant_product.catalog_id:
                catalog_item = session.exec(
                    select(models.ProductCatalog).where(models.ProductCatalog.id == tenant_product.catalog_id)
                ).first()
                if catalog_item and catalog_item.description:
                    product.description = catalog_item.description
                    session.add(product)
                    updated_count += 1

            # Backfill image from provider if missing
            if not product.image_filename and tenant_product.provider_product_id:
                # Get image from provider product
                provider_product = session.exec(
                    select(models.ProviderProduct).where(
                        models.ProviderProduct.id == tenant_product.provider_product_id
                    )
                ).first()
                if provider_product and provider_product.image_filename:
                    provider = session.exec(
                        select(models.Provider).where(models.Provider.id == provider_product.provider_id)
                    ).first()
                    if provider:
                        product.image_filename = f"providers/{provider.token}/products/{provider_product.image_filename}"
                        session.add(product)
                        updated_count += 1
    
    # Commit all changes
    if tenant_products_without_product or updated_count > 0:
        session.commit()
        # Refresh products to get updated image_filename
        for product in products:
            session.refresh(product)
    
    product_ids = [product.id for product in products if product.id is not None]
    questions_by_product: dict[int, list[dict]] = {}
    if product_ids:
        questions = session.exec(
            select(models.ProductQuestion).where(
                models.ProductQuestion.tenant_id == current_user.tenant_id,
                models.ProductQuestion.product_id.in_(product_ids),
            ).order_by(
                models.ProductQuestion.product_id,
                models.ProductQuestion.sort_order,
                models.ProductQuestion.id,
            )
        ).all()
        for question in questions:
            questions_by_product.setdefault(question.product_id, []).append(
                {
                    "id": question.id,
                    "type": question.type.value if hasattr(question.type, "value") else str(question.type),
                    "label": question.label,
                    "options": question.options,
                    "sort_order": question.sort_order,
                    "required": question.required,
                    "multi": (
                        choice_options_is_multi(question.options)
                        if question.type == models.ProductQuestionType.choice
                        else False
                    ),
                }
            )

    response: list[dict] = []
    price_time = datetime.now(timezone.utc)
    tenant = session.get(models.Tenant, current_user.tenant_id)
    lunch_only = lunch_menu_active(tenant, price_time)
    stir_fry = lunch_only and tenant.lunch_stir_fry_day == singapore_day(price_time)
    for product in products:
        product_data = product.model_dump(mode="json")
        if lunch_only:
            product_data["ordering_category"] = lunch_category(product.category, product.name, stir_fry=stir_fry)
        scheduled_price = lunch_menu_price(tenant, product, product.price_cents, price_time)
        product_data["questions"] = questions_by_product.get(product.id, [])
        if scheduled_price:
            product_data.update(scheduled_price.presentation())
            product_data["questions"] = scheduled_price.questions(product_data["questions"])
        response.append(product_data)
    return response


@app.post("/products")
def create_product(
    product: models.Product,
    current_user: Annotated[models.User, Depends(require_permission(Permission.PRODUCT_WRITE))],
    session: Session = Depends(get_session),
) -> models.Product:
    product.tenant_id = current_user.tenant_id
    if product.category is not None:
        from .category_codes import normalize_product_category

        product.category = normalize_product_category(product.category)
    if getattr(product, "kitchen_station_id", None):
        try:
            validate_kitchen_station_belongs(
                session, product.kitchen_station_id, current_user.tenant_id
            )
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid kitchen station")
    session.add(product)
    session.commit()
    session.refresh(product)
    return product


@app.put("/products/{product_id}")
def update_product(
    product_id: int,
    product_update: models.ProductUpdate,
    current_user: Annotated[models.User, Depends(require_permission(Permission.PRODUCT_WRITE))],
    session: Session = Depends(get_session),
) -> models.Product:
    product = session.exec(
        select(models.Product).where(
            models.Product.id == product_id,
            models.Product.tenant_id == current_user.tenant_id,
        )
    ).first()

    if not product:
        raise HTTPException(status_code=404, detail="Product not found")

    if product_update.name is not None:
        product.name = product_update.name
    if product_update.price_cents is not None:
        product.price_cents = product_update.price_cents
    if product_update.cost_cents is not None:
        product.cost_cents = product_update.cost_cents
    if product_update.ingredients is not None:
        product.ingredients = product_update.ingredients
    if product_update.category is not None:
        from .category_codes import normalize_product_category

        product.category = normalize_product_category(product_update.category)
    if product_update.subcategory is not None:
        product.subcategory = product_update.subcategory
    if product_update.tax_id is not None:
        if product_update.tax_id:
            tax = session.get(models.Tax, product_update.tax_id)
            if not tax or tax.tenant_id != current_user.tenant_id:
                raise HTTPException(status_code=400, detail="Invalid tax")
        product.tax_id = product_update.tax_id or None
    pu = product_update.model_dump(exclude_unset=True)
    if "available_from" in pu:
        product.available_from = pu["available_from"]
    if "available_until" in pu:
        product.available_until = pu["available_until"]
    if "kitchen_station_id" in pu:
        val = pu["kitchen_station_id"]
        if val is None:
            product.kitchen_station_id = None
        else:
            try:
                validate_kitchen_station_belongs(session, int(val), current_user.tenant_id)
            except ValueError:
                raise HTTPException(status_code=400, detail="Invalid kitchen station")
            product.kitchen_station_id = int(val)

    session.add(product)
    # Sync availability dates to TenantProduct(s) so customer QR/POS menu stays consistent.
    #
    # Most tenant products are linked through TenantProduct.product_id. Some older/imported rows
    # were created without that linkage but share the same tenant-scoped product name; include
    # those as a fallback so an operations "sold out today" action does not hide the item from
    # staff POS while leaving it visible on the customer QR menu.
    if "available_from" in pu or "available_until" in pu:
        tenant_products_for_product = session.exec(
            select(models.TenantProduct).where(
                models.TenantProduct.tenant_id == current_user.tenant_id,
            )
        ).all()
        product_name_key = product.name.strip().casefold()
        linked = [
            tp for tp in tenant_products_for_product
            if tp.product_id == product.id or tp.name.strip().casefold() == product_name_key
        ]
        for tp in linked:
            if "available_from" in pu:
                tp.available_from = pu["available_from"]
            if "available_until" in pu:
                tp.available_until = pu["available_until"]
            session.add(tp)
    session.commit()
    session.refresh(product)
    return product


def _clear_product_references_before_delete(
    session: Session,
    tenant_id: int,
    product_ids: list[int],
) -> None:
    """Unlink or remove rows that reference product before delete (DB FKs may lack ON DELETE)."""
    if not product_ids:
        return
    for tp in session.exec(
        select(models.TenantProduct).where(
            models.TenantProduct.tenant_id == tenant_id,
            models.TenantProduct.product_id.in_(product_ids),
        )
    ).all():
        session.delete(tp)
    for recipe in session.exec(
        select(inventory_models.ProductRecipe).where(
            inventory_models.ProductRecipe.tenant_id == tenant_id,
            inventory_models.ProductRecipe.product_id.in_(product_ids),
        )
    ).all():
        session.delete(recipe)
    for question in session.exec(
        select(models.ProductQuestion).where(
            models.ProductQuestion.tenant_id == tenant_id,
            models.ProductQuestion.product_id.in_(product_ids),
        )
    ).all():
        session.delete(question)


@app.delete("/products/all")
def delete_all_products(
    current_user: Annotated[models.User, Depends(require_permission(Permission.PRODUCT_WRITE))],
    session: Session = Depends(get_session),
) -> dict:
    """Delete every product for the current tenant."""
    products = session.exec(
        select(models.Product).where(models.Product.tenant_id == current_user.tenant_id)
    ).all()
    product_ids = [p.id for p in products if p.id is not None]
    count = len(products)
    _clear_product_references_before_delete(session, current_user.tenant_id, product_ids)
    for product in products:
        session.delete(product)
    session.commit()
    return {"status": "deleted", "count": count}


@app.delete("/products/{product_id}")
def delete_product(
    product_id: int,
    current_user: Annotated[models.User, Depends(require_permission(Permission.PRODUCT_WRITE))],
    session: Session = Depends(get_session),
) -> dict:
    product = session.exec(
        select(models.Product).where(
            models.Product.id == product_id,
            models.Product.tenant_id == current_user.tenant_id,
        )
    ).first()

    if not product:
        raise HTTPException(status_code=404, detail="Product not found")

    _clear_product_references_before_delete(session, current_user.tenant_id, [product_id])
    session.delete(product)
    session.commit()
    return {"status": "deleted", "id": product_id}


@app.post("/products/{product_id}/image")
@limiter.limit(
    f"{getattr(settings, 'rate_limit_upload_per_hour', 10)}/hour",
    key_func=_rate_limit_key_user,
)
async def upload_product_image(
    request: Request,
    product_id: int,
    file: Annotated[UploadFile, File()],
    current_user: Annotated[models.User, Depends(require_permission(Permission.PRODUCT_WRITE))],
    session: Session = Depends(get_session),
) -> JSONResponse:
    """Upload an image for a product. Validates file type and size."""
    product = session.exec(
        select(models.Product).where(
            models.Product.id == product_id,
            models.Product.tenant_id == current_user.tenant_id,
        )
    ).first()

    if not product:
        raise HTTPException(status_code=404, detail="Product not found")

    # Read file and check size (before content-type sniff; GitHub #40)
    contents = await file.read()
    if len(contents) > MAX_IMAGE_SIZE:
        raise HTTPException(
            status_code=400,
            detail=f"File too large. Max size: {MAX_IMAGE_SIZE // (1024 * 1024)}MB",
        )

    content_type = _resolve_raster_image_content_type(file, contents)
    if content_type not in ALLOWED_IMAGE_TYPES:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid file type. Allowed: {', '.join(sorted(ALLOWED_IMAGE_TYPES))}",
        )

    # Optimize image locally
    contents = optimize_image(contents, content_type)

    # Create tenant upload directory
    tenant_dir = UPLOADS_DIR / str(current_user.tenant_id) / "products"
    tenant_dir.mkdir(parents=True, exist_ok=True)

    previous_image = product.image_filename

    # Generate unique filename
    ext = Path(file.filename or "image.jpg").suffix.lower()
    if ext not in [".jpg", ".jpeg", ".png", ".webp", ".avif"]:
        ext = ".jpg"
    new_filename = f"{uuid4()}{ext}"

    # Save file
    file_path = tenant_dir / new_filename
    file_path.write_bytes(contents)

    # Update product
    product.image_filename = new_filename
    session.add(product)
    session.commit()
    session.refresh(product)

    # Two portions can share a photo. Keep the file until the last product replaces it.
    if previous_image and not session.exec(select(models.Product.id).where(
        models.Product.tenant_id == current_user.tenant_id,
        models.Product.image_filename == previous_image,
    ).limit(1)).first():
        _delete_product_image_on_disk(previous_image, current_user.tenant_id)

    # Get file size for response
    image_size = get_file_size(file_path)
    product_dict = product.model_dump(mode="json")
    product_dict["image_size_bytes"] = image_size
    product_dict["image_size_formatted"] = format_file_size(image_size)

    # JSONResponse so slowapi can inject rate-limit headers (requires a Response instance)
    return JSONResponse(content=product_dict, status_code=status.HTTP_200_OK)


@app.get("/products/{product_id}/questions")
@limiter.limit(
    f"{getattr(settings, 'rate_limit_admin_per_minute', 30)}/minute",
    key_func=_rate_limit_key_user,
)
def list_product_questions(
    request: Request,
    response: Response,
    product_id: int,
    current_user: Annotated[models.User, Depends(require_permission(Permission.PRODUCT_READ))],
    session: Session = Depends(get_session),
) -> list[dict]:
    """List customization questions for a product (staff)."""
    product = session.exec(
        select(models.Product).where(
            models.Product.id == product_id,
            models.Product.tenant_id == current_user.tenant_id,
        )
    ).first()
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    questions = session.exec(
        select(models.ProductQuestion).where(
            models.ProductQuestion.product_id == product_id,
            models.ProductQuestion.tenant_id == current_user.tenant_id,
        ).order_by(models.ProductQuestion.sort_order, models.ProductQuestion.id)
    ).all()
    return [
        {
            "id": q.id,
            "type": q.type.value if hasattr(q.type, "value") else str(q.type),
            "label": q.label,
            "options": q.options,
            "sort_order": q.sort_order,
            "required": q.required,
            "multi": (
                choice_options_is_multi(q.options)
                if q.type == models.ProductQuestionType.choice
                else False
            ),
        }
        for q in questions
    ]


def _validate_product_question_options(
    qtype: models.ProductQuestionType, options: dict | list | None
) -> dict | list | None:
    """Normalize and validate options for choice / scale / text."""
    if qtype == models.ProductQuestionType.text:
        return None
    if qtype == models.ProductQuestionType.choice:
        if options is None:
            raise HTTPException(
                status_code=422,
                detail="choice questions require options as a non-empty list of strings or {choices, multi}",
            )
        if isinstance(options, list):
            opts = [str(x).strip() for x in options if str(x).strip()]
            if not opts:
                raise HTTPException(
                    status_code=422,
                    detail="choice questions require at least one option",
                )
            return opts
        if isinstance(options, dict):
            multi = bool(options.get("multi"))
            raw_choices = options.get("choices")
            if not isinstance(raw_choices, list):
                raise HTTPException(
                    status_code=422,
                    detail="choice options must be a list of strings or {choices: string[], multi?: boolean}",
                )
            opts = [str(x).strip() for x in raw_choices if str(x).strip()]
            if not opts:
                raise HTTPException(
                    status_code=422,
                    detail="choice questions require at least one option in choices",
                )
            normalized: dict = {"choices": opts, "multi": multi}
            raw_prices = options.get("prices_cents")
            if raw_prices is not None:
                if not isinstance(raw_prices, dict):
                    raise HTTPException(
                        status_code=422,
                        detail="choice prices_cents must be an object mapping option names to integer cents",
                    )
                prices: dict[str, int] = {}
                for option_name, raw_price in raw_prices.items():
                    name = str(option_name).strip()
                    if name not in opts:
                        raise HTTPException(
                            status_code=422,
                            detail=f'choice surcharge key "{name}" is not one of the configured choices',
                        )
                    if isinstance(raw_price, bool):
                        raise HTTPException(
                            status_code=422,
                            detail=f'choice surcharge for "{name}" must be integer cents',
                        )
                    try:
                        price = int(raw_price)
                    except (TypeError, ValueError) as exc:
                        raise HTTPException(
                            status_code=422,
                            detail=f'choice surcharge for "{name}" must be integer cents',
                        ) from exc
                    if price < 0 or price > 1_000_000:
                        raise HTTPException(
                            status_code=422,
                            detail=f'choice surcharge for "{name}" must be between 0 and 1000000 cents',
                        )
                    if price > 0:
                        prices[name] = price
                if prices:
                    normalized["prices_cents"] = prices
            return normalized
        raise HTTPException(
            status_code=422,
            detail="choice options must be a JSON array of strings or {choices: string[], multi?: boolean}",
        )
    if qtype == models.ProductQuestionType.scale:
        if options is None or not isinstance(options, dict):
            raise HTTPException(
                status_code=422,
                detail='scale questions require options as {"min": int, "max": int}',
            )
        try:
            mn = int(options["min"])
            mx = int(options["max"])
        except (KeyError, TypeError, ValueError) as e:
            raise HTTPException(
                status_code=422,
                detail='scale options must be {"min": int, "max": int}',
            ) from e
        if mn >= mx:
            raise HTTPException(
                status_code=422, detail="scale min must be less than max"
            )
        return {"min": mn, "max": mx}
    return options


@app.post("/products/{product_id}/questions")
@limiter.limit(
    f"{getattr(settings, 'rate_limit_admin_per_minute', 30)}/minute",
    key_func=_rate_limit_key_user,
)
def create_product_question(
    request: Request,
    response: Response,
    product_id: int,
    body: models.ProductQuestionCreate,
    current_user: Annotated[models.User, Depends(require_permission(Permission.PRODUCT_WRITE))],
    session: Session = Depends(get_session),
) -> dict:
    """Add a customization question to a product (staff)."""
    product = session.exec(
        select(models.Product).where(
            models.Product.id == product_id,
            models.Product.tenant_id == current_user.tenant_id,
        )
    ).first()
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    lab = body.label.strip() if isinstance(body.label, str) else body.label
    if not lab:
        raise HTTPException(status_code=422, detail="label cannot be empty")
    opts = _validate_product_question_options(body.type, body.options)
    question = models.ProductQuestion(
        tenant_id=current_user.tenant_id,
        product_id=product_id,
        type=body.type,
        label=lab,
        options=opts,
        sort_order=body.sort_order,
        required=body.required,
    )
    session.add(question)
    session.commit()
    session.refresh(question)
    return {
        "id": question.id,
        "type": question.type.value if hasattr(question.type, "value") else str(question.type),
        "label": question.label,
        "options": question.options,
        "sort_order": question.sort_order,
        "required": question.required,
        "multi": (
            choice_options_is_multi(question.options)
            if question.type == models.ProductQuestionType.choice
            else False
        ),
    }


@app.patch("/products/{product_id}/questions/{question_id}")
@limiter.limit(
    f"{getattr(settings, 'rate_limit_admin_per_minute', 30)}/minute",
    key_func=_rate_limit_key_user,
)
def update_product_question(
    request: Request,
    response: Response,
    product_id: int,
    question_id: int,
    body: models.ProductQuestionUpdate,
    current_user: Annotated[models.User, Depends(require_permission(Permission.PRODUCT_WRITE))],
    session: Session = Depends(get_session),
) -> dict:
    """Update a customization question (staff)."""
    product = session.exec(
        select(models.Product).where(
            models.Product.id == product_id,
            models.Product.tenant_id == current_user.tenant_id,
        )
    ).first()
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    question = session.exec(
        select(models.ProductQuestion).where(
            models.ProductQuestion.id == question_id,
            models.ProductQuestion.product_id == product_id,
            models.ProductQuestion.tenant_id == current_user.tenant_id,
        )
    ).first()
    if not question:
        raise HTTPException(status_code=404, detail="Question not found")

    old_type = question.type
    new_type = body.type if body.type is not None else question.type

    if body.label is not None:
        lab = body.label.strip()
        if not lab:
            raise HTTPException(status_code=422, detail="label cannot be empty")
        question.label = lab

    if body.sort_order is not None:
        question.sort_order = body.sort_order

    if body.required is not None:
        question.required = body.required

    if body.options is not None:
        question.options = _validate_product_question_options(new_type, body.options)
    elif body.type is not None and body.type != old_type:
        question.options = _validate_product_question_options(new_type, None)

    if body.type is not None:
        question.type = body.type

    session.add(question)
    session.commit()
    session.refresh(question)
    return {
        "id": question.id,
        "type": question.type.value if hasattr(question.type, "value") else str(question.type),
        "label": question.label,
        "options": question.options,
        "sort_order": question.sort_order,
        "required": question.required,
        "multi": (
            choice_options_is_multi(question.options)
            if question.type == models.ProductQuestionType.choice
            else False
        ),
    }


@app.delete("/products/{product_id}/questions/{question_id}")
@limiter.limit(
    f"{getattr(settings, 'rate_limit_admin_per_minute', 30)}/minute",
    key_func=_rate_limit_key_user,
)
def delete_product_question(
    request: Request,
    response: Response,
    product_id: int,
    question_id: int,
    current_user: Annotated[models.User, Depends(require_permission(Permission.PRODUCT_WRITE))],
    session: Session = Depends(get_session),
) -> dict:
    """Delete a customization question (staff)."""
    product = session.exec(
        select(models.Product).where(
            models.Product.id == product_id,
            models.Product.tenant_id == current_user.tenant_id,
        )
    ).first()
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    question = session.exec(
        select(models.ProductQuestion).where(
            models.ProductQuestion.id == question_id,
            models.ProductQuestion.product_id == product_id,
            models.ProductQuestion.tenant_id == current_user.tenant_id,
        )
    ).first()
    if not question:
        raise HTTPException(status_code=404, detail="Question not found")
    session.delete(question)
    session.commit()
    return {"status": "deleted", "id": question_id}


@app.put("/products/{product_id}/questions/reorder")
@limiter.limit(
    f"{getattr(settings, 'rate_limit_admin_per_minute', 30)}/minute",
    key_func=_rate_limit_key_user,
)
def reorder_product_questions(
    request: Request,
    response: Response,
    product_id: int,
    body: models.ProductQuestionReorder,
    current_user: Annotated[models.User, Depends(require_permission(Permission.PRODUCT_WRITE))],
    session: Session = Depends(get_session),
) -> list[dict]:
    """Set sort_order from the given question id order (0, 1, 2, …)."""
    product = session.exec(
        select(models.Product).where(
            models.Product.id == product_id,
            models.Product.tenant_id == current_user.tenant_id,
        )
    ).first()
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")

    existing = session.exec(
        select(models.ProductQuestion).where(
            models.ProductQuestion.product_id == product_id,
            models.ProductQuestion.tenant_id == current_user.tenant_id,
        )
    ).all()
    existing_ids = {q.id for q in existing if q.id is not None}
    if set(body.question_ids) != existing_ids:
        raise HTTPException(
            status_code=422,
            detail="question_ids must include every question for this product exactly once",
        )

    id_to_question = {q.id: q for q in existing if q.id is not None}
    for i, qid in enumerate(body.question_ids):
        id_to_question[qid].sort_order = i
        session.add(id_to_question[qid])
    session.commit()

    questions = session.exec(
        select(models.ProductQuestion).where(
            models.ProductQuestion.product_id == product_id,
            models.ProductQuestion.tenant_id == current_user.tenant_id,
        ).order_by(models.ProductQuestion.sort_order, models.ProductQuestion.id)
    ).all()
    return [
        {
            "id": q.id,
            "type": q.type.value if hasattr(q.type, "value") else str(q.type),
            "label": q.label,
            "options": q.options,
            "sort_order": q.sort_order,
            "required": q.required,
        }
        for q in questions
    ]


# ============ PROVIDERS ============


@app.get("/providers")
@limiter.limit(
    f"{getattr(settings, 'rate_limit_admin_per_minute', 30)}/minute",
    key_func=_rate_limit_key_user,
)
def list_providers(
    request: Request,
    response: Response,
    current_user: Annotated[models.User, Depends(require_permission(Permission.CATALOG_READ))],
    session: Session = Depends(get_session),
    active_only: bool = True,
) -> list[models.Provider]:
    """List product providers: global (tenant_id is null) and this tenant's personal providers."""
    query = select(models.Provider).where(
        (models.Provider.tenant_id.is_(None)) | (models.Provider.tenant_id == current_user.tenant_id)
    )
    if active_only:
        query = query.where(models.Provider.is_active == True)
    return session.exec(query.order_by(models.Provider.name)).all()


@app.get("/providers/{provider_id}")
@limiter.limit(
    f"{getattr(settings, 'rate_limit_admin_per_minute', 30)}/minute",
    key_func=_rate_limit_key_user,
)
def get_provider(
    request: Request,
    response: Response,
    provider_id: int,
    current_user: Annotated[models.User, Depends(require_permission(Permission.CATALOG_READ))],
    session: Session = Depends(get_session),
) -> models.Provider:
    """Get a specific provider (global or owned by current tenant)."""
    provider = session.exec(
        select(models.Provider).where(models.Provider.id == provider_id)
    ).first()
    if not provider:
        raise HTTPException(status_code=404, detail="Provider not found")
    if provider.tenant_id is not None and provider.tenant_id != current_user.tenant_id:
        raise HTTPException(status_code=404, detail="Provider not found")
    return provider


@app.post("/providers")
@limiter.limit(
    f"{getattr(settings, 'rate_limit_admin_per_minute', 30)}/minute",
    key_func=_rate_limit_key_user,
)
def create_provider(
    request: Request,
    response: Response,
    body: models.ProviderCreate,
    current_user: Annotated[models.User, Depends(require_permission(Permission.CATALOG_WRITE))],
    session: Session = Depends(get_session),
) -> models.Provider:
    """Create a personal provider for the current tenant (owner/admin). Name is unique per tenant."""
    if current_user.tenant_id is None:
        raise HTTPException(status_code=403, detail="Tenant required")
    existing = session.exec(
        select(models.Provider).where(
            models.Provider.tenant_id == current_user.tenant_id,
            models.Provider.name == body.name,
        )
    ).first()
    if existing:
        raise HTTPException(status_code=409, detail="A provider with this name already exists")
    provider = models.Provider(
        tenant_id=current_user.tenant_id,
        name=body.name,
        url=body.url,
        full_company_name=body.full_company_name,
        address=body.address,
        tax_number=body.tax_number,
        phone=body.phone,
        email=body.email,
    )
    session.add(provider)
    session.commit()
    session.refresh(provider)
    return provider


@app.patch("/providers/{provider_id}")
@limiter.limit(
    f"{getattr(settings, 'rate_limit_admin_per_minute', 30)}/minute",
    key_func=_rate_limit_key_user,
)
def update_personal_provider(
    request: Request,
    response: Response,
    provider_id: int,
    body: models.PersonalProviderUpdate,
    current_user: Annotated[models.User, Depends(require_permission(Permission.CATALOG_WRITE))],
    session: Session = Depends(get_session),
) -> models.Provider:
    """Update a tenant-owned (personal) provider. Global/catalog providers cannot be edited here."""
    if current_user.tenant_id is None:
        raise HTTPException(status_code=403, detail="Tenant required")
    provider = session.exec(
        select(models.Provider).where(models.Provider.id == provider_id)
    ).first()
    if not provider:
        raise HTTPException(status_code=404, detail="Provider not found")
    if provider.tenant_id is None:
        raise HTTPException(
            status_code=403,
            detail="Catalog providers cannot be edited from restaurant settings",
        )
    if provider.tenant_id != current_user.tenant_id:
        raise HTTPException(status_code=404, detail="Provider not found")

    data = body.model_dump(exclude_unset=True)
    if "name" in data:
        new_name = (data["name"] or "").strip()
        if not new_name:
            raise HTTPException(status_code=422, detail="Name cannot be empty")
        if new_name != provider.name:
            existing = session.exec(
                select(models.Provider).where(
                    models.Provider.tenant_id == current_user.tenant_id,
                    models.Provider.name == new_name,
                    models.Provider.id != provider.id,
                )
            ).first()
            if existing:
                raise HTTPException(
                    status_code=409,
                    detail="A provider with this name already exists",
                )
        provider.name = new_name
    str_fields = (
        "url",
        "full_company_name",
        "address",
        "tax_number",
        "phone",
        "email",
    )
    for key in str_fields:
        if key not in data:
            continue
        val = data[key]
        if val is None:
            setattr(provider, key, None)
        else:
            s = str(val).strip()
            setattr(provider, key, s or None)
    if "is_active" in data and data["is_active"] is not None:
        provider.is_active = bool(data["is_active"])

    session.add(provider)
    session.commit()
    session.refresh(provider)
    return provider


# ============ PRODUCT CATALOG ============


@app.get("/catalog")
async def list_catalog(
    request: Request,
    response: Response,
    current_user: Annotated[models.User, Depends(require_permission(Permission.CATALOG_READ))],
    session: Session = Depends(get_session),
    category: str | None = None,
    subcategory: str | None = None,
    search: str | None = None,
):
    """List products from catalog with price comparison across providers."""
    query = select(models.ProductCatalog)

    if category:
        query = query.where(models.ProductCatalog.category == category)
    if subcategory:
        query = query.where(models.ProductCatalog.subcategory == subcategory)
    if search:
        search_term = f"%{search.lower()}%"
        query = query.where(
            (models.ProductCatalog.name.ilike(search_term))
            | (models.ProductCatalog.description.ilike(search_term))
        )

    catalog_items = session.exec(query.order_by(models.ProductCatalog.name)).all()

    result = []
    for item in catalog_items:
        # Get all provider products for this catalog item
        provider_products = session.exec(
            select(models.ProviderProduct).where(
                models.ProviderProduct.catalog_id == item.id,
                models.ProviderProduct.availability == True,
            )
        ).all()

        # Get provider info
        providers_data = []
        for pp in provider_products:
            provider = session.exec(
                select(models.Provider).where(models.Provider.id == pp.provider_id)
            ).first()
            if provider:
                # Construct image URL - only use local images, never external URLs
                image_url = None
                if pp.image_filename:
                    image_url = f"/uploads/providers/{provider.token}/products/{pp.image_filename}"

                providers_data.append(
                    {
                        "provider_id": provider.id,
                        "provider_name": provider.name,
                        "provider_product_id": pp.id,
                        "price_cents": pp.price_cents,
                        "image_url": image_url,
                        "country": pp.country,
                        "region": pp.region,
                        "grape_variety": pp.grape_variety,
                        "volume_ml": pp.volume_ml,
                        "unit": pp.unit,
                        "detailed_description": pp.detailed_description,
                        "wine_style": pp.wine_style,
                        "vintage": pp.vintage,
                        "winery": pp.winery,
                        "aromas": pp.aromas,
                        "elaboration": pp.elaboration,
                    }
                )

        # Sort providers by price (lowest first)
        providers_data.sort(
            key=lambda x: x["price_cents"] if x["price_cents"] else float("inf")
        )

        # Get main image from first provider (if available)
        main_image_url = None
        if providers_data and providers_data[0].get("image_url"):
            main_image_url = providers_data[0]["image_url"]

        # Get origin (country/region) and detailed info from first provider - this is product-level info
        origin_country = None
        origin_region = None
        detailed_description = None
        wine_style = None
        vintage = None
        winery = None
        grape_variety = None
        aromas = None
        elaboration = None

        if providers_data:
            # Use first provider's data (most common case)
            origin_country = providers_data[0].get("country")
            origin_region = providers_data[0].get("region")
            detailed_description = providers_data[0].get("detailed_description")
            wine_style = providers_data[0].get("wine_style")
            vintage = providers_data[0].get("vintage")
            winery = providers_data[0].get("winery")
            grape_variety = providers_data[0].get("grape_variety")
            aromas = providers_data[0].get("aromas")
            elaboration = providers_data[0].get("elaboration")

        result.append(
            {
                "id": item.id,
                "name": item.name,
                "description": item.description,
                "detailed_description": detailed_description,
                "category": item.category,
                "subcategory": item.subcategory,
                "barcode": item.barcode,
                "brand": item.brand,
                "image_url": main_image_url,
                "country": origin_country,
                "region": origin_region,
                "wine_style": wine_style,
                "vintage": vintage,
                "winery": winery,
                "grape_variety": grape_variety,
                "aromas": aromas,
                "elaboration": elaboration,
                "providers": providers_data,
                "min_price_cents": min(
                    [p["price_cents"] for p in providers_data if p["price_cents"]],
                    default=None,
                ),
                "max_price_cents": max(
                    [p["price_cents"] for p in providers_data if p["price_cents"]],
                    default=None,
                ),
            }
        )

    return JSONResponse(content=result)


@app.get("/catalog/categories")
async def get_catalog_categories(
    request: Request,
    response: Response,
    current_user: Annotated[models.User, Depends(require_permission(Permission.CATALOG_READ))],
    session: Session = Depends(get_session),
) -> dict:
    """Get categories and subcategories: catalog + tenant custom + product-derived."""
    from .tenant_subcategories import tenant_categories_for_ui

    return JSONResponse(
        content=tenant_categories_for_ui(session, current_user.tenant_id)
    )


@app.get("/catalog/{catalog_id}")
async def get_catalog_item(
    request: Request,
    response: Response,
    catalog_id: int,
    current_user: Annotated[models.User, Depends(require_permission(Permission.CATALOG_READ))],
    session: Session = Depends(get_session),
) -> dict:
    """Get a specific catalog item with price comparison."""
    catalog_item = session.exec(
        select(models.ProductCatalog).where(models.ProductCatalog.id == catalog_id)
    ).first()

    if not catalog_item:
        raise HTTPException(status_code=404, detail="Catalog item not found")

    # Get all provider products
    provider_products = session.exec(
        select(models.ProviderProduct).where(
            models.ProviderProduct.catalog_id == catalog_id,
            models.ProviderProduct.availability == True,
        )
    ).all()

    providers_data = []
    for pp in provider_products:
        provider = session.exec(
            select(models.Provider).where(models.Provider.id == pp.provider_id)
        ).first()
        if provider:
            # Construct image URL - only use local images, never external URLs
            image_url = None
            if pp.image_filename:
                image_url = (
                    f"/uploads/providers/{provider.token}/products/{pp.image_filename}"
                )

            providers_data.append(
                {
                    "provider_id": provider.id,
                    "provider_name": provider.name,
                    "price_cents": pp.price_cents,
                    "image_url": image_url,
                    "country": pp.country,
                    "region": pp.region,
                    "grape_variety": pp.grape_variety,
                    "volume_ml": pp.volume_ml,
                    "unit": pp.unit,
                }
            )

    providers_data.sort(
        key=lambda x: x["price_cents"] if x["price_cents"] else float("inf")
    )

    # Get main image from first provider (if available)
    main_image_url = None
    if providers_data and providers_data[0].get("image_url"):
        main_image_url = providers_data[0]["image_url"]

    # Get origin (country/region) and detailed info from first provider - this is product-level info
    origin_country = None
    origin_region = None
    detailed_description = None
    wine_style = None
    vintage = None
    winery = None
    grape_variety = None
    aromas = None
    elaboration = None

    if providers_data:
        origin_country = providers_data[0].get("country")
        origin_region = providers_data[0].get("region")
        detailed_description = providers_data[0].get("detailed_description")
        wine_style = providers_data[0].get("wine_style")
        vintage = providers_data[0].get("vintage")
        winery = providers_data[0].get("winery")
        grape_variety = providers_data[0].get("grape_variety")
        aromas = providers_data[0].get("aromas")
        elaboration = providers_data[0].get("elaboration")

    payload = {
        "id": catalog_item.id,
        "name": catalog_item.name,
        "description": catalog_item.description,
        "detailed_description": detailed_description,
        "category": catalog_item.category,
        "subcategory": catalog_item.subcategory,
        "barcode": catalog_item.barcode,
        "brand": catalog_item.brand,
        "image_url": main_image_url,
        "country": origin_country,
        "region": origin_region,
        "wine_style": wine_style,
        "vintage": vintage,
        "winery": winery,
        "grape_variety": grape_variety,
        "aromas": aromas,
        "elaboration": elaboration,
        "providers": providers_data,
        "min_price_cents": min(
            [p["price_cents"] for p in providers_data if p["price_cents"]], default=None
        ),
        "max_price_cents": max(
            [p["price_cents"] for p in providers_data if p["price_cents"]], default=None
        ),
    }
    return JSONResponse(content=payload)


# ============ PROVIDER PRODUCTS ============


@app.get("/providers/{provider_id}/products")
def list_provider_products(
    provider_id: int,
    current_user: Annotated[models.User, Depends(require_permission(Permission.CATALOG_READ))],
    session: Session = Depends(get_session),
) -> list[models.ProviderProduct]:
    """List all products from a specific provider (global or owned by current tenant)."""
    provider = session.exec(
        select(models.Provider).where(models.Provider.id == provider_id)
    ).first()
    if not provider:
        raise HTTPException(status_code=404, detail="Provider not found")
    if provider.tenant_id is not None and provider.tenant_id != current_user.tenant_id:
        raise HTTPException(status_code=404, detail="Provider not found")

    return session.exec(
        select(models.ProviderProduct)
        .where(models.ProviderProduct.provider_id == provider_id)
        .order_by(models.ProviderProduct.name)
    ).all()


@app.post("/providers/{provider_id}/products")
@limiter.limit(
    f"{getattr(settings, 'rate_limit_admin_per_minute', 30)}/minute",
    key_func=_rate_limit_key_user,
)
def create_provider_product_for_tenant(
    request: Request,
    provider_id: int,
    body: models.ProviderProductCreate,
    current_user: Annotated[models.User, Depends(require_permission(Permission.CATALOG_WRITE))],
    session: Session = Depends(get_session),
) -> dict:
    """Create a product on a tenant-owned (personal) provider. Only allowed when provider.tenant_id == current tenant."""
    provider = session.exec(
        select(models.Provider).where(models.Provider.id == provider_id)
    ).first()
    if not provider:
        raise HTTPException(status_code=404, detail="Provider not found")
    if provider.tenant_id is None or provider.tenant_id != current_user.tenant_id:
        raise HTTPException(
            status_code=403,
            detail="You can only add products to providers you created",
        )
    try:
        catalog_id = body.catalog_id
        if catalog_id is not None:
            catalog_item = session.get(models.ProductCatalog, catalog_id)
            if not catalog_item:
                raise HTTPException(status_code=404, detail="Catalog item not found")
            name = body.name or catalog_item.name
        else:
            normalized = _catalog_normalized_name(body.name)
            existing = session.exec(
                select(models.ProductCatalog).where(
                    models.ProductCatalog.normalized_name == normalized
                )
            ).first()
            if existing:
                catalog_item = existing
                name = body.name or catalog_item.name
            else:
                catalog_item = models.ProductCatalog(
                    name=body.name,
                    normalized_name=normalized,
                    category=body.category,
                    subcategory=body.subcategory,
                    description=body.description,
                    brand=body.brand,
                    barcode=body.barcode,
                )
                session.add(catalog_item)
                session.commit()
                session.refresh(catalog_item)
                name = body.name
            catalog_id = catalog_item.id
        external_id = body.external_id or f"pp-{provider.id}-{uuid4().hex[:12]}"
        pp = models.ProviderProduct(
            catalog_id=catalog_id,
            provider_id=provider.id,
            external_id=external_id,
            name=name,
            price_cents=body.price_cents,
            availability=body.availability,
            country=body.country,
            region=body.region,
            grape_variety=body.grape_variety,
            volume_ml=body.volume_ml,
            unit=body.unit,
            detailed_description=body.detailed_description,
            wine_style=body.wine_style,
            vintage=body.vintage,
            winery=body.winery,
            aromas=body.aromas,
            elaboration=body.elaboration,
        )
        session.add(pp)
        session.commit()
        session.refresh(pp)
        return pp.model_dump(mode="json")
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        session.rollback()
        raise HTTPException(
            status_code=500,
            detail=f"Failed to create product: {e!s}",
        ) from e


# ============ PROVIDER PORTAL (provider-scoped auth) ============


def _catalog_normalized_name(name: str) -> str:
    """Normalize product name for catalog matching."""
    return " ".join(name.lower().strip().split())


@app.get("/provider/me")
def provider_me(
    current: Annotated[
        tuple[models.User, models.Provider],
        Depends(security.get_current_provider_user),
    ],
    session: Session = Depends(get_session),
) -> dict:
    """Return current provider info (for provider portal)."""
    _user, provider = current
    return {
        "id": provider.id,
        "name": provider.name,
        "token": provider.token,
        "url": provider.url,
        "is_active": provider.is_active,
        "full_company_name": provider.full_company_name,
        "address": provider.address,
        "tax_number": provider.tax_number,
        "phone": provider.phone,
        "email": provider.email,
        "bank_iban": provider.bank_iban,
        "bank_bic": provider.bank_bic,
        "bank_name": provider.bank_name,
        "bank_account_holder": provider.bank_account_holder,
    }


@app.put("/provider/me")
def provider_update_me(
    body: models.ProviderUpdate,
    current: Annotated[
        tuple[models.User, models.Provider],
        Depends(security.get_current_provider_user),
    ],
    session: Session = Depends(get_session),
) -> dict:
    """Update current provider company/contact details."""
    _user, provider = current
    data = body.model_dump(exclude_unset=True)
    for k, v in data.items():
        setattr(provider, k, v)
    session.add(provider)
    session.commit()
    session.refresh(provider)
    return {
        "id": provider.id,
        "name": provider.name,
        "token": provider.token,
        "url": provider.url,
        "is_active": provider.is_active,
        "full_company_name": provider.full_company_name,
        "address": provider.address,
        "tax_number": provider.tax_number,
        "phone": provider.phone,
        "email": provider.email,
        "bank_iban": provider.bank_iban,
        "bank_bic": provider.bank_bic,
        "bank_name": provider.bank_name,
        "bank_account_holder": provider.bank_account_holder,
    }


# ============ COURIER PORTAL (courier-scoped auth) ============


@app.get("/courier/me")
def courier_me(
    current_user: Annotated[models.User, Depends(security.get_current_courier_user)],
    session: Session = Depends(get_session),
) -> dict:
    """Return current courier profile and tenant context."""
    tenant = session.get(models.Tenant, current_user.tenant_id) if current_user.tenant_id else None
    return {
        "id": current_user.id,
        "email": current_user.email,
        "full_name": current_user.full_name,
        "role": current_user.role.value,
        "tenant_id": current_user.tenant_id,
        "tenant_name": tenant.name if tenant else None,
    }


@app.get("/provider/catalog")
def provider_list_catalog(
    current: Annotated[
        tuple[models.User, models.Provider],
        Depends(security.get_current_provider_user),
    ],
    session: Session = Depends(get_session),
    search: str | None = None,
) -> list[dict]:
    """List catalog items (id, name, category) for linking provider products."""
    _user, _provider = current
    query = select(models.ProductCatalog).order_by(models.ProductCatalog.name)
    if search:
        term = f"%{search.lower()}%"
        query = query.where(models.ProductCatalog.name.ilike(term))
    items = session.exec(query.limit(200)).all()
    return [{"id": c.id, "name": c.name, "category": c.category, "subcategory": c.subcategory} for c in items]


@app.get("/provider/products")
def provider_list_products(
    current: Annotated[
        tuple[models.User, models.Provider],
        Depends(security.get_current_provider_user),
    ],
    session: Session = Depends(get_session),
) -> list[dict]:
    """List all products for the current provider."""
    _user, provider = current
    products = session.exec(
        select(models.ProviderProduct)
        .where(models.ProviderProduct.provider_id == provider.id)
        .order_by(models.ProviderProduct.name)
    ).all()
    result = []
    for pp in products:
        catalog_item = session.get(models.ProductCatalog, pp.catalog_id)
        image_url = None
        if pp.image_filename:
            image_url = f"/uploads/providers/{provider.token}/products/{pp.image_filename}"
        result.append(
            {
                "id": pp.id,
                "catalog_id": pp.catalog_id,
                "catalog_name": catalog_item.name if catalog_item else None,
                "name": pp.name,
                "price_cents": pp.price_cents,
                "availability": pp.availability,
                "image_url": image_url,
                "external_id": pp.external_id,
                "country": pp.country,
                "region": pp.region,
                "volume_ml": pp.volume_ml,
                "unit": pp.unit,
                "detailed_description": pp.detailed_description,
                "grape_variety": pp.grape_variety,
                "wine_style": pp.wine_style,
                "vintage": pp.vintage,
                "winery": pp.winery,
                "aromas": pp.aromas,
                "elaboration": pp.elaboration,
            }
        )
    return result


@app.post("/provider/products")
def provider_create_product(
    current: Annotated[
        tuple[models.User, models.Provider],
        Depends(security.get_current_provider_user),
    ],
    body: models.ProviderProductCreate,
    session: Session = Depends(get_session),
) -> dict:
    """Create a provider product; create new catalog item if catalog_id not provided."""
    _user, provider = current
    try:
        catalog_id = body.catalog_id
        if catalog_id is not None:
            catalog_item = session.get(models.ProductCatalog, catalog_id)
            if not catalog_item:
                raise HTTPException(status_code=404, detail="Catalog item not found")
            name = body.name or catalog_item.name
        else:
            # Create new catalog item
            normalized = _catalog_normalized_name(body.name)
            existing = session.exec(
                select(models.ProductCatalog).where(
                    models.ProductCatalog.normalized_name == normalized
                )
            ).first()
            if existing:
                catalog_item = existing
                name = body.name or catalog_item.name
            else:
                catalog_item = models.ProductCatalog(
                    name=body.name,
                    normalized_name=normalized,
                    category=body.category,
                    subcategory=body.subcategory,
                    description=body.description,
                    brand=body.brand,
                    barcode=body.barcode,
                )
                session.add(catalog_item)
                session.commit()
                session.refresh(catalog_item)
                name = body.name
            catalog_id = catalog_item.id
        external_id = body.external_id or f"pp-{provider.id}-{uuid4().hex[:12]}"
        pp = models.ProviderProduct(
            catalog_id=catalog_id,
            provider_id=provider.id,
            external_id=external_id,
            name=name,
            price_cents=body.price_cents,
            availability=body.availability,
            country=body.country,
            region=body.region,
            grape_variety=body.grape_variety,
            volume_ml=body.volume_ml,
            unit=body.unit,
            detailed_description=body.detailed_description,
            wine_style=body.wine_style,
            vintage=body.vintage,
            winery=body.winery,
            aromas=body.aromas,
            elaboration=body.elaboration,
        )
        session.add(pp)
        session.commit()
        session.refresh(pp)
        return pp.model_dump(mode="json")
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        session.rollback()
        raise HTTPException(
            status_code=500,
            detail=f"Failed to create product: {e!s}",
        ) from e


@app.put("/provider/products/{product_id}")
def provider_update_product(
    product_id: int,
    current: Annotated[
        tuple[models.User, models.Provider],
        Depends(security.get_current_provider_user),
    ],
    body: models.ProviderProductUpdate,
    session: Session = Depends(get_session),
) -> models.ProviderProduct:
    """Update a provider product (own products only)."""
    _user, provider = current
    pp = session.exec(
        select(models.ProviderProduct).where(
            models.ProviderProduct.id == product_id,
            models.ProviderProduct.provider_id == provider.id,
        )
    ).first()
    if not pp:
        raise HTTPException(status_code=404, detail="Product not found")
    data = body.model_dump(exclude_unset=True)
    for k, v in data.items():
        setattr(pp, k, v)
    session.add(pp)
    session.commit()
    session.refresh(pp)
    return pp


@app.delete("/provider/products/{product_id}")
def provider_delete_product(
    product_id: int,
    current: Annotated[
        tuple[models.User, models.Provider],
        Depends(security.get_current_provider_user),
    ],
    session: Session = Depends(get_session),
) -> dict:
    """Delete a provider product (own products only)."""
    _user, provider = current
    pp = session.exec(
        select(models.ProviderProduct).where(
            models.ProviderProduct.id == product_id,
            models.ProviderProduct.provider_id == provider.id,
        )
    ).first()
    if not pp:
        raise HTTPException(status_code=404, detail="Product not found")
    session.delete(pp)
    session.commit()
    return {"status": "deleted", "id": product_id}


@app.post("/provider/products/{product_id}/image")
@limiter.limit(
    f"{getattr(settings, 'rate_limit_upload_per_hour', 10)}/hour",
    key_func=_rate_limit_key_user,
)
async def provider_upload_product_image(
    request: Request,
    product_id: int,
    current: Annotated[
        tuple[models.User, models.Provider],
        Depends(security.get_current_provider_user),
    ],
    file: Annotated[UploadFile, File()],
    session: Session = Depends(get_session),
) -> JSONResponse:
    """Upload image for a provider product."""
    _user, provider = current
    pp = session.exec(
        select(models.ProviderProduct).where(
            models.ProviderProduct.id == product_id,
            models.ProviderProduct.provider_id == provider.id,
        )
    ).first()
    if not pp:
        raise HTTPException(status_code=404, detail="Product not found")
    contents = await file.read()
    if len(contents) > MAX_IMAGE_SIZE:
        raise HTTPException(
            status_code=400,
            detail=f"File too large. Max size: {MAX_IMAGE_SIZE // (1024 * 1024)}MB",
        )
    content_type = _resolve_raster_image_content_type(file, contents)
    if content_type not in ALLOWED_IMAGE_TYPES:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid file type. Allowed: {', '.join(sorted(ALLOWED_IMAGE_TYPES))}",
        )
    contents = optimize_image(contents, content_type)
    provider_dir = UPLOADS_DIR / "providers" / provider.token / "products"
    provider_dir.mkdir(parents=True, exist_ok=True)
    if pp.image_filename:
        old_path = provider_dir / pp.image_filename
        if old_path.exists():
            old_path.unlink()
    ext = Path(file.filename or "image.jpg").suffix.lower()
    if ext not in [".jpg", ".jpeg", ".png", ".webp", ".avif"]:
        ext = ".jpg"
    new_filename = f"{uuid4()}{ext}"
    (provider_dir / new_filename).write_bytes(contents)
    pp.image_filename = new_filename
    session.add(pp)
    session.commit()
    session.refresh(pp)
    image_url = f"/uploads/providers/{provider.token}/products/{pp.image_filename}"
    return JSONResponse(
        content={
            "id": pp.id,
            "image_filename": pp.image_filename,
            "image_url": image_url,
        },
        status_code=status.HTTP_200_OK,
    )


# ============ TENANT PRODUCTS ============


@app.get("/tenant-products")
def list_tenant_products(
    request: Request,
    response: Response,
    current_user: Annotated[models.User, Depends(require_permission(Permission.PRODUCT_READ))],
    session: Session = Depends(get_session),
    active_only: bool = True,
) -> list[dict]:
    """List products selected by the tenant (restaurant)."""
    query = select(models.TenantProduct).where(
        models.TenantProduct.tenant_id == current_user.tenant_id
    )

    if active_only:
        query = query.where(models.TenantProduct.is_active == True)

    tenant_products = session.exec(query.order_by(models.TenantProduct.name)).all()

    result = []
    price_time = datetime.now(timezone.utc)
    tenant = session.get(models.Tenant, current_user.tenant_id)
    lunch_only = lunch_menu_active(tenant, price_time)
    stir_fry = lunch_only and tenant.lunch_stir_fry_day == singapore_day(price_time)
    for tp in tenant_products:
        # Get catalog item info
        catalog_item = session.exec(
            select(models.ProductCatalog).where(
                models.ProductCatalog.id == tp.catalog_id
            )
        ).first()

        # Get provider product info if linked
        provider_info = None
        if tp.provider_product_id:
            provider_product = session.exec(
                select(models.ProviderProduct).where(
                    models.ProviderProduct.id == tp.provider_product_id
                )
            ).first()
            if provider_product:
                provider = session.exec(
                    select(models.Provider).where(
                        models.Provider.id == provider_product.provider_id
                    )
                ).first()
                if provider:
                    provider_info = {
                        "provider_id": provider.id,
                        "provider_name": provider.name,
                        "provider_price_cents": provider_product.price_cents,
                    }

        scheduled_price = lunch_menu_price(tenant, catalog_item, tp.price_cents, price_time)
        result.append(
            {
                "id": tp.id,
                "name": tp.name,
                "price_cents": tp.price_cents,
                **(scheduled_price.presentation() if scheduled_price else {}),
                **({"ordering_category": lunch_category(catalog_item.category if catalog_item else None, tp.name, stir_fry=stir_fry)}
                   if lunch_only else {}),
                "image_filename": tp.image_filename,
                "ingredients": tp.ingredients,
                "is_active": tp.is_active,
                "catalog_id": tp.catalog_id,
                "catalog_name": catalog_item.name if catalog_item else None,
                "provider_info": provider_info,
                "product_id": tp.product_id,  # For backward compatibility
                "available_from": tp.available_from.isoformat() if tp.available_from else None,
                "available_until": tp.available_until.isoformat() if tp.available_until else None,
            }
        )

    return JSONResponse(content=result)


@app.post("/tenant-products")
def create_tenant_product(
    product_data: models.TenantProductCreate,
    current_user: Annotated[models.User, Depends(require_permission(Permission.PRODUCT_WRITE))],
    session: Session = Depends(get_session),
) -> models.TenantProduct:
    """Add a product from catalog to tenant's menu.

    This creates BOTH:
    1. A Product entry (shows on /products page)
    2. A TenantProduct entry (links to catalog for metadata)
    """
    # Get catalog item
    catalog_item = session.exec(
        select(models.ProductCatalog).where(
            models.ProductCatalog.id == product_data.catalog_id
        )
    ).first()
    if not catalog_item:
        raise HTTPException(status_code=404, detail="Catalog item not found")

    # Get provider product for additional info if specified
    provider_product = None
    if product_data.provider_product_id:
        provider_product = session.exec(
            select(models.ProviderProduct).where(
                models.ProviderProduct.id == product_data.provider_product_id,
                models.ProviderProduct.catalog_id == product_data.catalog_id,
            )
        ).first()
        if not provider_product:
            raise HTTPException(
                status_code=404,
                detail="Provider product not found or doesn't match catalog",
            )

    # Use catalog name if name not provided
    product_name = product_data.name or catalog_item.name

    # Determine price
    price_cents = product_data.price_cents
    if price_cents is None and provider_product:
        price_cents = provider_product.price_cents
    if price_cents is None:
        raise HTTPException(status_code=400, detail="Price is required")
    # Cost: optional; default from provider price when adding from catalog
    cost_cents = product_data.cost_cents
    if cost_cents is None and provider_product and provider_product.price_cents is not None:
        cost_cents = provider_product.price_cents

    # Determine category and subcategory from catalog
    category = catalog_item.category
    subcategory = catalog_item.subcategory

    # Get image from provider product if available
    image_filename = None
    if provider_product and provider_product.image_filename:
        provider = session.exec(
            select(models.Provider).where(
                models.Provider.id == provider_product.provider_id
            )
        ).first()
        if provider:
            image_filename = (
                f"providers/{provider.token}/products/{provider_product.image_filename}"
            )

    # 1. Create the actual Product (shows on /products page)
    product = models.Product(
        tenant_id=current_user.tenant_id,
        name=product_name,
        price_cents=price_cents,
        cost_cents=cost_cents,
        description=catalog_item.description,
        image_filename=image_filename,
        category=category,
        subcategory=subcategory,
        available_from=product_data.available_from,
        available_until=product_data.available_until,
    )
    session.add(product)
    session.commit()
    session.refresh(product)

    # 2. Create TenantProduct (links to catalog for metadata tracking)
    tenant_product = models.TenantProduct(
        tenant_id=current_user.tenant_id,
        catalog_id=product_data.catalog_id,
        provider_product_id=product_data.provider_product_id,
        product_id=product.id,  # Link to the actual Product
        name=product_name,
        price_cents=price_cents,
        cost_cents=cost_cents,
        available_from=product_data.available_from,
        available_until=product_data.available_until,
    )

    session.add(tenant_product)
    session.commit()
    session.refresh(tenant_product)

    # 3. Create or find inventory Supplier from Provider (if provider selected)
    inventory_supplier_id = None
    if provider_product:
        provider = session.exec(
            select(models.Provider).where(
                models.Provider.id == provider_product.provider_id
            )
        ).first()
        if provider:
            # Check if Supplier already exists for this provider+tenant
            existing_supplier = session.exec(
                select(inventory_models.Supplier).where(
                    inventory_models.Supplier.tenant_id == current_user.tenant_id,
                    inventory_models.Supplier.code == f"PROV-{provider.id}",
                    inventory_models.Supplier.is_deleted == False,
                )
            ).first()

            if existing_supplier:
                inventory_supplier_id = existing_supplier.id
            else:
                # Create new Supplier from Provider
                new_supplier = inventory_models.Supplier(
                    tenant_id=current_user.tenant_id,
                    name=provider.name,
                    code=f"PROV-{provider.id}",
                    notes=f"Auto-created from catalog provider: {provider.name}",
                )
                session.add(new_supplier)
                session.commit()
                session.refresh(new_supplier)
                inventory_supplier_id = new_supplier.id

    # 4. Create InventoryItem for this product (if inventory tracking enabled)
    tenant = session.exec(
        select(models.Tenant).where(models.Tenant.id == current_user.tenant_id)
    ).first()

    if tenant:
        # Generate SKU from catalog info
        sku_base = catalog_item.name[:20].upper().replace(" ", "-").replace(".", "")
        sku = f"CAT-{catalog_item.id}-{sku_base}"

        # Check if InventoryItem already exists (by SKU)
        existing_item = session.exec(
            select(inventory_models.InventoryItem).where(
                inventory_models.InventoryItem.tenant_id == current_user.tenant_id,
                inventory_models.InventoryItem.sku == sku,
                inventory_models.InventoryItem.is_deleted == False,
            )
        ).first()

        if not existing_item:
            # Map catalog category to inventory category
            inv_category = "other"
            if category:
                cat_lower = category.lower()
                if (
                    "wine" in cat_lower
                    or "beverage" in cat_lower
                    or "drink" in cat_lower
                ):
                    inv_category = "beverages"
                elif (
                    "food" in cat_lower or "main" in cat_lower or "starter" in cat_lower
                ):
                    inv_category = "ingredients"

            # Create InventoryItem
            inventory_item = inventory_models.InventoryItem(
                tenant_id=current_user.tenant_id,
                sku=sku,
                name=product_name,
                description=catalog_item.description,
                unit="piece",  # Default to piece for catalog items
                category=inv_category,
                reorder_level=5,  # Default reorder level
                reorder_quantity=10,  # Default reorder quantity
                default_supplier_id=inventory_supplier_id,
                current_quantity=0,  # Start with 0 stock
                average_cost_cents=provider_product.price_cents
                if provider_product and provider_product.price_cents
                else 0,
            )
            session.add(inventory_item)
            session.commit()

    return tenant_product


@app.put("/tenant-products/{tenant_product_id}")
def update_tenant_product(
    tenant_product_id: int,
    product_update: models.TenantProductUpdate,
    current_user: Annotated[models.User, Depends(require_permission(Permission.PRODUCT_WRITE))],
    session: Session = Depends(get_session),
) -> models.TenantProduct:
    """Update a tenant product."""
    tenant_product = session.exec(
        select(models.TenantProduct).where(
            models.TenantProduct.id == tenant_product_id,
            models.TenantProduct.tenant_id == current_user.tenant_id,
        )
    ).first()

    if not tenant_product:
        raise HTTPException(status_code=404, detail="Tenant product not found")

    partial = product_update.model_dump(exclude_unset=True)
    if product_update.name is not None:
        tenant_product.name = product_update.name
    # DB column is NOT NULL; explicit JSON null must not clear the selling price.
    if "price_cents" in partial and partial["price_cents"] is not None:
        tenant_product.price_cents = partial["price_cents"]
    if product_update.cost_cents is not None:
        tenant_product.cost_cents = product_update.cost_cents
    if product_update.is_active is not None:
        tenant_product.is_active = product_update.is_active
    if product_update.tax_id is not None:
        if product_update.tax_id:
            tax = session.get(models.Tax, product_update.tax_id)
            if not tax or tax.tenant_id != current_user.tenant_id:
                raise HTTPException(status_code=400, detail="Invalid tax")
        tenant_product.tax_id = product_update.tax_id or None
    if "available_from" in partial:
        tenant_product.available_from = partial["available_from"]
    if "available_until" in partial:
        tenant_product.available_until = partial["available_until"]

    session.add(tenant_product)
    session.commit()
    session.refresh(tenant_product)
    return tenant_product


@app.delete("/tenant-products/{tenant_product_id}")
def delete_tenant_product(
    tenant_product_id: int,
    current_user: Annotated[models.User, Depends(require_permission(Permission.PRODUCT_WRITE))],
    session: Session = Depends(get_session),
) -> dict:
    """Delete a tenant product."""
    tenant_product = session.exec(
        select(models.TenantProduct).where(
            models.TenantProduct.id == tenant_product_id,
            models.TenantProduct.tenant_id == current_user.tenant_id,
        )
    ).first()

    if not tenant_product:
        raise HTTPException(status_code=404, detail="Tenant product not found")

    session.delete(tenant_product)
    session.commit()
    return {"status": "deleted", "id": tenant_product_id}


# ============ FLOORS ============


@app.get("/floors")
def list_floors(
    current_user: Annotated[models.User, Depends(require_permission(Permission.FLOOR_READ))],
    session: Session = Depends(get_session),
) -> list[dict]:
    """List all floors for this tenant, including default waiter info."""
    floors = session.exec(
        select(models.Floor)
        .where(models.Floor.tenant_id == current_user.tenant_id)
        .order_by(models.Floor.sort_order, models.Floor.name)
    ).all()

    # Collect waiter IDs to resolve names in one query
    waiter_ids = {f.default_waiter_id for f in floors if f.default_waiter_id}
    waiter_map: dict[int, str] = {}
    if waiter_ids:
        waiters = session.exec(
            select(models.User).where(models.User.id.in_(waiter_ids))
        ).all()
        waiter_map = {w.id: (w.full_name or w.email) for w in waiters}

    result = []
    for f in floors:
        d = f.model_dump()
        d["default_waiter_name"] = waiter_map.get(f.default_waiter_id) if f.default_waiter_id else None
        result.append(d)
    return result


@app.post("/floors")
def create_floor(
    floor_data: models.FloorCreate,
    current_user: Annotated[models.User, Depends(require_permission(Permission.FLOOR_WRITE))],
    session: Session = Depends(get_session),
) -> models.Floor:
    """Create a new floor/zone."""
    # Auto-assign sort_order if not provided
    sort_order = floor_data.sort_order
    if sort_order is None:
        max_order = session.exec(
            select(models.Floor.sort_order)
            .where(models.Floor.tenant_id == current_user.tenant_id)
            .order_by(models.Floor.sort_order.desc())
        ).first()
        sort_order = (max_order or 0) + 1

    sz = (
        _parse_floor_seating_zone_for_write(floor_data.seating_zone)
        if floor_data.seating_zone is not None
        else "any"
    )
    floor = models.Floor(
        name=floor_data.name,
        sort_order=sort_order,
        tenant_id=current_user.tenant_id,
        is_active=floor_data.is_active if floor_data.is_active is not None else True,
        seating_zone=sz,
    )
    session.add(floor)
    session.commit()
    session.refresh(floor)
    return floor


@app.put("/floors/{floor_id}")
def update_floor(
    floor_id: int,
    floor_update: models.FloorUpdate,
    current_user: Annotated[models.User, Depends(require_permission(Permission.FLOOR_WRITE))],
    session: Session = Depends(get_session),
) -> models.Floor:
    """Update a floor."""
    floor = session.exec(
        select(models.Floor).where(
            models.Floor.id == floor_id,
            models.Floor.tenant_id == current_user.tenant_id,
        )
    ).first()

    if not floor:
        raise HTTPException(status_code=404, detail="Floor not found")

    if floor_update.name is not None:
        floor.name = floor_update.name
    if floor_update.sort_order is not None:
        floor.sort_order = floor_update.sort_order
    if floor_update.default_waiter_id is not None:
        if floor_update.default_waiter_id == 0:
            floor.default_waiter_id = None
        else:
            waiter = session.exec(
                select(models.User).where(
                    models.User.id == floor_update.default_waiter_id,
                    models.User.tenant_id == current_user.tenant_id,
                    models.User.role == models.UserRole.waiter,
                )
            ).first()
            if not waiter:
                raise HTTPException(status_code=400, detail="Waiter not found")
            floor.default_waiter_id = waiter.id
    if floor_update.is_active is not None:
        floor.is_active = floor_update.is_active
    if floor_update.seating_zone is not None:
        floor.seating_zone = _parse_floor_seating_zone_for_write(floor_update.seating_zone)

    session.add(floor)
    session.commit()
    session.refresh(floor)
    return floor


@app.delete("/floors/{floor_id}")
def delete_floor(
    floor_id: int,
    current_user: Annotated[models.User, Depends(require_permission(Permission.FLOOR_WRITE))],
    session: Session = Depends(get_session),
) -> dict:
    """Delete a floor. Tables on this floor will have floor_id set to null."""
    floor = session.exec(
        select(models.Floor).where(
            models.Floor.id == floor_id,
            models.Floor.tenant_id == current_user.tenant_id,
        )
    ).first()

    if not floor:
        raise HTTPException(status_code=404, detail="Floor not found")

    session.delete(floor)
    session.commit()
    return {"status": "deleted", "id": floor_id}


@app.put("/floors/{floor_id}/assign-waiter")
def assign_waiter_to_floor(
    floor_id: int,
    body: dict,
    current_user: Annotated[models.User, Depends(require_permission(Permission.TABLE_WRITE))],
    session: Session = Depends(get_session),
) -> dict:
    """Assign a default waiter to a floor. Send waiter_id=null to unassign."""
    floor = session.exec(
        select(models.Floor).where(
            models.Floor.id == floor_id,
            models.Floor.tenant_id == current_user.tenant_id,
        )
    ).first()
    if not floor:
        raise HTTPException(status_code=404, detail="Floor not found")

    waiter_id = body.get("waiter_id")
    if waiter_id is not None:
        waiter = session.exec(
            select(models.User).where(
                models.User.id == waiter_id,
                models.User.tenant_id == current_user.tenant_id,
                models.User.role == models.UserRole.waiter,
            )
        ).first()
        if not waiter:
            raise HTTPException(status_code=400, detail="Waiter not found or not a waiter role")
        floor.default_waiter_id = waiter.id
    else:
        floor.default_waiter_id = None

    session.add(floor)
    session.commit()
    session.refresh(floor)

    # Resolve waiter name for response
    waiter_name = None
    if floor.default_waiter_id:
        w = session.get(models.User, floor.default_waiter_id)
        waiter_name = w.full_name or w.email if w else None

    return {
        "floor_id": floor.id,
        "default_waiter_id": floor.default_waiter_id,
        "default_waiter_name": waiter_name,
    }


# ============ WORKING PLAN (SCHEDULE) ============

def _shift_to_dict(shift: models.Shift, user_name: str, user_role: str) -> dict:
    """Build shift response with user name and role."""
    return {
        "id": shift.id,
        "tenant_id": shift.tenant_id,
        "user_id": shift.user_id,
        "user_name": user_name,
        "user_role": user_role,
        "date": shift.shift_date.isoformat() if shift.shift_date else None,
        "start_time": shift.start_time.strftime("%H:%M") if shift.start_time else None,
        "end_time": shift.end_time.strftime("%H:%M") if shift.end_time else None,
        "label": shift.label,
        "created_at": shift.created_at.isoformat() if shift.created_at else None,
        "updated_at": shift.updated_at.isoformat() if shift.updated_at else None,
    }


def _mark_working_plan_updated(session: Session, tenant_id: int) -> None:
    """Set tenant.working_plan_updated_at so owner sees the '*' in nav."""
    tenant = session.get(models.Tenant, tenant_id)
    if tenant:
        tenant.working_plan_updated_at = datetime.now(timezone.utc)
        session.add(tenant)


def _mark_working_plan_seen_by_owner(session: Session, tenant_id: int) -> None:
    """Set tenant.working_plan_owner_seen_at when owner views the working plan."""
    tenant = session.get(models.Tenant, tenant_id)
    if tenant:
        tenant.working_plan_owner_seen_at = datetime.now(timezone.utc)
        session.add(tenant)


@app.get("/schedule/notification")
def schedule_notification(
    current_user: Annotated[models.User, Depends(security.get_current_user)],
    session: Session = Depends(get_session),
) -> dict:
    """Return whether the owner has unseen working plan updates (for '*' in nav). Only owners get has_updates."""
    if current_user.tenant_id is None or current_user.role != models.UserRole.owner:
        return {"has_updates": False}
    tenant = session.get(models.Tenant, current_user.tenant_id)
    if not tenant or not tenant.working_plan_updated_at:
        return {"has_updates": False}
    if not tenant.working_plan_owner_seen_at:
        return {"has_updates": True}
    return {"has_updates": tenant.working_plan_updated_at > tenant.working_plan_owner_seen_at}


@app.get("/schedule")
def list_schedule(
    current_user: Annotated[models.User, Depends(require_permission(Permission.SCHEDULE_READ))],
    session: Session = Depends(get_session),
    from_date: str = Query(..., description="Start date YYYY-MM-DD"),
    to_date: str = Query(..., description="End date YYYY-MM-DD"),
) -> list[dict]:
    """List shifts for the tenant in the given date range (inclusive)."""
    from datetime import datetime as dt_parse
    try:
        fd = dt_parse.strptime(from_date, "%Y-%m-%d").date()
        td = dt_parse.strptime(to_date, "%Y-%m-%d").date()
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid date format; use YYYY-MM-DD")
    if fd > td:
        raise HTTPException(status_code=400, detail="from_date must be <= to_date")
    shifts = session.exec(
        select(models.Shift)
        .where(models.Shift.tenant_id == current_user.tenant_id)
        .where(models.Shift.shift_date >= fd)
        .where(models.Shift.shift_date <= td)
    ).all()
    user_ids = {s.user_id for s in shifts}
    user_map: dict[int, tuple[str, str]] = {}
    if user_ids:
        users = session.exec(
            select(models.User).where(models.User.id.in_(user_ids))
        ).all()
        for u in users:
            user_map[u.id] = (u.full_name or u.email or "", u.role.value if u.role else "")
    if current_user.role == models.UserRole.owner and current_user.tenant_id:
        _mark_working_plan_seen_by_owner(session, current_user.tenant_id)
        session.commit()
    return [_shift_to_dict(s, user_map.get(s.user_id, ("", ""))[0], user_map.get(s.user_id, ("", ""))[1]) for s in shifts]


def _parse_schedule_date(value: str, field_name: str) -> date:
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        raise HTTPException(status_code=400, detail=f"Invalid {field_name}; use YYYY-MM-DD")


def _leave_record_to_dict(record: models.StaffLeaveRecord, user: models.User | None = None) -> dict:
    return {
        "id": record.id,
        "tenant_id": record.tenant_id,
        "user_id": record.user_id,
        "user_name": (user.full_name or user.email) if user else "",
        "user_role": user.role.value if user and user.role else "",
        "kind": record.kind,
        "date_from": record.date_from.isoformat(),
        "date_to": record.date_to.isoformat(),
        "days": record.days,
        "status": record.status,
        "notes": record.notes,
        "created_by_user_id": record.created_by_user_id,
        "created_at": record.created_at.isoformat() if record.created_at else None,
    }


@app.get("/schedule/leave-records")
def list_schedule_leave_records(
    current_user: Annotated[models.User, Depends(require_permission(Permission.SCHEDULE_READ))],
    session: Session = Depends(get_session),
    from_date: str = Query(..., description="Start date YYYY-MM-DD"),
    to_date: str = Query(..., description="End date YYYY-MM-DD"),
) -> list[dict]:
    """List annual leave / MC records that overlap the selected Timetable range."""
    if current_user.tenant_id is None:
        raise HTTPException(status_code=403, detail="Tenant required")
    fd = _parse_schedule_date(from_date, "from_date")
    td = _parse_schedule_date(to_date, "to_date")
    if fd > td:
        raise HTTPException(status_code=400, detail="from_date must be <= to_date")
    if (td - fd).days > 366:
        raise HTTPException(status_code=400, detail="Date range is too large")
    records = session.exec(
        select(models.StaffLeaveRecord)
        .where(models.StaffLeaveRecord.tenant_id == current_user.tenant_id)
        .where(models.StaffLeaveRecord.date_from <= td)
        .where(models.StaffLeaveRecord.date_to >= fd)
        .order_by(models.StaffLeaveRecord.date_from.asc(), models.StaffLeaveRecord.id.asc())
    ).all()
    user_ids = {r.user_id for r in records}
    users = session.exec(select(models.User).where(models.User.id.in_(user_ids))).all() if user_ids else []
    user_map = {u.id: u for u in users if u.id is not None}
    return [_leave_record_to_dict(record, user_map.get(record.user_id)) for record in records]


@app.post("/schedule/leave-records")
def create_schedule_leave_record(
    body: models.StaffLeaveRecordCreate,
    current_user: Annotated[models.User, Depends(require_permission(Permission.SCHEDULE_WRITE))],
    session: Session = Depends(get_session),
) -> dict:
    """Create a simple approved leave/MC ledger row for Timetable planning."""
    if current_user.tenant_id is None:
        raise HTTPException(status_code=403, detail="Tenant required")
    if not can_manage_all_schedules(current_user):
        raise HTTPException(status_code=403, detail="Only managers can record leave/MC entries")
    fd = _parse_schedule_date(body.date_from, "date_from")
    td = _parse_schedule_date(body.date_to, "date_to")
    if fd > td:
        raise HTTPException(status_code=400, detail="date_from must be <= date_to")
    kind = (body.kind or "").strip().lower()
    if kind not in {"annual_leave", "mc"}:
        raise HTTPException(status_code=400, detail="kind must be annual_leave or mc")
    status_value = (body.status or "approved").strip().lower()
    if status_value not in {"approved", "pending", "rejected"}:
        raise HTTPException(status_code=400, detail="status must be approved, pending, or rejected")
    target = session.exec(
        select(models.User).where(
            models.User.id == body.user_id,
            models.User.tenant_id == current_user.tenant_id,
        )
    ).first()
    if not target or target.role not in _SCHEDULE_PLAN_USER_ROLES:
        raise HTTPException(status_code=400, detail="User cannot be scheduled on the working plan")
    record = models.StaffLeaveRecord(
        tenant_id=current_user.tenant_id,
        user_id=target.id,
        kind=kind,
        date_from=fd,
        date_to=td,
        days=float(body.days),
        status=status_value,
        notes=(body.notes or "").strip() or None,
        created_by_user_id=current_user.id,
    )
    session.add(record)
    _mark_working_plan_updated(session, current_user.tenant_id)
    session.commit()
    session.refresh(record)
    return _leave_record_to_dict(record, target)


@app.delete("/schedule/leave-records/{record_id}")
def delete_schedule_leave_record(
    record_id: int,
    current_user: Annotated[models.User, Depends(require_permission(Permission.SCHEDULE_WRITE))],
    session: Session = Depends(get_session),
) -> dict:
    """Delete a leave/MC ledger row. Kept simple for launch; audit table can follow with HR approvals."""
    if current_user.tenant_id is None:
        raise HTTPException(status_code=403, detail="Tenant required")
    if not can_manage_all_schedules(current_user):
        raise HTTPException(status_code=403, detail="Only managers can delete leave/MC entries")
    record = session.exec(
        select(models.StaffLeaveRecord).where(
            models.StaffLeaveRecord.id == record_id,
            models.StaffLeaveRecord.tenant_id == current_user.tenant_id,
        )
    ).first()
    if not record:
        raise HTTPException(status_code=404, detail="Leave record not found")
    session.delete(record)
    _mark_working_plan_updated(session, current_user.tenant_id)
    session.commit()
    return {"deleted": True, "id": record_id}


_SCHEDULE_PLAN_USER_ROLES = frozenset(
    {
        models.UserRole.owner,
        models.UserRole.admin,
        models.UserRole.kitchen,
        models.UserRole.bartender,
        models.UserRole.waiter,
        models.UserRole.receptionist,
    }
)


def _require_schedule_shift_access(actor: models.User, shift_user_id: int) -> None:
    """Non-owner/admin callers may only write shifts assigned to themselves."""
    if can_manage_all_schedules(actor):
        return
    if shift_user_id != actor.id:
        raise HTTPException(status_code=403, detail="Permission denied")


@app.get("/schedule/export")
def export_schedule_month(
    current_user: Annotated[models.User, Depends(require_permission(Permission.SCHEDULE_READ))],
    session: Session = Depends(get_session),
    user_id: int = Query(..., description="Scheduled worker (must belong to tenant)"),
    year: int = Query(..., ge=2000, le=2100),
    month: int = Query(..., ge=1, le=12),
    lang: str | None = Query(None, description="UI language for column headers (e.g. en, de, es)"),
) -> StreamingResponse:
    """Export one worker's shifts for a calendar month as Excel. Dates/times match the schedule API (tenant calendar day + local times)."""
    if current_user.tenant_id is None:
        raise HTTPException(status_code=403, detail="Tenant required")
    target = session.exec(
        select(models.User).where(
            models.User.id == user_id,
            models.User.tenant_id == current_user.tenant_id,
        )
    ).first()
    if not target:
        raise HTTPException(status_code=400, detail="User not found")
    if target.role not in _SCHEDULE_PLAN_USER_ROLES:
        raise HTTPException(status_code=400, detail="User cannot be scheduled on the working plan")
    fd = date(year, month, 1)
    ld = date(year, month, monthrange(year, month)[1])
    shifts = session.exec(
        select(models.Shift)
        .where(models.Shift.tenant_id == current_user.tenant_id)
        .where(models.Shift.user_id == user_id)
        .where(models.Shift.shift_date >= fd)
        .where(models.Shift.shift_date <= ld)
        .order_by(models.Shift.shift_date.asc(), models.Shift.start_time.asc())
    ).all()
    L = schedule_export_labels(lang)
    try:
        from openpyxl import Workbook
    except ImportError:
        raise HTTPException(status_code=500, detail="Excel export requires openpyxl")
    wb = Workbook()
    ws = wb.active
    title_base = f"{L['sheet']} {year}-{month:02d}"
    ws.title = title_base[:31]
    worker_name = target.full_name or target.email or str(user_id)
    user_role = target.role.value if target.role else ""
    ws.append(
        [
            L["date"],
            L["start_time"],
            L["end_time"],
            L["label"],
            L["employee"],
            L["role"],
        ]
    )
    for s in shifts:
        ws.append(
            [
                s.shift_date.isoformat(),
                s.start_time.strftime("%H:%M") if s.start_time else "",
                s.end_time.strftime("%H:%M") if s.end_time else "",
                (s.label or ""),
                worker_name,
                user_role,
            ]
        )
    start_dt = datetime.combine(fd, time.min, tzinfo=timezone.utc)
    end_dt = datetime.combine(ld, time.max, tzinfo=timezone.utc)
    tip_orders = session.exec(
        select(models.Order)
        .where(models.Order.tenant_id == current_user.tenant_id)
        .where(models.Order.tip_attributed_user_id == user_id)
        .where(models.Order.status == models.OrderStatus.paid)
        .where(models.Order.deleted_at.is_(None))
        .where(models.Order.paid_at >= start_dt)
        .where(models.Order.paid_at <= end_dt)
    ).all()
    tip_total = sum(int(o.tip_amount_cents or 0) for o in tip_orders)
    ws.append([])
    ws.append(
        [
            L["tips_month"],
            "",
            "",
            "",
            "",
            str(tip_total),
        ]
    )
    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    fn = f"working-plan-{user_id}-{year}-{month:02d}.xlsx"
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{fn}"'},
    )


@app.get("/schedule/plan-users", response_model=list[models.UserResponse])
def list_schedule_plan_users(
    current_user: Annotated[models.User, Depends(require_permission(Permission.SCHEDULE_READ))],
    session: Session = Depends(get_session),
) -> list[models.UserResponse]:
    """Staff who may be assigned shifts (same role set as Excel export). Uses SCHEDULE_READ only so kitchen/bar/waiters can load the worker list without user:read."""
    if current_user.tenant_id is None:
        raise HTTPException(status_code=403, detail="Tenant required")
    rows = session.exec(
        select(models.User).where(models.User.tenant_id == current_user.tenant_id)
    ).all()
    out: list[models.UserResponse] = []
    for u in rows:
        if u.role in _SCHEDULE_PLAN_USER_ROLES:
            out.append(
                models.UserResponse(
                    id=u.id,
                    email=u.email,
                    full_name=u.full_name,
                    role=u.role,
                    tenant_id=u.tenant_id,
                    provider_id=getattr(u, "provider_id", None),
                    employee_number=u.employee_number,
                    job_title=u.job_title,
                    phone=u.phone,
                    employment_start_date=u.employment_start_date,
                    profile_completed_at=u.profile_completed_at,
                )
            )
    out.sort(key=lambda r: ((r.full_name or r.email or "").lower(), r.id))
    return out


def _shift_duration_minutes(start_t: time, end_t: time) -> int:
    sm = start_t.hour * 60 + start_t.minute
    em = end_t.hour * 60 + end_t.minute
    return max(0, em - sm)


def _format_hours_minutes_for_export(total_minutes: int) -> str:
    if total_minutes == 0:
        return "0"
    h, m = divmod(total_minutes, 60)
    if m:
        return f"{h}h {m}m"
    return f"{h}h"


def _format_hours_minutes_signed_for_export(total_minutes: int) -> str:
    if total_minutes == 0:
        return "0"
    sign = "+" if total_minutes > 0 else "−"
    return sign + _format_hours_minutes_for_export(abs(total_minutes))


def _schedule_planned_vs_actual_row_dicts(
    session: Session,
    tenant_id: int,
    fd: date,
    td: date,
    user_id_filter: int | None = None,
) -> list[dict]:
    """Planned shift minutes vs clocked net minutes per user per day (UTC day for actual)."""
    shifts = session.exec(
        select(models.Shift)
        .where(models.Shift.tenant_id == tenant_id)
        .where(models.Shift.shift_date >= fd)
        .where(models.Shift.shift_date <= td)
    ).all()
    start_utc = datetime.combine(fd, time.min, tzinfo=timezone.utc)
    end_exclusive = datetime.combine(td + timedelta(days=1), time.min, tzinfo=timezone.utc)
    q = (
        select(models.WorkSession)
        .where(models.WorkSession.tenant_id == tenant_id)
        .where(models.WorkSession.started_at >= start_utc)
        .where(models.WorkSession.started_at < end_exclusive)
    )
    rows_ws = session.exec(q).all()

    planned: dict[tuple[int, date], int] = {}
    actual: dict[tuple[int, date], int] = {}
    user_ids: set[int] = set()

    for s in shifts:
        key = (s.user_id, s.shift_date)
        planned[key] = planned.get(key, 0) + _shift_duration_minutes(s.start_time, s.end_time)
        user_ids.add(s.user_id)

    for ws in rows_ws:
        if ws.ended_at is None:
            continue
        nm = work_session_net_duration_minutes(ws, session)
        if nm is None:
            continue
        d = ws.started_at.date()
        key = (ws.user_id, d)
        actual[key] = actual.get(key, 0) + nm
        user_ids.add(ws.user_id)

    all_keys = set(planned.keys()) | set(actual.keys())
    names: dict[int, str] = {}
    if user_ids:
        users = session.exec(select(models.User).where(models.User.id.in_(user_ids))).all()
        for u in users:
            names[u.id] = u.full_name or u.email or ""

    out_rows: list[dict] = []
    for user_id, day in sorted(all_keys, key=lambda x: (x[1], x[0])):
        p = planned.get((user_id, day), 0)
        a = actual.get((user_id, day), 0)
        out_rows.append(
            {
                "user_id": user_id,
                "user_name": names.get(user_id, ""),
                "date": day.isoformat(),
                "planned_minutes": p,
                "actual_minutes": a,
                "variance_minutes": a - p,
            }
        )
    if user_id_filter is not None:
        out_rows = [r for r in out_rows if r["user_id"] == user_id_filter]
    return out_rows


def _week_start_monday(d: date) -> date:
    """Monday as first day of week (Python Monday=0)."""
    return d - timedelta(days=d.weekday())


@app.post("/schedule/copy-week")
def copy_schedule_week(
    body: models.ShiftWeekCopy,
    current_user: Annotated[models.User, Depends(require_permission(Permission.SCHEDULE_WRITE))],
    session: Session = Depends(get_session),
) -> dict:
    """Copy all planned shifts from one Mon–Sun week to another (e.g. repeat rota). Both week starts must be Mondays."""
    from datetime import datetime as dt_parse

    if current_user.tenant_id is None:
        raise HTTPException(status_code=403, detail="Tenant required")
    try:
        src = dt_parse.strptime(body.source_week_start, "%Y-%m-%d").date()
        tgt = dt_parse.strptime(body.target_week_start, "%Y-%m-%d").date()
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid date format; use YYYY-MM-DD")
    if src.weekday() != 0 or tgt.weekday() != 0:
        raise HTTPException(status_code=400, detail="source_week_start and target_week_start must be Mondays")
    if src == tgt:
        raise HTTPException(status_code=400, detail="Source and target week must differ")
    delta_days = (tgt - src).days
    src_end = src + timedelta(days=6)
    stmt = (
        select(models.Shift)
        .where(models.Shift.tenant_id == current_user.tenant_id)
        .where(models.Shift.shift_date >= src)
        .where(models.Shift.shift_date <= src_end)
    )
    if not can_manage_all_schedules(current_user):
        stmt = stmt.where(models.Shift.user_id == current_user.id)
    shifts = session.exec(stmt).all()
    created_count = 0
    skipped_existing_count = 0
    for s in shifts:
        new_date = s.shift_date + timedelta(days=delta_days)
        if body.skip_days_with_existing_shift:
            existing = session.exec(
                select(models.Shift)
                .where(models.Shift.tenant_id == current_user.tenant_id)
                .where(models.Shift.user_id == s.user_id)
                .where(models.Shift.shift_date == new_date)
                .limit(1)
            ).first()
            if existing is not None:
                skipped_existing_count += 1
                continue
        new_shift = models.Shift(
            tenant_id=current_user.tenant_id,
            user_id=s.user_id,
            shift_date=new_date,
            start_time=s.start_time,
            end_time=s.end_time,
            label=s.label,
        )
        session.add(new_shift)
        created_count += 1
    if created_count:
        _mark_working_plan_updated(session, current_user.tenant_id)
    session.commit()
    return {"created_count": created_count, "skipped_existing_count": skipped_existing_count}


@app.get("/schedule/planned-vs-actual")
def schedule_planned_vs_actual(
    current_user: Annotated[models.User, Depends(require_permission(Permission.SCHEDULE_READ))],
    session: Session = Depends(get_session),
    from_date: str = Query(..., description="Start date YYYY-MM-DD"),
    to_date: str = Query(..., description="End date YYYY-MM-DD (inclusive)"),
    user_id: int | None = Query(None, description="If set, only this tenant user’s rows (same tenant)"),
) -> dict:
    """Compare planned shift minutes (working plan) to clocked net minutes (UTC day by started_at)."""
    try:
        fd = datetime.strptime(from_date, "%Y-%m-%d").date()
        td = datetime.strptime(to_date, "%Y-%m-%d").date()
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid date format; use YYYY-MM-DD")
    if fd > td:
        raise HTTPException(status_code=400, detail="from_date must be <= to_date")
    if current_user.tenant_id is None:
        raise HTTPException(status_code=403, detail="Tenant required")
    if user_id is not None:
        target = session.exec(
            select(models.User).where(
                models.User.id == user_id,
                models.User.tenant_id == current_user.tenant_id,
            )
        ).first()
        if not target:
            raise HTTPException(status_code=400, detail="User not found")
    if current_user.role == models.UserRole.owner and current_user.tenant_id:
        _mark_working_plan_seen_by_owner(session, current_user.tenant_id)
        session.commit()

    out_rows = _schedule_planned_vs_actual_row_dicts(session, current_user.tenant_id, fd, td, user_id)
    return {"rows": out_rows}


@app.get("/schedule/planned-vs-actual/export")
def export_schedule_planned_vs_actual(
    current_user: Annotated[models.User, Depends(require_permission(Permission.SCHEDULE_READ))],
    session: Session = Depends(get_session),
    from_date: str = Query(..., description="Start date YYYY-MM-DD"),
    to_date: str = Query(..., description="End date YYYY-MM-DD (inclusive)"),
    user_id: int | None = Query(None, description="If set, only this tenant user’s rows (same tenant)"),
    lang: str | None = Query(None, description="UI language for column headers (e.g. en, de, es)"),
) -> StreamingResponse:
    """Export planned vs clocked table for the date range as Excel (.xlsx); columns match the working-plan UI."""
    try:
        fd = datetime.strptime(from_date, "%Y-%m-%d").date()
        td = datetime.strptime(to_date, "%Y-%m-%d").date()
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid date format; use YYYY-MM-DD")
    if fd > td:
        raise HTTPException(status_code=400, detail="from_date must be <= to_date")
    if current_user.tenant_id is None:
        raise HTTPException(status_code=403, detail="Tenant required")
    if current_user.role == models.UserRole.owner and current_user.tenant_id:
        _mark_working_plan_seen_by_owner(session, current_user.tenant_id)
        session.commit()

    target: models.User | None = None
    if user_id is not None:
        target = session.exec(
            select(models.User).where(
                models.User.id == user_id,
                models.User.tenant_id == current_user.tenant_id,
            )
        ).first()
        if not target:
            raise HTTPException(status_code=400, detail="User not found")

    raw_rows = _schedule_planned_vs_actual_row_dicts(session, current_user.tenant_id, fd, td, user_id)
    rows = [r for r in raw_rows if r["planned_minutes"] > 0 or r["actual_minutes"] > 0]

    L = planned_vs_export_labels(lang)
    totals_scope = L["scope_all"]
    if user_id is not None and target is not None:
        totals_scope = target.full_name or target.email or str(user_id)
    try:
        from openpyxl import Workbook
    except ImportError:
        raise HTTPException(status_code=500, detail="Excel export requires openpyxl")

    wb = Workbook()
    ws = wb.active
    title = f"{L['sheet']} {from_date}_{to_date}"
    ws.title = title[:31]
    ws.append([L["date"], L["staff"], L["planned"], L["clocked"], L["variance"]])
    total_p = 0
    total_a = 0
    for r in rows:
        total_p += int(r["planned_minutes"])
        total_a += int(r["actual_minutes"])
        ws.append(
            [
                r["date"],
                r["user_name"],
                _format_hours_minutes_for_export(int(r["planned_minutes"])),
                _format_hours_minutes_for_export(int(r["actual_minutes"])),
                _format_hours_minutes_signed_for_export(int(r["variance_minutes"])),
            ]
        )
    ws.append([])
    ws.append(
        [
            L["totals"],
            totals_scope,
            _format_hours_minutes_for_export(total_p),
            _format_hours_minutes_for_export(total_a),
            _format_hours_minutes_signed_for_export(total_a - total_p),
        ]
    )

    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    fn = f"planned-vs-clocked-{from_date}-to-{to_date}.xlsx"
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{fn}"'},
    )


@app.get("/schedule/compliance-summary")
def schedule_compliance_summary(
    current_user: Annotated[models.User, Depends(require_permission(Permission.SCHEDULE_READ))],
    session: Session = Depends(get_session),
    from_date: str = Query(..., description="Start date YYYY-MM-DD"),
    to_date: str = Query(..., description="End date YYYY-MM-DD (inclusive)"),
    max_weekly_minutes: int = Query(
        2400,
        ge=60,
        le=10080,
        description="Flag weekly planned total above this (default 40h)",
    ),
    min_rest_minutes: int = Query(
        660,
        ge=0,
        le=1440,
        description="Minimum gap between end of one shift and start of next (default 11h)",
    ),
    yearly_warn_minutes: int = Query(
        108000,
        ge=60,
        description="Warn when yearly planned minutes exceed this (default 1800h)",
    ),
) -> dict:
    """Heuristic compliance checks on planned shifts: weekly load, rest between shifts, yearly threshold."""
    try:
        fd = datetime.strptime(from_date, "%Y-%m-%d").date()
        td = datetime.strptime(to_date, "%Y-%m-%d").date()
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid date format; use YYYY-MM-DD")
    if fd > td:
        raise HTTPException(status_code=400, detail="from_date must be <= to_date")
    if current_user.tenant_id is None:
        raise HTTPException(status_code=403, detail="Tenant required")
    if current_user.role == models.UserRole.owner and current_user.tenant_id:
        _mark_working_plan_seen_by_owner(session, current_user.tenant_id)
        session.commit()

    shifts = session.exec(
        select(models.Shift)
        .where(models.Shift.tenant_id == current_user.tenant_id)
        .where(models.Shift.shift_date >= fd)
        .where(models.Shift.shift_date <= td)
    ).all()
    warnings: list[dict] = []

    # Weekly planned totals per user per ISO week (Monday start)
    weekly: dict[tuple[int, date], int] = {}
    for s in shifts:
        wk = _week_start_monday(s.shift_date)
        key = (s.user_id, wk)
        weekly[key] = weekly.get(key, 0) + _shift_duration_minutes(s.start_time, s.end_time)

    user_ids = {s.user_id for s in shifts}
    names: dict[int, str] = {}
    if user_ids:
        users = session.exec(select(models.User).where(models.User.id.in_(user_ids))).all()
        for u in users:
            names[u.id] = u.full_name or u.email or ""

    for (uid, wk), minutes in weekly.items():
        if minutes > max_weekly_minutes:
            warnings.append(
                {
                    "code": "weekly_planned_over_limit",
                    "user_id": uid,
                    "user_name": names.get(uid, ""),
                    "week_start": wk.isoformat(),
                    "planned_minutes": minutes,
                    "limit_minutes": max_weekly_minutes,
                }
            )

    # Rest between consecutive shifts (per user, chronological)
    by_user: dict[int, list[models.Shift]] = {}
    for s in shifts:
        by_user.setdefault(s.user_id, []).append(s)
    for uid, lst in by_user.items():
        lst.sort(key=lambda x: (x.shift_date, x.start_time))
        for i in range(len(lst) - 1):
            a, b = lst[i], lst[i + 1]
            end_a = datetime.combine(a.shift_date, a.end_time)
            start_b = datetime.combine(b.shift_date, b.start_time)
            gap_min = (start_b - end_a).total_seconds() / 60.0
            if gap_min >= 0 and gap_min < min_rest_minutes:
                warnings.append(
                    {
                        "code": "rest_between_shifts",
                        "user_id": uid,
                        "user_name": names.get(uid, ""),
                        "after_shift_id": a.id,
                        "before_shift_id": b.id,
                        "gap_minutes": int(gap_min),
                        "required_min_rest_minutes": min_rest_minutes,
                    }
                )

    # Calendar-year planned totals (full year per calendar year overlapping the query range)
    years = list(range(fd.year, td.year + 1))
    yearly: dict[tuple[int, int], int] = {}
    for y in years:
        y_shifts = session.exec(
            select(models.Shift)
            .where(models.Shift.tenant_id == current_user.tenant_id)
            .where(models.Shift.shift_date >= date(y, 1, 1))
            .where(models.Shift.shift_date <= date(y, 12, 31))
        ).all()
        for s in y_shifts:
            key = (s.user_id, y)
            yearly[key] = yearly.get(key, 0) + _shift_duration_minutes(s.start_time, s.end_time)
            user_ids.add(s.user_id)

    if user_ids:
        users = session.exec(select(models.User).where(models.User.id.in_(user_ids))).all()
        for u in users:
            names[u.id] = u.full_name or u.email or ""

    for (uid, year), minutes in yearly.items():
        if minutes >= yearly_warn_minutes:
            warnings.append(
                {
                    "code": "yearly_planned_hours_threshold",
                    "user_id": uid,
                    "user_name": names.get(uid, ""),
                    "year": year,
                    "planned_minutes": minutes,
                    "warn_at_minutes": yearly_warn_minutes,
                }
            )

    return {
        "warnings": warnings,
        "params": {
            "max_weekly_minutes": max_weekly_minutes,
            "min_rest_minutes": min_rest_minutes,
            "yearly_warn_minutes": yearly_warn_minutes,
        },
    }


@app.get("/schedule/{shift_id}")
def get_shift(
    shift_id: int,
    current_user: Annotated[models.User, Depends(require_permission(Permission.SCHEDULE_READ))],
    session: Session = Depends(get_session),
) -> dict:
    """Get one shift by id."""
    shift = session.exec(
        select(models.Shift).where(
            models.Shift.id == shift_id,
            models.Shift.tenant_id == current_user.tenant_id,
        )
    ).first()
    if not shift:
        raise HTTPException(status_code=404, detail="Shift not found")
    user = session.get(models.User, shift.user_id)
    user_name = (user.full_name or user.email or "") if user else ""
    user_role = user.role.value if user and user.role else ""
    return _shift_to_dict(shift, user_name, user_role)


@app.post("/schedule")
def create_shift(
    body: models.ShiftCreate,
    current_user: Annotated[models.User, Depends(require_permission(Permission.SCHEDULE_WRITE))],
    session: Session = Depends(get_session),
) -> dict:
    """Create a shift. User must belong to tenant and have role owner, admin, kitchen, bartender, waiter, or receptionist."""
    from datetime import datetime as dt_parse
    if current_user.tenant_id is None:
        raise HTTPException(status_code=403, detail="Tenant required")
    user = session.exec(
        select(models.User).where(
            models.User.id == body.user_id,
            models.User.tenant_id == current_user.tenant_id,
        )
    ).first()
    if not user:
        raise HTTPException(status_code=400, detail="User not found")
    _require_schedule_shift_access(current_user, body.user_id)
    if user.role not in (models.UserRole.owner, models.UserRole.admin, models.UserRole.kitchen, models.UserRole.bartender, models.UserRole.waiter, models.UserRole.receptionist):
        raise HTTPException(status_code=400, detail="User must have role owner, admin, kitchen, bartender, waiter, or receptionist")
    try:
        shift_date = dt_parse.strptime(body.date, "%Y-%m-%d").date()
        start_time = dt_parse.strptime(body.start_time[:5], "%H:%M").time()
        end_time = dt_parse.strptime(body.end_time[:5], "%H:%M").time()
    except (ValueError, TypeError):
        raise HTTPException(status_code=400, detail="Invalid date or time format; use YYYY-MM-DD and HH:MM")
    if start_time >= end_time:
        raise HTTPException(status_code=400, detail="start_time must be before end_time")
    shift = models.Shift(
        tenant_id=current_user.tenant_id,
        user_id=body.user_id,
        shift_date=shift_date,
        start_time=start_time,
        end_time=end_time,
        label=body.label,
    )
    session.add(shift)
    _mark_working_plan_updated(session, current_user.tenant_id)
    session.commit()
    session.refresh(shift)
    user_name = user.full_name or user.email or ""
    return _shift_to_dict(shift, user_name, user.role.value)


def _date_to_js_weekday(d: date) -> int:
    """Match JavaScript Date.getDay(): Sunday=0 .. Saturday=6."""
    return (d.weekday() + 1) % 7


@app.post("/schedule/bulk")
def create_shifts_bulk(
    body: models.ShiftBulkCreate,
    current_user: Annotated[models.User, Depends(require_permission(Permission.SCHEDULE_WRITE))],
    session: Session = Depends(get_session),
) -> dict:
    """Create the same shift on selected weekdays for every day in a calendar month.

    When skip_days_with_existing_shift is true, days where the user already has any shift are left unchanged
    so single-day edits and exceptions stay intact.
    """
    from datetime import datetime as dt_parse

    if current_user.tenant_id is None:
        raise HTTPException(status_code=403, detail="Tenant required")
    weekday_set = set(body.weekdays)
    if not weekday_set.issubset(range(7)):
        raise HTTPException(status_code=400, detail="weekdays must be integers 0–6 (Sunday=0 .. Saturday=6)")
    user = session.exec(
        select(models.User).where(
            models.User.id == body.user_id,
            models.User.tenant_id == current_user.tenant_id,
        )
    ).first()
    if not user:
        raise HTTPException(status_code=400, detail="User not found")
    _require_schedule_shift_access(current_user, body.user_id)
    if user.role not in (
        models.UserRole.owner,
        models.UserRole.admin,
        models.UserRole.kitchen,
        models.UserRole.bartender,
        models.UserRole.waiter,
        models.UserRole.receptionist,
    ):
        raise HTTPException(
            status_code=400,
            detail="User must have role owner, admin, kitchen, bartender, waiter, or receptionist",
        )
    try:
        start_time = dt_parse.strptime(body.start_time[:5], "%H:%M").time()
        end_time = dt_parse.strptime(body.end_time[:5], "%H:%M").time()
    except (ValueError, TypeError):
        raise HTTPException(status_code=400, detail="Invalid start_time or end_time; use HH:MM")
    if start_time >= end_time:
        raise HTTPException(status_code=400, detail="start_time must be before end_time")

    first = date(body.year, body.month, 1)
    last_day = monthrange(body.year, body.month)[1]
    created_count = 0
    skipped_existing_count = 0

    for dom in range(1, last_day + 1):
        shift_date = date(body.year, body.month, dom)
        if _date_to_js_weekday(shift_date) not in weekday_set:
            continue
        if body.skip_days_with_existing_shift:
            existing = session.exec(
                select(models.Shift)
                .where(models.Shift.tenant_id == current_user.tenant_id)
                .where(models.Shift.user_id == body.user_id)
                .where(models.Shift.shift_date == shift_date)
                .limit(1)
            ).first()
            if existing is not None:
                skipped_existing_count += 1
                continue
        shift = models.Shift(
            tenant_id=current_user.tenant_id,
            user_id=body.user_id,
            shift_date=shift_date,
            start_time=start_time,
            end_time=end_time,
            label=body.label,
        )
        session.add(shift)
        created_count += 1

    if created_count:
        _mark_working_plan_updated(session, current_user.tenant_id)
    session.commit()
    return {
        "created_count": created_count,
        "skipped_existing_count": skipped_existing_count,
    }


@app.put("/schedule/{shift_id}")
def update_shift(
    shift_id: int,
    body: models.ShiftUpdate,
    current_user: Annotated[models.User, Depends(require_permission(Permission.SCHEDULE_WRITE))],
    session: Session = Depends(get_session),
) -> dict:
    """Update a shift."""
    shift = session.exec(
        select(models.Shift).where(
            models.Shift.id == shift_id,
            models.Shift.tenant_id == current_user.tenant_id,
        )
    ).first()
    if not shift:
        raise HTTPException(status_code=404, detail="Shift not found")
    _require_schedule_shift_access(current_user, shift.user_id)
    from datetime import datetime as dt_parse
    if body.user_id is not None:
        _require_schedule_shift_access(current_user, body.user_id)
        user = session.exec(
            select(models.User).where(
                models.User.id == body.user_id,
                models.User.tenant_id == current_user.tenant_id,
            )
        ).first()
        if not user:
            raise HTTPException(status_code=400, detail="User not found")
        if user.role not in (models.UserRole.owner, models.UserRole.admin, models.UserRole.kitchen, models.UserRole.bartender, models.UserRole.waiter, models.UserRole.receptionist):
            raise HTTPException(status_code=400, detail="User must have role owner, admin, kitchen, bartender, waiter, or receptionist")
        shift.user_id = body.user_id
    if body.date is not None:
        try:
            shift.shift_date = dt_parse.strptime(body.date, "%Y-%m-%d").date()
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid date format; use YYYY-MM-DD")
    if body.start_time is not None:
        try:
            shift.start_time = dt_parse.strptime(body.start_time[:5], "%H:%M").time()
        except (ValueError, TypeError):
            raise HTTPException(status_code=400, detail="Invalid start_time; use HH:MM")
    if body.end_time is not None:
        try:
            shift.end_time = dt_parse.strptime(body.end_time[:5], "%H:%M").time()
        except (ValueError, TypeError):
            raise HTTPException(status_code=400, detail="Invalid end_time; use HH:MM")
    if body.label is not None:
        shift.label = body.label
    if shift.start_time >= shift.end_time:
        raise HTTPException(status_code=400, detail="start_time must be before end_time")
    shift.updated_at = datetime.now(timezone.utc)
    session.add(shift)
    _mark_working_plan_updated(session, current_user.tenant_id)
    session.commit()
    session.refresh(shift)
    user = session.get(models.User, shift.user_id)
    user_name = (user.full_name or user.email or "") if user else ""
    user_role = user.role.value if user and user.role else ""
    return _shift_to_dict(shift, user_name, user_role)


@app.delete("/schedule/{shift_id}")
def delete_shift(
    shift_id: int,
    current_user: Annotated[models.User, Depends(require_permission(Permission.SCHEDULE_WRITE))],
    session: Session = Depends(get_session),
) -> dict:
    """Delete a shift."""
    shift = session.exec(
        select(models.Shift).where(
            models.Shift.id == shift_id,
            models.Shift.tenant_id == current_user.tenant_id,
        )
    ).first()
    if not shift:
        raise HTTPException(status_code=404, detail="Shift not found")
    _require_schedule_shift_access(current_user, shift.user_id)
    _mark_working_plan_updated(session, current_user.tenant_id)
    session.delete(shift)
    session.commit()
    return {"deleted": True, "id": shift_id}


# ============ TABLES ============


@app.get("/tables")
@limiter.limit(
    f"{getattr(settings, 'rate_limit_admin_per_minute', 30)}/minute",
    key_func=_rate_limit_key_user,
)
def list_tables(
    request: Request,
    response: Response,
    current_user: Annotated[models.User, Depends(require_permission(Permission.TABLE_READ))],
    session: Session = Depends(get_session),
) -> list[dict]:
    tables = session.exec(
        select(models.Table).where(models.Table.tenant_id == current_user.tenant_id)
    ).all()

    # Resolve assigned waiter names (table-level and floor-level fallback)
    waiter_ids = set()
    floor_ids = set()
    for t in tables:
        if t.assigned_waiter_id:
            waiter_ids.add(t.assigned_waiter_id)
        if t.floor_id:
            floor_ids.add(t.floor_id)

    # Get floors for fallback waiter
    floor_waiter_map: dict[int, int | None] = {}
    if floor_ids:
        floors = session.exec(
            select(models.Floor).where(models.Floor.id.in_(floor_ids))
        ).all()
        for f in floors:
            floor_waiter_map[f.id] = f.default_waiter_id
            if f.default_waiter_id:
                waiter_ids.add(f.default_waiter_id)

    waiter_map: dict[int, str] = {}
    if waiter_ids:
        waiters = session.exec(
            select(models.User).where(models.User.id.in_(waiter_ids))
        ).all()
        waiter_map = {w.id: (w.full_name or w.email) for w in waiters}

    result = []
    for t in tables:
        d = t.model_dump()
        d["qr_access"] = _sign_public_table_qr_access(t.token)
        effective_waiter_id = t.assigned_waiter_id or floor_waiter_map.get(t.floor_id)
        d["assigned_waiter_name"] = waiter_map.get(t.assigned_waiter_id) if t.assigned_waiter_id else None
        d["effective_waiter_id"] = effective_waiter_id
        d["effective_waiter_name"] = waiter_map.get(effective_waiter_id) if effective_waiter_id else None
        _append_table_group_fields(session, current_user.tenant_id, t, d)
        result.append(d)
    return result


@app.get("/tables/with-status")
@limiter.limit(
    f"{getattr(settings, 'rate_limit_admin_per_minute', 30)}/minute",
    key_func=_rate_limit_key_user,
)
def list_tables_with_status(
    request: Request,
    response: Response,
    current_user: Annotated[models.User, Depends(require_permission(Permission.TABLE_READ))],
    session: Session = Depends(get_session),
) -> list[dict]:
    """List tables with computed status: available, reserved, or occupied.

    Each row includes ``operational_status`` for table **surface fill** (service pipeline only):
    available, reserved, occupied (seated/session without an in-flight kitchen order),
    open_order (active order not yet kitchen-ready), or ready_to_serve (order ``ready`` or
    ``completed`` — kitchen/service done; payment may still be pending).
    Payment/collection is separate: ``payment_status`` is ``none``, ``pending`` (bill or
    payment requested on the active order), or ``paid`` (table still links to a paid order
    while staff clears the session — chip only; often absent once the table is released).
    Reserved tables include ``upcoming_reservation`` only for assigned bookings on the
    tenant's current local service date. Future bookings remain in Reservations.
    """
    tables = session.exec(
        select(models.Table).where(models.Table.tenant_id == current_user.tenant_id)
    ).all()
    tenant = session.get(models.Tenant, current_user.tenant_id)
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")
    tenant_today = datetime.now(timezone.utc).astimezone(_tenant_timezone(tenant)).date()
    dinner_holds = _always_open(tenant) and not lunch_menu_active(tenant, datetime.now(timezone.utc))

    waiter_ids = set()
    floor_ids = set()
    for t in tables:
        if t.assigned_waiter_id:
            waiter_ids.add(t.assigned_waiter_id)
        if t.floor_id:
            floor_ids.add(t.floor_id)

    floor_waiter_map: dict[int, int | None] = {}
    if floor_ids:
        floors = session.exec(
            select(models.Floor).where(models.Floor.id.in_(floor_ids))
        ).all()
        for f in floors:
            floor_waiter_map[f.id] = f.default_waiter_id
            if f.default_waiter_id:
                waiter_ids.add(f.default_waiter_id)

    waiter_map: dict[int, str] = {}
    if waiter_ids:
        waiters = session.exec(
            select(models.User).where(models.User.id.in_(waiter_ids))
        ).all()
        waiter_map = {w.id: (w.full_name or w.email) for w in waiters}

    _in_flight_order_statuses = (
        models.OrderStatus.pending,
        models.OrderStatus.preparing,
        models.OrderStatus.ready,
        models.OrderStatus.partially_delivered,
        models.OrderStatus.completed,
    )

    result = []
    for table in tables:
        # Prefer the table's shared session order (same as get_current_order); a bare
        # .first() can pick another row when multiple in-flight orders exist on the table.
        active_order = None
        if table.active_order_id:
            cand = session.get(models.Order, table.active_order_id)
            if (
                cand
                and cand.table_id == table.id
                and cand.deleted_at is None
                and cand.status in _in_flight_order_statuses
            ):
                active_order = cand
        if active_order is None:
            active_order_candidates = session.exec(
                select(models.Order)
                .where(
                    models.Order.table_id == table.id,
                    models.Order.deleted_at.is_(None),
                    models.Order.status.in_(_in_flight_order_statuses),
                )
                .order_by(models.Order.id.desc())
            ).all()
            active_order = next(
                (
                    candidate
                    for candidate in active_order_candidates
                    if table.is_active
                    and (
                        table.activated_at is None
                        or _is_order_in_current_table_session(candidate, table)
                    )
                ),
                None,
            )
        seated_here = session.exec(
            select(models.Reservation).where(
                models.Reservation.table_id == table.id,
                models.Reservation.status == models.ReservationStatus.seated,
            )
        ).first()
        seated_queue_here = session.exec(
            select(models.GuestQueueEntry)
            .where(
                models.GuestQueueEntry.tenant_id == current_user.tenant_id,
                models.GuestQueueEntry.seated_table_id == table.id,
                models.GuestQueueEntry.status == models.GuestQueueStatus.seated,
            )
            .order_by(models.GuestQueueEntry.seated_at.desc(), models.GuestQueueEntry.id.desc())
        ).first()
        upcoming_reservation = None
        seated_reservation = None
        seated_queue_entry = None
        payment_orders: list[models.Order] = []
        if table.is_active or active_order or seated_here:
            status = "occupied"
            if active_order:
                # Service-only fill: kitchen phase, not payment/bill state.
                if active_order.status in (
                    models.OrderStatus.ready,
                    models.OrderStatus.completed,
                ):
                    operational_status = "ready_to_serve"
                else:
                    operational_status = "open_order"
            else:
                operational_status = "occupied"
                if seated_here:
                    seated_reservation = {
                        "reservation_id": seated_here.id,
                        "customer_name": seated_here.customer_name or "",
                        "party_size": seated_here.party_size,
                    }
            if seated_queue_here:
                seated_queue_entry = {
                    "id": seated_queue_here.id,
                    "queue_number": seated_queue_here.queue_number,
                    "queue_label": (
                        f"Q{seated_queue_here.queue_number:03d}"
                        if seated_queue_here.queue_number is not None
                        else "Queue"
                    ),
                    "customer_name": seated_queue_here.customer_name or "",
                    "party_size": seated_queue_here.party_size,
                    "status": seated_queue_here.status.value,
                }
        else:
            reserved_here = session.exec(
                select(models.Reservation).where(
                    models.Reservation.table_id == table.id,
                    models.Reservation.status == models.ReservationStatus.booked,
                    models.Reservation.reservation_date == tenant_today,
                ).order_by(models.Reservation.reservation_time)
            ).first()
            status = "reserved" if reserved_here else "available"
            operational_status = "reserved" if reserved_here else "available"
            if reserved_here:
                upcoming_reservation = {
                    "reservation_id": reserved_here.id,
                    "reservation_date": reserved_here.reservation_date.isoformat(),
                    "reservation_time": reserved_here.reservation_time.strftime("%H:%M"),
                    "customer_name": reserved_here.customer_name or "",
                }
        effective_waiter_id = table.assigned_waiter_id or floor_waiter_map.get(table.floor_id)

        if table.is_active:
            current_session_orders = session.exec(
                select(models.Order).where(
                    models.Order.tenant_id == current_user.tenant_id,
                    models.Order.table_id == table.id,
                    models.Order.deleted_at.is_(None),
                )
            ).all()
            session_orders_with_items: list[models.Order] = []
            for session_order in current_session_orders:
                if not _is_order_in_current_table_session(session_order, table):
                    continue
                session_items = session.exec(
                    select(models.OrderItem).where(models.OrderItem.order_id == session_order.id)
                ).all()
                if _always_open(tenant) and _served_paid_round(session_order, session_items):
                    continue
                if any(_order_item_is_active(item) for item in session_items):
                    session_orders_with_items.append(session_order)

            payment_orders = session_orders_with_items

        if active_order and not any(order.id == active_order.id for order in payment_orders):
            active_order_items = session.exec(
                select(models.OrderItem).where(models.OrderItem.order_id == active_order.id)
            ).all()
            if (
                any(_order_item_is_active(item) for item in active_order_items)
                or _order_is_settled(active_order)
                or active_order.bill_requested_at is not None
                or active_order.hitpay_payment_request_id is not None
            ):
                payment_orders.append(active_order)

        if table.active_order_id and not any(
            order.id == table.active_order_id for order in payment_orders
        ):
            linked_payment_order = session.get(models.Order, table.active_order_id)
            if (
                linked_payment_order
                and linked_payment_order.tenant_id == current_user.tenant_id
                and linked_payment_order.table_id == table.id
                and linked_payment_order.deleted_at is None
                and linked_payment_order.status != models.OrderStatus.cancelled
            ):
                linked_items = session.exec(
                    select(models.OrderItem).where(
                        models.OrderItem.order_id == linked_payment_order.id
                    )
                ).all()
                has_active_items = any(_order_item_is_active(item) for item in linked_items)
                if (
                    has_active_items
                    or _order_is_settled(linked_payment_order)
                    or linked_payment_order.bill_requested_at is not None
                    or linked_payment_order.hitpay_payment_request_id is not None
                ):
                    payment_orders.append(linked_payment_order)

        payment_summary = _derive_table_payment_summary(payment_orders)
        payment_status = _legacy_table_payment_status(payment_summary["status"])

        row = {
            "id": table.id,
            "name": table.name,
            "token": table.token,
            "qr_access": _sign_public_table_qr_access(table.token),
            "tenant_id": table.tenant_id,
            "floor_id": table.floor_id,
            "x_position": table.x_position,
            "y_position": table.y_position,
            "rotation": table.rotation,
            "shape": table.shape,
            "width": table.width,
            "height": table.height,
            "seat_count": table.seat_count,
            "status": status,
            "operational_status": operational_status,
            "payment_status": payment_status,
            "payment_before_prep": _paid_first_enabled(tenant),
            "staff_dinner_holds": dinner_holds,
            "payment_summary": payment_summary,
            "is_active": table.is_active,
            "activated_at": table.activated_at.isoformat() if table.activated_at else None,
            "always_open": _always_open(tenant),
            "public_session_stale": not _always_open(tenant) and _table_public_session_is_stale(table),
            "active_order_id": table.active_order_id,
            "assigned_waiter_id": table.assigned_waiter_id,
            "assigned_waiter_name": waiter_map.get(table.assigned_waiter_id) if table.assigned_waiter_id else None,
            "effective_waiter_id": effective_waiter_id,
            "effective_waiter_name": waiter_map.get(effective_waiter_id) if effective_waiter_id else None,
        }
        if upcoming_reservation is not None:
            row["upcoming_reservation"] = upcoming_reservation
        if seated_reservation is not None:
            row["seated_reservation"] = seated_reservation
        if seated_queue_entry is not None:
            row["seated_queue_entry"] = seated_queue_entry
        _append_table_group_fields(session, current_user.tenant_id, table, row)
        result.append(row)

    # Merge status across joined tables so the canvas shows one coherent party state.
    group_to_indices: dict[int, list[int]] = {}
    for i, table in enumerate(tables):
        if table.id is None or not table.table_group_id:
            continue
        group_to_indices.setdefault(table.table_group_id, []).append(i)

    for _gid, indices in group_to_indices.items():
        if len(indices) < 2:
            continue
        op_stats = [result[i]["operational_status"] for i in indices]
        st_stats = [result[i]["status"] for i in indices]
        payment_summaries = [
            result[i].get("payment_summary") or _derive_table_payment_summary([])
            for i in indices
        ]
        merged_op = _merge_operational_statuses(op_stats)
        merged_st = _merge_table_statuses(st_stats)
        merged_payment_summary = _merge_table_payment_summaries(payment_summaries)
        merged_pay = _legacy_table_payment_status(merged_payment_summary["status"])
        upcoming_list = [result[i].get("upcoming_reservation") for i in indices]
        merged_up = next((u for u in upcoming_list if u), None)
        seated_list = [result[i].get("seated_reservation") for i in indices]
        merged_seated = next((r for r in seated_list if r), None)
        seated_queue_list = [result[i].get("seated_queue_entry") for i in indices]
        merged_seated_queue = next((entry for entry in seated_queue_list if entry), None)
        any_active = any(result[i].get("is_active") for i in indices)
        active_oid = next(
            (result[i].get("active_order_id") for i in indices if result[i].get("active_order_id")),
            None,
        )
        for i in indices:
            result[i]["operational_status"] = merged_op
            result[i]["status"] = merged_st
            result[i]["payment_status"] = merged_pay
            result[i]["payment_summary"] = merged_payment_summary
            result[i]["is_active"] = any_active
            if active_oid is not None:
                result[i]["active_order_id"] = active_oid
            if merged_up is not None:
                result[i]["upcoming_reservation"] = merged_up
            elif merged_st != "reserved":
                result[i].pop("upcoming_reservation", None)
            if merged_seated is not None:
                result[i]["seated_reservation"] = merged_seated
            elif merged_op != "occupied":
                result[i].pop("seated_reservation", None)
            if merged_seated_queue is not None:
                result[i]["seated_queue_entry"] = merged_seated_queue
            elif merged_op != "occupied":
                result[i].pop("seated_queue_entry", None)

    return result


@app.post("/tables")
@limiter.limit(
    f"{getattr(settings, 'rate_limit_admin_per_minute', 30)}/minute",
    key_func=_rate_limit_key_user,
)
def create_table(
    request: Request,
    table_data: models.TableCreate,
    current_user: Annotated[models.User, Depends(require_permission(Permission.TABLE_WRITE))],
    session: Session = Depends(get_session),
) -> JSONResponse:
    table = models.Table(
        name=table_data.name,
        tenant_id=current_user.tenant_id,
        floor_id=table_data.floor_id,
    )
    session.add(table)
    session.commit()
    session.refresh(table)
    # Return JSONResponse so slowapi can inject rate-limit headers (it requires a Response instance)
    return JSONResponse(
        content=table.model_dump(mode="json"),
        status_code=status.HTTP_201_CREATED,
    )


@app.put("/tables/{table_id}")
@limiter.limit(
    f"{getattr(settings, 'rate_limit_admin_per_minute', 30)}/minute",
    key_func=_rate_limit_key_user,
)
def update_table(
    request: Request,
    table_id: int,
    table_update: models.TableUpdate,
    current_user: Annotated[models.User, Depends(require_permission(Permission.TABLE_WRITE))],
    session: Session = Depends(get_session),
) -> JSONResponse:
    """Update table properties including canvas layout."""
    table = session.exec(
        select(models.Table).where(
            models.Table.id == table_id,
            models.Table.tenant_id == current_user.tenant_id,
        )
    ).first()

    if not table:
        raise HTTPException(status_code=404, detail="Table not found")

    # Update all provided fields
    if table_update.name is not None:
        table.name = table_update.name
    if table_update.floor_id is not None and table.table_group_id:
        raise HTTPException(
            status_code=400,
            detail="Unjoin the table group before moving this table to another floor",
        )
    if table_update.floor_id is not None:
        table.floor_id = table_update.floor_id
    if table_update.x_position is not None:
        table.x_position = table_update.x_position
    if table_update.y_position is not None:
        table.y_position = table_update.y_position
    if table_update.rotation is not None:
        table.rotation = table_update.rotation
    if table_update.shape is not None:
        table.shape = table_update.shape
    if table_update.width is not None:
        table.width = table_update.width
    if table_update.height is not None:
        table.height = table_update.height
    if table_update.seat_count is not None:
        table.seat_count = table_update.seat_count

    session.add(table)
    session.commit()
    session.refresh(table)
    # Return JSONResponse so slowapi can inject rate-limit headers (it requires a Response instance)
    return JSONResponse(
        content=table.model_dump(mode="json"),
        status_code=status.HTTP_200_OK,
    )


@app.post("/table-groups")
@limiter.limit(
    f"{getattr(settings, 'rate_limit_admin_per_minute', 30)}/minute",
    key_func=_rate_limit_key_user,
)
def create_table_group(
    request: Request,
    body: models.TableGroupCreate,
    current_user: Annotated[models.User, Depends(require_permission(Permission.TABLE_WRITE))],
    session: Session = Depends(get_session),
) -> JSONResponse:
    """Join N tables into one logical group (same floor, no open orders or blocking reservations)."""
    ids = sorted({int(x) for x in body.table_ids})
    if len(ids) < 2:
        raise HTTPException(status_code=400, detail="At least two tables are required")
    tables = session.exec(
        select(models.Table).where(
            models.Table.id.in_(ids),
            models.Table.tenant_id == current_user.tenant_id,
        )
    ).all()
    if len(tables) != len(ids):
        raise HTTPException(status_code=404, detail="One or more tables not found")
    if any(t.table_group_id for t in tables):
        raise HTTPException(
            status_code=400,
            detail="A selected table is already in a group; unjoin it first",
        )
    floor_ids = {t.floor_id for t in tables}
    if len(floor_ids) != 1:
        raise HTTPException(status_code=400, detail="Tables must be on the same floor to join")
    for t in tables:
        if t.is_active:
            raise HTTPException(
                status_code=400,
                detail="Close active table sessions before joining",
            )
        ao = session.exec(
            select(models.Order).where(
                models.Order.table_id == t.id,
                models.Order.deleted_at.is_(None),
                models.Order.status.in_(
                    [
                        models.OrderStatus.pending,
                        models.OrderStatus.preparing,
                        models.OrderStatus.ready,
                        models.OrderStatus.partially_delivered,
                    ]
                ),
            )
        ).first()
        if ao:
            raise HTTPException(
                status_code=400,
                detail="Finish or clear open orders on all selected tables before joining",
            )
        seated = session.exec(
            select(models.Reservation).where(
                models.Reservation.table_id == t.id,
                models.Reservation.status == models.ReservationStatus.seated,
            )
        ).first()
        if seated:
            raise HTTPException(
                status_code=400,
                detail="Finish seated reservations on all selected tables before joining",
            )
        booked = session.exec(
            select(models.Reservation).where(
                models.Reservation.table_id == t.id,
                models.Reservation.status == models.ReservationStatus.booked,
            )
        ).first()
        if booked:
            raise HTTPException(
                status_code=400,
                detail="Resolve booked reservations on all selected tables before joining",
            )

    g = models.TableGroup(tenant_id=current_user.tenant_id)
    session.add(g)
    session.commit()
    session.refresh(g)
    for t in tables:
        t.table_group_id = g.id
        session.add(t)
    session.commit()
    # JSONResponse so slowapi can inject rate-limit headers (requires a Response instance)
    return JSONResponse(
        content={
            "id": g.id,
            "table_ids": ids,
            "tenant_id": current_user.tenant_id,
        },
        status_code=status.HTTP_201_CREATED,
    )


@app.delete("/table-groups/{group_id}")
@limiter.limit(
    f"{getattr(settings, 'rate_limit_admin_per_minute', 30)}/minute",
    key_func=_rate_limit_key_user,
)
def delete_table_group(
    request: Request,
    group_id: int,
    current_user: Annotated[models.User, Depends(require_permission(Permission.TABLE_WRITE))],
    session: Session = Depends(get_session),
) -> JSONResponse:
    """Dissolve a table group; physical tables and tokens are unchanged."""
    g = session.exec(
        select(models.TableGroup).where(
            models.TableGroup.id == group_id,
            models.TableGroup.tenant_id == current_user.tenant_id,
        )
    ).first()
    if not g:
        raise HTTPException(status_code=404, detail="Table group not found")
    members = _tables_in_group(session, current_user.tenant_id, group_id)
    member_ids = [m.id for m in members if m.id is not None]
    for t in members:
        t.table_group_id = None
        session.add(t)
    session.delete(g)
    session.commit()
    return JSONResponse(
        content={"dissolved": True, "id": group_id, "table_ids": member_ids},
        status_code=status.HTTP_200_OK,
    )


@app.delete("/tables/{table_id}")
@limiter.limit(
    f"{getattr(settings, 'rate_limit_admin_per_minute', 30)}/minute",
    key_func=_rate_limit_key_user,
)
def delete_table(
    request: Request,
    table_id: int,
    current_user: Annotated[models.User, Depends(require_permission(Permission.TABLE_WRITE))],
    session: Session = Depends(get_session),
    lang: str = Depends(_get_requested_language),
    reassign_to_table_id: int | None = Query(None, description="Reassign orders and reservations to this table before deleting"),
) -> JSONResponse:
    table = session.exec(
        select(models.Table).where(
            models.Table.id == table_id,
            models.Table.tenant_id == current_user.tenant_id,
        ).with_for_update()
    ).first()

    if not table:
        raise HTTPException(status_code=404, detail=api_error_payload("table_not_found", lang))

    if table.is_active and (
        _paid_first_enabled(session.get(models.Tenant, table.tenant_id))
        or any(order.payment_before_prep and _is_order_in_current_table_session(order, table)
               for order in session.exec(select(models.Order).where(
                   models.Order.table_id == table.id, models.Order.payment_before_prep == True,
               )).all())
    ):
        raise HTTPException(status_code=409, detail="Settle or cancel the current visit and close the table before deleting it.")

    has_orders = session.exec(
        select(models.Order).where(
            models.Order.tenant_id == current_user.tenant_id,
            models.Order.table_id == table_id,
            models.Order.deleted_at.is_(None),
        )
    ).first() is not None

    if has_orders and not reassign_to_table_id:
        raise HTTPException(
            status_code=400,
            detail=api_error_payload("table_has_orders", lang),
        )

    if reassign_to_table_id is not None:
        if reassign_to_table_id == table_id:
            raise HTTPException(
                status_code=400,
                detail=api_error_payload("reassign_target_must_differ", lang),
            )
        target = session.exec(
            select(models.Table).where(
                models.Table.id == reassign_to_table_id,
                models.Table.tenant_id == current_user.tenant_id,
            )
        ).first()
        if not target:
            raise HTTPException(
                status_code=404,
                detail=api_error_payload("reassign_target_not_found", lang),
            )
        # Reassign active orders only (soft-deleted are unlinked or have no table)
        orders_linked = session.exec(
            select(models.Order).where(
                models.Order.tenant_id == current_user.tenant_id,
                models.Order.table_id == table_id,
                models.Order.deleted_at.is_(None),
            )
        ).all()
        for order in orders_linked:
            order.table_id = reassign_to_table_id
            session.add(order)
        # Reassign reservations (optional link)
        reservations_linked = session.exec(
            select(models.Reservation).where(
                models.Reservation.tenant_id == current_user.tenant_id,
                models.Reservation.table_id == table_id,
            )
        ).all()
        for res in reservations_linked:
            res.table_id = reassign_to_table_id
            res.updated_at = datetime.now(timezone.utc)
            session.add(res)
    else:
        # No orders: just unlink reservations (set to null) before delete
        reservations_linked = session.exec(
            select(models.Reservation).where(
                models.Reservation.tenant_id == current_user.tenant_id,
                models.Reservation.table_id == table_id,
            )
        ).all()
        for res in reservations_linked:
            res.table_id = None
            res.updated_at = datetime.now(timezone.utc)
            session.add(res)

    gid = table.table_group_id
    others_in_group: list[models.Table] = []
    if gid:
        others_in_group = list(
            session.exec(
                select(models.Table).where(
                    models.Table.tenant_id == current_user.tenant_id,
                    models.Table.table_group_id == gid,
                    models.Table.id != table_id,
                )
            ).all()
        )

    session.delete(table)

    if gid:
        grp = session.get(models.TableGroup, gid)
        if grp and grp.tenant_id == current_user.tenant_id:
            if len(others_in_group) == 0:
                session.delete(grp)
            elif len(others_in_group) == 1:
                lone = others_in_group[0]
                lone.table_group_id = None
                session.add(lone)
                session.delete(grp)

    session.commit()
    return JSONResponse(
        content={"status": "deleted", "id": table_id},
        status_code=status.HTTP_200_OK,
    )


# ============ RESERVATIONS ============


def _parse_reservation_date(s: str) -> date:
    """Parse YYYY-MM-DD to date. Accepts full ISO datetime strings (takes first 10 chars)."""
    s = s.strip()
    if len(s) < 10:
        raise ValueError(f"Invalid date format: {s!r}. Use YYYY-MM-DD.")
    try:
        return datetime.strptime(s[:10], "%Y-%m-%d").date()
    except ValueError as e:
        raise ValueError(f"Invalid date format: {s[:10]!r}. Use YYYY-MM-DD.") from e


def _parse_reservation_time(s: str) -> time:
    """Parse HH:MM or HH:MM:SS to time. Accepts longer strings (takes first 8 chars for HH:MM:SS)."""
    s = s.strip()
    if len(s) < 5:
        raise ValueError(f"Invalid time format: {s!r}. Use HH:MM or HH:MM:SS.")
    try:
        if len(s) <= 5:
            return datetime.strptime(s[:5], "%H:%M").time()
        return datetime.strptime(s[:8], "%H:%M:%S").time()
    except ValueError as e:
        raise ValueError(f"Invalid time format: {s[:8]!r}. Use HH:MM or HH:MM:SS.") from e


def _filter_windows_by_service(
    windows: List[Tuple[time, time]], service: str | None
) -> List[Tuple[time, time]]:
    """Keep lunch (first segment) or dinner (last segment) when the day has a lunch/dinner split."""
    if not windows:
        return []
    s = (service or "").strip().lower()
    if s in ("", "all", "any"):
        return windows
    if s == "lunch":
        return [windows[0]] if len(windows) >= 1 else []
    if s == "dinner":
        return [windows[-1]] if len(windows) >= 2 else windows
    return windows


def _raise_if_reservation_time_invalid_for_opening_hours(
    session: Session,
    tenant: models.Tenant,
    res_date: date,
    res_time: time,
    service: str | None = None,
) -> None:
    windows = _opening_service_windows_for_date(session, tenant, res_date)
    if windows is None:
        return
    if len(windows) == 0:
        raise HTTPException(status_code=400, detail="Restaurant is closed on that day")
    windows = _filter_windows_by_service(windows, service)
    if len(windows) == 0:
        raise HTTPException(status_code=400, detail="Restaurant is closed for this service")
    for open_t, close_t in windows:
        if res_time < open_t:
            continue
        if _reservation_time_allowed_before_closing(res_time, close_t):
            return
    raise HTTPException(
        status_code=400,
        detail="Reservation time is outside opening hours or too close to closing.",
    )


def _effective_reservation_slot_minutes(tenant: models.Tenant) -> int:
    """Minutes between bookable start times on the public grid; null/invalid → 15 (legacy)."""
    v = tenant.reservation_slot_minutes
    if v is None or v <= 0:
        return 15
    return int(v)


def _grid_slot_times_for_windows(
    windows: List[Tuple[time, time]], slot_step_minutes: int
) -> List[time]:
    """Start times on a fixed minute grid within each window, strictly before close, respecting 1h-before-close rule."""
    step = max(1, min(120, int(slot_step_minutes)))
    seen: set[int] = set()
    out: List[time] = []
    for open_t, close_t in windows:
        om = open_t.hour * 60 + open_t.minute
        end_of_day = close_t == time.max
        cm = 24 * 60 if end_of_day else close_t.hour * 60 + close_t.minute
        t = ((om + step - 1) // step) * step
        while t < cm:
            slot = time(t // 60, t % 60)
            if end_of_day or _reservation_time_allowed_before_closing(slot, close_t):
                key = slot.hour * 60 + slot.minute
                if key not in seen:
                    seen.add(key)
                    out.append(slot)
            t += step
    out.sort(key=lambda x: x.hour * 60 + x.minute)
    return out


def _closing_time_for_date(session: Session, tenant: models.Tenant, res_date: date) -> time | None:
    """Last segment closing time for the day, or None if not configured / closed / unparseable."""
    windows = _opening_service_windows_for_date(session, tenant, res_date)
    if not windows:
        return None
    return windows[-1][1]


def _reservation_time_allowed_before_closing(reservation_time: time, closing_time: time) -> bool:
    """True if reservation_time is at least 1 hour before closing_time."""
    if closing_time == time.max:
        # An overnight service is represented as an evening segment ending at
        # the calendar boundary plus a carry-over segment on the next date.
        # Do not apply the one-hour cutoff to the artificial midnight split.
        return reservation_time < closing_time
    close_mins = closing_time.hour * 60 + closing_time.minute
    last_mins = (close_mins - 60) % (24 * 60)
    res_mins = reservation_time.hour * 60 + reservation_time.minute
    return res_mins <= last_mins


def _reservation_to_dict(
    r: models.Reservation, session: Session | None = None, include_client_tech: bool = False
) -> dict:
    """Serialize reservation for JSON (date/time as ISO strings). Includes table_name when table_id set if session provided.
    include_client_tech: when True (staff), include client_ip, user_agent, fingerprint, screen; never expose to public."""
    out = {
        "id": r.id,
        "tenant_id": r.tenant_id,
        "customer_name": r.customer_name,
        "customer_phone": r.customer_phone,
        "customer_email": r.customer_email,
        "reservation_date": r.reservation_date.isoformat() if r.reservation_date else None,
        "reservation_time": r.reservation_time.strftime("%H:%M") if r.reservation_time else None,
        "party_size": r.party_size,
        "status": r.status.value,
        "table_id": r.table_id,
        "seated_at": r.seated_at.isoformat() if r.seated_at else None,
        "token": r.token,
        "source": getattr(r, "source", models.ReservationSource.public).value,
        "created_at": r.created_at.isoformat() if r.created_at else None,
        "updated_at": r.updated_at.isoformat() if r.updated_at else None,
        "client_notes": r.client_notes,
        "customer_notes": getattr(r, "customer_notes", None),
        "owner_notes": r.owner_notes,
        "delay_notice": getattr(r, "delay_notice", None),
        "service_type": getattr(r, "service_type", None),
        "seating_preference": getattr(r, "seating_preference", None),
        "allergies_has": bool(getattr(r, "allergies_has", False)),
        "allergies_detail": getattr(r, "allergies_detail", None),
        "preferred_floor_id": getattr(r, "preferred_floor_id", None),
        "locale": getattr(r, "locale", None),
    }
    pfid = getattr(r, "preferred_floor_id", None)
    if pfid is not None and session:
        fl = session.get(models.Floor, pfid)
        out["preferred_floor_name"] = fl.name if fl else None
    else:
        out["preferred_floor_name"] = None
    if session and r.table_id is not None:
        table = session.get(models.Table, r.table_id)
        out["table_name"] = table.name if table else None
    else:
        out["table_name"] = None
    if include_client_tech:
        out["client_ip"] = r.client_ip
        out["client_user_agent"] = r.client_user_agent
        out["client_fingerprint"] = r.client_fingerprint
        out["client_screen_width"] = r.client_screen_width
        out["client_screen_height"] = r.client_screen_height
    return out


def _queue_utc_iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    normalized = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
    return normalized.astimezone(timezone.utc).isoformat()


def _queue_entry_to_dict(q: models.GuestQueueEntry, session: Session | None = None) -> dict:
    queue_label = f"Q{q.queue_number:03d}" if q.queue_number is not None else "Queue"
    out = {
        "id": q.id,
        "tenant_id": q.tenant_id,
        "service_date": q.service_date.isoformat() if q.service_date else None,
        "queue_number": q.queue_number,
        "queue_label": queue_label,
        "status_version": q.status_version,
        "customer_name": q.customer_name,
        "customer_phone": q.customer_phone,
        "party_size": q.party_size,
        "quoted_wait_minutes": q.quoted_wait_minutes,
        "status": q.status.value,
        "source": q.source.value,
        "requested_at": _queue_utc_iso(q.requested_at),
        "notified_at": _queue_utc_iso(q.notified_at),
        "arrived_at": _queue_utc_iso(q.arrived_at),
        "seated_at": _queue_utc_iso(q.seated_at),
        "completed_at": _queue_utc_iso(q.completed_at),
        "preferred_floor_id": q.preferred_floor_id,
        "preferred_table_size": q.preferred_table_size,
        "notes": q.notes,
        "linked_reservation_id": q.linked_reservation_id,
        "seated_table_id": q.seated_table_id,
        "seated_order_id": q.seated_order_id,
        "cancel_reason": q.cancel_reason,
        "created_by_user_id": q.created_by_user_id,
        "updated_at": _queue_utc_iso(q.updated_at),
    }
    if session and q.preferred_floor_id is not None:
        floor = session.get(models.Floor, q.preferred_floor_id)
        out["preferred_floor_name"] = floor.name if floor else None
    else:
        out["preferred_floor_name"] = None
    if session and q.seated_table_id is not None:
        table = session.get(models.Table, q.seated_table_id)
        out["seated_table_name"] = table.name if table else None
    else:
        out["seated_table_name"] = None
    return out


def _public_queue_entry_to_dict(q: models.GuestQueueEntry, session: Session) -> dict:
    active_statuses = [models.GuestQueueStatus.waiting, models.GuestQueueStatus.notified]
    position = None
    if q.status in active_statuses:
        active_rows = session.exec(
            select(models.GuestQueueEntry)
            .where(
                models.GuestQueueEntry.tenant_id == q.tenant_id,
                models.GuestQueueEntry.service_date == q.service_date,
                models.GuestQueueEntry.status.in_(active_statuses),
            )
            .order_by(models.GuestQueueEntry.queue_number.asc(), models.GuestQueueEntry.id.asc())
        ).all()
        active_rows = [row for row in active_rows if not _is_stale_queue_entry(row)]
        position = next((index + 1 for index, row in enumerate(active_rows) if row.id == q.id), None)

    tenant = session.get(models.Tenant, q.tenant_id)
    queue_label = f"Q{q.queue_number:03d}" if q.queue_number is not None else "Queue"
    return {
        "token": q.public_token,
        "reference": queue_label,
        "queue_number": q.queue_number,
        "queue_label": queue_label,
        "service_date": q.service_date.isoformat() if q.service_date else None,
        "status_version": q.status_version,
        "tenant_id": q.tenant_id,
        "tenant_name": tenant.name if tenant else "Restaurant",
        "customer_name": q.customer_name,
        "party_size": q.party_size,
        "quoted_wait_minutes": q.quoted_wait_minutes,
        "status": q.status.value,
        "position": position,
        "requested_at": _queue_utc_iso(q.requested_at),
        "notified_at": _queue_utc_iso(q.notified_at),
        "seated_at": _queue_utc_iso(q.seated_at),
        "completed_at": _queue_utc_iso(q.completed_at),
    }


def _capacity_for_tenant(session: Session, tenant_id: int) -> tuple[int, int]:
    """Return (total_seats, total_tables) for the tenant."""
    tables = session.exec(
        select(models.Table).where(models.Table.tenant_id == tenant_id)
    ).all()
    total_seats = sum(t.seat_count for t in tables)
    return (total_seats, len(tables))


def _tables_in_group(
    session: Session, tenant_id: int, group_id: int
) -> list[models.Table]:
    return list(
        session.exec(
            select(models.Table).where(
                models.Table.tenant_id == tenant_id,
                models.Table.table_group_id == group_id,
            )
        ).all()
    )


def _group_total_seats(session: Session, tenant_id: int, table: models.Table) -> int:
    if not table.table_group_id:
        return table.seat_count
    members = _tables_in_group(session, tenant_id, table.table_group_id)
    return sum(m.seat_count for m in members)


def _group_member_table_ids(session: Session, tenant_id: int, table: models.Table) -> list[int]:
    if not table.table_group_id:
        return [table.id] if table.id is not None else []
    return sorted(
        tid
        for tid in (
            m.id for m in _tables_in_group(session, tenant_id, table.table_group_id)
        )
        if tid is not None
    )


def _reservation_slots_overlap(
    first: models.Reservation,
    second: models.Reservation,
    turn_minutes: int | None,
) -> bool:
    """Return whether two reservations compete for the same table turn."""
    first_start = datetime.combine(first.reservation_date, first.reservation_time)
    second_start = datetime.combine(second.reservation_date, second.reservation_time)
    if turn_minutes is None or turn_minutes <= 0:
        return first_start == second_start
    turn = timedelta(minutes=turn_minutes)
    return first_start < second_start + turn and second_start < first_start + turn


def _conflicting_assigned_reservation(
    session: Session,
    reservation: models.Reservation,
    member_ids: list[int],
    tenant: models.Tenant,
) -> models.Reservation | None:
    if not member_ids:
        return None
    assigned = session.exec(
        select(models.Reservation).where(
            models.Reservation.tenant_id == reservation.tenant_id,
            models.Reservation.id != reservation.id,
            models.Reservation.table_id.in_(member_ids),
            models.Reservation.status.in_(
                [models.ReservationStatus.booked, models.ReservationStatus.seated]
            ),
        )
    ).all()
    return next(
        (
            other
            for other in assigned
            if _reservation_slots_overlap(
                reservation,
                other,
                tenant.reservation_average_table_turn_minutes,
            )
        ),
        None,
    )


def _table_group_blocks_reservation_slot(
    session: Session,
    reservation: models.Reservation,
    member_ids: list[int],
    tenant: models.Tenant,
) -> bool:
    now_utc = datetime.now(timezone.utc)
    active_statuses = [
        models.OrderStatus.pending,
        models.OrderStatus.preparing,
        models.OrderStatus.ready,
        models.OrderStatus.partially_delivered,
    ]
    for member_id in member_ids:
        member = session.get(models.Table, member_id)
        if member is None:
            continue
        seated = session.exec(
            select(models.Reservation).where(
                models.Reservation.tenant_id == reservation.tenant_id,
                models.Reservation.table_id == member_id,
                models.Reservation.status == models.ReservationStatus.seated,
                models.Reservation.id != reservation.id,
            )
        ).first()
        order = session.exec(
            select(models.Order).where(
                models.Order.tenant_id == reservation.tenant_id,
                models.Order.table_id == member_id,
                models.Order.status.in_(active_statuses),
            )
        ).first()
        if _table_blocks_reservation_slot(
            member,
            seated,
            order,
            reservation.reservation_date,
            reservation.reservation_time,
            tenant,
            now_utc,
        ):
            return True
    return False


def _table_group_display_label(session: Session, tenant_id: int, table: models.Table) -> str | None:
    if not table.table_group_id:
        return None
    members = _tables_in_group(session, tenant_id, table.table_group_id)
    names = sorted((m.name or "") for m in members)
    return " + ".join(names) if names else None


def _append_table_group_fields(
    session: Session,
    tenant_id: int,
    table: models.Table,
    row: dict,
) -> None:
    """Mutates row with group_member_ids, group_seat_total, table_group_id."""
    row["table_group_id"] = table.table_group_id
    if not table.table_group_id or table.id is None:
        row["group_member_ids"] = None
        row["group_seat_total"] = None
        return
    members = _tables_in_group(session, tenant_id, table.table_group_id)
    ids = sorted(m.id for m in members if m.id is not None)
    row["group_member_ids"] = ids
    row["group_seat_total"] = sum(m.seat_count for m in members)


_OP_STATUS_RANK = {
    "available": 1,
    "reserved": 2,
    "occupied": 3,
    "open_order": 4,
    "ready_to_serve": 5,
}


def _merge_operational_statuses(statuses: list[str]) -> str:
    best = "available"
    best_r = 0
    for s in statuses:
        r = _OP_STATUS_RANK.get(s, 0)
        if r > best_r:
            best_r = r
            best = s
    return best


def _merge_table_statuses(statuses: list[str]) -> str:
    if any(s == "occupied" for s in statuses):
        return "occupied"
    if any(s == "reserved" for s in statuses):
        return "reserved"
    return "available"


def _ensure_aware_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _always_open(tenant: models.Tenant | None) -> bool:
    # The permanent QR is independent of the staff visit/occupancy lifecycle.
    return bool(tenant and is_morinaga(tenant) and _paid_first_enabled(tenant))


def _live_round(session: Session, order: models.Order, table: models.Table | None) -> bool:
    if not table or table.tenant_id != order.tenant_id or not _is_order_in_current_table_session(order, table):
        return False
    return table.active_order_id == order.id or (
        order.payment_before_prep and _always_open(session.get(models.Tenant, table.tenant_id))
    )


def _guest_draft(session: Session, table: models.Table, owner: str | None, *, lock: bool = False):
    if not owner or not table.is_active:
        return None
    stmt = select(models.Order).where(
        models.Order.tenant_id == table.tenant_id, models.Order.table_id == table.id,
        models.Order.payment_before_prep.is_(True), models.Order.paid_at.is_(None),
        models.Order.deleted_at.is_(None), models.Order.prep_released_at.is_(None),
        models.Order.status.notin_([models.OrderStatus.paid, models.OrderStatus.cancelled]),
        models.Order.items.any(models.OrderItem.added_by_session == owner),
    ).order_by(models.Order.id.desc())
    for order in session.exec(stmt.with_for_update() if lock else stmt):
        if _is_order_in_current_table_session(order, table) and _owns_round(order, owner):
            return order
    return None


def _owns_round(order: models.Order, owner: str | None) -> bool:
    return bool(owner) and {i.added_by_session for i in order.items if _order_item_is_active(i)} == {owner}


def _draft_revision(order: models.Order) -> str:
    lines = sorted((i.id, i.quantity, i.price_cents, i.customization_summary, i.notes)
                   for i in order.items if _order_item_is_active(i))
    return hashlib.sha256(repr((order.id, lines)).encode()).hexdigest()


def _table_public_session_is_stale(table: models.Table | object) -> bool:
    """Protect a permanent QR from exposing an abandoned previous visit."""
    if not getattr(table, "is_active", False):
        return False
    activated_at = getattr(table, "activated_at", None)
    if activated_at is None:
        # Legacy active rows may predate activation timestamps; flag them in a
        # later data migration rather than unexpectedly locking a live table.
        return False
    cutoff = datetime.now(timezone.utc) - timedelta(hours=PUBLIC_TABLE_SESSION_MAX_HOURS)
    return _ensure_aware_utc(activated_at) < cutoff


def _is_order_in_current_table_session(
    order: models.Order,
    table: models.Table | None,
) -> bool:
    """Return true when an order belongs to the currently open table visit.

    A table session can contain multiple tickets/rounds for the same seated guests.
    `table.active_order_id` points at the latest/live bill, but older tickets from
    the same activation must remain visible with the current visit until staff
    closes the table.
    """
    if not table or not table.is_active or order.table_id != table.id:
        return False
    if order.status == models.OrderStatus.cancelled:
        return False
    if table.active_order_id is not None and table.active_order_id == order.id:
        return True
    if table.activated_at is None:
        return False
    return _ensure_aware_utc(order.created_at) >= _ensure_aware_utc(table.activated_at)


def _order_item_is_active(item: models.OrderItem) -> bool:
    return (
        not item.removed_by_customer
        and item.removed_by_user_id is None
        and item.status != models.OrderItemStatus.cancelled
    )


def _order_is_settled(order: models.Order) -> bool:
    return order.status == models.OrderStatus.paid or order.paid_at is not None


def _paid_first_enabled(tenant: models.Tenant | None) -> bool:
    return bool(tenant and (tenant.require_payment_before_prep or tenant.id == settings.paid_first_tenant_id))


def _awaiting_prep_release(order: models.Order) -> bool:
    return order.payment_before_prep and order.prep_released_at is None


def _counter_payment_requested(order: models.Order) -> bool:
    return bool(order.payment_before_prep and not _order_is_settled(order) and not order.requires_hitpay
                and order.bill_requested_at and order.payment_method == "terminal")


def _staff_bill_held(order: models.Order) -> bool:
    return bool(order.staff_hold_rounds and order.prep_released_at and not _order_is_settled(order)
                and not order.deleted_at and order.status != models.OrderStatus.cancelled)


def _guard_frozen_paid_first_order(order: models.Order) -> None:
    if order.payment_before_prep and (order.prep_released_at or order.hitpay_checkout_started_at
                                      or order.staff_terminal_checkout or _order_is_settled(order)):
        raise HTTPException(status_code=409, detail="This order is locked for payment. Reconcile it before editing.")


def _release_paid_first_order(
    session: Session, tenant: models.Tenant, order: models.Order, table: models.Table | None,
    *, alongside_qr_id: int | None = None, counter_checkout: bool = False,
) -> None:
    """Release once under the order lock, at settlement or explicit counter checkout."""
    if not _awaiting_prep_release(order):
        return
    if order.requires_hitpay and not (
        (order.payment_method == "hitpay" and order.hitpay_charge_id)
        or (order.payment_method == "terminal" and order.staff_terminal_checkout and order.paid_by_user_id)
    ):
        raise HTTPException(409, "HitPay must confirm this QR order before kitchen release.")
    released_at = order.paid_at
    if counter_checkout and not tenant.customer_online_payment_enabled and _counter_payment_requested(order):
        released_at = order.bill_requested_at
    if (
        not released_at or order.deleted_at or not table or not table.is_active
        or order.table_id != table.id or order.tenant_id != table.tenant_id
        or ((not _always_open(tenant) and table.active_order_id != alongside_qr_id) if alongside_qr_id is not None
            else not _live_round(session, order, table))
    ):
        raise HTTPException(status_code=409, detail="Payment needs reconciliation; this table round is no longer active.")
    items = [i for i in order.items if _order_item_is_active(i)]
    if not items or any(i.status != models.OrderItemStatus.pending for i in items):
        raise HTTPException(status_code=409, detail="This round cannot be released. Ask staff to reconcile the order.")
    lines = [
        {"product_id": i.product_id, "name": i.product_name, "quantity": i.quantity,
         "notes": i.notes, "customization": i.customization_summary, "modifiers": i.line_modifiers_summary}
        for i in sorted(items, key=lambda item: item.id or 0)
    ]
    enqueue_kitchen_receipts(session, tenant=tenant, table=table, order=order, lines=lines)
    order.prep_released_at = released_at
    if getattr(tenant, "inventory_tracking_enabled", False):
        try:
            with session.begin_nested():
                deduct_inventory_for_order(session, order, tenant, order.paid_by_user_id, items=items)
        except Exception:
            logger.exception("Inventory deduction needs review for released order %s", order.id)


_TABLE_PAYMENT_PRIORITY = {
    "none": 0,
    "paid": 1,
    "requested": 2,
    "unpaid": 3,
}


def _table_payment_method(order: models.Order) -> str | None:
    if order.hitpay_payment_request_id:
        return "hitpay"
    value = (order.payment_method or "").strip().lower()
    if value in {"card_terminal", "card", "paywave", "nets"}:
        return "terminal"
    if value in {"hitpay", "terminal", "cash"}:
        return value
    return value or None


def _single_table_payment_method(orders: list[models.Order]) -> str | None:
    methods = {_table_payment_method(order) for order in orders}
    methods.discard(None)
    return next(iter(methods)) if len(methods) == 1 else None


def _derive_table_payment_summary(orders: list[models.Order]) -> dict[str, Any]:
    """Derive collection state for billable orders in one open table visit.

    Callers decide which orders belong to the current visit and have active items.
    The helper is deliberately pure and safe-by-default so Tables, POS, and joined
    table groups render the same server-authoritative payment state.
    """
    unique_orders = list({order.id: order for order in orders if order.id is not None}.values())
    if not unique_orders:
        return {
            "status": "none",
            "method": None,
            "requested_at": None,
            "paid_at": None,
            "order_ids": [],
        }

    unsettled = [order for order in unique_orders if not _order_is_settled(order)]
    requested = [
        order
        for order in unsettled
        if order.bill_requested_at is not None or order.hitpay_payment_request_id is not None
    ]

    if not unsettled:
        status = "paid"
        method_orders = unique_orders
    elif requested:
        status = "requested"
        method_orders = requested
    else:
        status = "unpaid"
        method_orders = unsettled

    requested_times = [order.bill_requested_at for order in requested if order.bill_requested_at]
    paid_times = [order.paid_at for order in unique_orders if order.paid_at]
    return {
        "status": status,
        "method": _single_table_payment_method(method_orders),
        "requested_at": max(requested_times).isoformat() if requested_times else None,
        "paid_at": max(paid_times).isoformat() if status == "paid" and paid_times else None,
        "order_ids": sorted(order.id for order in unique_orders if order.id is not None),
    }


def _legacy_table_payment_status(status: str) -> str:
    """Compatibility value for clients that predate the canonical summary."""
    if status == "requested":
        return "pending"
    if status == "paid":
        return "paid"
    return "none"


def _merge_table_payment_summaries(summaries: list[dict[str, Any]]) -> dict[str, Any]:
    if not summaries:
        return _derive_table_payment_summary([])

    merged_status = max(
        (str(summary.get("status") or "none") for summary in summaries),
        key=lambda status: _TABLE_PAYMENT_PRIORITY.get(status, 0),
    )
    relevant = [summary for summary in summaries if summary.get("status") == merged_status]
    methods = {summary.get("method") for summary in relevant if summary.get("method")}
    requested_values = [
        str(summary["requested_at"])
        for summary in relevant
        if summary.get("requested_at")
    ]
    paid_values = [
        str(summary["paid_at"])
        for summary in relevant
        if summary.get("paid_at")
    ]
    order_ids = sorted(
        {
            int(order_id)
            for summary in summaries
            for order_id in summary.get("order_ids", [])
        }
    )
    return {
        "status": merged_status,
        "method": next(iter(methods)) if len(methods) == 1 else None,
        "requested_at": max(requested_values) if requested_values else None,
        "paid_at": max(paid_values) if merged_status == "paid" and paid_values else None,
        "order_ids": order_ids,
    }


def _slot_datetime_utc(res_date: date, slot_time: time, tenant: models.Tenant) -> datetime:
    tz = ZoneInfo(tenant.timezone) if tenant.timezone else timezone.utc
    local = datetime.combine(res_date, slot_time, tzinfo=tz)
    return local.astimezone(timezone.utc)


def _table_busy_interval_turn(
    table: models.Table,
    seated: models.Reservation | None,
    order: models.Order | None,
    turn_minutes: int,
    now_utc: datetime,
) -> tuple[datetime, datetime] | None:
    """Single busy window [start, end) from earliest relevant signal."""
    starts: list[datetime] = []
    if seated is not None:
        s = seated.seated_at or seated.updated_at or seated.created_at
        starts.append(_ensure_aware_utc(s))
    if order is not None:
        starts.append(_ensure_aware_utc(order.created_at))
    if table.is_active and table.activated_at is not None:
        starts.append(_ensure_aware_utc(table.activated_at))
    if table.is_active and not starts:
        starts.append(now_utc)
    if not starts:
        return None
    st = min(starts)
    return (st, st + timedelta(minutes=turn_minutes))


def _bookable_floors_for_public(session: Session, tenant_id: int) -> list[models.Floor]:
    """Active floors that have at least one table on that floor (public zone list)."""
    floors = session.exec(
        select(models.Floor)
        .where(models.Floor.tenant_id == tenant_id, models.Floor.is_active.is_(True))
        .order_by(models.Floor.sort_order, models.Floor.name)
    ).all()
    out: list[models.Floor] = []
    for f in floors:
        if f.id is None:
            continue
        one = session.exec(
            select(models.Table)
            .where(models.Table.tenant_id == tenant_id, models.Table.floor_id == f.id)
            .limit(1)
        ).first()
        if one is not None:
            out.append(f)
    return out


def _table_blocks_reservation_slot(
    table: models.Table,
    seated: models.Reservation | None,
    order: models.Order | None,
    res_date: date,
    slot_time: time,
    tenant: models.Tenant,
    now_utc: datetime,
) -> bool:
    """True if this table cannot be counted for reservations at (res_date, slot_time)."""
    turn = tenant.reservation_average_table_turn_minutes
    tz = ZoneInfo(tenant.timezone) if tenant.timezone else timezone.utc
    today_local = now_utc.astimezone(tz).date()
    slot_utc = _slot_datetime_utc(res_date, slot_time, tenant)

    if turn is None or turn <= 0:
        if res_date != today_local:
            return False
        if seated is not None or order is not None or table.is_active:
            return True
        return False

    interval = _table_busy_interval_turn(table, seated, order, turn, now_utc)
    if interval is None:
        return False
    start, end = interval
    return start <= slot_utc < end


def _lock_booking_pool(session: Session, tenant_id: int) -> models.Tenant:
    # Serialize allocation across overlapping slots and table groups, not across tenants.
    tenant = session.exec(select(models.Tenant).where(models.Tenant.id == tenant_id)
                          .with_for_update(key_share=True).execution_options(populate_existing=True)).first()
    if not tenant:
        raise HTTPException(404, "Tenant not found")
    return tenant


def _assign_available_unit(session: Session, tenant: models.Tenant, booking: models.Reservation,
                           pool: list[tuple[int, int]]) -> None:
    # The capacity calculation already excluded busy groups and the walk-in reserve.
    for seats, table_id in sorted(pool, key=lambda unit: unit[1] != booking.table_id):
        if seats < booking.party_size:
            continue
        table = session.get(models.Table, table_id)
        if not table or table.tenant_id != tenant.id:
            continue
        if table.floor_id is not None:
            floor = session.get(models.Floor, table.floor_id)
            if not floor or not floor.is_active or not _floor_matches_seating_preference(floor, booking.seating_preference):
                continue
        members = _group_member_table_ids(session, tenant.id, table)
        if not _conflicting_assigned_reservation(session, booking, members, tenant):
            booking.table_id = table_id
            return
    raise HTTPException(409, "No matching table remains available. Choose another time.")


def _lock_seating_group(session: Session, tenant_id: int, table: models.Table) -> list[int]:
    members = _group_member_table_ids(session, tenant_id, table)
    rows = session.exec(select(models.Table).where(
        models.Table.tenant_id == tenant_id, models.Table.id.in_(members)
    ).order_by(models.Table.id).with_for_update().execution_options(populate_existing=True)).all()
    if len(rows) != len(members) or any(row.is_active for row in rows) or session.exec(
        select(models.Reservation.id).where(models.Reservation.tenant_id == tenant_id,
            models.Reservation.table_id.in_(members), models.Reservation.status == models.ReservationStatus.seated)
    ).first() or session.exec(
        select(models.GuestQueueEntry.id).where(models.GuestQueueEntry.tenant_id == tenant_id,
            models.GuestQueueEntry.seated_table_id.in_(members), models.GuestQueueEntry.status == models.GuestQueueStatus.seated)
    ).first():
        raise HTTPException(400, "Table is already occupied")
    return members


def _reservable_capacity_for_tenant(
    session: Session,
    tenant_id: int,
    res_date: date,
    tenant: models.Tenant,
    slot_time: time,
    *,
    _now_utc: datetime | None = None,
    floor_id: int | None = None,
    availability_context: dict[str, Any] | None = None,
    available_units: list[tuple[int, int]] | None = None,
) -> tuple[int, int]:
    """Seats and table count in the reservation pool for one slot.

    Excludes tables busy at that slot (turn-time windows when configured; else same-day block).
    Then drops the smallest ``reservation_walk_in_tables_reserved`` tables from the pool for walk-ins.

    When ``floor_id`` is set, only tables on that floor are counted (``Table.floor_id == floor_id``).
    Tables with ``floor_id`` null are never counted for a zone-specific pool — they only contribute
    to venue-wide capacity (``floor_id`` None).
    """
    now_utc = _now_utc or datetime.now(timezone.utc)
    if availability_context is not None:
        tables = availability_context["tables"]
    else:
        tables = session.exec(
            select(models.Table).where(models.Table.tenant_id == tenant_id)
        ).all()
        if floor_id is not None:
            tables = [t for t in tables if t.floor_id == floor_id]
    if not tables:
        return (0, 0)
    table_ids = [t.id for t in tables if t.id is not None]
    if not table_ids:
        return (0, 0)

    if availability_context is not None:
        seated_by_table = availability_context["seated_by_table"]
        orders_by_table = availability_context["orders_by_table"]
    else:
        seated_rows = session.exec(
            select(models.Reservation).where(
                models.Reservation.tenant_id == tenant_id,
                models.Reservation.table_id.in_(table_ids),
                models.Reservation.status == models.ReservationStatus.seated,
            )
        ).all()
        seated_by_table = {r.table_id: r for r in seated_rows if r.table_id is not None}

        orders_all = session.exec(
            select(models.Order).where(
                models.Order.table_id.in_(table_ids),
                models.Order.status.in_(
                    [
                        models.OrderStatus.pending,
                        models.OrderStatus.preparing,
                        models.OrderStatus.ready,
                        models.OrderStatus.partially_delivered,
                    ]
                ),
            )
        ).all()
        orders_by_table = {}
        for o in orders_all:
            tid = o.table_id
            if tid not in orders_by_table or o.created_at < orders_by_table[tid].created_at:
                orders_by_table[tid] = o

    blocked: set[int] = set()
    for t in tables:
        if t.id is None:
            continue
        if _table_blocks_reservation_slot(
            t,
            seated_by_table.get(t.id),
            orders_by_table.get(t.id),
            res_date,
            slot_time,
            tenant,
            now_utc,
        ):
            blocked.add(t.id)

    seen_group: set[int] = set()
    for t in tables:
        if t.id is None or not t.table_group_id:
            continue
        if t.table_group_id in seen_group:
            continue
        seen_group.add(t.table_group_id)
        member_ids = [
            x.id for x in tables if x.table_group_id == t.table_group_id and x.id is not None
        ]
        if any(mid in blocked for mid in member_ids):
            blocked.update(member_ids)

    # Reservation pool units: standalone tables or one unit per table group (combined seats).
    units: list[tuple[int, int]] = []  # (seat_weight, sort_id)
    seen_group = set()
    for t in tables:
        if t.id is None:
            continue
        if t.table_group_id:
            if t.table_group_id in seen_group:
                continue
            seen_group.add(t.table_group_id)
            members = [x for x in tables if x.table_group_id == t.table_group_id]
            member_ids = [m.id for m in members if m.id is not None]
            if any(mid in blocked for mid in member_ids):
                continue
            w = sum(m.seat_count for m in members)
            rid = min(member_ids)
            units.append((w, rid))
        else:
            if t.id in blocked:
                continue
            units.append((t.seat_count, t.id))

    units.sort(key=lambda u: (u[0], u[1]))
    walk = max(0, tenant.reservation_walk_in_tables_reserved or 0)
    if walk >= len(units):
        return (0, 0)
    pool = units[walk:]
    if available_units is not None:
        available_units.extend(pool)
    total_seats = sum(u[0] for u in pool)
    n_tables = len(pool)
    cap = tenant.reservation_max_guests_per_slot
    if cap is not None and cap > 0:
        total_seats = min(total_seats, cap)
    return (total_seats, n_tables)


def _largest_reservable_party_unit_for_tenant(
    session: Session,
    tenant_id: int,
    res_date: date,
    tenant: models.Tenant,
    slot_time: time,
    *,
    floor_id: int | None = None,
) -> int:
    """Largest single reservable seating unit at a slot.

    A seating unit is either a standalone table or an explicitly grouped/combined table. This is
    separate from total venue capacity: ten 2-seat tables do not safely accept one 20-pax party.
    """
    now_utc = datetime.now(timezone.utc)
    tables = session.exec(
        select(models.Table).where(models.Table.tenant_id == tenant_id)
    ).all()
    if floor_id is not None:
        tables = [t for t in tables if t.floor_id == floor_id]
    if not tables:
        return 0
    table_ids = [t.id for t in tables if t.id is not None]
    if not table_ids:
        return 0

    seated_rows = session.exec(
        select(models.Reservation).where(
            models.Reservation.tenant_id == tenant_id,
            models.Reservation.table_id.in_(table_ids),
            models.Reservation.status == models.ReservationStatus.seated,
        )
    ).all()
    seated_by_table: dict[int, models.Reservation] = {
        r.table_id: r for r in seated_rows if r.table_id is not None
    }

    orders_all = session.exec(
        select(models.Order).where(
            models.Order.table_id.in_(table_ids),
            models.Order.status.in_(
                [
                    models.OrderStatus.pending,
                    models.OrderStatus.preparing,
                    models.OrderStatus.ready,
                    models.OrderStatus.partially_delivered,
                ]
            ),
        )
    ).all()
    orders_by_table: dict[int, models.Order] = {}
    for o in orders_all:
        tid = o.table_id
        if tid not in orders_by_table or o.created_at < orders_by_table[tid].created_at:
            orders_by_table[tid] = o

    blocked: set[int] = set()
    for t in tables:
        if t.id is None:
            continue
        if _table_blocks_reservation_slot(
            t,
            seated_by_table.get(t.id),
            orders_by_table.get(t.id),
            res_date,
            slot_time,
            tenant,
            now_utc,
        ):
            blocked.add(t.id)

    seen_group: set[int] = set()
    for t in tables:
        if t.id is None or not t.table_group_id:
            continue
        if t.table_group_id in seen_group:
            continue
        seen_group.add(t.table_group_id)
        member_ids = [
            x.id for x in tables if x.table_group_id == t.table_group_id and x.id is not None
        ]
        if any(mid in blocked for mid in member_ids):
            blocked.update(member_ids)

    units: list[tuple[int, int]] = []
    seen_group = set()
    for t in tables:
        if t.id is None:
            continue
        if t.table_group_id:
            if t.table_group_id in seen_group:
                continue
            seen_group.add(t.table_group_id)
            members = [x for x in tables if x.table_group_id == t.table_group_id]
            member_ids = [m.id for m in members if m.id is not None]
            if any(mid in blocked for mid in member_ids):
                continue
            units.append((sum(m.seat_count for m in members), min(member_ids)))
        elif t.id not in blocked:
            units.append((t.seat_count, t.id))

    units.sort(key=lambda u: (u[0], u[1]))
    walk = max(0, tenant.reservation_walk_in_tables_reserved or 0)
    pool = units[walk:] if walk < len(units) else []
    return max((seat_count for seat_count, _ in pool), default=0)


def _normalize_floor_seating_zone_value(raw: str | None) -> str:
    if raw is None or not str(raw).strip():
        return "any"
    s = str(raw).strip().lower()
    if s in ("indoor", "outdoor", "any"):
        return s
    return "any"


def _parse_floor_seating_zone_for_write(raw: str | None) -> str:
    """Validate API input for Floor.seating_zone (indoor | outdoor | any)."""
    if raw is None or not str(raw).strip():
        return "any"
    s = str(raw).strip().lower()
    if s in ("indoor", "outdoor", "any"):
        return s
    raise HTTPException(status_code=400, detail="Invalid seating_zone")


def _floor_matches_seating_preference(floor: models.Floor, seating_pref: str | None) -> bool:
    """Whether a floor's seating_zone is compatible with reservation seating_preference."""
    zone = _normalize_floor_seating_zone_value(getattr(floor, "seating_zone", None))
    sp = (seating_pref or "no_preference").strip().lower()
    if sp in ("", "no_preference"):
        return True
    if zone == "any":
        return True
    if sp == "indoor":
        return zone == "indoor"
    if sp == "terrace":
        return zone == "outdoor"
    return True


def _bookable_floors_matching_seating(
    session: Session, tenant_id: int, seating_pref: str | None
) -> list[models.Floor]:
    """Active public book zones whose seating_zone matches the guest's seating preference."""
    bookable = _bookable_floors_for_public(session, tenant_id)
    return [f for f in bookable if _floor_matches_seating_preference(f, seating_pref)]


def _validate_floor_seating_pair_or_raise(
    floor: models.Floor | None, seating_pref: str | None, lang: str
) -> None:
    if floor is None:
        return
    if not _floor_matches_seating_preference(floor, seating_pref):
        raise HTTPException(
            status_code=400, detail=api_error_payload("reservation_seating_floor_mismatch", lang)
        )


def _demand_for_slot(
    session: Session,
    tenant_id: int,
    slot_date: date,
    slot_time: time,
    exclude_reservation_id: int | None = None,
    floor_id: int | None = None,
    availability_context: dict[str, Any] | None = None,
) -> tuple[int, int]:
    """Return (reserved_guests, reserved_parties) for the slot. Active = booked, seated.

    Venue-wide (floor_id None): all reservations on the slot count.

    Zone-scoped (floor_id set): counts reservations with ``preferred_floor_id == floor_id``, plus
    reservations with no preferred floor but a seated table on that floor (``table.floor_id``).
    Booked parties without preferred floor and without a table do not consume zone capacity (they
    only count venue-wide).
    """
    if availability_context is not None:
        return availability_context["demand_by_slot"].get((slot_date, slot_time), (0, 0))

    q = select(models.Reservation).where(
        models.Reservation.tenant_id == tenant_id,
        models.Reservation.reservation_date == slot_date,
        models.Reservation.reservation_time == slot_time,
        models.Reservation.status.in_([models.ReservationStatus.booked, models.ReservationStatus.seated]),
    )
    if exclude_reservation_id is not None:
        q = q.where(models.Reservation.id != exclude_reservation_id)
    reservations = session.exec(q).all()
    if floor_id is None:
        reserved_guests = sum(r.party_size for r in reservations)
        return (reserved_guests, len(reservations))
    table_ids = [r.table_id for r in reservations if r.table_id]
    tables_map: dict[int, models.Table] = {}
    if table_ids:
        tbls = session.exec(select(models.Table).where(models.Table.id.in_(table_ids))).all()
        tables_map = {t.id: t for t in tbls if t.id is not None}
    included: list[models.Reservation] = []
    for r in reservations:
        pf = getattr(r, "preferred_floor_id", None)
        if pf == floor_id:
            included.append(r)
        elif pf is None and r.table_id:
            t = tables_map.get(r.table_id)
            if t and t.floor_id == floor_id:
                included.append(r)
    reserved_guests = sum(r.party_size for r in included)
    return (reserved_guests, len(included))


def _build_reservation_availability_context(
    session: Session,
    tenant_id: int,
    date_from: date,
    date_to: date,
    *,
    floor_id: int | None = None,
    exclude_reservation_id: int | None = None,
) -> dict[str, Any]:
    """Load table occupancy and reservation demand once for a calendar request."""
    all_tables = session.exec(
        select(models.Table).where(models.Table.tenant_id == tenant_id)
    ).all()
    tables = all_tables if floor_id is None else [t for t in all_tables if t.floor_id == floor_id]
    table_ids = [t.id for t in tables if t.id is not None]

    seated_by_table: dict[int, models.Reservation] = {}
    orders_by_table: dict[int, models.Order] = {}
    if table_ids:
        seated_rows = session.exec(
            select(models.Reservation).where(
                models.Reservation.tenant_id == tenant_id,
                models.Reservation.table_id.in_(table_ids),
                models.Reservation.status == models.ReservationStatus.seated,
            )
        ).all()
        seated_by_table = {r.table_id: r for r in seated_rows if r.table_id is not None}
        orders_all = session.exec(
            select(models.Order).where(
                models.Order.table_id.in_(table_ids),
                models.Order.status.in_(
                    [
                        models.OrderStatus.pending,
                        models.OrderStatus.preparing,
                        models.OrderStatus.ready,
                        models.OrderStatus.partially_delivered,
                    ]
                ),
            )
        ).all()
        for order in orders_all:
            tid = order.table_id
            if tid not in orders_by_table or order.created_at < orders_by_table[tid].created_at:
                orders_by_table[tid] = order

    demand_query = select(models.Reservation).where(
        models.Reservation.tenant_id == tenant_id,
        models.Reservation.reservation_date >= date_from,
        models.Reservation.reservation_date <= date_to,
        models.Reservation.status.in_([models.ReservationStatus.booked, models.ReservationStatus.seated]),
    )
    if exclude_reservation_id is not None:
        demand_query = demand_query.where(models.Reservation.id != exclude_reservation_id)
    demand_rows = session.exec(demand_query).all()
    table_map = {t.id: t for t in all_tables if t.id is not None}
    demand_by_slot: dict[tuple[date, time], tuple[int, int]] = {}
    for reservation in demand_rows:
        if floor_id is not None:
            preferred_floor_id = getattr(reservation, "preferred_floor_id", None)
            seated_table = table_map.get(reservation.table_id) if reservation.table_id else None
            if preferred_floor_id != floor_id and not (
                preferred_floor_id is None and seated_table and seated_table.floor_id == floor_id
            ):
                continue
        key = (reservation.reservation_date, reservation.reservation_time)
        guests, parties = demand_by_slot.get(key, (0, 0))
        demand_by_slot[key] = (guests + reservation.party_size, parties + 1)

    return {
        "tables": tables,
        "seated_by_table": seated_by_table,
        "orders_by_table": orders_by_table,
        "demand_by_slot": demand_by_slot,
    }


def _normalize_reservation_service_type(raw: str | None) -> str | None:
    if raw is None or not str(raw).strip():
        return None
    s = str(raw).strip().lower()
    if s in ("all", "any"):
        return None
    if s in ("lunch", "dinner"):
        return s
    raise HTTPException(status_code=400, detail="Invalid service_type")


def _normalize_seating_preference(raw: str | None) -> str | None:
    if raw is None or not str(raw).strip():
        return None
    s = str(raw).strip().lower()
    if s in ("indoor", "terrace", "no_preference"):
        return s
    raise HTTPException(status_code=400, detail="Invalid seating_preference")


def _normalize_allergies_for_booking(
    allergies_has: bool | None, allergies_detail: str | None
) -> tuple[bool, str | None]:
    has = bool(allergies_has) if allergies_has is not None else False
    detail = (allergies_detail or "").strip() if allergies_detail else None
    if has and not detail:
        raise HTTPException(
            status_code=400,
            detail="Allergies detail is required when allergies are indicated",
        )
    if not has:
        return (False, None)
    return (True, detail)


def _reservation_party_size_limit_for_tenant(
    tenant: models.Tenant,
    *,
    public_booking: bool,
) -> int | None:
    """Business-facing reservation party-size ceiling.

    Slot capacity is still validated separately. This keeps public guests from bypassing the
    book-page max input with a crafted request while preserving staff/manager override room.
    """
    configured = tenant.reservation_max_guests_per_slot
    if configured is not None and configured > 0:
        return min(20, configured) if public_booking else configured
    return 20 if public_booking else None


def _raise_if_reservation_party_size_invalid(
    party_size: int,
    tenant: models.Tenant,
    *,
    public_booking: bool,
) -> None:
    if party_size < 1:
        raise HTTPException(status_code=400, detail="Party size must be at least 1.")
    limit = _reservation_party_size_limit_for_tenant(tenant, public_booking=public_booking)
    if limit is not None and party_size > limit:
        raise HTTPException(
            status_code=400,
            detail=f"Party size is too large for online booking. Maximum allowed is {limit} guests.",
        )


@app.get("/reservations/slot-capacity")
def get_slot_capacity(
    current_user: Annotated[models.User, Depends(require_permission(Permission.RESERVATION_READ))],
    session: Session = Depends(get_session),
    date_str: str = Query(..., description="Date YYYY-MM-DD"),
    time_str: str = Query(..., description="Time HH:MM"),
    exclude_reservation_id: int | None = Query(None, description="Exclude this reservation (for edit)"),
    floor_id: int | None = Query(None, description="Optional zone: capacity for that floor only"),
) -> dict:
    """Capacity and demand for one slot (for create/edit form). Staff only."""
    try:
        d = _parse_reservation_date(date_str)
        slot_time = _parse_reservation_time(time_str)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    tenant_id = current_user.tenant_id
    tenant = session.get(models.Tenant, tenant_id)
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")
    total_seats, total_tables = _reservable_capacity_for_tenant(
        session, tenant_id, d, tenant, slot_time, floor_id=floor_id
    )
    reserved_guests, reserved_parties = _demand_for_slot(
        session, tenant_id, d, slot_time, exclude_reservation_id=exclude_reservation_id, floor_id=floor_id
    )
    return {
        "total_seats": total_seats,
        "total_tables": total_tables,
        "reserved_guests": reserved_guests,
        "reserved_parties": reserved_parties,
        "seats_left": max(0, total_seats - reserved_guests),
        "tables_left": max(0, total_tables - reserved_parties),
    }


@app.get("/reservations/upcoming-no-table-count")
def get_upcoming_reservations_no_table_count(
    current_user: Annotated[models.User, Depends(require_permission(Permission.RESERVATION_READ))],
    session: Session = Depends(get_session),
    date_str: str = Query(..., description="Date YYYY-MM-DD (e.g. reservation date for seat modal)"),
    reservation_id: int | None = Query(None, description="If seating this reservation, exclude it and count others at same time or later"),
) -> dict:
    """Count of other booked reservations on the given date with no table assigned (for seat modal warning). Staff only."""
    try:
        d = _parse_reservation_date(date_str)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    tenant_id = current_user.tenant_id

    q = select(models.Reservation).where(
        models.Reservation.tenant_id == tenant_id,
        models.Reservation.reservation_date == d,
        models.Reservation.status == models.ReservationStatus.booked,
        models.Reservation.table_id.is_(None),
    )
    if reservation_id is not None:
        res = session.exec(
            select(models.Reservation).where(
                models.Reservation.id == reservation_id,
                models.Reservation.tenant_id == tenant_id,
            )
        ).first()
        if res:
            q = q.where(models.Reservation.id != reservation_id)
            q = q.where(models.Reservation.reservation_time >= res.reservation_time)
        # else reservation not found; count all
    else:
        today_utc = datetime.now(timezone.utc).date()
        now_utc = datetime.now(timezone.utc).time()
        if d == today_utc:
            q = q.where(models.Reservation.reservation_time > now_utc)

    count = len(session.exec(q).all())
    return {"count": count}


@app.get("/reservations/overbooking-report")
def get_reservations_overbooking_report(
    current_user: Annotated[models.User, Depends(require_permission(Permission.RESERVATION_READ))],
    session: Session = Depends(get_session),
    date_str: str = Query(..., description="Date YYYY-MM-DD"),
    time_from: str | None = Query(None, description="Start time HH:MM (optional)"),
    time_to: str | None = Query(None, description="End time HH:MM (optional)"),
) -> dict:
    """Per-slot overbooking metrics for the given date. Staff only."""
    try:
        d = _parse_reservation_date(date_str)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    tenant_id = current_user.tenant_id
    tenant = session.get(models.Tenant, tenant_id)
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")

    # Collect slot times: distinct reservation times on that date, or default 08:00–23:00 in 15-min steps
    reservations_on_date = session.exec(
        select(models.Reservation.reservation_time).where(
            models.Reservation.tenant_id == tenant_id,
            models.Reservation.reservation_date == d,
            models.Reservation.status.in_([models.ReservationStatus.booked, models.ReservationStatus.seated]),
        ).distinct()
    ).all()
    slot_times_set: set[time] = set(reservations_on_date)
    if not slot_times_set:
        slot_step = _effective_reservation_slot_minutes(tenant)
        for st in _grid_slot_times_for_windows([(time(8, 0), time(23, 0))], slot_step):
            slot_times_set.add(st)
    slot_times = sorted(slot_times_set)

    time_from_parsed: time | None = None
    time_to_parsed: time | None = None
    if time_from:
        try:
            time_from_parsed = _parse_reservation_time(time_from)
        except ValueError:
            pass
    if time_to:
        try:
            time_to_parsed = _parse_reservation_time(time_to)
        except ValueError:
            pass
    if time_from_parsed is not None:
        slot_times = [t for t in slot_times if t >= time_from_parsed]
    if time_to_parsed is not None:
        slot_times = [t for t in slot_times if t <= time_to_parsed]

    slots = []
    for st in slot_times:
        total_seats, total_tables = _reservable_capacity_for_tenant(
            session, tenant_id, d, tenant, st
        )
        reserved_guests, reserved_parties = _demand_for_slot(session, tenant_id, d, st)
        over_seats = reserved_guests > total_seats
        over_tables = reserved_parties > total_tables
        slots.append({
            "reservation_time": st.strftime("%H:%M"),
            "total_seats": total_seats,
            "total_tables": total_tables,
            "reserved_guests": reserved_guests,
            "reserved_parties": reserved_parties,
            "over_seats": over_seats,
            "over_tables": over_tables,
        })
    phys_seats, phys_tables = _capacity_for_tenant(session, tenant_id)
    return {
        "date": d.isoformat(),
        "total_seats": phys_seats,
        "total_tables": phys_tables,
        "slots": slots,
    }


def _client_ip_from_request(request: Request) -> str | None:
    """Client IP: X-Forwarded-For (first hop) or request.client.host."""
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    if request.client:
        return request.client.host
    return None


def _send_reservation_confirmation_background(tenant_id: int, reservation_id: int) -> None:
    """Background task: load tenant and reservation, send confirmation email if customer_email is set."""
    with Session(engine) as session:
        tenant = session.get(models.Tenant, tenant_id)
        reservation = session.get(models.Reservation, reservation_id)
        if not tenant or not reservation:
            logger.warning("Reservation confirmation skipped: tenant_id=%s reservation_id=%s not found", tenant_id, reservation_id)
            return
        if not (reservation.customer_email and reservation.customer_email.strip()):
            logger.info("Reservation confirmation skipped: reservation_id=%s has no customer_email", reservation_id)
            return
        # Use tenant SMTP if configured; else fall back to global config.env SMTP
        has_tenant_smtp = bool(tenant.smtp_user and tenant.smtp_password)
        has_global_smtp = bool(settings.smtp_user and settings.smtp_password)
        if not has_tenant_smtp and not has_global_smtp:
            logger.warning(
                "Reservation confirmation skipped: tenant_id=%s (name=%s) has no SMTP and global SMTP not set. "
                "Configure Settings → Email for this tenant or set SMTP_* in config.env.",
                tenant_id,
                tenant.name,
            )
            return
        smtp_tenant = tenant if has_tenant_smtp else None  # None => email_svc uses global config
        view_url = None
        if settings.public_app_base_url and reservation.token:
            view_url = f"{settings.public_app_base_url.rstrip('/')}/reservation?token={reservation.token}"
        date_str = reservation.reservation_date.isoformat() if reservation.reservation_date else ""
        time_str = reservation.reservation_time.strftime("%H:%M") if reservation.reservation_time else ""
        try:
            asyncio.run(
                email_svc.send_reservation_confirmation(
                    to_email=reservation.customer_email.strip(),
                    customer_name=reservation.customer_name,
                    reservation_date=date_str,
                    reservation_time=time_str,
                    party_size=reservation.party_size,
                    tenant=tenant,
                    view_url=view_url,
                    smtp_tenant=smtp_tenant,
                    reservation=reservation,
                )
            )
            logger.info("Reservation confirmation email sent for reservation_id=%s to %s", reservation_id, reservation.customer_email.strip())
        except Exception as e:
            logger.exception("Reservation confirmation email failed for reservation_id=%s: %s", reservation_id, e)


@app.post("/reservations")
def create_reservation(
    request: Request,
    body: models.ReservationCreate,
    current_user: Annotated[models.User | None, Depends(security.get_current_user_optional)],
    background_tasks: BackgroundTasks,
    session: Session = Depends(get_session),
    lang: str = Depends(_get_requested_language),
) -> dict:
    """Create a reservation. Authenticated: tenant from user. Public: tenant_id required in body."""
    if current_user:
        tenant_id = current_user.tenant_id
        data = body
    else:
        if body.tenant_id is None:
            raise HTTPException(
                status_code=400,
                detail=api_error_payload("tenant_id_required_for_booking", lang),
            )
        tenant_id = body.tenant_id
        data = body
    # Validate tenant exists
    tenant = session.get(models.Tenant, tenant_id)
    if not tenant:
        raise HTTPException(status_code=404, detail=api_error_payload("tenant_not_found", lang))
    _raise_if_reservation_party_size_invalid(
        data.party_size,
        tenant,
        public_booking=current_user is None,
    )
    try:
        res_date = _parse_reservation_date(data.reservation_date)
        res_time = _parse_reservation_time(data.reservation_time)
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail=api_error_payload("invalid_reservation_datetime", lang),
        )
    # Reject past date/time (use business timezone if configured, else UTC)
    tz = ZoneInfo(tenant.timezone) if tenant.timezone else timezone.utc
    now_local = datetime.now(tz)
    if res_date < now_local.date():
        raise HTTPException(
            status_code=400,
            detail=api_error_payload("reservation_date_must_be_today_or_future", lang),
        )
    max_ahead_date = now_local.date() + timedelta(days=366)
    if res_date > max_ahead_date:
        raise HTTPException(status_code=400, detail=api_error_payload("reservation_date_too_far", lang))
    res_dt = datetime.combine(res_date, res_time, tzinfo=tz)
    if not current_user:
        min_dt = now_local + timedelta(minutes=RESERVATION_PUBLIC_MIN_LEAD_MINUTES)
        if res_dt < min_dt:
            raise HTTPException(
                status_code=400,
                detail=api_error_payload(
                    "reservation_min_lead_time",
                    lang,
                    minutes=RESERVATION_PUBLIC_MIN_LEAD_MINUTES,
                ),
            )
    else:
        if res_dt <= now_local:
            raise HTTPException(
                status_code=400,
                detail=api_error_payload("reservation_time_must_be_future", lang),
            )
    service_type = _normalize_reservation_service_type(getattr(data, "service_type", None))
    seating_pref = _normalize_seating_preference(getattr(data, "seating_preference", None))
    ah_raw = getattr(data, "allergies_has", None)
    ad_raw = getattr(data, "allergies_detail", None)
    allergies_has, allergies_detail = _normalize_allergies_for_booking(ah_raw, ad_raw)
    _raise_if_reservation_time_invalid_for_opening_hours(
        session, tenant, res_date, res_time, service_type
    )
    bookable = _bookable_floors_for_public(session, tenant_id)
    matching = _bookable_floors_matching_seating(session, tenant_id, seating_pref)
    matching_ids = {f.id for f in matching if f.id is not None}
    bookable_ids = {f.id for f in bookable if f.id is not None}
    raw_pf = getattr(data, "preferred_floor_id", None)
    eff_floor: int | None = None
    if current_user:
        if raw_pf is not None:
            fl = session.exec(
                select(models.Floor).where(
                    models.Floor.id == raw_pf,
                    models.Floor.tenant_id == tenant_id,
                )
            ).first()
            if not fl:
                raise HTTPException(status_code=400, detail=api_error_payload("floor_not_found", lang))
            _validate_floor_seating_pair_or_raise(fl, seating_pref, lang)
            eff_floor = raw_pf
    else:
        if raw_pf is not None:
            if raw_pf not in bookable_ids:
                raise HTTPException(status_code=400, detail=api_error_payload("reservation_invalid_seating_area", lang))
            if raw_pf not in matching_ids:
                raise HTTPException(status_code=400, detail=api_error_payload("reservation_invalid_seating_area", lang))
            eff_floor = raw_pf
        elif len(matching) == 1:
            eff_floor = matching[0].id
        elif len(matching) >= 2:
            raise HTTPException(status_code=400, detail=api_error_payload("reservation_location_required", lang))
        elif len(bookable) >= 1 and len(matching) == 0:
            raise HTTPException(
                status_code=400, detail=api_error_payload("reservation_seating_no_matching_zone", lang)
            )
        else:
            eff_floor = None
    tenant = _lock_booking_pool(session, tenant_id)
    units = []
    total_seats, total_tables = _reservable_capacity_for_tenant(
        session, tenant_id, res_date, tenant, res_time, floor_id=eff_floor, available_units=units
    )
    max_party_unit = _largest_reservable_party_unit_for_tenant(
        session, tenant_id, res_date, tenant, res_time, floor_id=eff_floor
    )
    if data.party_size > max_party_unit:
        raise HTTPException(
            status_code=400,
            detail=(
                f"No available table setup can seat {data.party_size} guests at this time. "
                f"Largest available table/group seats {max_party_unit}."
            ),
        )
    reserved_guests, reserved_parties = _demand_for_slot(
        session, tenant_id, res_date, res_time, exclude_reservation_id=None, floor_id=eff_floor
    )
    if reserved_guests + data.party_size > total_seats or reserved_parties + 1 > total_tables:
        raise HTTPException(
            status_code=400,
            detail=f"Slot is over capacity: {reserved_guests + data.party_size} guests / {reserved_parties + 1} parties for this time (max {total_seats} seats, {total_tables} tables).",
        )
    try:
        phone_e164 = normalize_phone_e164(data.customer_phone, settings.default_phone_country)
    except ValueError:
        raise HTTPException(status_code=400, detail=api_error_payload("invalid_phone", lang))
    cust_email = None
    if data.customer_email is not None and str(data.customer_email).strip():
        try:
            cust_email = normalize_email_address(data.customer_email)
        except ValueError:
            raise HTTPException(status_code=400, detail=api_error_payload("invalid_email", lang))
    token_str = str(uuid4())
    client_ip = _client_ip_from_request(request)
    user_agent = (request.headers.get("user-agent") or "")[:512]
    reservation = models.Reservation(
        tenant_id=tenant_id,
        customer_name=data.customer_name,
        customer_phone=phone_e164,
        customer_email=cust_email,
        reservation_date=res_date,
        reservation_time=res_time,
        party_size=data.party_size,
        status=models.ReservationStatus.booked,
        token=token_str,
        source=(
            models.ReservationSource.staff
            if current_user is not None
            else models.ReservationSource.public
        ),
        client_notes=data.client_notes,
        customer_notes=getattr(data, "customer_notes", None),
        owner_notes=None,
        client_ip=client_ip,
        client_user_agent=user_agent or None,
        client_fingerprint=data.client_fingerprint,
        client_screen_width=data.client_screen_width,
        client_screen_height=data.client_screen_height,
        service_type=service_type,
        seating_preference=seating_pref,
        allergies_has=allergies_has,
        allergies_detail=allergies_detail,
        preferred_floor_id=eff_floor,
        locale=lang,
    )
    _assign_available_unit(session, tenant, reservation, units)
    session.add(reservation)
    session.commit()
    session.refresh(reservation)
    # Send confirmation whenever customer email is present (staff or public; token only adds view/cancel link)
    if reservation.customer_email and reservation.customer_email.strip():
        background_tasks.add_task(_send_reservation_confirmation_background, tenant_id, reservation.id)
    out = _reservation_to_dict(reservation, session, include_client_tech=current_user is not None)
    publish_reservation_update(tenant_id, {"type": "new_reservation", "reservation": out})
    return out


@app.get("/reservations")
def list_reservations(
    current_user: Annotated[models.User, Depends(require_permission(Permission.RESERVATION_READ))],
    session: Session = Depends(get_session),
    reservation_date: str | None = Query(None, description="Filter by date YYYY-MM-DD"),
    status: str | None = Query(None, description="Filter by status"),
    phone: str | None = Query(None, description="Search by phone (partial)"),
) -> list[dict]:
    """List reservations for the tenant. Staff only."""
    q = select(models.Reservation).where(models.Reservation.tenant_id == current_user.tenant_id)
    if reservation_date:
        try:
            d = _parse_reservation_date(reservation_date)
            q = q.where(models.Reservation.reservation_date == d)
        except ValueError:
            pass
    if status:
        q = q.where(models.Reservation.status == status)
    if phone and phone.strip():
        q = q.where(models.Reservation.customer_phone.contains(phone.strip()))
    q = q.order_by(models.Reservation.reservation_date, models.Reservation.reservation_time)
    reservations = session.exec(q).all()
    return [_reservation_to_dict(r, session, include_client_tech=True) for r in reservations]


@app.get("/reservations/prefill-by-phone")
def get_reservation_prefill_by_phone(
    current_user: Annotated[models.User, Depends(require_permission(Permission.RESERVATION_READ))],
    session: Session = Depends(get_session),
    phone: str = Query(..., min_length=1, description="Customer phone (partial match)"),
) -> dict:
    """Return the most recent reservation for this tenant matching the phone, for pre-filling a new reservation form. Staff only."""
    if not phone or not phone.strip():
        raise HTTPException(status_code=400, detail="Phone is required")
    q = (
        select(models.Reservation)
        .where(models.Reservation.tenant_id == current_user.tenant_id)
        .where(models.Reservation.customer_phone.contains(phone.strip()))
        .order_by(
            models.Reservation.reservation_date.desc(),
            models.Reservation.reservation_time.desc(),
        )
        .limit(1)
    )
    r = session.exec(q).first()
    if not r:
        raise HTTPException(status_code=404, detail="No previous reservation found for this phone")
    return _reservation_to_dict(r, session, include_client_tech=False)


@app.get("/reservations/book-calendar")
def get_reservation_book_calendar(
    tenant_id: int = Query(...),
    year: int = Query(..., ge=2000, le=2100),
    month: int = Query(..., ge=1, le=12),
    session: Session = Depends(get_session),
) -> dict:
    """Public: per-day open/closed for a month from tenant opening hours (for book page calendar)."""
    tenant = session.get(models.Tenant, tenant_id)
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")

    _, last_day = monthrange(year, month)
    days: list[dict] = []
    for dom in range(1, last_day + 1):
        d = date(year, month, dom)
        windows = _opening_service_windows_for_date(session, tenant, d)
        if windows is None:
            state = "open"
        elif len(windows) == 0:
            state = "closed"
        else:
            state = "open"
        days.append({"date": d.isoformat(), "state": state})

    return {"year": year, "month": month, "days": days}


def _public_book_slot_cells_for_single_date(
    session: Session,
    tenant_id: int,
    tenant: models.Tenant,
    d: date,
    party_size: int,
    exclude_reservation_id: int | None,
    svc: str | None,
    tz: ZoneInfo,
    now_local: datetime,
    today_local: date,
    min_dt: datetime,
    max_book: date,
    floor_id: int | None = None,
    availability_context: dict[str, Any] | None = None,
    opening_windows_by_date: dict[date, list[tuple[time, time]] | None] | None = None,
) -> dict[str, str]:
    """Per time-slot state for one calendar day (same rules as book-week-slots)."""
    slot_step = _effective_reservation_slot_minutes(tenant)
    windows = (
        opening_windows_by_date.get(d)
        if opening_windows_by_date is not None
        else _opening_service_windows_for_date(session, tenant, d)
    )
    if windows is None:
        windows = [(time(8, 0), time(23, 0))]
    windows_f = _filter_windows_by_service(windows, svc)
    day_closed = len(windows) == 0 or len(windows_f) == 0
    allowed_times: set[time] = set()
    if not day_closed:
        allowed_times = set(_grid_slot_times_for_windows(windows_f, slot_step))
    times_sorted = sorted(allowed_times, key=lambda x: x.hour * 60 + x.minute)
    cells: dict[str, str] = {}
    for st in times_sorted:
        key = st.strftime("%H:%M")
        if d > max_book:
            cells[key] = "out_of_range"
            continue
        if day_closed:
            cells[key] = "closed_day"
            continue
        if st not in allowed_times:
            cells[key] = "out_of_hours"
            continue
        if d < today_local:
            cells[key] = "past"
            continue
        slot_dt = datetime.combine(d, st, tzinfo=tz)
        if slot_dt < min_dt:
            cells[key] = "past"
            continue
        total_seats, total_tables = _reservable_capacity_for_tenant(
            session,
            tenant_id,
            d,
            tenant,
            st,
            floor_id=floor_id,
            availability_context=availability_context,
        )
        if total_tables < 1 or total_seats < party_size:
            cells[key] = "full"
            continue
        reserved_guests, reserved_parties = _demand_for_slot(
            session,
            tenant_id,
            d,
            st,
            exclude_reservation_id=exclude_reservation_id,
            floor_id=floor_id,
            availability_context=availability_context,
        )
        if reserved_guests + party_size <= total_seats and reserved_parties + 1 <= total_tables:
            cells[key] = "available"
        else:
            cells[key] = "full"
    return cells


def _aggregate_public_day_slot_state(cells: dict[str, str]) -> str:
    """Single UI state for a day cell from per-slot states."""
    if not cells:
        return "closed_day"
    vals = set(cells.values())
    if "available" in vals:
        return "available"
    if vals == {"closed_day"}:
        return "closed_day"
    if vals == {"out_of_range"}:
        return "out_of_range"
    if "full" in vals:
        return "full"
    if vals <= {"past"}:
        return "past"
    if "past" in vals:
        return "past"
    return "out_of_hours"


def _monday_on_or_before(d: date) -> date:
    """ISO weekday: Monday=0 … Sunday=6."""
    return d - timedelta(days=d.weekday())


@app.get("/reservations/book-week-slots")
def get_reservation_book_week_slots(
    tenant_id: int = Query(...),
    week_anchor: str | None = Query(
        None,
        alias="week_anchor",
        description="Any date YYYY-MM-DD in the target week; Mon–Sun grid (tenant calendar). Omit = week containing today",
    ),
    party_size: int = Query(2, ge=1, le=100),
    exclude_reservation_id: int | None = Query(
        None,
        description="Exclude this reservation from demand (staff edit: current booking)",
    ),
    service: str | None = Query(
        None,
        description="Optional lunch|dinner to show only that service window when opening hours have a break",
    ),
    floor_id: int | None = Query(
        None,
        description="Optional seating zone: capacity and demand for that floor only",
    ),
    session: Session = Depends(get_session),
) -> dict:
    """Public: per-slot availability for a Mon–Sun grid (party size and capacity)."""
    tenant = session.get(models.Tenant, tenant_id)
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")

    svc: str | None = None
    if service and str(service).strip():
        svc = _normalize_reservation_service_type(str(service).strip())

    tz = ZoneInfo(tenant.timezone) if tenant.timezone else timezone.utc
    now_local = datetime.now(tz)
    today_local = now_local.date()
    min_dt = now_local + timedelta(minutes=RESERVATION_PUBLIC_MIN_LEAD_MINUTES)
    max_book = today_local + timedelta(days=366)

    if week_anchor and str(week_anchor).strip():
        try:
            anchor_day = _parse_reservation_date(str(week_anchor).strip())
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
    else:
        anchor_day = today_local

    anchor_monday = _monday_on_or_before(anchor_day)
    availability_context = _build_reservation_availability_context(
        session,
        tenant_id,
        anchor_monday,
        anchor_monday + timedelta(days=6),
        floor_id=floor_id,
        exclude_reservation_id=exclude_reservation_id,
    )
    opening_windows_by_date = _opening_service_windows_for_range(
        session, tenant, anchor_monday, anchor_monday + timedelta(days=6)
    )

    slot_step = _effective_reservation_slot_minutes(tenant)
    all_slot_times: set[time] = set()
    for i in range(7):
        d = anchor_monday + timedelta(days=i)
        windows = opening_windows_by_date.get(d)
        if windows is None:
            windows = [(time(8, 0), time(23, 0))]
        if len(windows) == 0:
            continue
        windows = _filter_windows_by_service(windows, svc)
        if len(windows) == 0:
            continue
        for st in _grid_slot_times_for_windows(windows, slot_step):
            all_slot_times.add(st)

    times_sorted = sorted(all_slot_times, key=lambda x: x.hour * 60 + x.minute)
    time_strings = [t.strftime("%H:%M") for t in times_sorted]

    days_out: list[dict] = []
    for i in range(7):
        d = anchor_monday + timedelta(days=i)
        cells: dict[str, str] = {}
        windows = opening_windows_by_date.get(d)
        if windows is None:
            windows = [(time(8, 0), time(23, 0))]
        windows_f = _filter_windows_by_service(windows, svc)
        day_closed = len(windows) == 0 or len(windows_f) == 0
        allowed_times = set()
        if not day_closed:
            allowed_times = set(_grid_slot_times_for_windows(windows_f, slot_step))

        for st in times_sorted:
            key = st.strftime("%H:%M")
            if d > max_book:
                cells[key] = "out_of_range"
                continue
            if day_closed:
                cells[key] = "closed_day"
                continue
            if st not in allowed_times:
                cells[key] = "out_of_hours"
                continue
            if d < today_local:
                cells[key] = "past"
                continue
            slot_dt = datetime.combine(d, st, tzinfo=tz)
            if slot_dt < min_dt:
                cells[key] = "past"
                continue

            total_seats, total_tables = _reservable_capacity_for_tenant(
                session,
                tenant_id,
                d,
                tenant,
                st,
                floor_id=floor_id,
                availability_context=availability_context,
            )
            if total_tables < 1 or total_seats < party_size:
                cells[key] = "full"
                continue

            reserved_guests, reserved_parties = _demand_for_slot(
                session,
                tenant_id,
                d,
                st,
                exclude_reservation_id=exclude_reservation_id,
                floor_id=floor_id,
                availability_context=availability_context,
            )
            if reserved_guests + party_size <= total_seats and reserved_parties + 1 <= total_tables:
                cells[key] = "available"
            else:
                cells[key] = "full"

        days_out.append({"date": d.isoformat(), "cells": cells})

    earliest_week_monday = _monday_on_or_before(today_local)

    return {
        "week_start": anchor_monday.isoformat(),
        "earliest_week_monday": earliest_week_monday.isoformat(),
        "times": time_strings,
        "days": days_out,
    }


@app.get("/reservations/book-month-day-states")
def get_reservation_book_month_day_states(
    tenant_id: int = Query(...),
    year: int = Query(..., ge=2000, le=2100),
    month: int = Query(..., ge=1, le=12),
    party_size: int = Query(2, ge=1, le=100),
    exclude_reservation_id: int | None = Query(
        None,
        description="Exclude this reservation from demand (staff edit: current booking)",
    ),
    service: str | None = Query(
        None,
        description="Optional lunch|dinner when opening hours have a break",
    ),
    floor_id: int | None = Query(
        None,
        description="Optional seating zone: capacity for that floor only",
    ),
    session: Session = Depends(get_session),
) -> dict:
    """Public: per-day aggregate slot state for a month (month calendar cells)."""
    tenant = session.get(models.Tenant, tenant_id)
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")

    svc: str | None = None
    if service and str(service).strip():
        svc = _normalize_reservation_service_type(str(service).strip())

    tz = ZoneInfo(tenant.timezone) if tenant.timezone else timezone.utc
    now_local = datetime.now(tz)
    today_local = now_local.date()
    min_dt = now_local + timedelta(minutes=RESERVATION_PUBLIC_MIN_LEAD_MINUTES)
    max_book = today_local + timedelta(days=366)

    _, last_day = monthrange(year, month)
    month_start = date(year, month, 1)
    month_end = date(year, month, last_day)
    availability_context = _build_reservation_availability_context(
        session,
        tenant_id,
        month_start,
        month_end,
        floor_id=floor_id,
        exclude_reservation_id=exclude_reservation_id,
    )
    opening_windows_by_date = _opening_service_windows_for_range(
        session, tenant, month_start, month_end
    )
    days_out: list[dict] = []
    for dom in range(1, last_day + 1):
        d = date(year, month, dom)
        windows = opening_windows_by_date.get(d)
        cells = _public_book_slot_cells_for_single_date(
            session,
            tenant_id,
            tenant,
            d,
            party_size,
            exclude_reservation_id,
            svc,
            tz,
            now_local,
            today_local,
            min_dt,
            max_book,
            floor_id=floor_id,
            availability_context=availability_context,
            opening_windows_by_date=opening_windows_by_date,
        )
        after_midnight_only = bool(
            windows
            and any(start == time.min for start, _ in windows)
            and not any(start != time.min for start, _ in windows)
        )
        days_out.append({
            "date": d.isoformat(),
            "state": _aggregate_public_day_slot_state(cells),
            "after_midnight_only": after_midnight_only,
        })

    return {"year": year, "month": month, "days": days_out}


@app.get("/reservations/book-day-slots")
def get_reservation_book_day_slots(
    tenant_id: int = Query(...),
    date_str: str = Query(..., alias="date", description="Reservation date YYYY-MM-DD"),
    party_size: int = Query(2, ge=1, le=100),
    exclude_reservation_id: int | None = Query(
        None,
        description="Exclude this reservation from demand (staff edit: current booking)",
    ),
    service: str | None = Query(
        None,
        description="Optional lunch|dinner when opening hours have a break",
    ),
    floor_id: int | None = Query(
        None,
        description="Optional seating zone: capacity for that floor only",
    ),
    session: Session = Depends(get_session),
) -> dict:
    """Public: time rows for one day (dropdown after date pick on book page)."""
    tenant = session.get(models.Tenant, tenant_id)
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")

    svc: str | None = None
    if service and str(service).strip():
        svc = _normalize_reservation_service_type(str(service).strip())

    try:
        d = _parse_reservation_date(str(date_str).strip())
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    tz = ZoneInfo(tenant.timezone) if tenant.timezone else timezone.utc
    now_local = datetime.now(tz)
    today_local = now_local.date()
    min_dt = now_local + timedelta(minutes=RESERVATION_PUBLIC_MIN_LEAD_MINUTES)
    max_book = today_local + timedelta(days=366)

    availability_context = _build_reservation_availability_context(
        session,
        tenant_id,
        d,
        d,
        floor_id=floor_id,
        exclude_reservation_id=exclude_reservation_id,
    )
    opening_windows_by_date = _opening_service_windows_for_range(session, tenant, d, d)
    cells = _public_book_slot_cells_for_single_date(
        session,
        tenant_id,
        tenant,
        d,
        party_size,
        exclude_reservation_id,
        svc,
        tz,
        now_local,
        today_local,
        min_dt,
        max_book,
        floor_id=floor_id,
        availability_context=availability_context,
        opening_windows_by_date=opening_windows_by_date,
    )
    times_sorted = sorted(cells.keys(), key=lambda k: int(k[:2]) * 60 + int(k[3:5]))
    windows = opening_windows_by_date.get(d)
    after_midnight_times: list[str] = []
    if windows:
        after_midnight_windows = [window for window in windows if window[0] == time.min]
        allowed_after_midnight = {
            slot.strftime("%H:%M")
            for window in after_midnight_windows
            for slot in _grid_slot_times_for_windows([window], _effective_reservation_slot_minutes(tenant))
        }
        after_midnight_times = [slot for slot in times_sorted if slot in allowed_after_midnight]
    return {
        "date": d.isoformat(),
        "times": times_sorted,
        "cells": cells,
        "after_midnight_times": after_midnight_times,
        "after_midnight_only": bool(after_midnight_times) and len(after_midnight_times) == len(times_sorted),
    }


@app.get("/reservations/next-available")
def get_next_available_reservation_time(
    tenant_id: int = Query(...),
    date_str: str = Query(..., alias="date"),
    party_size: int = Query(2, ge=1, le=100, description="Party size for capacity check"),
    min_lead_minutes: int = Query(
        10,
        ge=0,
        le=240,
        description="Earliest slot must be at least this many minutes from now (use 0 for staff tools)",
    ),
    service: str | None = Query(None, description="Optional lunch|dinner for split opening hours"),
    floor_id: int | None = Query(None, description="Optional seating zone: capacity for that floor only"),
    session: Session = Depends(get_session),
) -> dict:
    """Public: find the next slot with capacity (by seats and table count)."""
    tenant = session.get(models.Tenant, tenant_id)
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")

    svc: str | None = None
    if service and str(service).strip():
        svc = _normalize_reservation_service_type(str(service).strip())

    tz = ZoneInfo(tenant.timezone) if tenant.timezone else timezone.utc
    now_local = datetime.now(tz)
    min_dt = now_local + timedelta(minutes=min_lead_minutes)

    try:
        check_date = _parse_reservation_date(date_str)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    slot_step = _effective_reservation_slot_minutes(tenant)
    for day_offset in range(8):
        d = check_date + timedelta(days=day_offset)
        windows = _opening_service_windows_for_date(session, tenant, d)
        if windows is None:
            windows = [(time(8, 0), time(23, 0))]
        if len(windows) == 0:
            continue
        windows = _filter_windows_by_service(windows, svc)
        if len(windows) == 0:
            continue

        for slot_time in _grid_slot_times_for_windows(windows, slot_step):
            slot_dt = datetime.combine(d, slot_time, tzinfo=tz)
            if slot_dt < min_dt:
                continue

            total_seats, total_tables = _reservable_capacity_for_tenant(
                session, tenant_id, d, tenant, slot_time, floor_id=floor_id
            )
            if total_tables < 1 or total_seats < party_size:
                continue

            reserved_guests, reserved_parties = _demand_for_slot(
                session, tenant_id, d, slot_time, exclude_reservation_id=None, floor_id=floor_id
            )
            if reserved_guests + party_size <= total_seats and reserved_parties + 1 <= total_tables:
                return {
                    "date": d.isoformat(),
                    "time": slot_time.strftime("%H:%M"),
                }

    raise HTTPException(status_code=404, detail="No available time slots found")


@app.get("/reservations/by-token")
def get_reservation_by_token(
    token: str = Query(..., description="Reservation token from booking confirmation"),
    session: Session = Depends(get_session),
) -> dict:
    """Public: get one reservation by token (for view/cancel)."""
    reservation = session.exec(
        select(models.Reservation).where(models.Reservation.token == token)
    ).first()
    if not reservation:
        raise HTTPException(status_code=404, detail="Reservation not found")
    return _reservation_to_dict(reservation, session)


@app.get("/reservations/{reservation_id}")
def get_reservation(
    reservation_id: int,
    current_user: Annotated[models.User, Depends(require_permission(Permission.RESERVATION_READ))],
    session: Session = Depends(get_session),
) -> dict:
    """Get one reservation by id. Staff only."""
    reservation = session.exec(
        select(models.Reservation).where(
            models.Reservation.id == reservation_id,
            models.Reservation.tenant_id == current_user.tenant_id,
        )
    ).first()
    if not reservation:
        raise HTTPException(status_code=404, detail="Reservation not found")
    return _reservation_to_dict(reservation, session, include_client_tech=True)


@app.put("/reservations/{reservation_id}")
def update_reservation(
    reservation_id: int,
    body: models.ReservationUpdate,
    current_user: Annotated[models.User, Depends(require_permission(Permission.RESERVATION_WRITE))],
    session: Session = Depends(get_session),
    lang: str = Depends(_get_requested_language),
) -> dict:
    """Update reservation. Only when status is booked. Staff only."""
    _lock_booking_pool(session, current_user.tenant_id)
    reservation = session.exec(
        select(models.Reservation).where(
            models.Reservation.id == reservation_id,
            models.Reservation.tenant_id == current_user.tenant_id,
        )
    ).first()
    if not reservation:
        raise HTTPException(status_code=404, detail="Reservation not found")
    if reservation.status != models.ReservationStatus.booked:
        raise HTTPException(status_code=400, detail="Can only edit reservations that are booked")
    if body.customer_name is not None:
        reservation.customer_name = body.customer_name
    if body.customer_phone is not None:
        try:
            reservation.customer_phone = normalize_phone_e164(
                body.customer_phone, settings.default_phone_country
            )
        except ValueError:
            raise HTTPException(status_code=400, detail=api_error_payload("invalid_phone", lang))
    if body.customer_email is not None:
        if not str(body.customer_email).strip():
            reservation.customer_email = None
        else:
            try:
                reservation.customer_email = normalize_email_address(body.customer_email)
            except ValueError:
                raise HTTPException(status_code=400, detail=api_error_payload("invalid_email", lang))
    if body.client_notes is not None:
        reservation.client_notes = body.client_notes
    if body.customer_notes is not None:
        reservation.customer_notes = body.customer_notes
    if body.owner_notes is not None:
        reservation.owner_notes = body.owner_notes
    if body.delay_notice is not None:
        reservation.delay_notice = body.delay_notice
    if body.reservation_date is not None:
        reservation.reservation_date = _parse_reservation_date(body.reservation_date)
    if body.reservation_time is not None:
        reservation.reservation_time = _parse_reservation_time(body.reservation_time)
    if body.party_size is not None:
        reservation.party_size = body.party_size
    upd = body.model_dump(exclude_unset=True)
    if "service_type" in upd:
        reservation.service_type = (
            _normalize_reservation_service_type(body.service_type) if body.service_type else None
        )
    if "seating_preference" in upd:
        reservation.seating_preference = (
            _normalize_seating_preference(body.seating_preference) if body.seating_preference else None
        )
    if "allergies_has" in upd:
        reservation.allergies_has = bool(body.allergies_has)
    if "allergies_detail" in upd:
        reservation.allergies_detail = (body.allergies_detail or "").strip() or None
    if "preferred_floor_id" in upd:
        if body.preferred_floor_id is None:
            reservation.preferred_floor_id = None
        else:
            fl = session.exec(
                select(models.Floor).where(
                    models.Floor.id == body.preferred_floor_id,
                    models.Floor.tenant_id == current_user.tenant_id,
                )
            ).first()
            if not fl:
                raise HTTPException(status_code=400, detail=api_error_payload("floor_not_found", lang))
            _validate_floor_seating_pair_or_raise(fl, reservation.seating_preference, lang)
            reservation.preferred_floor_id = body.preferred_floor_id
    ah_ok, ad_ok = _normalize_allergies_for_booking(
        reservation.allergies_has, reservation.allergies_detail
    )
    reservation.allergies_has = ah_ok
    reservation.allergies_detail = ad_ok
    # Drop zone if it no longer matches seating (e.g. staff changed indoor/terrace without sending preferred_floor_id).
    if reservation.preferred_floor_id is not None:
        fl_pf = session.get(models.Floor, reservation.preferred_floor_id)
        if not fl_pf or fl_pf.tenant_id != current_user.tenant_id:
            reservation.preferred_floor_id = None
        elif not _floor_matches_seating_preference(fl_pf, reservation.seating_preference):
            reservation.preferred_floor_id = None
    tenant = session.get(models.Tenant, reservation.tenant_id)
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")
    tz = ZoneInfo(tenant.timezone) if tenant.timezone else timezone.utc
    now_local = datetime.now(tz)
    max_ahead_date = now_local.date() + timedelta(days=366)
    if reservation.reservation_date and reservation.reservation_date > max_ahead_date:
        raise HTTPException(status_code=400, detail=api_error_payload("reservation_date_too_far", lang))
    _raise_if_reservation_time_invalid_for_opening_hours(
        session,
        tenant,
        reservation.reservation_date,
        reservation.reservation_time,
        reservation.service_type,
    )
    cap_floor = reservation.preferred_floor_id
    units = []
    total_seats, total_tables = _reservable_capacity_for_tenant(
        session,
        current_user.tenant_id,
        reservation.reservation_date,
        tenant,
        reservation.reservation_time,
        floor_id=cap_floor, available_units=units,
    )
    reserved_guests, reserved_parties = _demand_for_slot(
        session,
        current_user.tenant_id,
        reservation.reservation_date,
        reservation.reservation_time,
        exclude_reservation_id=reservation_id,
        floor_id=cap_floor,
    )
    if reserved_guests + reservation.party_size > total_seats or reserved_parties + 1 > total_tables:
        raise HTTPException(
            status_code=400,
            detail=f"Slot is over capacity: {reserved_guests + reservation.party_size} guests / {reserved_parties + 1} parties for this time (max {total_seats} seats, {total_tables} tables).",
        )
    _assign_available_unit(session, tenant, reservation, units)
    reservation.updated_at = datetime.now(timezone.utc)
    session.add(reservation)
    session.commit()
    session.refresh(reservation)
    out = _reservation_to_dict(reservation, session, include_client_tech=True)
    publish_reservation_update(current_user.tenant_id, {"type": "reservation_updated", "reservation": out})
    return out


@app.put("/reservations/{reservation_id}/status")
def update_reservation_status(
    reservation_id: int,
    body: models.ReservationStatusUpdate,
    current_user: Annotated[models.User, Depends(require_permission(Permission.RESERVATION_WRITE))],
    session: Session = Depends(get_session),
) -> dict:
    """Update reservation status (e.g. cancel, seat, finish). Staff only."""
    _lock_booking_pool(session, current_user.tenant_id)
    if body.status in (models.ReservationStatus.booked, models.ReservationStatus.seated):
        raise HTTPException(409, "Use the reservation assignment or seating workflow.")
    reservation = session.exec(
        select(models.Reservation).where(
            models.Reservation.id == reservation_id,
            models.Reservation.tenant_id == current_user.tenant_id,
        )
    ).first()
    if not reservation:
        raise HTTPException(status_code=404, detail="Reservation not found")
    if body.status == models.ReservationStatus.cancelled:
        reservation.status = models.ReservationStatus.cancelled
        reservation.table_id = None
        reservation.seated_at = None
    elif body.status == models.ReservationStatus.no_show:
        reservation.status = models.ReservationStatus.no_show
        reservation.table_id = None
        reservation.seated_at = None
    elif body.status == models.ReservationStatus.finished:
        _mark_reservation_finished(reservation)
    else:
        reservation.status = body.status
    reservation.updated_at = datetime.now(timezone.utc)
    session.add(reservation)
    session.commit()
    session.refresh(reservation)
    out = _reservation_to_dict(reservation, session, include_client_tech=True)
    publish_reservation_update(current_user.tenant_id, {"type": "reservation_status", "reservation": out})
    return out


@app.put("/reservations/{reservation_id}/assign-table")
def assign_reservation_table(
    reservation_id: int,
    body: models.ReservationSeat,
    current_user: Annotated[models.User, Depends(require_permission(Permission.RESERVATION_WRITE))],
    session: Session = Depends(get_session),
    lang: str = Depends(_get_requested_language),
) -> dict:
    """Reserve a table for a future booking without starting a live table session."""
    _lock_booking_pool(session, current_user.tenant_id)
    reservation = session.exec(
        select(models.Reservation).where(
            models.Reservation.id == reservation_id,
            models.Reservation.tenant_id == current_user.tenant_id,
        )
    ).first()
    if not reservation:
        raise HTTPException(status_code=404, detail="Reservation not found")
    if reservation.status != models.ReservationStatus.booked:
        raise HTTPException(status_code=400, detail="Only booked reservations can be assigned a table")
    table = session.exec(
        select(models.Table).where(
            models.Table.id == body.table_id,
            models.Table.tenant_id == current_user.tenant_id,
        )
    ).first()
    if not table:
        raise HTTPException(status_code=404, detail="Table not found")
    tenant = session.get(models.Tenant, current_user.tenant_id)
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")
    if _group_total_seats(session, current_user.tenant_id, table) < reservation.party_size:
        raise HTTPException(status_code=400, detail="Table capacity is less than party size")
    if table.floor_id is not None:
        floor = session.get(models.Floor, table.floor_id)
        if floor and floor.tenant_id == current_user.tenant_id:
            _validate_floor_seating_pair_or_raise(
                floor,
                getattr(reservation, "seating_preference", None),
                lang,
            )
    member_ids = _group_member_table_ids(session, current_user.tenant_id, table)
    conflict = _conflicting_assigned_reservation(session, reservation, member_ids, tenant)
    if conflict:
        raise HTTPException(
            status_code=409,
            detail="Table is already assigned to another reservation during this time slot.",
        )
    if _table_group_blocks_reservation_slot(session, reservation, member_ids, tenant):
        raise HTTPException(
            status_code=409,
            detail="Table is expected to still be occupied during this reservation slot.",
        )
    reservation.table_id = body.table_id
    reservation.seated_at = None
    reservation.updated_at = datetime.now(timezone.utc)
    session.add(reservation)
    session.commit()
    session.refresh(reservation)
    out = _reservation_to_dict(reservation, session, include_client_tech=True)
    publish_reservation_update(
        current_user.tenant_id,
        {"type": "reservation_table_assigned", "reservation": out},
    )
    return out


@app.put("/reservations/{reservation_id}/seat")
def seat_reservation(
    reservation_id: int,
    body: models.ReservationSeat,
    current_user: Annotated[models.User, Depends(require_permission(Permission.RESERVATION_WRITE))],
    session: Session = Depends(get_session),
    lang: str = Depends(_get_requested_language),
) -> dict:
    """Assign table to reservation (seat the party). Staff only."""
    _lock_booking_pool(session, current_user.tenant_id)
    reservation = session.exec(
        select(models.Reservation).where(
            models.Reservation.id == reservation_id,
            models.Reservation.tenant_id == current_user.tenant_id,
        )
    ).first()
    if not reservation:
        raise HTTPException(status_code=404, detail="Reservation not found")
    if reservation.status != models.ReservationStatus.booked:
        raise HTTPException(status_code=400, detail="Reservation must be booked to seat")
    table = session.exec(
        select(models.Table).where(
            models.Table.id == body.table_id,
            models.Table.tenant_id == current_user.tenant_id,
        )
    ).first()
    if not table:
        raise HTTPException(status_code=404, detail="Table not found")
    tenant = session.get(models.Tenant, current_user.tenant_id)
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")
    group_total = _group_total_seats(session, current_user.tenant_id, table)
    if group_total < reservation.party_size:
        raise HTTPException(status_code=400, detail="Table capacity is less than party size")
    if table.floor_id is not None:
        fl = session.get(models.Floor, table.floor_id)
        if fl and fl.tenant_id == current_user.tenant_id:
            _validate_floor_seating_pair_or_raise(fl, getattr(reservation, "seating_preference", None), lang)
    member_ids = _lock_seating_group(session, current_user.tenant_id, table)
    # Check no member table is currently occupied.
    for mid in member_ids:
        active_order = session.exec(
            select(models.Order).where(
                models.Order.table_id == mid,
                models.Order.status.in_(
                    [
                        models.OrderStatus.pending,
                        models.OrderStatus.preparing,
                        models.OrderStatus.ready,
                        models.OrderStatus.partially_delivered,
                    ]
                ),
            )
        ).first()
        if active_order:
            raise HTTPException(status_code=400, detail="Table is already occupied")
    if _conflicting_assigned_reservation(session, reservation, member_ids, tenant):
        raise HTTPException(
            status_code=409,
            detail="Table is already assigned to another reservation during this time slot.",
        )
    _activate_table_for_seated_party(table)
    reservation.table_id = body.table_id
    reservation.status = models.ReservationStatus.seated
    reservation.seated_at = datetime.now(timezone.utc)
    reservation.updated_at = reservation.seated_at
    session.add(reservation)
    session.commit()
    session.refresh(reservation)
    out = _reservation_to_dict(reservation, session, include_client_tech=True)
    publish_reservation_update(current_user.tenant_id, {"type": "reservation_seated", "reservation": out})
    return out


def _mark_reservation_finished(reservation: models.Reservation) -> None:
    """Set reservation to finished and clear table assignment. Caller commits and publishes."""
    reservation.status = models.ReservationStatus.finished
    reservation.table_id = None
    reservation.seated_at = None
    reservation.updated_at = datetime.now(timezone.utc)


@app.put("/reservations/{reservation_id}/finish")
def finish_reservation(
    reservation_id: int,
    current_user: Annotated[models.User, Depends(require_permission(Permission.RESERVATION_WRITE))],
    session: Session = Depends(get_session),
) -> dict:
    """Clear table assignment and mark reservation finished. Staff only."""
    reservation = session.exec(
        select(models.Reservation).where(
            models.Reservation.id == reservation_id,
            models.Reservation.tenant_id == current_user.tenant_id,
        )
    ).first()
    if not reservation:
        raise HTTPException(status_code=404, detail="Reservation not found")
    _mark_reservation_finished(reservation)
    session.add(reservation)
    session.commit()
    session.refresh(reservation)
    out = _reservation_to_dict(reservation, session, include_client_tech=True)
    publish_reservation_update(current_user.tenant_id, {"type": "reservation_finished", "reservation": out})
    return out


@app.put("/reservations/{reservation_id}/cancel")
def cancel_reservation_public(
    reservation_id: int,
    token: str = Query(..., description="Reservation token"),
    session: Session = Depends(get_session),
) -> dict:
    """Public: cancel reservation with token."""
    reservation = session.exec(
        select(models.Reservation).where(
            models.Reservation.id == reservation_id,
            models.Reservation.token == token,
        )
    ).first()
    if not reservation:
        raise HTTPException(status_code=404, detail="Reservation not found")
    if reservation.status == models.ReservationStatus.cancelled:
        return _reservation_to_dict(reservation, session)
    reservation.status = models.ReservationStatus.cancelled
    reservation.table_id = None
    reservation.seated_at = None
    reservation.updated_at = datetime.now(timezone.utc)
    session.add(reservation)
    session.commit()
    session.refresh(reservation)
    out = _reservation_to_dict(reservation, session)
    publish_reservation_update(reservation.tenant_id, {"type": "reservation_cancelled", "reservation": out})
    return out


@app.put("/reservations/{reservation_id}/public")
def update_reservation_public(
    request: Request,
    reservation_id: int,
    token: str = Query(..., description="Reservation token from booking confirmation"),
    body: models.PublicReservationUpdate | None = Body(None),
    session: Session = Depends(get_session),
) -> dict:
    """Public: update reservation by token (delay notice, reservation notes, customer notes). Only when status is booked."""
    reservation = session.exec(
        select(models.Reservation).where(
            models.Reservation.id == reservation_id,
            models.Reservation.token == token,
        )
    ).first()
    if not reservation:
        raise HTTPException(status_code=404, detail="Reservation not found")
    if reservation.status != models.ReservationStatus.booked:
        raise HTTPException(status_code=400, detail="Can only update a booked reservation")
    if body:
        if body.delay_notice is not None:
            _dn = body.delay_notice.strip() if isinstance(body.delay_notice, str) else ""
            if _dn:
                _enforce_reservation_delay_notice_rate_limit(request, reservation_id)
            reservation.delay_notice = _dn if _dn else None
        if body.client_notes is not None:
            reservation.client_notes = body.client_notes.strip() if isinstance(body.client_notes, str) and body.client_notes.strip() else None
        if body.customer_notes is not None:
            reservation.customer_notes = body.customer_notes.strip() if isinstance(body.customer_notes, str) and body.customer_notes.strip() else None
    reservation.updated_at = datetime.now(timezone.utc)
    session.add(reservation)
    session.commit()
    session.refresh(reservation)
    out = _reservation_to_dict(reservation, session)
    publish_reservation_update(reservation.tenant_id, {"type": "reservation_updated", "reservation": out})
    return out


@app.post("/reservations/{reservation_id}/send-reminder")
async def send_reservation_reminder(
    reservation_id: int,
    current_user: Annotated[models.User, Depends(require_permission(Permission.RESERVATION_WRITE))],
    session: Session = Depends(get_session),
) -> dict:
    """Send a reminder for an upcoming reservation via email and/or WhatsApp. Staff only.
    Requires at least one of customer_email or customer_phone (when WhatsApp is configured)."""
    reservation = session.exec(
        select(models.Reservation).where(
            models.Reservation.id == reservation_id,
            models.Reservation.tenant_id == current_user.tenant_id,
        )
    ).first()
    if not reservation:
        raise HTTPException(status_code=404, detail="Reservation not found")
    if reservation.status != models.ReservationStatus.booked:
        raise HTTPException(status_code=400, detail="Can only send reminders for booked reservations")

    has_email = bool(reservation.customer_email and reservation.customer_email.strip())
    has_phone = bool(reservation.customer_phone and reservation.customer_phone.strip())
    whatsapp_ok = whatsapp_svc.is_whatsapp_configured()

    if not has_email and not (has_phone and whatsapp_ok):
        raise HTTPException(
            status_code=400,
            detail="Reservation has no email address and no phone for WhatsApp reminder (or WhatsApp is not configured)",
        )

    tenant = session.get(models.Tenant, reservation.tenant_id)
    tenant_name = tenant.name if tenant else "Restaurant"
    date_str = reservation.reservation_date.isoformat() if reservation.reservation_date else ""
    time_str = reservation.reservation_time.strftime("%H:%M") if reservation.reservation_time else ""
    default_country = settings.default_phone_country or "SG"
    if tenant and tenant.timezone:
        # Optional: derive country from timezone later; for now use global default.
        pass

    email_sent = False
    whatsapp_sent = False
    to_email = reservation.customer_email.strip() if has_email else None
    to_phone = None

    if has_email:
        view_url = None
        if reservation.token and settings.public_app_base_url:
            base = settings.public_app_base_url.rstrip("/")
            view_url = f"{base}/reservation?token={reservation.token}"
        ok = await email_svc.send_reservation_reminder(
            to_email=reservation.customer_email.strip(),
            customer_name=reservation.customer_name,
            reservation_date=date_str,
            reservation_time=time_str,
            party_size=reservation.party_size,
            tenant_name=tenant_name,
            view_url=view_url,
            tenant=tenant,
            reservation=reservation,
        )
        email_sent = ok

    if has_phone and whatsapp_ok:
        ok_wa = await whatsapp_svc.send_reservation_reminder_whatsapp_async(
            to_phone=reservation.customer_phone.strip(),
            customer_name=reservation.customer_name,
            reservation_date=date_str,
            reservation_time=time_str,
            party_size=reservation.party_size,
            tenant_name=tenant_name,
            default_country=default_country,
        )
        whatsapp_sent = ok_wa
        if ok_wa:
            normalized = normalize_phone_to_e164(reservation.customer_phone.strip(), default_country)
            to_phone = normalized

    attempted_email = has_email
    attempted_wa = bool(has_phone and whatsapp_ok)
    delivered = email_sent or whatsapp_sent
    if (attempted_email or attempted_wa) and not delivered:
        raise HTTPException(
            status_code=503,
            detail=email_svc.reminder_send_failure_message(
                attempted_email,
                email_sent,
                attempted_wa,
                whatsapp_sent,
                tenant,
            ),
        )

    # Mark both reminder slots as sent so the autonomous heartbeat won't send again
    now_utc = datetime.now(timezone.utc)
    reservation.reminder_24h_sent_at = now_utc
    reservation.reminder_2h_sent_at = now_utc
    session.add(reservation)
    session.commit()

    return {
        "email_sent": email_sent,
        "whatsapp_sent": whatsapp_sent,
        "to_email": to_email,
        "to_phone": to_phone,
    }


def _seat_queue_entry_on_table(
    queue_entry: models.GuestQueueEntry,
    table_id: int,
    tenant_id: int,
    session: Session,
) -> models.Table:
    tenant = session.get(models.Tenant, tenant_id)
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")
    service_date = _guest_queue_service_date(tenant)
    table = session.exec(
        select(models.Table).where(
            models.Table.id == table_id,
            models.Table.tenant_id == tenant_id,
        )
    ).first()
    if not table:
        raise HTTPException(status_code=404, detail="Table not found")
    group_total = _group_total_seats(session, tenant_id, table)
    if group_total < queue_entry.party_size:
        raise HTTPException(status_code=400, detail="Table capacity is less than party size")
    member_ids = _lock_seating_group(session, tenant_id, table)
    for mid in member_ids:
        active_order = session.exec(
            select(models.Order).where(
                models.Order.table_id == mid,
                models.Order.status.in_(
                    [
                        models.OrderStatus.pending,
                        models.OrderStatus.preparing,
                        models.OrderStatus.ready,
                        models.OrderStatus.partially_delivered,
                    ]
                ),
                models.Order.deleted_at.is_(None),
            )
        ).first()
        if active_order:
            raise HTTPException(status_code=400, detail="Table is already occupied")
        other_reserved = session.exec(
            select(models.Reservation).where(
                models.Reservation.table_id == mid,
                models.Reservation.status == models.ReservationStatus.booked,
                models.Reservation.reservation_date == service_date,
            )
        ).first()
        if other_reserved:
            raise HTTPException(status_code=400, detail="Table is already reserved")
    _activate_table_for_seated_party(table)
    queue_entry.seated_table_id = table_id
    queue_entry.status = models.GuestQueueStatus.seated
    queue_entry.seated_at = datetime.now(timezone.utc)
    queue_entry.updated_at = queue_entry.seated_at
    return table


@app.get("/queue")
def list_guest_queue(
    current_user: models.User = Depends(require_permission(Permission.RESERVATION_READ)),
    include_closed: bool = Query(False),
    session: Session = Depends(get_session),
) -> list[dict]:
    stmt = select(models.GuestQueueEntry).where(models.GuestQueueEntry.tenant_id == current_user.tenant_id)
    if not include_closed:
        tenant = session.get(models.Tenant, current_user.tenant_id)
        if not tenant:
            raise HTTPException(status_code=404, detail="Tenant not found")
        stmt = stmt.where(
            models.GuestQueueEntry.service_date == _guest_queue_service_date(tenant),
            models.GuestQueueEntry.status.in_(
                [
                    models.GuestQueueStatus.waiting,
                    models.GuestQueueStatus.notified,
                    models.GuestQueueStatus.seated,
                ]
            )
        )
    rows = session.exec(
        stmt.order_by(
            models.GuestQueueEntry.service_date.desc(),
            models.GuestQueueEntry.queue_number.asc(),
            models.GuestQueueEntry.id.asc(),
        )
    ).all()
    return [_queue_entry_to_dict(row, session) for row in rows]


@app.get("/queue/summary")
def guest_queue_summary(
    current_user: models.User = Depends(require_permission(Permission.RESERVATION_READ)),
    session: Session = Depends(get_session),
) -> dict:
    tenant = session.get(models.Tenant, current_user.tenant_id)
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")
    rows = session.exec(
        select(models.GuestQueueEntry).where(
            models.GuestQueueEntry.tenant_id == current_user.tenant_id,
            models.GuestQueueEntry.service_date == _guest_queue_service_date(tenant),
        )
    ).all()
    live_rows = [row for row in rows if not _is_stale_queue_entry(row)]
    counts = {status.value: 0 for status in models.GuestQueueStatus}
    waiting_guests = 0
    notified_guests = 0
    for row in live_rows:
        counts[row.status.value] = counts.get(row.status.value, 0) + 1
        if row.status == models.GuestQueueStatus.waiting:
            waiting_guests += row.party_size
        elif row.status == models.GuestQueueStatus.notified:
            notified_guests += row.party_size
    return {
        "total_entries": len(live_rows),
        "waiting_guests": waiting_guests,
        "notified_guests": notified_guests,
        "counts": counts,
    }


@app.post("/queue")
def create_guest_queue_entry(
    body: models.GuestQueueCreate,
    current_user: models.User = Depends(require_permission(Permission.RESERVATION_WRITE)),
    session: Session = Depends(get_session),
) -> dict:
    tenant = session.get(models.Tenant, current_user.tenant_id)
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")
    service_date = _guest_queue_service_date(tenant)
    phone_e164: str | None = None
    if isinstance(body.customer_phone, str) and body.customer_phone.strip():
        try:
            phone_e164 = normalize_phone_e164(body.customer_phone, settings.default_phone_country)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Enter a valid mobile number") from exc

    if body.preferred_floor_id is not None:
        floor = session.exec(
            select(models.Floor).where(
                models.Floor.id == body.preferred_floor_id,
                models.Floor.tenant_id == current_user.tenant_id,
            )
        ).first()
        if not floor:
            raise HTTPException(status_code=404, detail="Preferred floor not found")
    if body.linked_reservation_id is not None:
        reservation = session.exec(
            select(models.Reservation).where(
                models.Reservation.id == body.linked_reservation_id,
                models.Reservation.tenant_id == current_user.tenant_id,
            )
        ).first()
        if not reservation:
            raise HTTPException(status_code=404, detail="Linked reservation not found")
    active_statuses = [models.GuestQueueStatus.waiting, models.GuestQueueStatus.notified]
    if phone_e164:
        existing = session.exec(
            select(models.GuestQueueEntry)
            .where(
                models.GuestQueueEntry.tenant_id == current_user.tenant_id,
                models.GuestQueueEntry.service_date == service_date,
                models.GuestQueueEntry.customer_phone == phone_e164,
                models.GuestQueueEntry.status.in_(active_statuses),
            )
            .order_by(models.GuestQueueEntry.requested_at.desc())
        ).first()
        if existing:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"{existing.customer_name} is already in the active queue as "
                    f"{_queue_entry_to_dict(existing)['queue_label']} "
                    f"({existing.status.value}). Update that entry instead."
                ),
            )
    if body.linked_reservation_id is not None:
        existing_link = session.exec(
            select(models.GuestQueueEntry)
            .where(
                models.GuestQueueEntry.tenant_id == current_user.tenant_id,
                models.GuestQueueEntry.service_date == service_date,
                models.GuestQueueEntry.linked_reservation_id == body.linked_reservation_id,
                models.GuestQueueEntry.status.in_(active_statuses),
            )
            .order_by(models.GuestQueueEntry.requested_at.desc())
        ).first()
        if existing_link:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"This reservation is already in the active queue as "
                    f"{_queue_entry_to_dict(existing_link)['queue_label']} "
                    f"({existing_link.status.value}). Seat or update that entry instead."
                ),
            )
    now_utc = datetime.now(timezone.utc)
    queue_entry = models.GuestQueueEntry(
        tenant_id=current_user.tenant_id,
        service_date=service_date,
        customer_name=body.customer_name.strip(),
        customer_phone=phone_e164,
        party_size=body.party_size,
        quoted_wait_minutes=body.quoted_wait_minutes,
        preferred_floor_id=body.preferred_floor_id,
        preferred_table_size=body.preferred_table_size,
        linked_reservation_id=body.linked_reservation_id,
        notes=body.notes.strip() if isinstance(body.notes, str) and body.notes.strip() else None,
        source=body.source,
        arrived_at=now_utc if body.arrived_now else None,
        created_by_user_id=current_user.id,
        updated_at=now_utc,
    )
    session.add(queue_entry)
    session.commit()
    session.refresh(queue_entry)
    out = _queue_entry_to_dict(queue_entry, session)
    publish_queue_update(
        current_user.tenant_id,
        {"type": "queue_created", "queue_entry": out},
        queue_entry,
    )
    return out


@app.get("/queue/{queue_entry_id}")
def get_guest_queue_entry(
    queue_entry_id: int,
    current_user: models.User = Depends(require_permission(Permission.RESERVATION_READ)),
    session: Session = Depends(get_session),
) -> dict:
    queue_entry = session.exec(
        select(models.GuestQueueEntry).where(
            models.GuestQueueEntry.id == queue_entry_id,
            models.GuestQueueEntry.tenant_id == current_user.tenant_id,
        )
    ).first()
    if not queue_entry:
        raise HTTPException(status_code=404, detail="Queue entry not found")
    return _queue_entry_to_dict(queue_entry, session)


@app.put("/queue/{queue_entry_id}")
def update_guest_queue_entry(
    queue_entry_id: int,
    body: models.GuestQueueUpdate,
    current_user: models.User = Depends(require_permission(Permission.RESERVATION_WRITE)),
    session: Session = Depends(get_session),
) -> dict:
    queue_entry = session.exec(
        select(models.GuestQueueEntry).where(
            models.GuestQueueEntry.id == queue_entry_id,
            models.GuestQueueEntry.tenant_id == current_user.tenant_id,
        )
    ).first()
    if not queue_entry:
        raise HTTPException(status_code=404, detail="Queue entry not found")
    if body.preferred_floor_id is not None:
        floor = session.exec(
            select(models.Floor).where(
                models.Floor.id == body.preferred_floor_id,
                models.Floor.tenant_id == current_user.tenant_id,
            )
        ).first()
        if not floor:
            raise HTTPException(status_code=404, detail="Preferred floor not found")
    update_data = body.model_dump(exclude_unset=True)
    if "customer_phone" in update_data:
        raw_phone = update_data.get("customer_phone")
        phone_e164: str | None = None
        if isinstance(raw_phone, str) and raw_phone.strip():
            try:
                phone_e164 = normalize_phone_e164(raw_phone, settings.default_phone_country)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail="Enter a valid mobile number") from exc

            if queue_entry.status in {models.GuestQueueStatus.waiting, models.GuestQueueStatus.notified}:
                existing = session.exec(
                    select(models.GuestQueueEntry)
                    .where(
                        models.GuestQueueEntry.tenant_id == current_user.tenant_id,
                        models.GuestQueueEntry.id != queue_entry.id,
                        models.GuestQueueEntry.service_date == queue_entry.service_date,
                        models.GuestQueueEntry.customer_phone == phone_e164,
                        models.GuestQueueEntry.status.in_(
                            [models.GuestQueueStatus.waiting, models.GuestQueueStatus.notified]
                        ),
                    )
                    .order_by(models.GuestQueueEntry.requested_at.desc())
                ).first()
                if existing:
                    raise HTTPException(
                        status_code=409,
                        detail=(
                            f"{existing.customer_name} is already in the active queue as "
                            f"{_queue_entry_to_dict(existing)['queue_label']} "
                            f"({existing.status.value}). Update that entry instead."
                        ),
                    )
        update_data["customer_phone"] = phone_e164

    for key, value in update_data.items():
        if isinstance(value, str):
            value = value.strip() or None
        setattr(queue_entry, key, value)
    queue_entry.updated_at = datetime.now(timezone.utc)
    session.add(queue_entry)
    session.commit()
    session.refresh(queue_entry)
    out = _queue_entry_to_dict(queue_entry, session)
    publish_queue_update(
        current_user.tenant_id,
        {"type": "queue_updated", "queue_entry": out},
        queue_entry,
    )
    return out


@app.put("/queue/{queue_entry_id}/status")
def update_guest_queue_status(
    queue_entry_id: int,
    body: models.GuestQueueStatusUpdate,
    current_user: models.User = Depends(require_permission(Permission.RESERVATION_WRITE)),
    session: Session = Depends(get_session),
) -> dict:
    queue_entry = session.exec(
        select(models.GuestQueueEntry).where(
            models.GuestQueueEntry.id == queue_entry_id,
            models.GuestQueueEntry.tenant_id == current_user.tenant_id,
        )
    ).first()
    if not queue_entry:
        raise HTTPException(status_code=404, detail="Queue entry not found")
    if body.status in (models.GuestQueueStatus.seated, models.GuestQueueStatus.converted_to_reservation):
        raise HTTPException(409, "Use the seating or reservation workflow to assign a table.")
    now_utc = datetime.now(timezone.utc)
    queue_entry.status = body.status
    if body.status == models.GuestQueueStatus.notified:
        queue_entry.notified_at = now_utc
    elif body.status in {
        models.GuestQueueStatus.completed,
        models.GuestQueueStatus.cancelled,
        models.GuestQueueStatus.no_show,
        models.GuestQueueStatus.expired,
    }:
        queue_entry.cancel_reason = body.reason.strip() if isinstance(body.reason, str) and body.reason.strip() else queue_entry.cancel_reason
        queue_entry.completed_at = now_utc
    elif body.status == models.GuestQueueStatus.waiting:
        queue_entry.cancel_reason = None
        queue_entry.completed_at = None
    queue_entry.updated_at = now_utc
    session.add(queue_entry)
    session.commit()
    session.refresh(queue_entry)
    out = _queue_entry_to_dict(queue_entry, session)
    publish_queue_update(
        current_user.tenant_id,
        {"type": "queue_status", "queue_entry": out},
        queue_entry,
    )
    return out


@app.put("/queue/{queue_entry_id}/seat")
def seat_guest_queue_entry(
    queue_entry_id: int,
    body: models.GuestQueueSeat,
    current_user: models.User = Depends(require_permission(Permission.RESERVATION_WRITE)),
    session: Session = Depends(get_session),
) -> dict:
    tenant = _lock_booking_pool(session, current_user.tenant_id)
    queue_entry = session.exec(
        select(models.GuestQueueEntry).where(
            models.GuestQueueEntry.id == queue_entry_id,
            models.GuestQueueEntry.tenant_id == current_user.tenant_id,
        )
    ).first()
    if not queue_entry:
        raise HTTPException(status_code=404, detail="Queue entry not found")
    if queue_entry.status not in {models.GuestQueueStatus.waiting, models.GuestQueueStatus.notified}:
        raise HTTPException(status_code=400, detail="Queue entry must be waiting or notified to seat")
    _seat_queue_entry_on_table(queue_entry, body.table_id, current_user.tenant_id, session)
    session.add(queue_entry)
    session.commit()
    session.refresh(queue_entry)
    out = _queue_entry_to_dict(queue_entry, session)
    publish_queue_update(
        current_user.tenant_id,
        {"type": "queue_seated", "queue_entry": out},
        queue_entry,
    )
    return out


@app.put("/queue/{queue_entry_id}/convert-to-reservation")
def convert_guest_queue_to_reservation(
    queue_entry_id: int,
    body: models.GuestQueueConvertToReservation,
    current_user: models.User = Depends(require_permission(Permission.RESERVATION_WRITE)),
    session: Session = Depends(get_session),
) -> dict:
    tenant = _lock_booking_pool(session, current_user.tenant_id)
    queue_entry = session.exec(
        select(models.GuestQueueEntry).where(
            models.GuestQueueEntry.id == queue_entry_id,
            models.GuestQueueEntry.tenant_id == current_user.tenant_id,
        )
    ).first()
    if not queue_entry:
        raise HTTPException(status_code=404, detail="Queue entry not found")
    if queue_entry.status not in {models.GuestQueueStatus.waiting, models.GuestQueueStatus.notified}:
        raise HTTPException(status_code=400, detail="Queue entry can no longer be converted")
    try:
        reservation_date = date.fromisoformat(body.reservation_date)
        reservation_time = time.fromisoformat(body.reservation_time)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid reservation date/time: {exc}") from exc
    reservation = models.Reservation(
        tenant_id=current_user.tenant_id,
        customer_name=queue_entry.customer_name,
        customer_phone=queue_entry.customer_phone or "",
        customer_email=body.customer_email.strip() if isinstance(body.customer_email, str) and body.customer_email.strip() else None,
        reservation_date=reservation_date,
        reservation_time=reservation_time,
        party_size=queue_entry.party_size,
        status=models.ReservationStatus.booked,
        token=str(uuid4()),
        source=models.ReservationSource.queue,
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
        client_notes=body.client_notes.strip() if isinstance(body.client_notes, str) and body.client_notes.strip() else queue_entry.notes,
        customer_notes=body.customer_notes.strip() if isinstance(body.customer_notes, str) and body.customer_notes.strip() else None,
        service_type=body.service_type,
        seating_preference=body.seating_preference,
        preferred_floor_id=queue_entry.preferred_floor_id,
    )
    units = []
    _raise_if_reservation_time_invalid_for_opening_hours(
        session, tenant, reservation_date, reservation_time, reservation.service_type
    )
    seats, tables = _reservable_capacity_for_tenant(
        session, tenant.id, reservation_date, tenant, reservation_time,
        floor_id=reservation.preferred_floor_id, available_units=units,
    )
    guests, parties = _demand_for_slot(session, tenant.id, reservation_date, reservation_time,
                                        floor_id=reservation.preferred_floor_id)
    if parties >= tables or guests + reservation.party_size > seats:
        raise HTTPException(409, "This time slot is full.")
    _assign_available_unit(session, tenant, reservation, units)
    session.add(reservation)
    session.flush()
    queue_entry.linked_reservation_id = reservation.id
    queue_entry.status = models.GuestQueueStatus.converted_to_reservation
    queue_entry.completed_at = datetime.now(timezone.utc)
    queue_entry.updated_at = queue_entry.completed_at
    session.add(queue_entry)
    session.commit()
    session.refresh(queue_entry)
    session.refresh(reservation)
    queue_out = _queue_entry_to_dict(queue_entry, session)
    reservation_out = _reservation_to_dict(reservation, session, include_client_tech=True)
    publish_queue_update(
        current_user.tenant_id,
        {"type": "queue_converted", "queue_entry": queue_out, "reservation": reservation_out},
        queue_entry,
    )
    publish_reservation_update(current_user.tenant_id, {"type": "reservation_created", "reservation": reservation_out})
    return {"queue_entry": queue_out, "reservation": reservation_out}


# ============ TABLE SESSION MANAGEMENT ============


def _activate_table_for_seated_party(table: models.Table) -> None:
    """Start a clean table session as part of a queue or reservation handoff."""
    table.order_pin = None
    table.is_active = True
    table.active_order_id = None
    table.activated_at = datetime.now(timezone.utc)


def _end_visit(session: Session, table: models.Table) -> tuple[list[int], list[int]]:
    # Clear session data
    table.order_pin = None
    table.is_active = False
    table.active_order_id = None

    seated_at_table = session.exec(
        select(models.Reservation).where(
            models.Reservation.tenant_id == table.tenant_id,
            models.Reservation.table_id == table.id,
            models.Reservation.status == models.ReservationStatus.seated,
        )
    ).all()
    finished_reservation_ids: list[int] = []
    for res in seated_at_table:
        _mark_reservation_finished(res)
        session.add(res)
        if res.id is not None:
            finished_reservation_ids.append(res.id)

    seated_queue_entries = session.exec(
        select(models.GuestQueueEntry).where(
            models.GuestQueueEntry.tenant_id == table.tenant_id,
            models.GuestQueueEntry.seated_table_id == table.id,
            models.GuestQueueEntry.status == models.GuestQueueStatus.seated,
        )
    ).all()
    completed_queue_entry_ids: list[int] = []
    queue_completed_at = datetime.now(timezone.utc)
    for queue_entry in seated_queue_entries:
        queue_entry.status = models.GuestQueueStatus.completed
        queue_entry.completed_at = queue_completed_at
        queue_entry.updated_at = queue_completed_at
        session.add(queue_entry)
        if queue_entry.id is not None:
            completed_queue_entry_ids.append(queue_entry.id)
    session.add(table)
    return finished_reservation_ids, completed_queue_entry_ids


def _served_paid_round(order: models.Order, items: list[models.OrderItem]) -> bool:
    return bool(order.paid_at and order.prep_released_at and all(
        i.status == models.OrderItemStatus.delivered for i in items if _order_item_is_active(i)
    ))


def _finish_served_visit(session: Session, table: models.Table, *, automatic: bool = False) -> None:
    """End occupancy, not QR access. Retain any other live bills or kitchen tickets."""
    session.flush()
    pending = select(models.Order.id).join(models.OrderItem).where(
        models.Order.tenant_id == table.tenant_id, models.Order.table_id == table.id,
        models.Order.deleted_at.is_(None), models.Order.status != models.OrderStatus.cancelled,
        models.OrderItem.removed_by_customer == False, models.OrderItem.removed_by_user_id.is_(None),
        models.OrderItem.status != models.OrderItemStatus.cancelled,
        (models.OrderItem.status != models.OrderItemStatus.delivered) | models.Order.paid_at.is_(None),
    )
    if table.activated_at:
        pending = pending.where(models.Order.created_at >= table.activated_at)
    remaining = session.exec(pending.order_by(models.Order.paid_at.is_(None).desc(), models.Order.id.desc()).limit(1)).first()
    if remaining:
        table.active_order_id = remaining
        session.add(table)
    elif automatic:
        # Ticket age does not establish that a seated party has left.
        table.active_order_id = None
        seated = session.exec(select(models.Reservation.id).where(
            models.Reservation.tenant_id == table.tenant_id, models.Reservation.table_id == table.id,
            models.Reservation.status == models.ReservationStatus.seated,
        ).limit(1)).first() or session.exec(select(models.GuestQueueEntry.id).where(
            models.GuestQueueEntry.tenant_id == table.tenant_id, models.GuestQueueEntry.seated_table_id == table.id,
            models.GuestQueueEntry.status == models.GuestQueueStatus.seated,
        ).limit(1)).first()
        if not seated:
            table.is_active = False
            table.order_pin = None
        session.add(table)
    else:
        _end_visit(session, table)


_AUTO_SERVE_DELAY = timedelta(minutes=30)


def _due_rounds(tenant_id: int, cutoff: datetime):
    return select(models.Order).where(
        models.Order.tenant_id == tenant_id,
        models.Order.paid_at.is_not(None), models.Order.status == models.OrderStatus.paid,
        models.Order.payment_before_prep.is_(True), models.Order.prep_released_at <= cutoff,
        models.Order.deleted_at.is_(None),
        models.Order.items.any(models.OrderItem.status.in_([models.OrderItemStatus.pending, models.OrderItemStatus.ready])),
    )


def _auto_serve_table(session: Session, table_id: int, tenant_id: int, now: datetime) -> list[int]:
    """Retire only printed, idle tickets. Table then order locks match the POS serve action."""
    if not _always_open(session.get(models.Tenant, tenant_id)):
        return []
    table = session.exec(select(models.Table).where(
        models.Table.id == table_id, models.Table.tenant_id == tenant_id, models.Table.is_active.is_(True),
    ).with_for_update(skip_locked=True)).first()
    if not table:
        return []
    cutoff = now - _AUTO_SERVE_DELAY
    stmt = _due_rounds(tenant_id, cutoff).where(models.Order.table_id == table_id)
    if table.activated_at:
        stmt = stmt.where(models.Order.created_at >= table.activated_at)
    served = []
    for order in session.exec(stmt.order_by(models.Order.id).with_for_update(skip_locked=True)):
        if not _live_round(session, order, table):
            continue
        items = [i for i in order.items if _order_item_is_active(i)]
        if _served_paid_round(order, items) or any(
            i.status == models.OrderItemStatus.preparing
            or (i.status_updated_at and _ensure_aware_utc(i.status_updated_at) > cutoff) for i in items
        ):
            continue
        slips = session.exec(select(models.PrintJob).where(
            models.PrintJob.tenant_id == tenant_id, models.PrintJob.order_id == order.id,
            models.PrintJob.job_type.in_(["kitchen_receipt", "bar_receipt"]),
        )).all()
        if not slips or any(j.status != models.PrintJobStatus.completed or j.held_for_review
                            or not j.completed_at or _ensure_aware_utc(j.completed_at) > cutoff for j in slips):
            continue
        for item in items:
            if item.status != models.OrderItemStatus.delivered:
                item.status = models.OrderItemStatus.delivered
                item.status_updated_at = now
                item.delivered_by_user_id = None
        served.append(order.id)
    if served:
        _finish_served_visit(session, table, automatic=True)
    return served


def _auto_serve_due_tickets(now: datetime | None = None) -> None:
    now = now or datetime.now(timezone.utc)
    with Session(engine) as session:
        if not _always_open(session.get(models.Tenant, MORINAGA_TENANT_ID)):
            return
        due = _due_rounds(MORINAGA_TENANT_ID, now - _AUTO_SERVE_DELAY)
        tables = session.exec(select(models.Table.id).where(
            models.Table.tenant_id == MORINAGA_TENANT_ID, models.Table.is_active.is_(True),
            models.Table.id.in_(due.with_only_columns(models.Order.table_id)),
        )).all()
    for table_id in tables:
        try:
            with Session(engine) as session:
                served = _auto_serve_table(session, table_id, MORINAGA_TENANT_ID, now)
                if not served:
                    continue
                session.commit()
            logger.info("Automatically served printed orders %s at table %s", served, table_id)
            publish_order_update(MORINAGA_TENANT_ID, {
                "type": "items_served", "table_id": table_id, "automatic": True,
            }, table_id=table_id)
        except Exception:
            logger.exception("Automatic service deferred for table %s", table_id)


async def _auto_serve_loop() -> None:
    while True:
        try:
            await asyncio.to_thread(_auto_serve_due_tickets)
        except Exception:
            logger.exception("Automatic ticket cleanup failed; will retry")
        await asyncio.sleep(60)


@app.post("/tables/{table_id}/serve")
def serve_paid_rounds(
    table_id: int, order_ids: list[int],
    current_user: Annotated[models.User, Depends(require_permission(Permission.ORDER_UPDATE_STATUS))],
    session: Session = Depends(get_session),
) -> dict:
    table = session.exec(select(models.Table).where(
        models.Table.id == table_id, models.Table.tenant_id == current_user.tenant_id,
    ).with_for_update()).first()
    if not table or not _always_open(session.get(models.Tenant, table.tenant_id)):
        raise HTTPException(404, "Table not found.")
    # Mark only the tickets the cashier saw, not a concurrent incoming ticket.
    orders = session.exec(select(models.Order).where(
        models.Order.tenant_id == table.tenant_id, models.Order.table_id == table.id,
        models.Order.id.in_(order_ids),
    ).order_by(models.Order.id).with_for_update()).all()
    if not orders or len(orders) != len(set(order_ids)):
        raise HTTPException(409, "Review the current tickets.")
    for order in orders:
        if (not _live_round(session, order, table) or not order.paid_at
                or not order.prep_released_at or order.deleted_at):
            raise HTTPException(409, "Only paid kitchen tickets can be served.")
        for item in order.items:
            if _order_item_is_active(item) and item.status != models.OrderItemStatus.delivered:
                item.status = models.OrderItemStatus.delivered
                item.status_updated_at = datetime.now(timezone.utc)
                item.delivered_by_user_id = current_user.id
    _finish_served_visit(session, table)
    session.commit()
    publish_order_update(current_user.tenant_id, {"type": "items_served", "table_id": table_id}, table_id=table_id)
    return {"served": order_ids}


@app.post("/tables/{table_id}/activate")
@limiter.limit(
    f"{getattr(settings, 'rate_limit_admin_per_minute', 30)}/minute",
    key_func=_rate_limit_key_user,
)
def activate_table(
    request: Request,
    table_id: int,
    current_user: Annotated[models.User, Depends(require_permission(Permission.TABLE_ACTIVATE))],
    session: Session = Depends(get_session),
) -> dict:
    """
    Activate a table for ordering.
    No order is created until the first item is added via the menu.
    """
    table = session.exec(
        select(models.Table).where(
            models.Table.id == table_id,
            models.Table.tenant_id == current_user.tenant_id,
        ).with_for_update()
    ).first()

    if not table:
        raise HTTPException(status_code=404, detail="Table not found")

    # Activate table only; order is created when customer adds first items via POST /menu/.../order
    if not table.is_active:
        _activate_table_for_seated_party(table)
        session.commit()
        session.refresh(table)

    return JSONResponse(content={
        "id": table.id,
        "name": table.name,
        "is_active": True,
        "active_order_id": table.active_order_id,
        "activated_at": table.activated_at.isoformat() if table.activated_at else None,
    })


@app.post("/tables/{table_id}/close")
@limiter.limit(
    f"{getattr(settings, 'rate_limit_admin_per_minute', 30)}/minute",
    key_func=_rate_limit_key_user,
)
def close_table(
    request: Request,
    table_id: int,
    current_user: Annotated[models.User, Depends(require_permission(Permission.TABLE_ACTIVATE))],
    session: Session = Depends(get_session),
    options: models.TableCloseOptions | None = None,
) -> dict:
    """
    Close a table session.
    Deactivates the table. Deletes the active order if it has no items.
    Finishes any seated reservation on this table so floor status matches staff closing the session.
    """
    table = session.exec(
        select(models.Table).where(
            models.Table.id == table_id,
            models.Table.tenant_id == current_user.tenant_id,
        ).with_for_update()
    ).first()

    if not table:
        raise HTTPException(status_code=404, detail="Table not found")
    if _always_open(session.get(models.Tenant, table.tenant_id)):
        raise HTTPException(409, "QR ordering stays open. Mark paid items served instead.")

    current_session_orders = session.exec(
        select(models.Order).where(
            models.Order.tenant_id == current_user.tenant_id,
            models.Order.table_id == table.id,
            models.Order.deleted_at.is_(None),
        ).with_for_update()
    ).all()
    open_order_ids: list[int] = []
    finalized_kitchen_item_count = 0
    closed_at = datetime.now(timezone.utc)

    for order in current_session_orders:
        if not _is_order_in_current_table_session(order, table):
            continue

        all_items = session.exec(
            select(models.OrderItem).where(models.OrderItem.order_id == order.id)
        ).all()
        active_count = sum(1 for it in all_items if _order_item_is_active(it))
        if _awaiting_prep_release(order) and order.hitpay_checkout_started_at and not order.staff_terminal_checkout:
            raise HTTPException(status_code=409, detail="Reconcile the pending online checkout before closing this table.")
        if order.payment_before_prep and any(
            _order_item_is_active(it) and it.status != models.OrderItemStatus.delivered
            for it in all_items
        ) and _order_is_settled(order):
            if not (options and options.confirm_served):
                raise HTTPException(status_code=409, detail="Mark the paid round served before closing this table.")
            if not has_permission(current_user, Permission.ORDER_UPDATE_STATUS):
                raise HTTPException(403, "You do not have permission to mark this order served.")

        # If there is an active order with no active items, delete it so we don't keep empty orders.
        if order.id == table.active_order_id and active_count == 0:
            for it in all_items:
                session.delete(it)
            session.delete(order)
            continue

        if active_count > 0 and not _order_is_settled(order):
            if order.id is not None:
                open_order_ids.append(order.id)

    if open_order_ids:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "table_has_unpaid_orders",
                "message": "Settle all current table tickets before closing the table.",
                "params": {"count": len(open_order_ids)},
                "order_ids": open_order_ids,
            },
        )

    for order in current_session_orders:
        if not _is_order_in_current_table_session(order, table) or not _order_is_settled(order):
            continue

        items = session.exec(
            select(models.OrderItem).where(models.OrderItem.order_id == order.id)
        ).all()
        for item in items:
            if not _order_item_is_active(item):
                continue
            if item.status == models.OrderItemStatus.delivered:
                continue
            item.status = models.OrderItemStatus.delivered
            item.status_updated_at = closed_at
            item.delivered_by_user_id = current_user.id
            session.add(item)
            finalized_kitchen_item_count += 1

    finished_reservation_ids, completed_queue_entry_ids = _end_visit(session, table)

    session.commit()
    session.refresh(table)

    for rid in finished_reservation_ids:
        r = session.get(models.Reservation, rid)
        if r:
            out = _reservation_to_dict(r, session, include_client_tech=True)
            publish_reservation_update(
                current_user.tenant_id, {"type": "reservation_finished", "reservation": out}
            )

    for queue_entry_id in completed_queue_entry_ids:
        queue_entry = session.get(models.GuestQueueEntry, queue_entry_id)
        if queue_entry:
            publish_queue_update(
                current_user.tenant_id,
                {"type": "queue_completed", "queue_entry": _queue_entry_to_dict(queue_entry, session)},
                queue_entry,
            )

    # Notify connected customers via WebSocket that the table has been closed
    publish_order_update(
        tenant_id=current_user.tenant_id,
        order_data={"type": "table_closed", "table_id": table_id},
        table_id=table_id,
    )

    return JSONResponse(content={
        "id": table.id,
        "name": table.name,
        "is_active": False,
        "completed_queue_entries": len(completed_queue_entry_ids),
        "finalized_kitchen_items": finalized_kitchen_item_count,
        "message": "Table closed successfully",
    })


@app.post("/tables/{table_id}/release-empty")
@limiter.limit(
    f"{getattr(settings, 'rate_limit_admin_per_minute', 30)}/minute",
    key_func=_rate_limit_key_user,
)
def release_empty_table(
    request: Request,
    table_id: int,
    current_user: Annotated[models.User, Depends(require_permission(Permission.TABLE_ACTIVATE))],
    session: Session = Depends(get_session),
) -> dict:
    """
    Release an active seated table that never sent a bill.

    This path is intentionally stricter than paid table close. If any current-session
    order has active items, staff must settle the bill through the normal close flow.
    """
    table = session.exec(
        select(models.Table).where(
            models.Table.id == table_id,
            models.Table.tenant_id == current_user.tenant_id,
        ).with_for_update()
    ).first()

    if not table:
        raise HTTPException(status_code=404, detail="Table not found")
    if _always_open(session.get(models.Tenant, table.tenant_id)):
        raise HTTPException(409, "QR ordering stays open. Mark paid items served instead.")

    current_session_orders = session.exec(
        select(models.Order).where(
            models.Order.tenant_id == current_user.tenant_id,
            models.Order.table_id == table.id,
            models.Order.deleted_at.is_(None),
        )
    ).all()
    active_order_ids: list[int] = []

    for order in current_session_orders:
        if not _is_order_in_current_table_session(order, table):
            continue
        if _awaiting_prep_release(order) and order.hitpay_checkout_started_at and not order.staff_terminal_checkout:
            raise HTTPException(409, "Reconcile the pending online checkout before closing this table.")

        all_items = session.exec(
            select(models.OrderItem).where(models.OrderItem.order_id == order.id)
        ).all()
        active_count = sum(1 for it in all_items if _order_item_is_active(it))
        if active_count > 0:
            if order.id is not None:
                active_order_ids.append(order.id)
            continue

        if order.id == table.active_order_id:
            for item in all_items:
                session.delete(item)
            session.delete(order)

    if active_order_ids:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "table_has_active_orders",
                "message": "This table already has sent items. Collect payment before closing it.",
                "params": {"count": len(active_order_ids)},
                "order_ids": active_order_ids,
            },
        )

    table.order_pin = None
    table.is_active = False
    table.active_order_id = None

    seated_at_table = session.exec(
        select(models.Reservation).where(
            models.Reservation.tenant_id == current_user.tenant_id,
            models.Reservation.table_id == table_id,
            models.Reservation.status == models.ReservationStatus.seated,
        )
    ).all()
    finished_reservation_ids: list[int] = []
    for res in seated_at_table:
        _mark_reservation_finished(res)
        session.add(res)
        if res.id is not None:
            finished_reservation_ids.append(res.id)

    seated_queue_entries = session.exec(
        select(models.GuestQueueEntry).where(
            models.GuestQueueEntry.tenant_id == current_user.tenant_id,
            models.GuestQueueEntry.seated_table_id == table_id,
            models.GuestQueueEntry.status == models.GuestQueueStatus.seated,
        )
    ).all()
    completed_queue_entry_ids: list[int] = []
    queue_completed_at = datetime.now(timezone.utc)
    for queue_entry in seated_queue_entries:
        queue_entry.status = models.GuestQueueStatus.completed
        queue_entry.completed_at = queue_completed_at
        queue_entry.updated_at = queue_completed_at
        session.add(queue_entry)
        if queue_entry.id is not None:
            completed_queue_entry_ids.append(queue_entry.id)

    session.commit()
    session.refresh(table)

    for rid in finished_reservation_ids:
        r = session.get(models.Reservation, rid)
        if r:
            out = _reservation_to_dict(r, session, include_client_tech=True)
            publish_reservation_update(
                current_user.tenant_id, {"type": "reservation_finished", "reservation": out}
            )

    for queue_entry_id in completed_queue_entry_ids:
        queue_entry = session.get(models.GuestQueueEntry, queue_entry_id)
        if queue_entry:
            publish_queue_update(
                current_user.tenant_id,
                {"type": "queue_completed", "queue_entry": _queue_entry_to_dict(queue_entry, session)},
                queue_entry,
            )

    publish_order_update(
        tenant_id=current_user.tenant_id,
        order_data={"type": "table_closed", "table_id": table_id},
        table_id=table_id,
    )

    return JSONResponse(content={
        "id": table.id,
        "name": table.name,
        "is_active": False,
        "active_order_id": None,
        "completed_queue_entries": len(completed_queue_entry_ids),
        "finished_reservations": len(finished_reservation_ids),
        "message": "Empty table released successfully",
    })


@app.post("/tables/{table_id}/move-bill")
@limiter.limit(
    f"{getattr(settings, 'rate_limit_admin_per_minute', 30)}/minute",
    key_func=_rate_limit_key_user,
)
def move_table_bill(
    request: Request,
    table_id: int,
    body: models.TableMoveBill,
    current_user: Annotated[models.User, Depends(require_permission(Permission.TABLE_ACTIVATE, Permission.ORDER_READ))],
    session: Session = Depends(get_session),
) -> dict:
    """
    Move the currently open table visit to another ready table.

    This is intentionally conservative: it refuses to merge two active bills so a
    waiter cannot accidentally mix different guests' orders. Use joined-table
    setup before seating for true combined tables.
    """
    tables = session.exec(
        select(models.Table).where(
            models.Table.id.in_([table_id, body.target_table_id]),
            models.Table.tenant_id == current_user.tenant_id,
        ).order_by(models.Table.id).with_for_update()
    ).all()
    table_by_id = {table.id: table for table in tables}
    source, target = table_by_id.get(table_id), table_by_id.get(body.target_table_id)

    if not source:
        raise HTTPException(status_code=404, detail="Source table not found")
    if not target:
        raise HTTPException(status_code=404, detail="Target table not found")
    if source.id == target.id:
        raise HTTPException(status_code=400, detail="Choose a different table to move the bill.")
    if target.is_active or target.active_order_id is not None:
        raise HTTPException(
            status_code=409,
            detail="Target table already has an active session or live bill. Close or move it first.",
        )
    target_seated_reservation = session.exec(
        select(models.Reservation).where(
            models.Reservation.tenant_id == current_user.tenant_id,
            models.Reservation.table_id == target.id,
            models.Reservation.status == models.ReservationStatus.seated,
        )
    ).first()
    target_seated_queue = session.exec(
        select(models.GuestQueueEntry).where(
            models.GuestQueueEntry.tenant_id == current_user.tenant_id,
            models.GuestQueueEntry.seated_table_id == target.id,
            models.GuestQueueEntry.status == models.GuestQueueStatus.seated,
        )
    ).first()
    target_open_order = session.exec(
        select(models.Order).where(
            models.Order.tenant_id == current_user.tenant_id,
            models.Order.table_id == target.id,
            models.Order.deleted_at.is_(None),
            ~models.Order.status.in_([models.OrderStatus.paid, models.OrderStatus.cancelled]),
        )
    ).first()
    if target_seated_reservation or target_seated_queue or target_open_order:
        raise HTTPException(
            status_code=409,
            detail="Target table is occupied, seated, or still has a live ticket. Choose an available table.",
        )

    current_session_orders = session.exec(
        select(models.Order).where(
            models.Order.tenant_id == current_user.tenant_id,
            models.Order.table_id == source.id,
            models.Order.deleted_at.is_(None),
        ).with_for_update()
    ).all()
    orders_to_move = [
        order for order in current_session_orders if _is_order_in_current_table_session(order, source)
    ]
    if any(_awaiting_prep_release(order) and order.status != models.OrderStatus.cancelled for order in orders_to_move):
        raise HTTPException(status_code=409, detail="Finish or cancel the pending payment before moving this table.")

    seated_reservations = session.exec(
        select(models.Reservation).where(
            models.Reservation.tenant_id == current_user.tenant_id,
            models.Reservation.table_id == source.id,
            models.Reservation.status == models.ReservationStatus.seated,
        )
    ).all()

    seated_queue_entries = session.exec(
        select(models.GuestQueueEntry).where(
            models.GuestQueueEntry.tenant_id == current_user.tenant_id,
            models.GuestQueueEntry.seated_table_id == source.id,
            models.GuestQueueEntry.status == models.GuestQueueStatus.seated,
        )
    ).all()

    has_seated_visit = bool(seated_reservations or seated_queue_entries)
    if not source.is_active and not has_seated_visit:
        raise HTTPException(status_code=400, detail="Source table has no active visit to move.")
    if source.active_order_id is not None and not orders_to_move:
        raise HTTPException(status_code=400, detail="No current-session orders found on the source table.")

    moved_order_ids: list[int] = []
    reason = (body.reason or "").strip()
    actor = current_user.full_name or current_user.email or f"user#{current_user.id}"
    move_note = f"[STAFF MOVE] Bill moved from {source.name} to {target.name} by {actor}."
    if reason:
        move_note = f"{move_note} Reason: {reason}"

    for order in orders_to_move:
        order.table_id = target.id
        order.notes = f"{order.notes or ''}\n{move_note}".strip()
        session.add(order)
        if order.id is not None:
            moved_order_ids.append(order.id)

    moved_reservation_ids: list[int] = []
    for reservation in seated_reservations:
        reservation.table_id = target.id
        reservation.updated_at = datetime.now(timezone.utc)
        session.add(reservation)
        if reservation.id is not None:
            moved_reservation_ids.append(reservation.id)

    moved_queue_entry_ids: list[int] = []
    for queue_entry in seated_queue_entries:
        queue_entry.seated_table_id = target.id
        queue_entry.updated_at = datetime.now(timezone.utc)
        session.add(queue_entry)
        if queue_entry.id is not None:
            moved_queue_entry_ids.append(queue_entry.id)

    target.is_active = True
    target.active_order_id = source.active_order_id
    target.activated_at = source.activated_at or datetime.now(timezone.utc)
    target.order_pin = None

    source.is_active = False
    source.active_order_id = None
    source.activated_at = None
    source.order_pin = None

    session.add(source)
    session.add(target)
    session.commit()
    session.refresh(source)
    session.refresh(target)

    publish_order_update(
        tenant_id=current_user.tenant_id,
        order_data={
            "type": "table_bill_moved",
            "from_table_id": source.id,
            "from_table_name": source.name,
            "to_table_id": target.id,
            "to_table_name": target.name,
            "order_ids": moved_order_ids,
        },
        table_id=source.id,
    )
    publish_order_update(
        tenant_id=current_user.tenant_id,
        order_data={
            "type": "table_bill_moved",
            "from_table_id": source.id,
            "from_table_name": source.name,
            "to_table_id": target.id,
            "to_table_name": target.name,
            "order_ids": moved_order_ids,
        },
        table_id=target.id,
    )

    for rid in moved_reservation_ids:
        reservation = session.get(models.Reservation, rid)
        if reservation:
            publish_reservation_update(
                current_user.tenant_id,
                {
                    "type": "reservation_table_moved",
                    "reservation": _reservation_to_dict(reservation, session, include_client_tech=True),
                },
            )

    for qid in moved_queue_entry_ids:
        queue_entry = session.get(models.GuestQueueEntry, qid)
        if queue_entry:
            publish_queue_update(
                current_user.tenant_id,
                {"type": "queue_table_moved", "queue_entry": _queue_entry_to_dict(queue_entry, session)},
                queue_entry,
            )

    return JSONResponse(
        content={
            "status": "moved",
            "from_table_id": source.id,
            "from_table_name": source.name,
            "to_table_id": target.id,
            "to_table_name": target.name,
            "active_order_id": target.active_order_id,
            "moved_order_ids": moved_order_ids,
            "moved_reservation_ids": moved_reservation_ids,
            "moved_queue_entry_ids": moved_queue_entry_ids,
        }
    )


@app.put("/tables/{table_id}/assign-waiter")
@limiter.limit(
    f"{getattr(settings, 'rate_limit_admin_per_minute', 30)}/minute",
    key_func=_rate_limit_key_user,
)
def assign_waiter_to_table(
    request: Request,
    table_id: int,
    body: dict,
    current_user: Annotated[models.User, Depends(require_permission(Permission.TABLE_WRITE))],
    session: Session = Depends(get_session),
) -> dict:
    """Assign a waiter to a specific table. Send waiter_id=null to unassign."""
    table = session.exec(
        select(models.Table).where(
            models.Table.id == table_id,
            models.Table.tenant_id == current_user.tenant_id,
        )
    ).first()
    if not table:
        raise HTTPException(status_code=404, detail="Table not found")

    waiter_id = body.get("waiter_id")
    if waiter_id is not None:
        waiter = session.exec(
            select(models.User).where(
                models.User.id == waiter_id,
                models.User.tenant_id == current_user.tenant_id,
                models.User.role == models.UserRole.waiter,
            )
        ).first()
        if not waiter:
            raise HTTPException(status_code=400, detail="Waiter not found or not a waiter role")
        table.assigned_waiter_id = waiter.id
    else:
        table.assigned_waiter_id = None

    session.add(table)
    session.commit()
    session.refresh(table)

    # Resolve waiter name for response
    waiter_name = None
    if table.assigned_waiter_id:
        w = session.get(models.User, table.assigned_waiter_id)
        waiter_name = w.full_name or w.email if w else None

    return JSONResponse(content={
        "table_id": table.id,
        "assigned_waiter_id": table.assigned_waiter_id,
        "assigned_waiter_name": waiter_name,
    })


@app.get("/tables/{table_id}/staff-menu-token")
def get_staff_menu_token(
    table_id: int,
    current_user: Annotated[models.User, Depends(require_permission(Permission.ORDER_READ))],
    session: Session = Depends(get_session),
) -> dict:
    """Return a short-lived token for opening the public menu for this table without PIN (staff link)."""
    table = session.exec(
        select(models.Table).where(
            models.Table.id == table_id,
            models.Table.tenant_id == current_user.tenant_id,
        )
    ).first()
    if not table:
        raise HTTPException(status_code=404, detail="Table not found")
    token = _sign_staff_menu_token(table.token)
    return {
        "token": token,
        "table_token": table.token,
        "expires_in": STAFF_MENU_TOKEN_EXPIRY,
    }


# ============ INTERNAL VALIDATION (for ws-bridge) ============


class InternalPublicQueueTokenValidation(_BaseModel):
    token: str = Field(min_length=16, max_length=64)


@app.post("/internal/validate-public-queue")
@public_menu_ip_limit()
def validate_public_queue_token_for_bridge(
    request: Request,
    response: Response,
    body: InternalPublicQueueTokenValidation,
    session: Session = Depends(get_session),
) -> dict:
    """Validate a queue capability for the WebSocket bridge without returning guest PII."""

    queue_entry = session.exec(
        select(models.GuestQueueEntry).where(
            models.GuestQueueEntry.public_token == body.token
        )
    ).first()
    if not queue_entry:
        raise HTTPException(status_code=404, detail="Queue entry not found")
    return {
        "queue_entry_id": queue_entry.id,
        "fingerprint": public_queue_token_fingerprint(body.token),
        "valid": True,
    }

@app.get("/internal/validate-table/{table_token}")
@public_menu_ip_limit()
def validate_table_token(
    request: Request,
    response: Response,
    table_token: str,
    session: Session = Depends(get_session),
) -> dict:
    """Internal endpoint for ws-bridge to validate table tokens."""
    table = session.exec(select(models.Table).where(models.Table.token == table_token)).first()
    
    if not table:
        raise HTTPException(status_code=404, detail="Table not found")
    
    return {
        "table_id": table.id,
        "tenant_id": table.tenant_id,
        "valid": True
    }


# ============ PUBLIC MENU ============


def _available_on(product: models.Product | models.TenantProduct, day: date) -> bool:
    return (
        (product.available_from is None or product.available_from <= day)
        and (product.available_until is None or product.available_until >= day)
    )


def _catalog_item_available(
    item: models.TenantProduct, day: date, hidden_ids: set[int], hidden_names: set[str]
) -> bool:
    # Some older catalog entries share only a name with the staff-managed product.
    return (
        item.is_active and _available_on(item, day)
        and item.product_id not in hidden_ids
        and (item.name or "").strip().casefold() not in hidden_names
    )


@app.get("/menu/{table_token}")
@limiter.limit(f"{max(settings.rate_limit_global_per_minute, settings.rate_limit_public_menu_per_minute)}/minute")
@limiter.limit(
    f"{settings.rate_limit_public_menu_per_minute}/minute", key_func=table_menu_key,
)
def get_menu(
    request: Request,
    table_token: str,
    staff_access: str | None = Query(None, description="Staff link token: when valid, PIN is not required"),
    qr_access: str | None = Query(None, description="Signed bearer credential embedded in the printed table QR"),
    lang: str = Depends(_get_requested_language),
    session: Session = Depends(get_session),
) -> dict:
    """Public endpoint - get menu for a table by its token."""
    valid_staff_access = bool(staff_access and _verify_staff_menu_token(table_token, staff_access))
    if staff_access and not valid_staff_access:
        logger.warning("Menu staff_access token invalid or expired for table_token=%s", table_token[:8] + "...")
    if qr_access and not _verify_public_table_qr_access(table_token, qr_access):
        logger.warning("Menu qr_access token invalid for table_token=%s", table_token[:8] + "...")
    # Use raw SQL to avoid SQLAlchemy model issues
    from sqlalchemy import text

    try:
        result = session.execute(
            text("""
            SELECT id, tenant_id, name, token, is_active, order_pin, active_order_id, activated_at
            FROM "table"
            WHERE token = :token
        """),
            {"token": table_token},
        )
        table_row = result.fetchone()
        logger.debug("get_menu table query token=%s row=%s", table_token[:8] + "...", table_row)
    except Exception as e:
        logger.exception("get_menu table query failed: %s", e)
        raise HTTPException(
            status_code=500,
            detail=api_error_payload("database_error", lang),
        )

    if not table_row:
        logger.debug("get_menu: no table for token prefix=%s", table_token[:8] + "...")
        raise HTTPException(status_code=404, detail=api_error_payload("table_not_found", lang))

    # Create a simple object with the needed attributes
    class TableData:
        def __init__(
            self,
            id,
            tenant_id,
            name,
            token,
            is_active,
            order_pin,
            active_order_id,
            activated_at,
        ):
            self.id = id
            self.tenant_id = tenant_id
            self.name = name
            self.token = token
            self.is_active = is_active or False
            self.order_pin = order_pin
            self.active_order_id = active_order_id
            self.activated_at = activated_at

    table = TableData(
        table_row[0],
        table_row[1],
        table_row[2],
        table_row[3],
        table_row[4],
        table_row[5],
        table_row[6],
        table_row[7],
    )

    tenant = session.get(models.Tenant, table.tenant_id)
    always_open = _always_open(tenant)
    if not always_open and _table_public_session_is_stale(table) and not valid_staff_access:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "TABLE_SESSION_STALE",
                "message": (
                    "This table visit has been open for more than 24 hours. "
                    "Please ask staff to close and reset the table before ordering."
                ),
                "table_name": table.name,
            },
        )

    if not table.is_active and not always_open:
        raise HTTPException(
            status_code=403,
            detail={
                "code": "TABLE_CLOSED",
                "message": get_message("table_currently_closed", lang),
                "table_name": table.name,
                "tenant_name": tenant.name if tenant else None,
                "tenant_logo": tenant.logo_filename if tenant else None,
                "tenant_header_background_filename": tenant.header_background_filename if tenant else None,
                "tenant_id": table.tenant_id,
                "tenant_public_background_color": tenant.public_background_color if tenant else None,
            },
        )

    # Get products from TenantProduct (new catalog system) and Product (legacy)
    tenant_products = session.exec(
        select(models.TenantProduct).where(
            models.TenantProduct.tenant_id == table.tenant_id,
            models.TenantProduct.is_active == True,
        )
    ).all()

    legacy_products = session.exec(
        select(models.Product).where(models.Product.tenant_id == table.tenant_id)
    ).all()

    # Customer-facing: only show products available today (within available_from..available_until)
    today = datetime.now(_tenant_timezone(tenant)).date()
    hidden = [p for p in legacy_products if not _available_on(p, today)]
    hidden_ids = {p.id for p in hidden}
    hidden_names = {p.name.strip().casefold() for p in hidden if p.name}
    tenant_products = [
        tp for tp in tenant_products
        if _catalog_item_available(tp, today, hidden_ids, hidden_names)
    ]
    legacy_products = [p for p in legacy_products if p.id not in hidden_ids]

    # Load product questions for all effective product IDs (for customization e.g. doneness, spice level)
    effective_product_ids = [tp.product_id for tp in tenant_products if tp.product_id is not None]
    effective_product_ids.extend(lp.id for lp in legacy_products)
    questions_by_product: dict[int, list[dict]] = {}
    if effective_product_ids:
        product_questions = session.exec(
            select(models.ProductQuestion).where(
                models.ProductQuestion.tenant_id == table.tenant_id,
                models.ProductQuestion.product_id.in_(effective_product_ids),
            ).order_by(models.ProductQuestion.sort_order, models.ProductQuestion.id)
        ).all()
        for q in product_questions:
            if always_open and q.type == models.ProductQuestionType.text:
                continue
            questions_by_product.setdefault(q.product_id, []).append({
                "id": q.id,
                "type": q.type.value if hasattr(q.type, "value") else str(q.type),
                "label": q.label,
                "options": q.options,
                "required": q.required,
                "multi": (
                    choice_options_is_multi(q.options)
                    if q.type == models.ProductQuestionType.choice
                    else False
                ),
            })

    # Combine products from both sources
    products_list = []
    price_time = datetime.now(timezone.utc)
    lunch_only = lunch_menu_active(tenant, price_time)
    stir_fry = lunch_only and tenant.lunch_stir_fry_day == singapore_day(price_time)

    # Add TenantProducts (from catalog)
    for tp in tenant_products:
        # Get image from provider product if available, otherwise use tenant product image
        image_filename = tp.image_filename
        provider_product = None
        catalog_item = None

        # Get catalog item for description
        catalog_item = session.exec(
            select(models.ProductCatalog).where(
                models.ProductCatalog.id == tp.catalog_id
            )
        ).first()

        section = catalog_item.category if catalog_item else None
        if lunch_only:
            section = lunch_category(section, tp.name, stir_fry=stir_fry)
            if not section:
                continue

        # Get provider product for detailed wine info
        if tp.provider_product_id:
            provider_product = session.exec(
                select(models.ProviderProduct).where(
                    models.ProviderProduct.id == tp.provider_product_id
                )
            ).first()
            if provider_product and provider_product.image_filename:
                provider = session.exec(
                    select(models.Provider).where(
                        models.Provider.id == provider_product.provider_id
                    )
                ).first()
                if provider:
                    # Construct path to provider image
                    image_filename = f"providers/{provider.token}/products/{provider_product.image_filename}"

        # Build product data with detailed wine information
        product_data = {
            "id": tp.id,
            "name": tp.name or "",
            "price_cents": tp.price_cents,
            "image_filename": image_filename,
            "tenant_id": tp.tenant_id,
            "ingredients": tp.ingredients,
            "_source": "tenant_product",  # Indicate this is from TenantProduct table
        }
        scheduled_price = lunch_menu_price(tenant, catalog_item, tp.price_cents, price_time)
        if scheduled_price:
            product_data.update(scheduled_price.presentation())
            product_data["price_cents"] = scheduled_price.effective_cents

        # Get the actual product record to check for customized description
        if tp.product_id:
            custom_product = session.get(models.Product, tp.product_id)
            if custom_product and custom_product.description:
                product_data["description"] = custom_product.description

        # Add translations for tenant product
        if lang != "en":  # Only add if different from default
            display_name = TranslationService.get_translated_field(
                session,
                table.tenant_id,
                "tenant_product",
                tp.id,
                "name",
                lang,
                tp.name or "",
            )
            if display_name != (tp.name or ""):
                product_data["display_name"] = display_name

            if tp.ingredients:
                display_ingredients = TranslationService.get_translated_field(
                    session,
                    table.tenant_id,
                    "tenant_product",
                    tp.id,
                    "ingredients",
                    lang,
                    tp.ingredients,
                )
                if display_ingredients != tp.ingredients:
                    product_data["display_ingredients"] = display_ingredients

        # Add catalog category, subcategory and description
        # Use codes for internationalization
        if catalog_item:
            if section:
                from .category_codes import get_category_code

                product_data["category"] = section
                product_data["category_code"] = get_category_code(section)
            if catalog_item.subcategory:
                product_data["subcategory"] = catalog_item.subcategory
            if catalog_item.description and not product_data.get("description"):
                product_data["description"] = catalog_item.description

                # Add translated description if available
                if lang != "en":
                    display_description = TranslationService.get_translated_field(
                        session,
                        table.tenant_id,
                        "product_catalog",
                        catalog_item.id,
                        "description",
                        lang,
                        catalog_item.description,
                    )
                    if display_description != catalog_item.description:
                        product_data["display_description"] = display_description

        # Extract wine type - use API category ID first, but check description for conflicts
        wine_type = None
        description_wine_type = None

        # Get description text first to check for conflicts
        description_text = ""
        if provider_product and provider_product.detailed_description:
            description_text = provider_product.detailed_description.lower()
        elif catalog_item and catalog_item.description:
            description_text = catalog_item.description.lower()

        # Extract wine type from description
        if description_text:
            if "vino blanco" in description_text:
                description_wine_type = "White Wine"
            elif "vino tinto" in description_text:
                description_wine_type = "Red Wine"
            elif "espumoso" in description_text or "cava" in description_text:
                description_wine_type = "Sparkling Wine"
            elif "rosado" in description_text or "rosé" in description_text:
                description_wine_type = "Rosé Wine"

        # First, use the category ID from provider product (direct from API)
        category_wine_type = None
        if provider_product and provider_product.wine_category_id:
            from app.seeds.wine_import import get_category_name

            category_wine_type = get_category_name(
                provider_product.wine_category_id, None
            )
            # If we got a valid wine type, use it
            if category_wine_type and category_wine_type == "Wine":
                category_wine_type = None

        # If description explicitly contradicts category, trust description (more reliable)
        if description_wine_type and category_wine_type:
            if description_wine_type != category_wine_type:
                # Description contradicts category - trust description
                wine_type = description_wine_type
            else:
                # They match - use category (from API)
                wine_type = category_wine_type
        elif description_wine_type:
            # Only description available
            wine_type = description_wine_type
        elif category_wine_type:
            # Only category available
            wine_type = category_wine_type

        # If still no wine type, try subcategory as last resort
        if not wine_type and catalog_item and catalog_item.subcategory:
            # Subcategory format: "Red Wine - D.O. Empordà - Wine by Glass"
            # Extract first part before first " - "
            subcategory_parts = catalog_item.subcategory.split(" - ")
            first_part = subcategory_parts[0].strip()
            # Check if it's a known wine type
            wine_types = [
                "Red Wine",
                "White Wine",
                "Sparkling Wine",
                "Rosé Wine",
                "Sweet Wine",
                "Fortified Wine",
            ]
            if first_part in wine_types:
                wine_type = first_part
            # Also check for translated wine terms
            elif "Red" in first_part or "Tinto" in first_part or "Tintos" in first_part:
                wine_type = "Red Wine"
            elif (
                "White" in first_part
                or "Blanco" in first_part
                or "Blancos" in first_part
            ):
                wine_type = "White Wine"
            elif (
                "Sparkling" in first_part
                or "Espumoso" in first_part
                or "Cava" in first_part
            ):
                wine_type = "Sparkling Wine"
            elif "Rosé" in first_part or "Rosado" in first_part:
                wine_type = "Rosé Wine"

        # Now build subcategory_codes AFTER wine_type is determined
        # This ensures wine_type takes precedence over subcategory string
        subcategory_codes = []

        # First, extract all non-wine-type codes from subcategory (e.g., WINE_BY_GLASS)
        if catalog_item and catalog_item.subcategory:
            from .category_codes import (
                get_all_subcategory_codes,
                extract_wine_type_code,
            )

            all_codes = get_all_subcategory_codes(catalog_item.subcategory)
            # Remove wine type codes - we'll add the correct one based on wine_type
            wine_type_codes = [
                "WINE_RED",
                "WINE_WHITE",
                "WINE_SPARKLING",
                "WINE_ROSE",
                "WINE_SWEET",
                "WINE_FORTIFIED",
            ]
            for code in all_codes:
                if code not in wine_type_codes:
                    subcategory_codes.append(code)

        # Add the correct wine type code based on determined wine_type
        if wine_type:
            product_data["wine_type"] = wine_type
            from .category_codes import extract_wine_type_code

            wine_type_code = extract_wine_type_code(wine_type)
            if wine_type_code and wine_type_code not in subcategory_codes:
                subcategory_codes.append(wine_type_code)

        # Set subcategory_codes if we have any
        if subcategory_codes:
            product_data["subcategory_codes"] = subcategory_codes

        # Product customization questions (e.g. doneness, spice level)
        if tp.product_id is not None:
            product_data["questions"] = questions_by_product.get(tp.product_id, [])
            if scheduled_price:
                product_data["questions"] = scheduled_price.questions(product_data["questions"])
        else:
            product_data["questions"] = []

        # Add detailed wine information from provider product
        if provider_product:
            if provider_product.detailed_description:
                product_data["detailed_description"] = (
                    provider_product.detailed_description
                )
            if provider_product.country:
                product_data["country"] = provider_product.country
            if provider_product.region:
                product_data["region"] = provider_product.region
            if provider_product.wine_style:
                product_data["wine_style"] = provider_product.wine_style
            if provider_product.vintage:
                product_data["vintage"] = provider_product.vintage
            if provider_product.winery:
                product_data["winery"] = provider_product.winery
            if provider_product.grape_variety:
                product_data["grape_variety"] = provider_product.grape_variety
            if provider_product.aromas:
                product_data["aromas"] = provider_product.aromas
            if provider_product.elaboration:
                product_data["elaboration"] = provider_product.elaboration

        products_list.append(product_data)

    # Add legacy Products
    for lp in legacy_products:
        section = lunch_category(lp.category, lp.name, stir_fry=stir_fry) if lunch_only else lp.category
        if lunch_only and not section:
            continue
        product_data = {
            "id": lp.id,
            "name": lp.name,
            "price_cents": lp.price_cents,
            "description": lp.description,
            "image_filename": lp.image_filename,
            "tenant_id": lp.tenant_id,
            "ingredients": lp.ingredients,
            "category": section,
            "subcategory": lp.subcategory,
            "_source": "product",
        }
        scheduled_price = lunch_menu_price(tenant, lp, lp.price_cents, price_time)
        if scheduled_price:
            product_data.update(scheduled_price.presentation())
            product_data["price_cents"] = scheduled_price.effective_cents

        # Add translations for legacy product
        if lang != "en":
            display_name = TranslationService.get_translated_field(
                session, table.tenant_id, "product", lp.id, "name", lang, lp.name or ""
            )
            if display_name != (lp.name or ""):
                product_data["display_name"] = display_name

            if lp.ingredients:
                display_ingredients = TranslationService.get_translated_field(
                    session,
                    table.tenant_id,
                    "product",
                    lp.id,
                    "ingredients",
                    lang,
                    lp.ingredients,
                )
                if display_ingredients != lp.ingredients:
                    product_data["display_ingredients"] = display_ingredients

        # Add category and subcategory if they exist
        if section:
            from .category_codes import get_category_code

            product_data["category_code"] = get_category_code(section)

        if lp.subcategory:
            product_data["subcategory"] = lp.subcategory
            from .category_codes import get_all_subcategory_codes

            subcategory_codes = get_all_subcategory_codes(lp.subcategory)
            if subcategory_codes:
                product_data["subcategory_codes"] = subcategory_codes

        # Product customization questions
        product_data["questions"] = questions_by_product.get(lp.id, [])
        if scheduled_price:
            product_data["questions"] = scheduled_price.questions(product_data["questions"])

        products_list.append(product_data)

    sort_menu_drinks(products_list, table.tenant_id)
    # Build tenant response data
    table_session_started_at = None if always_open else table.activated_at
    if table_session_started_at and table_session_started_at.tzinfo is None:
        table_session_started_at = table_session_started_at.replace(tzinfo=timezone.utc)

    menu_default_tax = (
        session.get(models.Tax, tenant.default_tax_id)
        if tenant and tenant.default_tax_id
        else None
    )

    tenant_data = {
        "table_name": table.name,
        "table_id": table.id,
        "tenant_id": table.tenant_id,  # For WebSocket connection
        "tenant_name": tenant.name if tenant else "Unknown",
        "tenant_logo": tenant.logo_filename if tenant else None,
        "tenant_header_background_filename": tenant.header_background_filename if tenant else None,
        "tenant_description": tenant.description if tenant else None,
        "tenant_phone": tenant.phone if tenant else None,
        "tenant_whatsapp": tenant.whatsapp if tenant else None,
        "tenant_address": tenant.address if tenant else None,
        "tenant_website": tenant.website if tenant else None,
        "tenant_currency_code": (
            _menu_cc := normalize_tenant_currency_fields(
                tenant.currency_code if tenant else None,
                tenant.currency if tenant else None,
            )
        )[0],
        "tenant_currency": _menu_cc[1],
        "tenant_hitpay_configured": bool(_tenant_hitpay_api_key(tenant)) and (
            not _paid_first_enabled(tenant) or bool(_tenant_hitpay_webhook_salt(tenant))
        ),
        "tenant_customer_online_payment_enabled": bool(
            tenant.customer_online_payment_enabled
        ) if tenant else False,
        "tenant_immediate_payment_required": tenant.immediate_payment_required
        if tenant
        else False,
        "tenant_payment_before_prep": _paid_first_enabled(tenant),
        "tenant_location_check_enabled": bool(tenant and tenant.location_check_enabled),
        "tenant_service_charge_percent": int(tenant.service_charge_percent or 0)
        if tenant
        else 0,
        "tenant_prices_include_tax": bool(tenant.prices_include_tax) if tenant else True,
        "tenant_default_tax_rate_percent": int(menu_default_tax.rate_percent)
        if menu_default_tax
        else 0,
        "tenant_public_background_color": tenant.public_background_color if tenant else None,
        "table_is_active": always_open or table.is_active,
        "always_open": always_open,
        "table_requires_pin": False,
        "active_order_id": None if always_open else table.active_order_id,
        "table_session_started_at": (
            table_session_started_at.isoformat() if table_session_started_at else None
        ),
        "products": products_list,
    }

    # Add translations for tenant fields if requested language differs from default
    if tenant and lang != "en":
        # Translate tenant name
        display_name = TranslationService.get_translated_field(
            session, tenant.id, "tenant", tenant.id, "name", lang, tenant.name or ""
        )
        if display_name != (tenant.name or ""):
            tenant_data["display_tenant_name"] = display_name

        # Translate tenant description
        if tenant.description:
            display_description = TranslationService.get_translated_field(
                session,
                tenant.id,
                "tenant",
                tenant.id,
                "description",
                lang,
                tenant.description,
            )
            if display_description != tenant.description:
                tenant_data["display_tenant_description"] = display_description

        # Translate tenant address
        if tenant.address:
            display_address = TranslationService.get_translated_field(
                session, tenant.id, "tenant", tenant.id, "address", lang, tenant.address
            )
            if display_address != tenant.address:
                tenant_data["display_tenant_address"] = display_address

    return JSONResponse(content=tenant_data, headers={"Cache-Control": "no-store"})


@app.get("/menu/{table_token}/order")
# This URL is shared by every phone at the table. Bound both individual
# polling and aggregate traffic, even if a client rotates its session ID.
@limiter.limit(f"{max(settings.rate_limit_global_per_minute, settings.rate_limit_public_menu_per_minute)}/minute")
@limiter.limit(
    f"{settings.rate_limit_public_menu_per_minute}/minute", key_func=current_order_reader_key,
)
def get_current_order(
    request: Request,
    table_token: str,
    session_id: str | None = Query(None, description="Session identifier for order isolation"),
    staff_access: str | None = Query(None),
    qr_access: str | None = Query(None),
    session: Session = Depends(get_session),
) -> dict:
    """Get the current order. Permanent QR tables return only this guest's draft.

    Order reads are limited per guest and IP, with a shared cap per table and IP.
    """
    table = session.exec(
        select(models.Table).where(models.Table.token == table_token)
    ).first()

    if not table:
        raise HTTPException(status_code=404, detail="Table not found")

    always_open = _always_open(session.get(models.Tenant, table.tenant_id))
    if always_open and not _has_valid_table_access(table_token, staff_access=staff_access, qr_access=qr_access):
        raise HTTPException(403, "Scan your table QR to view your order.")
    if not always_open and _table_public_session_is_stale(table) and not (
        staff_access and _verify_staff_menu_token(table_token, staff_access)
    ):
        raise HTTPException(
            status_code=409,
            detail={
                "code": "TABLE_SESSION_STALE",
                "message": "Please ask staff to close and reset this table before ordering.",
            },
        )

    active_order = _guest_draft(session, table, session_id) if always_open else None
    if always_open and not active_order:
        return JSONResponse(content={"order": None})

    # Prefer the table's shared active order (created when staff activates the table).
    # This is the canonical order for the PIN-based shared-order model.
    if not always_open and table.active_order_id:
        shared_order = session.get(models.Order, table.active_order_id)
        if (
            shared_order
            and shared_order.status
            not in (models.OrderStatus.paid, models.OrderStatus.cancelled)
            and "[PAID:" not in (shared_order.notes or "")
        ):
            active_order = shared_order

    # Fallback: search by session_id or any open order (not paid/cancelled; backward
    # compatibility for tables activated before the shared-order model was introduced).
    if not active_order:
        _not_closed = ~models.Order.status.in_(
            [models.OrderStatus.paid, models.OrderStatus.cancelled]
        )
        if session_id:
            potential_orders = session.exec(
                select(models.Order).where(
                    models.Order.table_id == table.id,
                    models.Order.session_id == session_id,
                    models.Order.deleted_at.is_(None),
                    _not_closed,
                ).order_by(models.Order.created_at.desc())
            ).all()
        else:
            potential_orders = session.exec(
                select(models.Order).where(
                    models.Order.table_id == table.id,
                    models.Order.deleted_at.is_(None),
                    _not_closed,
                ).order_by(models.Order.created_at.desc())
            ).all()

        for order in potential_orders:
            if not _order_is_settled(order) and (
                not order.payment_before_prep or _is_order_in_current_table_session(order, table)
            ):
                active_order = order
                break

    # Table shared order: when no order matched session_id, use table's active order so customer sees current order
    if not active_order and table.active_order_id:
        active_order = session.get(models.Order, table.active_order_id)
        if active_order and active_order.status in (
            models.OrderStatus.paid,
            models.OrderStatus.cancelled,
        ):
            active_order = None
        if active_order and "[PAID:" in (active_order.notes or ""):
            active_order = None

    if not active_order:
        return JSONResponse(content={"order": None})

    # Get order items (exclude removed items for customer view)
    # Order by ID descending so newest items appear first (for customer view)
    items = session.exec(
        select(models.OrderItem).where(
            models.OrderItem.order_id == active_order.id,
            models.OrderItem.removed_by_customer == False
        ).order_by(models.OrderItem.id.desc())
    ).all()
    
    items = [item for item in items if _order_item_is_active(item)]
    # Compute order status from items
    all_items = session.exec(select(models.OrderItem).where(models.OrderItem.order_id == active_order.id)).all()
    computed_status = compute_order_status_from_items(all_items)
    tenant = session.get(models.Tenant, table.tenant_id)
    totals = calculate_order_totals(items, tenant=tenant, order=active_order) if tenant else None

    payload = {
        "order": {
            "id": active_order.id,
            "status": computed_status.value,
            "payment_before_prep": active_order.payment_before_prep,
            "revision": _draft_revision(active_order) if always_open else None,
            "counter_payment_requested": _counter_payment_requested(active_order),
            "online_checkout_started": bool(active_order.hitpay_checkout_started_at and not active_order.staff_terminal_checkout),
            "can_edit_checkout": _can_edit_guest_checkout(active_order, table, session_id, staff_access),
            "staff_terminal_checkout": active_order.staff_terminal_checkout,
            "notes": active_order.notes,
            "session_id": active_order.session_id,
            "customer_name": active_order.customer_name,
            "created_at": active_order.created_at.isoformat(),
            "items": [
                {
                    "id": item.id,
                    "product_id": item.product_id,
                    "product_name": item.product_name,
                    "quantity": item.quantity,
                    "price_cents": item.price_cents,
                    "notes": item.notes,
                    "customization_answers": getattr(item, "customization_answers", None) or None,
                    "customization_summary": getattr(item, "customization_summary", None) or None,
                    "line_modifiers": getattr(item, "line_modifiers", None) or None,
                    "line_modifiers_summary": getattr(item, "line_modifiers_summary", None) or None,
                    "status": item.status.value if hasattr(item.status, "value") else str(item.status),
                    "tax_rate_percent": getattr(item, "tax_rate_percent", None),
                    "tax_amount_cents": getattr(item, "tax_amount_cents", None),
                }
                for item in items
            ],
            **(totals.as_dict() if totals else {
                "subtotal_cents": sum(item.price_cents * item.quantity for item in items),
                "service_charge_percent": 0,
                "service_charge_cents": 0,
                "tax_cents": 0,
                "tip_amount_cents": 0,
                "total_cents": sum(item.price_cents * item.quantity for item in items),
            }),
        }
    }
    return JSONResponse(content=payload)


@app.get("/menu/{table_token}/order-history")
@limiter.limit(
    f"{getattr(settings, 'rate_limit_public_menu_per_minute', 30)}/minute"
)
def get_table_order_history(
    request: Request,
    table_token: str,
    limit: int = Query(10, ge=1, le=50),
    session: Session = Depends(get_session),
) -> list[dict]:
    """Public endpoint retained for old clients, but previous diners' history is never exposed."""
    table = session.exec(
        select(models.Table)
        .where(models.Table.token == table_token)
        .with_for_update()
    ).first()
    if not table:
        raise HTTPException(status_code=404, detail="Table not found")

    return JSONResponse(content=[])


def haversine_distance(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Calculate the distance in meters between two GPS coordinates using Haversine formula."""
    import math
    R = 6371000  # Earth's radius in meters
    
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    delta_phi = math.radians(lat2 - lat1)
    delta_lambda = math.radians(lon2 - lon1)
    
    a = math.sin(delta_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(delta_lambda / 2) ** 2
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    
    return R * c


def _get_effective_tax(
    session: Session,
    tenant_id: int,
    product_tax_id: int | None,
    as_of: date | None = None,
) -> models.Tax | None:
    """
    Resolve the tax to apply for a product: product override or tenant default, valid at as_of date.
    Returns the Tax row or None (meaning 0% / exempt).
    """
    as_of = as_of or date.today()
    tax_id = product_tax_id
    if not tax_id:
        tenant = session.get(models.Tenant, tenant_id)
        if tenant and getattr(tenant, "default_tax_id", None):
            tax_id = tenant.default_tax_id
    if not tax_id:
        return None
    tax = session.get(models.Tax, tax_id)
    if not tax or tax.tenant_id != tenant_id:
        return None
    if tax.valid_from and as_of < tax.valid_from:
        return None
    if tax.valid_to is not None and as_of > tax.valid_to:
        return None
    return tax


def _price_cents_from_tenant_product_row(
    session: Session, tp: models.TenantProduct
) -> int | None:
    """Resolve selling price when tenant_product.price_cents is missing (legacy NULL rows)."""
    if tp.price_cents is not None:
        return tp.price_cents
    if tp.provider_product_id:
        pp = session.get(models.ProviderProduct, tp.provider_product_id)
        if pp is not None and pp.price_cents is not None:
            return pp.price_cents
    if tp.product_id:
        p = session.get(models.Product, tp.product_id)
        if p is not None and p.price_cents is not None:
            return p.price_cents
    return None


def _finalize_menu_order_line_price_cents(
    session: Session,
    *,
    tenant_id: int,
    request_product_id: int,
    effective_product_id: int,
    line_tenant_product: models.TenantProduct | None,
    price_cents: int | None,
    product_name: str | None,
) -> int:
    """Ensure order lines never insert NULL price_cents (DB NOT NULL on orderitem)."""
    if price_cents is not None:
        return price_cents
    if line_tenant_product is not None:
        resolved = _price_cents_from_tenant_product_row(session, line_tenant_product)
        if resolved is not None:
            return resolved
    p = session.get(models.Product, effective_product_id)
    if p is not None and p.price_cents is not None:
        return p.price_cents
    tp_by_request = session.exec(
        select(models.TenantProduct).where(
            models.TenantProduct.id == request_product_id,
            models.TenantProduct.tenant_id == tenant_id,
        )
    ).first()
    if tp_by_request is not None:
        resolved = _price_cents_from_tenant_product_row(session, tp_by_request)
        if resolved is not None:
            return resolved
    tp_linked = session.exec(
        select(models.TenantProduct).where(
            models.TenantProduct.tenant_id == tenant_id,
            models.TenantProduct.product_id == effective_product_id,
            models.TenantProduct.is_active == True,
        )
    ).first()
    if tp_linked is not None:
        resolved = _price_cents_from_tenant_product_row(session, tp_linked)
        if resolved is not None:
            return resolved
    raise HTTPException(
        status_code=400,
        detail=(
            f"Cannot add «{product_name or 'item'}»: no selling price is set. "
            "Set a price on the menu or product, or link a supplier price."
        ),
    )


@event.listens_for(Session, "before_flush")
def _tenantproduct_price_cents_guard(
    session: Session, flush_context: object, instances: object | None
) -> None:
    """Never persist tenantproduct.price_cents = NULL (column is NOT NULL). Coalesce from provider/product."""
    for obj in session.new.union(session.dirty):
        if not isinstance(obj, models.TenantProduct):
            continue
        if obj.price_cents is not None:
            continue
        resolved = _price_cents_from_tenant_product_row(session, obj)
        if resolved is not None:
            obj.price_cents = resolved
            continue
        raise InvalidRequestError(
            "tenantproduct.price_cents cannot be NULL; set a menu price or link a supplier/product price."
        )


def _tax_amount_cents_inclusive(price_cents: int, quantity: int, rate_percent: int) -> int:
    """Tax amount from tax-inclusive price. rate_percent e.g. 10, 21, 0."""
    if rate_percent <= 0:
        return 0
    total_incl = price_cents * quantity
    return round(total_incl * rate_percent / (100 + rate_percent))


def _tax_amount_cents_exclusive(price_cents: int, quantity: int, rate_percent: int) -> int:
    """Tax added after the advertised menu price."""
    return percentage_cents(price_cents * quantity, rate_percent)


# Public draft mutations use function-scoped sessions: release the connection
# before background link cleanup opens its own session, even after post-commit reads.
@app.post("/menu/{table_token}/order")
@limiter.limit(f"{max(settings.rate_limit_global_per_minute, settings.rate_limit_public_menu_per_minute)}/minute")
@limiter.limit(
    f"{settings.rate_limit_public_menu_per_minute}/minute", key_func=table_menu_key,
)
def create_order(
    background_tasks: BackgroundTasks,
    table_token: str,
    order_data: models.OrderCreate,
    request: Request,
    session: Session = Depends(get_session, scope="function"),
) -> dict:
    """Public endpoint - add items to the table's shared order."""
    return _create_table_order(table_token, order_data, session, from_staff_pos=False, background_tasks=background_tasks)


def _create_table_order(
    table_token: str, order_data: models.OrderCreate, session: Session, *, from_staff_pos: bool,
    separate_sale: tuple[models.SeparateStaffCheckout, models.User] | None = None,
    dinner_round: tuple[models.StaffDinnerRound, models.User] | None = None,
    background_tasks: BackgroundTasks | None = None,
) -> dict:
    table = session.exec(
        select(models.Table).where(models.Table.token == table_token).with_for_update()
        .execution_options(populate_existing=True)
    ).first()

    if not table:
        raise HTTPException(status_code=404, detail="Table not found")

    if not _has_valid_table_access(
        table_token,
        staff_access=order_data.staff_access,
        qr_access=order_data.qr_access,
    ):
        raise HTTPException(
            status_code=403,
            detail={
                "code": "TABLE_ACCESS_REQUIRED",
                "message": "Scan the printed table QR again before placing an order.",
            },
        )

    tenant = session.get(models.Tenant, table.tenant_id)
    always_open = _always_open(tenant)
    if not always_open and _table_public_session_is_stale(table) and not (
        order_data.staff_access and _verify_staff_menu_token(table_token, order_data.staff_access)
    ):
        raise HTTPException(
            status_code=409,
            detail={
                "code": "TABLE_SESSION_STALE",
                "message": "Please ask staff to close and reset this table before ordering.",
            },
        )

    if not order_data.items:
        raise HTTPException(status_code=400, detail="Order must have at least one item")

    if not tenant:
        raise HTTPException(status_code=404, detail="Restaurant not found")
    paid_first = _paid_first_enabled(tenant)
    requires_hitpay = paid_first and not from_staff_pos
    held_order = None
    if dinner_round:
        submission, staff = dinner_round
        if not from_staff_pos or not always_open or staff.tenant_id != tenant.id:
            raise HTTPException(403, "Dinner holds are not available for this restaurant.")
        round_key = str(submission.round_id)
        round_digest = hashlib.sha256(f"{staff.id}:{submission.model_dump_json()}".encode()).hexdigest()
        # The table lock serializes new bills. Lock the bill too, against final payment.
        candidates = session.exec(select(models.Order).where(
            models.Order.table_id == table.id, models.Order.tenant_id == tenant.id,
            (models.Order.staff_hold_rounds[round_key].as_string().is_not(None)) |
            (models.Order.paid_at.is_(None) & models.Order.deleted_at.is_(None)
             & (models.Order.status != models.OrderStatus.cancelled)
             & models.Order.staff_hold_rounds.is_not(None)),
        ).with_for_update().execution_options(populate_existing=True)).all()
        for candidate in candidates:
            rounds = candidate.staff_hold_rounds or {}
            if round_key in rounds:
                if rounds[round_key] != round_digest:
                    raise HTTPException(409, "This round has already been submitted with different items.")
                return {"status": "duplicate_ignored", "order_id": candidate.id, "duplicate": True}
            if _staff_bill_held(candidate) and _live_round(session, candidate, table):
                held_order = candidate
        if submission.bill_id != (held_order.id if held_order else None):
            raise HTTPException(409, "The held bill changed. Refresh the table and review it before sending.")
        if held_order and (held_order.requires_hitpay or held_order.hitpay_checkout_started_at
                           or held_order.staff_terminal_checkout or held_order.bill_requested_at):
            raise HTTPException(409, "Payment has already started on this bill.")
        if not held_order and lunch_menu_active(tenant, datetime.now(timezone.utc)):
            raise HTTPException(409, "Lunch is active. Refresh the menu before ordering.")
    if requires_hitpay and tenant.customer_online_payment_enabled and (
        not _tenant_hitpay_api_key(tenant) or not _tenant_hitpay_webhook_salt(tenant)
    ):
        raise HTTPException(status_code=403, detail="Online ordering is unavailable. No order was placed.")

    # ============ TABLE ACTIVATION ============
    if always_open and not from_staff_pos and not (order_data.session_id or "").strip():
        raise HTTPException(400, "Refresh the menu to start your order.")
    if not from_staff_pos:
        order_data.notes = None
        for line in order_data.items:
            line.notes = None
    if always_open and not table.is_active:
        _activate_table_for_seated_party(table)
        session.add(table)
    if not table.is_active:
        raise HTTPException(
            status_code=403, 
            detail="Table is not accepting orders. Please ask staff to activate the table."
        )

    if not always_open and not from_staff_pos and table.activated_at is not None and (
        paid_first or order_data.table_session_started_at is not None
    ):
        marker = order_data.table_session_started_at
        if marker is None or _ensure_aware_utc(marker) != _ensure_aware_utc(table.activated_at):
            raise HTTPException(409, detail={
                "code": "TABLE_VISIT_CHANGED",
                "message": "This table has a new visit. Scan the QR again before ordering.",
            })

    # ============ GET OR CREATE SHARED ORDER ============
    # Order is created when table is activated only as a slot; we create it on first item add.
    # If no active order yet, we will create one below (requires at least one item).
    idempotency_key = (order_data.idempotency_key or "").strip()[:128] or None
    if separate_sale:
        checkout, cashier = separate_sale
        if not from_staff_pos or not paid_first or cashier.tenant_id != table.tenant_id:
            raise HTTPException(409, "Separate checkout is not available for this table.")
        # Serialize retries under the table lock. Bind the key to the exact basket and tender.
        prefix = f"pos:{checkout.checkout_id}:"
        digest = hashlib.sha256(checkout.model_dump_json().encode()).hexdigest()
        idempotency_key = prefix + digest
        previous = session.exec(select(models.Order).where(
            models.Order.tenant_id == table.tenant_id, models.Order.table_id == table.id,
            models.Order.last_submission_key.startswith(prefix),
        )).first()
        if previous:
            if (previous.last_submission_key != idempotency_key or not previous.paid_at
                    or previous.paid_by_user_id != cashier.id or not _is_order_in_current_table_session(previous, table)):
                raise HTTPException(409, "Checkout changed. Check Receipts before collecting again.")
            return {"status": "paid", "order_id": previous.id, "duplicate": True}
        if not always_open and table.active_order_id != checkout.qr_order_id:
            raise HTTPException(409, "Table order changed. Refresh the table before continuing.")
    elif idempotency_key and idempotency_key.startswith("pos:"):
        raise HTTPException(400, "Invalid submission key.")
    elif paid_first and idempotency_key:
        previous = session.exec(select(models.Order).where(
            models.Order.tenant_id == table.tenant_id,
            models.Order.table_id == table.id,
            models.Order.payment_before_prep == True,
            models.Order.last_submission_key == idempotency_key,
        )).first()
        if previous and always_open and (previous.status == models.OrderStatus.cancelled
                                         or not _owns_round(previous, order_data.session_id)):
            raise HTTPException(409, "This cart has changed. Refresh your order.")
        if previous and (always_open or _is_order_in_current_table_session(previous, table)):
            return JSONResponse(content={
                "status": "duplicate_ignored",
                "counter_checkout": bool(previous.prep_released_at and previous.bill_requested_at
                                         and not previous.requires_hitpay and _owns_round(previous, order_data.session_id)),
                "order_id": previous.id,
                "session_id": previous.session_id,
                "duplicate": True,
                "payment_before_prep": True,
            })
    if order_data.counter_checkout and (
        from_staff_pos or not always_open or tenant.customer_online_payment_enabled or not idempotency_key
    ):
        raise HTTPException(409, "Counter checkout is unavailable. Refresh the menu before ordering.")
    order = None
    if dinner_round:
        order = held_order
    elif always_open and not from_staff_pos:
        # Serialize edits with payment. Retire the old order and insert the complete
        # replacement in one transaction, so a bad basket leaves its link intact.
        draft = _guest_draft(session, table, order_data.session_id, lock=True)
        if draft or order_data.replace_order_id is not None:
            if (not draft or draft.id != order_data.replace_order_id
                    or order_data.replace_revision != _draft_revision(draft)
                    or draft.staff_terminal_checkout or _counter_payment_requested(draft)
                    or any(i.status != models.OrderItemStatus.pending for i in draft.items if _order_item_is_active(i))):
                raise HTTPException(409, detail={"code": "CART_CHANGED", "message": "Order changed. Review your latest order."})
            if draft.hitpay_checkout_started_at:
                ref = _track_retired_checkout(session, draft).reference
                draft.hitpay_checkout_superseded = True
                draft.hitpay_checkout_url = None
                if background_tasks is not None:
                    background_tasks.add_task(_close_archived_hitpay_link, ref)
            draft.status = models.OrderStatus.cancelled
            draft.cancelled_at = datetime.now(timezone.utc)
            draft.cancelled_by = "customer"
            for old in draft.items:
                if _order_item_is_active(old):
                    old.removed_by_customer = True
                    old.removed_at = draft.cancelled_at
                    old.status = models.OrderItemStatus.cancelled
            session.add(draft)
    elif order_data.replace_order_id is not None:
        raise HTTPException(409, "This order cannot be replaced.")
    elif table.active_order_id or separate_sale:
        linked_id = checkout.qr_order_id if separate_sale else table.active_order_id
        order = session.get(models.Order, linked_id, with_for_update=True, populate_existing=True)
        if separate_sale:
            if (not order or not _live_round(session, order, table) or order.tenant_id != table.tenant_id
                    or not order.payment_before_prep or not order.requires_hitpay
                    or order.staff_terminal_checkout or order.deleted_at or order.status == models.OrderStatus.cancelled):
                raise HTTPException(409, "The QR order changed. Refresh the table before continuing.")
            # Keep the guest's link and active order intact, even if HitPay just confirmed it.
            order = None
        if order and idempotency_key and order.last_submission_key == idempotency_key:
            return JSONResponse(content={
                "status": "duplicate_ignored",
                "order_id": order.id,
                "session_id": order.session_id,
                "customer_name": order.customer_name,
                "duplicate": True,
                "payment_before_prep": order.payment_before_prep,
            })
        if paid_first and order and order.payment_before_prep and _order_is_settled(order):
            order = None  # A separately paid round can follow a previously released round.
        if order and _order_is_settled(order):
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "table_bill_paid_awaiting_close",
                    "message": "This table's bill is already paid. Please ask staff to close and reset the table before placing a new order.",
                    "order_id": order.id,
                },
            )
        if order and order.status == models.OrderStatus.cancelled:
            order = None  # Cancelled empty/old slot; allow a fresh order if the table is still active.
        if paid_first and order and not order.payment_before_prep:
            raise HTTPException(status_code=409, detail="Settle the earlier bill and reset this table before starting a paid-first round.")
        if order and order.payment_before_prep:
            raise HTTPException(status_code=409, detail="Finish payment or cancel the unpaid round before adding more items.")

    if order is None:
        # No order yet, or previous shared order was paid/cancelled: create new order only if customer is adding items
        if not order_data.items or len(order_data.items) == 0:
            raise HTTPException(
                status_code=400,
                detail="Add at least one product to place an order.",
            )
        new_order = models.Order(
            table_id=table.id,
            tenant_id=table.tenant_id,
            status=models.OrderStatus.pending,
            session_id=None,
            payment_before_prep=paid_first,
            requires_hitpay=requires_hitpay,
        )
        snapshot_order_billing_rules(new_order, tenant)
        session.add(new_order)
        session.flush()
        if not separate_sale:
            table.active_order_id = new_order.id
            session.add(table)
            session.flush()
        order = new_order
        is_new_order = True
    else:
        is_new_order = False

    payment_request_withdrawn = False
    if not dinner_round:
        _guard_frozen_paid_first_order(order)
    if order.hitpay_payment_request_id:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "ONLINE_CHECKOUT_ALREADY_CREATED",
                "message": (
                    "Online checkout has already started. Ask staff to cancel or finish "
                    "that payment before adding more items."
                ),
            },
        )
    if order.bill_requested_at is not None:
        order.bill_requested_at = None
        order.payment_method = None
        payment_request_withdrawn = True
        session.add(order)

    logger.debug(
        "POST /menu/.../order table_id=%s name=%s active=%s order_id=%s new=%s",
        table.id,
        table.name,
        table.is_active,
        order.id,
        is_new_order,
    )

    # ============ LOCATION VERIFICATION ============
    location_flagged = False
    if tenant and tenant.location_check_enabled and tenant.latitude and tenant.longitude:
        if order_data.latitude is not None and order_data.longitude is not None:
            distance = haversine_distance(
                tenant.latitude, tenant.longitude,
                order_data.latitude, order_data.longitude
            )
            logger.debug(
                "Location check: lat=%s lon=%s distance_m=%.0f radius_m=%s",
                order_data.latitude,
                order_data.longitude,
                distance,
                tenant.location_radius_meters,
            )

            if distance > tenant.location_radius_meters:
                location_flagged = True
                order.flagged_for_review = True
                order.flag_reason = f"Order placed from {distance:.0f}m away (limit: {tenant.location_radius_meters}m)"
                logger.debug("Order flagged for review: %s", order.flag_reason)
        else:
            logger.debug("Location check enabled but customer did not send coordinates")
    
    # Update customer name if provided (for display purposes)
    if order_data.customer_name and not order.customer_name:
        order.customer_name = order_data.customer_name

    # Append notes if provided
    if order_data.notes:
        order.notes = f"{order.notes or ''}\n{order_data.notes}".strip()

    # Add order items. Keep only this request's lines for station receipt routing.
    order_date = order.created_at.date() if order.created_at else date.today()
    print_lines: list[dict] = []
    round_items: list[models.OrderItem] = []
    price_time = datetime.now(timezone.utc)
    lunch_only = lunch_menu_active(tenant, price_time)
    service_day = price_time.astimezone(_tenant_timezone(tenant)).date()
    hidden_catalog_sources = None

    def catalog_line(item: models.OrderItemCreate):
        nonlocal hidden_catalog_sources
        # Use source indicator if provided, otherwise try TenantProduct first, then legacy Product
        product_name = None
        price_cents = None
        cost_cents: int | None = None
        product_tax_id: int | None = None
        effective_product_id: int  # Must be Product.id (OrderItem.product_id FK references product.id)
        line_tenant_product: models.TenantProduct | None = None

        if item.source == "tenant_product":
            # Explicitly look up TenantProduct (menu sends TenantProduct.id as product_id)
            tenant_product = session.exec(
                select(models.TenantProduct).where(
                    models.TenantProduct.id == item.product_id,
                    models.TenantProduct.tenant_id == table.tenant_id
                )
            ).first()
            if not tenant_product:
                raise HTTPException(status_code=400, detail=f"TenantProduct {item.product_id} not found")
            line_tenant_product = tenant_product
            product_name = tenant_product.name
            price_cents = tenant_product.price_cents
            cost_cents = getattr(tenant_product, "cost_cents", None)
            product_tax_id = getattr(tenant_product, "tax_id", None)
            if tenant_product.product_id is not None:
                effective_product_id = tenant_product.product_id
            else:
                # TenantProduct not yet linked to Product (e.g. catalog-only) - create Product and link
                link_price = _price_cents_from_tenant_product_row(session, tenant_product)
                if link_price is None:
                    raise HTTPException(
                        status_code=400,
                        detail=(
                            f"Menu item «{tenant_product.name}» has no selling price. "
                            "Set a price in the menu or link a supplier product with a price."
                        ),
                    )
                new_product = models.Product(
                    name=tenant_product.name,
                    price_cents=link_price,
                    cost_cents=cost_cents,
                    tenant_id=table.tenant_id,
                )
                session.add(new_product)
                session.flush()
                effective_product_id = new_product.id
                tenant_product.product_id = new_product.id
                if tenant_product.price_cents is None:
                    tenant_product.price_cents = link_price
                session.add(tenant_product)
                price_cents = link_price
        elif item.source == "product":
            # Explicitly look up legacy Product
            product = session.exec(
                select(models.Product).where(
                    models.Product.id == item.product_id,
                    models.Product.tenant_id == table.tenant_id,
                )
            ).first()
            if not product:
                raise HTTPException(status_code=400, detail=f"Product {item.product_id} not found")
            product_name = product.name
            price_cents = product.price_cents
            cost_cents = getattr(product, "cost_cents", None)
            product_tax_id = getattr(product, "tax_id", None)
            effective_product_id = product.id
        else:
            # No source specified - try TenantProduct first, then fallback to legacy Product
            tenant_product = session.exec(
                select(models.TenantProduct).where(
                    models.TenantProduct.id == item.product_id,
                    models.TenantProduct.tenant_id == table.tenant_id
                )
            ).first()

            if tenant_product:
                line_tenant_product = tenant_product
                product_name = tenant_product.name
                price_cents = tenant_product.price_cents
                cost_cents = getattr(tenant_product, "cost_cents", None)
                product_tax_id = getattr(tenant_product, "tax_id", None)
                if tenant_product.product_id is not None:
                    effective_product_id = tenant_product.product_id
                else:
                    link_price = _price_cents_from_tenant_product_row(session, tenant_product)
                    if link_price is None:
                        raise HTTPException(
                            status_code=400,
                            detail=(
                                f"Menu item «{tenant_product.name}» has no selling price. "
                                "Set a price in the menu or link a supplier product with a price."
                            ),
                        )
                    new_product = models.Product(
                        name=tenant_product.name,
                        price_cents=link_price,
                        cost_cents=cost_cents,
                        tenant_id=table.tenant_id,
                    )
                    session.add(new_product)
                    session.flush()
                    effective_product_id = new_product.id
                    tenant_product.product_id = new_product.id
                    if tenant_product.price_cents is None:
                        tenant_product.price_cents = link_price
                    session.add(tenant_product)
                    price_cents = link_price
            else:
                # Fallback to legacy Product table
                product = session.exec(
                    select(models.Product).where(
                        models.Product.id == item.product_id,
                        models.Product.tenant_id == table.tenant_id
                    )
                ).first()
                if not product:
                    raise HTTPException(status_code=400, detail=f"Product {item.product_id} not found")
                product_name = product.name
                price_cents = product.price_cents
                cost_cents = getattr(product, "cost_cents", None)
                product_tax_id = getattr(product, "tax_id", None)
                effective_product_id = product.id

        # Revalidate a stale cart at submission, before pricing or releasing any line.
        if line_tenant_product is not None:
            if hidden_catalog_sources is None:
                hidden = session.exec(select(models.Product.id, models.Product.name).where(
                    models.Product.tenant_id == table.tenant_id,
                    (models.Product.available_from > service_day) | (models.Product.available_until < service_day),
                )).all()
                hidden_catalog_sources = ({pid for pid, _ in hidden}, {name.strip().casefold() for _, name in hidden if name})
            available = _catalog_item_available(line_tenant_product, service_day, *hidden_catalog_sources)
        else:
            available = _available_on(product, service_day)
        if not available:
            raise HTTPException(status_code=409, detail={
                "code": "MENU_PRICE_CHANGED",
                "message": f"{product_name} is no longer available. Remove it from your cart and try again.",
            })

        price_cents = _finalize_menu_order_line_price_cents(
            session,
            tenant_id=table.tenant_id,
            request_product_id=item.product_id,
            effective_product_id=effective_product_id,
            line_tenant_product=line_tenant_product,
            price_cents=price_cents,
            product_name=product_name,
        )
        menu_product = (
            session.get(models.ProductCatalog, line_tenant_product.catalog_id)
            if line_tenant_product else product
        )
        if lunch_only and not lunch_category(
            menu_product.category if menu_product else None, product_name,
            stir_fry=tenant.lunch_stir_fry_day == singapore_day(price_time),
        ):
            raise HTTPException(status_code=409, detail={
                "code": "MENU_PRICE_CHANGED",
                "message": f"{product_name} is dinner only. Remove it from the cart to continue.",
            })
        scheduled_price = lunch_menu_price(tenant, menu_product, price_cents, price_time)
        if scheduled_price:
            price_cents = scheduled_price.effective_cents
        if (
            ((scheduled_price and scheduled_price.noodle_lunch is None) or item.expected_base_price_cents is not None)
            and item.expected_base_price_cents != price_cents
        ):
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "MENU_PRICE_CHANGED",
                    "message": "A menu price needs updating. Review the updated total before sending the order. If it persists, refresh or update the app.",
                },
            )

        # Validate the selected options first, then price them exclusively from
        # server-owned question metadata. Clients only submit option names and
        # can never choose or override the surcharge.
        raw_answers = item.customization_answers if hasattr(item, "customization_answers") else None
        item_answers, cust_summary = validate_and_normalize_customization_answers(
            session, table.tenant_id, effective_product_id, raw_answers, scheduled_price,
            allow_text=from_staff_pos or not always_open,
        )
        price_cents += customization_price_cents(
            session, table.tenant_id, effective_product_id, item_answers, scheduled_price
        )
        return effective_product_id, product_name, price_cents, cost_cents, product_tax_id, item_answers, cust_summary

    for item in order_data.items:
        if isinstance(item, models.StaffOpenItem):
            if not from_staff_pos:
                raise HTTPException(403, "Open items require a staff checkout")
            product_name, price_cents = item.name, item.price_cents
            effective_product_id = cost_cents = product_tax_id = None
            item_answers = cust_summary = None
        else:
            (effective_product_id, product_name, price_cents, cost_cents,
             product_tax_id, item_answers, cust_summary) = catalog_line(item)

        # Resolve tax for this line (product override or tenant default)
        effective_tax = _get_effective_tax(session, table.tenant_id, product_tax_id, order_date)
        tax_id = effective_tax.id if effective_tax else None
        tax_rate = effective_tax.rate_percent if effective_tax else 0
        line_tax_cents = (
            (
                _tax_amount_cents_inclusive(price_cents, item.quantity, tax_rate)
                if order.prices_include_tax_applied is not False
                else _tax_amount_cents_exclusive(price_cents, item.quantity, tax_rate)
            )
            if effective_tax
            else 0
        )

        # Merge only at the same price and with the same choices. A later round
        # must never reprice an earlier line, including across lunch boundaries.
        raw_lm = getattr(item, "line_modifiers", None)
        norm_modifiers, lm_summary = validate_and_normalize_line_modifiers(raw_lm)
        # A new round is a fresh kitchen line even if a prior bowl is still cooking.
        existing_items = [] if dinner_round else session.exec(
            select(models.OrderItem).where(
                models.OrderItem.order_id == order.id,
                models.OrderItem.product_id == effective_product_id,
                models.OrderItem.removed_by_customer == False,
                models.OrderItem.status != models.OrderItemStatus.delivered
            )
        ).all()
        existing_item = None
        for ei in existing_items:
            ei_answers = ei.customization_answers or {}
            if (
                ei.price_cents == price_cents
                and (effective_product_id is not None or ei.product_name == product_name)
                and _order_item_is_active(ei)
                and customization_dicts_equal(ei_answers, item_answers or {})
                and line_modifiers_equal(getattr(ei, "line_modifiers", None), norm_modifiers)
            ):
                existing_item = ei
                break

        if existing_item:
            existing_item.quantity += item.quantity
            if item.notes:
                existing_item.notes = (
                    f"{existing_item.notes or ''}, {item.notes}".strip(", ")
                )
            if location_flagged:
                existing_item.location_flagged = True
            # Recompute tax for new total quantity
            existing_item.tax_id = tax_id
            existing_item.tax_rate_percent = tax_rate if effective_tax else None
            existing_item.tax_amount_cents = (
                (
                    _tax_amount_cents_inclusive(price_cents, existing_item.quantity, tax_rate)
                    if order.prices_include_tax_applied is not False
                    else _tax_amount_cents_exclusive(price_cents, existing_item.quantity, tax_rate)
                )
                if effective_tax
                else None
            )
            session.add(existing_item)
        else:
            order_item = models.OrderItem(
                order_id=order.id,
                product_id=effective_product_id,
                product_name=product_name,
                quantity=item.quantity,
                price_cents=price_cents,
                cost_cents=cost_cents,
                notes=item.notes,
                customization_answers=item_answers if item_answers else None,
                customization_summary=cust_summary,
                line_modifiers=norm_modifiers,
                line_modifiers_summary=lm_summary,
                status=models.OrderItemStatus.pending,
                added_by_session=order_data.session_id,
                location_flagged=location_flagged,
                tax_id=tax_id,
                tax_rate_percent=tax_rate if effective_tax else None,
                tax_amount_cents=line_tax_cents if effective_tax else None,
            )
            session.add(order_item)
            if dinner_round:
                round_items.append(order_item)

        print_lines.append(
            {
                "product_id": effective_product_id,
                "name": product_name,
                "quantity": item.quantity,
                "notes": item.notes,
                "customization": cust_summary,
                "modifiers": lm_summary,
            }
        )
    
    # After adding items, recompute order status from all items (if not paid or cancelled)
    # This ensures correct status like 'partially_delivered' when there are both delivered and undelivered items
    if order.status not in [models.OrderStatus.paid, models.OrderStatus.cancelled]:
        all_items = session.exec(select(models.OrderItem).where(models.OrderItem.order_id == order.id)).all()
        computed_status = compute_order_status_from_items(all_items)
        order.status = computed_status
        logger.debug("Recomputed order status from items: %s", computed_status.value)

    # Persist the order and its station receipts in one transaction. A local agent
    # leases these jobs after commit and prints them on the restaurant network.
    if idempotency_key:
        order.last_submission_key = idempotency_key
        order.last_submission_at = datetime.now(timezone.utc)
        session.add(order)

    if separate_sale:
        # No standalone unpaid staff draft: settlement, kitchen slips and both copies
        # commit together or the whole new ticket rolls back.
        session.flush()
        session.refresh(order)
        return _record_manual_payment(session, order, cashier, models.OrderMarkPaid(
            payment_method=checkout.payment_method, expected_total_cents=checkout.expected_total_cents,
        ), alongside_qr_id=checkout.qr_order_id)

    if dinner_round:
        order.staff_hold_rounds = {**(order.staff_hold_rounds or {}), round_key: round_digest}
        order.prep_released_at = datetime.now(timezone.utc)
        enqueue_kitchen_receipts(session, tenant=tenant, table=table, order=order,
                                 lines=print_lines, staff_round_id=round_key)
        if getattr(tenant, "inventory_tracking_enabled", False):
            deduct_inventory_for_order(session, order, tenant, staff.id, items=round_items)

    if order_data.counter_checkout:
        # Save the entire dinner order and queue prep in the same transaction.
        # Do not depend on the phone staying online for two more round trips.
        session.flush()
        session.refresh(order)
        return _accept_counter_order(session, table, order, order_data.session_id)

    if not order.payment_before_prep:
        enqueue_kitchen_receipts(session, tenant=tenant, table=table, order=order, lines=print_lines)
    
    session.commit()
    session.refresh(order)

    # Auto-deduct inventory if enabled for tenant
    tenant = session.get(models.Tenant, table.tenant_id)
    if tenant and not order.payment_before_prep and getattr(tenant, "inventory_tracking_enabled", False):
        try:
            deduct_inventory_for_order(session, order, tenant)
            session.commit()
            logger.info(f"Inventory deducted for order #{order.id}")
        except Exception as e:
            # Log but don't fail the order - inventory can go negative
            logger.warning(f"Inventory deduction warning for order #{order.id}: {e}")

    # Publish to Redis for real-time updates
    publish_order_update(table.tenant_id, {
        "type": "payment_pending" if order.payment_before_prep and not dinner_round else ("new_order" if is_new_order else "items_added"),
        "staff_bill_held": bool(dinner_round),
        "order_id": order.id,
        "table_name": table.name,
        "status": order.status.value,
        "created_at": order.created_at.isoformat(),
        "payment_request_withdrawn": payment_request_withdrawn,
    }, table_id=None if dinner_round else table.id)

    return JSONResponse(content={
        "status": "created" if is_new_order else "updated",
        "order_id": order.id,
        "session_id": order.session_id,
        "customer_name": order.customer_name,
        "payment_request_withdrawn": payment_request_withdrawn,
        "payment_before_prep": order.payment_before_prep,
    })


@app.post("/orders/staff/hold")
def hold_staff_dinner_bill(
    submission: models.StaffDinnerRound,
    current_user: Annotated[models.User, Depends(require_permission(Permission.TABLE_ACTIVATE, Permission.ORDER_READ))],
    session: Session = Depends(get_session),
):
    table = session.get(models.Table, submission.table_id)
    if not table or table.tenant_id != current_user.tenant_id:
        raise HTTPException(404, "Table not found")
    return _create_table_order(table.token, models.StaffTableOrder(
        items=submission.items, customer_name=submission.customer_name, notes=submission.notes,
        staff_access=_sign_staff_menu_token(table.token),
    ), session, from_staff_pos=True, dinner_round=(submission, current_user))


@app.post("/orders/staff/checkout")
def checkout_separate_staff_sale(
    checkout: models.SeparateStaffCheckout,
    current_user: Annotated[models.User, Depends(require_permission(
        Permission.TABLE_ACTIVATE, Permission.ORDER_READ, Permission.ORDER_MARK_PAID,
    ))],
    session: Session = Depends(get_session),
) -> dict:
    table = session.get(models.Table, checkout.table_id)
    if not table or table.tenant_id != current_user.tenant_id:
        raise HTTPException(404, "Table not found")
    return _create_table_order(table.token, models.StaffTableOrder(
        items=checkout.items, notes=checkout.notes, customer_name=checkout.customer_name,
        staff_access=_sign_staff_menu_token(table.token),
    ), session, from_staff_pos=True, separate_sale=(checkout, current_user))


@app.post("/orders/staff")
def create_staff_order(
    order_data: models.StaffOrderCreate,
    request: Request,
    current_user: Annotated[
        models.User,
        Depends(require_permission(Permission.TABLE_ACTIVATE, Permission.ORDER_READ)),
    ],
    session: Session = Depends(get_session),
) -> dict:
    """Staff POS endpoint - add items to a tenant-scoped table without public PIN flow."""
    table = session.exec(
        select(models.Table).where(
            models.Table.id == order_data.table_id,
            models.Table.tenant_id == current_user.tenant_id,
        )
    ).first()

    if not table:
        raise HTTPException(status_code=404, detail="Table not found")

    if not table.is_active and not _always_open(session.get(models.Tenant, table.tenant_id)):
        raise HTTPException(
            status_code=403,
            detail="Table is not accepting orders. Activate the table before creating a ticket.",
        )

    shared_order = models.StaffTableOrder(
        items=order_data.items,
        notes=order_data.notes,
        customer_name=order_data.customer_name,
        staff_access=_sign_staff_menu_token(table.token),
        latitude=order_data.latitude,
        longitude=order_data.longitude,
    )
    return _create_table_order(table.token, shared_order, session, from_staff_pos=True)


# ============ PUBLIC: PAYMENT REQUEST & CALL WAITER ============


class PaymentRequest(_BaseModel):
    session_id: str | None = None
    payment_method: str  # Customer cashier handoff: 'card_terminal' only. HitPay uses its own endpoint.
    message: str | None = None  # Optional message/observation from customer
    staff_access: str | None = None
    qr_access: str | None = None


def _normalize_order_payment_method(raw: str | None) -> str:
    value = (raw or "").strip().lower().replace("-", "_").replace(" ", "_")
    if value in {"card_terminal", "terminal", "card"}:
        return "terminal"
    if value == "cash":
        return "cash"
    if value == "hitpay":
        return "hitpay"
    return value or "other"


@app.post("/menu/{table_token}/order/{order_id}/request-payment")
@limiter.limit(
    f"{getattr(settings, 'rate_limit_public_menu_per_minute', 30)}/minute"
)
def request_payment(
    request: Request,
    response: Response,
    table_token: str,
    order_id: int,
    payment_request: PaymentRequest,
    session: Session = Depends(get_session),
) -> dict:
    """
    Public endpoint - customer says they will pay at the cashier.
    Marks the bill as requested and notifies staff without asking a waiter to visit.
    """
    table = session.exec(
        select(models.Table).where(models.Table.token == table_token).with_for_update()
    ).first()

    if not table:
        raise HTTPException(status_code=404, detail="Table not found")

    if not _has_valid_table_access(
        table_token,
        staff_access=payment_request.staff_access,
        qr_access=payment_request.qr_access,
    ):
        raise HTTPException(
            status_code=403,
            detail="Scan the printed table QR again before requesting payment.",
        )

    if not _always_open(session.get(models.Tenant, table.tenant_id)) and _table_public_session_is_stale(table) and not (
        payment_request.staff_access
        and _verify_staff_menu_token(table_token, payment_request.staff_access)
    ):
        raise HTTPException(
            status_code=409,
            detail="Please ask staff to review this older table session.",
        )

    if not table.is_active:
        raise HTTPException(status_code=403, detail="Table is not active.")

    order = session.get(models.Order, order_id, with_for_update=True, populate_existing=True)
    if not order or order.table_id != table.id or order.tenant_id != table.tenant_id or order.deleted_at:
        raise HTTPException(status_code=404, detail="Order not found for this table.")

    if _order_is_settled(order):
        raise HTTPException(status_code=400, detail="Order is already paid.")
    if not _is_order_in_current_table_session(order, table):
        raise HTTPException(status_code=409, detail="This order is no longer active for payment.")

    normalized_payment_method = _normalize_order_payment_method(payment_request.payment_method)
    if normalized_payment_method != "terminal":
        raise HTTPException(
            status_code=400,
            detail="Customer payment requests only support terminal. Use HitPay online checkout for online payment.",
        )
    return _accept_counter_order(session, table, order, payment_request.session_id)


def _accept_counter_order(session: Session, table: models.Table, order: models.Order, owner: str | None):
    """Call only after QR authorization, under the table and order locks."""
    normalized_payment_method = "terminal"
    tenant = session.get(models.Tenant, table.tenant_id)
    if _always_open(tenant) and not _owns_round(order, owner):
        raise HTTPException(403, "This bill belongs to another guest.")
    if order.payment_before_prep or _paid_first_enabled(tenant):
        if not _live_round(session, order, table) or order.staff_terminal_checkout:
            raise HTTPException(status_code=409, detail="This round is not active for counter payment.")
        if _counter_payment_requested(order):
            return {"status": "payment_requested", "order_id": order.id, "payment_method": "terminal"}
        if not _awaiting_prep_release(order):
            raise HTTPException(status_code=409, detail="This round has already been released.")
        if not tenant or tenant.customer_online_payment_enabled:
            raise HTTPException(status_code=409, detail="Use HitPay when online checkout is on.")
        if (order.hitpay_checkout_started_at or order.hitpay_payment_request_id or session.exec(
            select(models.RetiredHitPayCheckout.reference)
            .where(models.RetiredHitPayCheckout.order_id == order.id).limit(1)
        ).first()):
            raise HTTPException(status_code=409, detail="This bill has a prior HitPay attempt. Ask staff to check it before paying at the counter.")
        order.requires_hitpay = False

    if order.bill_requested_at is None:
        order.bill_requested_at = datetime.now(timezone.utc)
    order.payment_method = normalized_payment_method

    if order.payment_before_prep:
        _release_paid_first_order(session, tenant, order, table, counter_checkout=True)
        if enqueue_customer_receipt(session, tenant=tenant, table=table, order=order, unpaid_bill=True) is None:
            raise HTTPException(status_code=409, detail="There are no items to bill.")

    session.commit()
    session.refresh(order)

    # Resolve assigned waiter (table-level, then floor-level fallback)
    effective_waiter_id = table.assigned_waiter_id
    effective_waiter_name = None
    if not effective_waiter_id and table.floor_id:
        floor = session.get(models.Floor, table.floor_id)
        if floor:
            effective_waiter_id = floor.default_waiter_id
    if effective_waiter_id:
        waiter = session.get(models.User, effective_waiter_id)
        if waiter:
            effective_waiter_name = waiter.full_name or waiter.email

    # Notify staff via WebSocket so the cashier can prepare the table bill.
    publish_order_update(table.tenant_id, {
        "type": "payment_requested",
        "order_id": order.id,
        "prep_released": bool(order.prep_released_at),
        "table_name": table.name,
        "table_id": table.id,
        "payment_method": normalized_payment_method,
        "checkout_location": "cashier",
        "message": None,
        "assigned_waiter_id": effective_waiter_id,
        "assigned_waiter_name": effective_waiter_name,
    }, table_id=table.id)

    return JSONResponse(content={
        "status": "payment_requested",
        "counter_checkout": bool(order.prep_released_at),
        "payment_before_prep": order.payment_before_prep,
        "order_id": order.id,
        "payment_method": normalized_payment_method,
    })


class CallWaiterRequest(_BaseModel):
    message: str | None = None  # Optional message/reason


class HitPayPaymentRequestCreate(_BaseModel):
    session_id: str | None = None
    redirect_path: str | None = None
    qr_access: str | None = None
    staff_access: str | None = None
    check_only: bool = False
    refresh_link: bool = False


@app.post("/menu/{table_token}/call-waiter")
@limiter.limit(
    f"{getattr(settings, 'rate_limit_public_menu_per_minute', 30)}/minute"
)
def call_waiter(
    request: Request,
    table_token: str,
    waiter_request: CallWaiterRequest,
    session: Session = Depends(get_session),
) -> dict:
    """
    Public endpoint - customer requests a waiter to come to the table.
    Sends a real-time notification to staff via WebSocket.
    """
    table = session.exec(
        select(models.Table).where(models.Table.token == table_token)
    ).first()

    if not table:
        raise HTTPException(status_code=404, detail="Table not found")

    if not table.is_active:
        raise HTTPException(status_code=403, detail="Table is not active.")

    # Resolve assigned waiter (table-level, then floor-level fallback)
    effective_waiter_id = table.assigned_waiter_id
    effective_waiter_name = None
    if not effective_waiter_id and table.floor_id:
        floor = session.get(models.Floor, table.floor_id)
        if floor:
            effective_waiter_id = floor.default_waiter_id
    if effective_waiter_id:
        waiter = session.get(models.User, effective_waiter_id)
        if waiter:
            effective_waiter_name = waiter.full_name or waiter.email

    # Notify staff via WebSocket
    publish_order_update(table.tenant_id, {
        "type": "call_waiter",
        "table_name": table.name,
        "table_id": table.id,
        "message": waiter_request.message,
        "assigned_waiter_id": effective_waiter_id,
        "assigned_waiter_name": effective_waiter_name,
    }, table_id=table.id)

    return JSONResponse(content={
        "status": "waiter_called",
        "table_name": table.name,
    })


# ============ ORDERS (Protected) ============


def _tip_presets_from_request(raw: Any) -> list[int]:
    """Validate owner-submitted tip presets: 0–4 unique integers 0–100."""
    if not isinstance(raw, list):
        raise HTTPException(
            status_code=400, detail="tip_preset_percents must be a JSON array"
        )
    out: list[int] = []
    for x in raw:
        try:
            v = int(x)
        except (TypeError, ValueError):
            continue
        if 0 <= v <= 100:
            out.append(v)
    seen: set[int] = set()
    uniq: list[int] = []
    for v in out:
        if v not in seen:
            seen.add(v)
            uniq.append(v)
    if len(uniq) > 4:
        raise HTTPException(
            status_code=400, detail="At most 4 tip percentages are allowed"
        )
    return uniq


def _allowed_tip_presets(tenant: models.Tenant) -> list[int]:
    """Presets offered at checkout; None in DB means legacy default 5/10/15/20."""
    raw = tenant.tip_preset_percents
    if raw is None:
        return [5, 10, 15, 20]
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            return []
    if not isinstance(raw, list):
        return []
    try:
        return _tip_presets_from_request(raw)
    except HTTPException:
        return []


def _active_order_subtotal_cents(session: Session, order_id: int) -> int:
    items = session.exec(
        select(models.OrderItem).where(models.OrderItem.order_id == order_id)
    ).all()
    active = [
        i
        for i in items
        if not i.removed_by_customer
        and i.removed_by_user_id is None
        and i.status != models.OrderItemStatus.cancelled
    ]
    return sum(i.price_cents * i.quantity for i in active)


def _active_order_totals(
    session: Session,
    order: models.Order,
    tenant: models.Tenant,
    *,
    tip_cents: int | None = None,
):
    items = session.exec(
        select(models.OrderItem).where(models.OrderItem.order_id == order.id)
    ).all()
    return calculate_order_totals(items, tenant=tenant, order=order, tip_cents=tip_cents)


def _order_total_cents_for_items(
    session: Session,
    order: models.Order,
    items: list[models.OrderItem],
) -> int:
    tenant = session.get(models.Tenant, order.tenant_id)
    if not tenant:
        return sum(i.price_cents * i.quantity for i in items)
    return calculate_order_totals(items, tenant=tenant, order=order).total_cents


def _tenant_tip_entry_mode(tenant: models.Tenant) -> str:
    raw = getattr(tenant, "tip_entry_mode", None) or "preset"
    if raw not in ("preset", "overpayment"):
        return "preset"
    return raw


def _effective_waiter_for_tip(session: Session, order: models.Order) -> int | None:
    if order.table_id is None:
        return None
    table = session.get(models.Table, order.table_id)
    if not table:
        return None
    if table.assigned_waiter_id:
        return table.assigned_waiter_id
    if table.floor_id:
        floor = session.get(models.Floor, table.floor_id)
        if floor and floor.default_waiter_id:
            return floor.default_waiter_id
    return None


def _resolve_tip_for_mark_paid(
    session: Session,
    tenant: models.Tenant,
    order_id: int,
    payment_data: models.OrderMarkPaid,
) -> tuple[int | None, int]:
    """Returns (tip_percent_applied, tip_amount_cents)."""
    mode = _tenant_tip_entry_mode(tenant)
    if mode == "overpayment":
        if payment_data.tip_amount_cents is None:
            raise HTTPException(
                status_code=400,
                detail="tip_amount_cents is required when tip entry mode is overpayment",
            )
        tip_amt = int(payment_data.tip_amount_cents)
        if tip_amt < 0:
            raise HTTPException(status_code=400, detail="Invalid tip_amount_cents")
        if tip_amt > 100_000_000:
            raise HTTPException(status_code=400, detail="tip_amount_cents too large")
        subtotal = _active_order_subtotal_cents(session, order_id)
        if subtotal <= 0 and tip_amt > 0:
            raise HTTPException(status_code=400, detail="Cannot add a tip to an empty order")
        if payment_data.amount_paid_cents is not None:
            ap = int(payment_data.amount_paid_cents)
            order = session.get(models.Order, order_id)
            payable = (
                _active_order_totals(session, order, tenant, tip_cents=tip_amt).total_cents
                if order
                else subtotal + tip_amt
            )
            if ap < payable:
                raise HTTPException(
                    status_code=400,
                    detail="amount_paid_cents must cover subtotal, charges, tax, and tip",
                )
        return None, tip_amt
    if payment_data.tip_amount_cents is not None:
        raise HTTPException(
            status_code=400,
            detail="tip_amount_cents is only used when tip entry mode is overpayment",
        )
    if payment_data.amount_paid_cents is not None:
        raise HTTPException(
            status_code=400,
            detail="amount_paid_cents is only used when tip entry mode is overpayment",
        )
    return _resolve_tip_on_mark_paid(
        session, tenant, order_id, payment_data.tip_percent
    )


def _resolve_tip_on_mark_paid(
    session: Session,
    tenant: models.Tenant,
    order_id: int,
    tip_percent: int | None,
) -> tuple[int | None, int]:
    """Returns (tip_percent_applied, tip_amount_cents)."""
    subtotal = _active_order_subtotal_cents(session, order_id)
    tp = 0 if tip_percent is None else int(tip_percent)
    if tp < 0 or tp > 100:
        raise HTTPException(status_code=400, detail="Invalid tip_percent")
    if tp == 0:
        return None, 0
    allowed = _allowed_tip_presets(tenant)
    if not allowed:
        raise HTTPException(
            status_code=400, detail="Tips are disabled for this restaurant"
        )
    if tp not in allowed:
        raise HTTPException(
            status_code=400, detail="Tip percent is not allowed for this restaurant"
        )
    if subtotal <= 0:
        raise HTTPException(status_code=400, detail="Cannot add a tip to an empty order")
    amt = (subtotal * tp + 50) // 100
    return tp, amt


def compute_order_status_from_items(items: list[models.OrderItem]) -> models.OrderStatus:
    """Compute order status from item statuses (single source of truth)."""
    if not items:
        return models.OrderStatus.pending
    
    # Filter out removed items for status computation (removed by customer OR staff)
    active_items = [item for item in items if not item.removed_by_customer and item.removed_by_user_id is None]
    if not active_items:
        return models.OrderStatus.cancelled
    
    # Check if all items are delivered
    all_delivered = all(item.status == models.OrderItemStatus.delivered for item in active_items)
    if all_delivered:
        return models.OrderStatus.completed
    
    # Check if some items are delivered (partial delivery)
    any_delivered = any(item.status == models.OrderItemStatus.delivered for item in active_items)
    if any_delivered:
        return models.OrderStatus.partially_delivered
    
    # Check if all items are ready
    all_ready = all(item.status == models.OrderItemStatus.ready for item in active_items)
    if all_ready:
        return models.OrderStatus.ready
    
    # Check if any item is preparing or ready
    any_preparing_or_ready = any(
        item.status in [models.OrderItemStatus.preparing, models.OrderItemStatus.ready] 
        for item in active_items
    )
    if any_preparing_or_ready:
        return models.OrderStatus.preparing
    
    # All items are pending
    return models.OrderStatus.pending


@app.get("/orders")
def list_orders(
    current_user: Annotated[models.User, Depends(require_permission(Permission.ORDER_READ))],
    include_removed: bool = Query(False, description="Include removed items in response"),
    include_refunds: bool = Query(False, description="Include refund workflow details for Receipts"),
    for_kitchen: bool = Query(False, description="Only orders released to preparation"),
    session: Session = Depends(get_session)
) -> list[dict]:
    kitchen_view = for_kitchen is True or current_user.role in {models.UserRole.kitchen, models.UserRole.bartender}
    show_refunds = include_refunds is True and not kitchen_view and has_permission(current_user, Permission.RECEIPT_REFUND)
    refunds_enabled = verified_refunds_enabled(current_user.tenant_id)
    refunds_by_order = {}
    if show_refunds:
        for refund in session.exec(select(models.ReceiptRefund).where(
            models.ReceiptRefund.tenant_id == current_user.tenant_id,
        ).order_by(models.ReceiptRefund.id)).all():
            refunds_by_order.setdefault(refund.order_id, []).append(refund_public(refund))
    query = select(models.Order).where(
        models.Order.tenant_id == current_user.tenant_id,
        models.Order.deleted_at.is_(None),
    )
    if kitchen_view:
        outstanding = select(models.OrderItem.order_id).where(
            models.OrderItem.removed_by_customer == False,
            models.OrderItem.removed_by_user_id.is_(None),
            models.OrderItem.status.notin_([models.OrderItemStatus.delivered, models.OrderItemStatus.cancelled]),
        )
        query = query.where(models.Order.id.in_(outstanding))
    orders = session.exec(query.order_by(models.Order.created_at.desc())).all()
    if not orders:
        return []

    # Load each relationship once per page instead of re-reading every ticket per poll.
    tables = session.exec(select(models.Table).where(models.Table.tenant_id == current_user.tenant_id)).all()
    table_by_id = {t.id: t for t in tables}
    groups: dict[int, list[str]] = {}
    for t in tables:
        if t.table_group_id:
            groups.setdefault(t.table_group_id, []).append(t.name or "")
    group_labels = {gid: " + ".join(sorted(names)) for gid, names in groups.items()}
    items_by_order: dict[int, list[models.OrderItem]] = {}
    order_ids = [o.id for o in orders]
    for offset in range(0, len(order_ids), 1000):
        for item in session.exec(select(models.OrderItem).where(
            models.OrderItem.order_id.in_(order_ids[offset:offset + 1000])
        ).order_by(models.OrderItem.removed_by_customer, models.OrderItem.id)):
            items_by_order.setdefault(item.order_id, []).append(item)
    product_ids = {item.product_id for items in items_by_order.values() for item in items if item.product_id is not None}
    product_map = {p.id: p for p in session.exec(select(models.Product).where(
        models.Product.tenant_id == current_user.tenant_id, models.Product.id.in_(product_ids)
    ))}
    customer_ids = {o.billing_customer_id for o in orders if o.billing_customer_id}
    customers = {c.id: c for c in session.exec(select(models.BillingCustomer).where(
        models.BillingCustomer.tenant_id == current_user.tenant_id, models.BillingCustomer.id.in_(customer_ids)
    ))} if customer_ids else {}

    adjustment_rows = session.exec(
        select(models.ReceiptAdjustment)
        .where(models.ReceiptAdjustment.tenant_id == current_user.tenant_id)
        .order_by(models.ReceiptAdjustment.created_at.asc())
    ).all()
    adjustments_by_order: dict[int, list[models.ReceiptAdjustment]] = {}
    adjustment_user_ids = {
        row.created_by_user_id for row in adjustment_rows if row.created_by_user_id is not None
    }
    adjustment_users = {
        user.id: user
        for user in (
            session.exec(select(models.User).where(models.User.id.in_(adjustment_user_ids))).all()
            if adjustment_user_ids
            else []
        )
    }
    for adjustment in adjustment_rows:
        adjustments_by_order.setdefault(adjustment.order_id, []).append(adjustment)

    tenant_row = session.get(models.Tenant, current_user.tenant_id)
    station_rows = session.exec(
        select(models.KitchenStation).where(
            models.KitchenStation.tenant_id == current_user.tenant_id
        )
    ).all()
    station_by_id = {s.id: s for s in station_rows if s.id is not None}

    result = []
    for order in orders:
        if kitchen_view and _awaiting_prep_release(order):
            continue
        table = table_by_id.get(order.table_id)
        all_items = items_by_order.get(order.id, [])
        active_items = [item for item in all_items if _order_item_is_active(item)]
        items = all_items if include_removed else active_items
        computed_status = order.status
        if order.status not in (models.OrderStatus.paid, models.OrderStatus.cancelled):
            computed_status = compute_order_status_from_items(all_items)
        
        # Do not list orders that have no products (empty orders are not allowed)
        if len(active_items) == 0:
            continue
        tip_amt = int(order.tip_amount_cents or 0)
        order_totals = (
            calculate_order_totals(active_items, tenant=tenant_row, order=order, tip_cents=tip_amt)
            if tenant_row
            else None
        )
        subtotal_cents = (
            order_totals.subtotal_cents
            if order_totals
            else sum(item.price_cents * item.quantity for item in active_items)
        )
        total_cents = order_totals.total_cents if order_totals else subtotal_cents + tip_amt
        receipt_adjustments = adjustments_by_order.get(order.id or 0, [])
        receipt_service_cents = order_totals.service_charge_cents if order_totals else 0
        receipt_tax_cents = order_totals.tax_cents if order_totals else 0
        if order.refund_basis and "paid_cents" in order.refund_basis:
            total_cents = order.refund_basis["paid_cents"]
            paid_lines = order.refund_basis["lines"].values()
            subtotal_cents = sum(line["subtotal_cents"] for line in paid_lines)
            receipt_service_cents = sum(line["service_charge_cents"] for line in paid_lines)
            receipt_tax_cents = sum(line["tax_cents"] for line in paid_lines)
        refunded_cents = sum(max(0, int(row.amount_cents or 0)) for row in receipt_adjustments)
        has_void = any(
            row.adjustment_type == models.ReceiptAdjustmentType.receipt_void
            for row in receipt_adjustments
        )
        if has_void:
            receipt_status = "voided"
        elif refunded_cents >= total_cents and refunded_cents > 0:
            receipt_status = "refunded"
        elif refunded_cents > 0:
            receipt_status = "partially_refunded"
        elif order.paid_at is not None or order.status == models.OrderStatus.paid:
            receipt_status = "paid"
        elif order.status == models.OrderStatus.cancelled:
            receipt_status = "cancelled"
        else:
            receipt_status = "open"

        billing_customer = None
        if order.billing_customer_id:
            bc = customers.get(order.billing_customer_id)
            if bc and bc.tenant_id == current_user.tenant_id:
                billing_customer = {
                    "id": bc.id,
                    "name": bc.name,
                    "company_name": bc.company_name,
                    "tax_id": bc.tax_id,
                    "address": bc.address,
                    "email": bc.email,
                    "phone": bc.phone,
                    "birth_date": bc.birth_date.isoformat() if bc.birth_date else None,
                }

        order_items_json: list[dict] = []
        for oi in items:
            prod = product_map.get(oi.product_id) if product_map else None
            if tenant_row:
                kid, knm, krt = resolve_order_item_kds(prod, tenant_row, station_by_id)
            else:
                kid, knm, krt = None, None, "kitchen"
            order_items_json.append(
                {
                    "id": oi.id,
                    "product_name": oi.product_name,
                    "quantity": oi.quantity,
                    "price_cents": oi.price_cents,
                    "notes": oi.notes,
                    "customization_answers": getattr(oi, "customization_answers", None) or None,
                    "customization_summary": getattr(oi, "customization_summary", None) or None,
                    "line_modifiers": getattr(oi, "line_modifiers", None) or None,
                    "line_modifiers_summary": getattr(oi, "line_modifiers_summary", None) or None,
                    "status": oi.status.value if hasattr(oi.status, "value") else str(oi.status),
                    "removed_by_customer": oi.removed_by_customer,
                    "removed_by_user_id": oi.removed_by_user_id,
                    "removed_at": oi.removed_at.isoformat() if oi.removed_at else None,
                    "removed_reason": oi.removed_reason,
                    "refunded_quantity": int(getattr(oi, "refunded_quantity", 0) or 0),
                    "refundable_quantity": max(
                        0,
                        int(oi.quantity) - int(getattr(oi, "refunded_quantity", 0) or 0),
                    ),
                    "tax_id": getattr(oi, "tax_id", None),
                    "tax_rate_percent": getattr(oi, "tax_rate_percent", None),
                    "tax_amount_cents": getattr(oi, "tax_amount_cents", None),
                    "category": getattr(product_map.get(oi.product_id), "category", None),
                    "kitchen_station_id": kid,
                    "kitchen_station_name": knm,
                    "kitchen_station_route": krt,
                }
            )

        tg_label = None
        if table:
            tg_label = group_labels.get(table.table_group_id)

        table_display = "Unknown"
        if getattr(order, "delivery_integration_id", None):
            table_display = "Delivery"
        elif table:
            table_display = table.name
        table_active_order_id = table.active_order_id if table else None
        table_is_active = bool(table.is_active) if table else False
        is_current_table_session = _is_order_in_current_table_session(order, table)
        if _always_open(tenant_row) and _served_paid_round(order, active_items):
            is_current_table_session = False

        row_out = {
            "id": order.id,
            "table_name": table_display,
            "table_id": table.id if table else None,
            "table_token": table.token if table else None,
            "table_is_active": table_is_active,
            "table_active_order_id": table_active_order_id,
            "is_current_table_session": is_current_table_session,
            "always_open": _always_open(tenant_row),
            "status": computed_status.value,
            "notes": order.notes,
            "session_id": order.session_id,
            "customer_name": order.customer_name,
            "billing_customer_id": order.billing_customer_id,
            "billing_customer": billing_customer,
            "created_at": order.created_at.isoformat(),
            "paid_at": order.paid_at.isoformat() if order.paid_at else None,
            "payment_method": order.payment_method,
            "payment_before_prep": order.payment_before_prep,
            "requires_hitpay": order.requires_hitpay,
            "counter_payment_requested": _counter_payment_requested(order),
            "counter_payment_group": order.counter_payment_group,
            "staff_bill_held": _staff_bill_held(order),
            "prep_released_at": order.prep_released_at.isoformat() if order.prep_released_at else None,
            "online_checkout_started": bool(order.hitpay_checkout_started_at and not order.staff_terminal_checkout),
            "staff_terminal_checkout": order.staff_terminal_checkout,
            "staff_urgent": bool(getattr(order, "staff_urgent", False)),
            "items": order_items_json,
            "subtotal_cents": subtotal_cents,
            "service_charge_percent": order_totals.service_charge_percent if order_totals else 0,
            "service_charge_cents": receipt_service_cents,
            "tax_cents": receipt_tax_cents,
            "tip_percent_applied": getattr(order, "tip_percent_applied", None),
            "tip_amount_cents": getattr(order, "tip_amount_cents", None),
            "tip_attributed_user_id": getattr(order, "tip_attributed_user_id", None),
            "total_cents": total_cents,
            "receipt_number": f"R-{int(order.id or 0):06d}",
            "receipt_status": receipt_status,
            "refunded_cents": refunded_cents,
            "net_total_cents": max(0, total_cents - refunded_cents),
            "receipt_adjustments": [
                {
                    "id": row.id,
                    "type": row.adjustment_type.value,
                    "order_item_id": row.order_item_id,
                    "quantity": row.quantity,
                    "amount_cents": row.amount_cents,
                    "reason": row.reason,
                    "created_at": row.created_at.isoformat(),
                    "created_by_user_id": row.created_by_user_id,
                    "created_by_name": (
                        adjustment_users[row.created_by_user_id].full_name
                        or adjustment_users[row.created_by_user_id].email
                    )
                    if row.created_by_user_id in adjustment_users
                    else None,
                }
                for row in receipt_adjustments
            ],
            "removed_items_count": len([item for item in all_items if item.removed_by_customer])
        }
        if tg_label:
            row_out["table_group_label"] = tg_label
        if include_refunds is True and not kitchen_view:
            row_out["verified_refunds_enabled"] = refunds_enabled
            if show_refunds:
                row_out["refund_attempts"] = refunds_by_order.get(order.id, [])
        result.append(row_out)
    
    return result


@app.put("/orders/{order_id}/status")
def update_order_status(
    order_id: int,
    status_update: models.OrderStatusUpdate,
    current_user: Annotated[models.User, Depends(require_permission(Permission.ORDER_UPDATE_STATUS))],
    session: Session = Depends(get_session),
) -> dict:
    order = session.exec(
        select(models.Order).where(
            models.Order.id == order_id,
            models.Order.tenant_id == current_user.tenant_id,
        ).with_for_update()
    ).first()

    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    if order.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Order not found")
    if order.payment_before_prep:
        raise HTTPException(status_code=409, detail="Use item preparation actions after payment, or the receipt workflow for corrections.")
    if order.refund_basis and status_update.status in {models.OrderStatus.cancelled, models.OrderStatus.paid}:
        raise HTTPException(409, "Use the payment or receipt workflow to change financial status.")

    # Update order status
    order.status = status_update.status

    # For backward compatibility: if updating order-level status, update all active items
    # Map order status to item status
    items = session.exec(select(models.OrderItem).where(models.OrderItem.order_id == order_id)).all()
    active_items = [item for item in items if not item.removed_by_customer]
    
    if active_items:
        status_mapping = {
            models.OrderStatus.pending: models.OrderItemStatus.pending,
            models.OrderStatus.preparing: models.OrderItemStatus.preparing,
            models.OrderStatus.ready: models.OrderItemStatus.ready,
            models.OrderStatus.completed: models.OrderItemStatus.delivered,  # completed = all items delivered
            models.OrderStatus.partially_delivered: models.OrderItemStatus.delivered,  # Partial delivery
        }
        
        item_status = status_mapping.get(status_update.status)
        if item_status:
            for item in active_items:
                # Only update if item is not already delivered
                if item.status != models.OrderItemStatus.delivered:
                    item.status = item_status
                    item.status_updated_at = datetime.now(timezone.utc)
                    if item_status == models.OrderItemStatus.ready:
                        item.prepared_by_user_id = current_user.id
                    elif item_status == models.OrderItemStatus.delivered:
                        item.delivered_by_user_id = current_user.id
                    session.add(item)
    
    session.add(order)
    session.commit()

    # Publish status update
    table = session.exec(select(models.Table).where(models.Table.id == order.table_id)).first()
    publish_order_update(current_user.tenant_id, {
        "type": "status_update",
        "order_id": order.id,
        "table_name": table.name if table else "Unknown",
        "status": order.status.value
    }, table_id=order.table_id)
    
    return {"status": "updated", "order_id": order.id, "new_status": order.status.value}


@app.post("/orders/{order_id}/prepare-terminal-payment", responses={
    200: {"description": "Terminal selected without waiting for old HitPay link closure."},
})
def prepare_terminal_payment(
    order_id: int,
    background_tasks: BackgroundTasks,
    current_user: Annotated[models.User, Depends(require_permission(Permission.ORDER_MARK_PAID))],
    session: Session = Depends(get_session),
) -> dict:
    """Switch an active online draft to terminal before staff collect payment."""
    order = session.exec(select(models.Order).where(
        models.Order.id == order_id, models.Order.tenant_id == current_user.tenant_id,
    ).with_for_update()).first()
    if not order:
        raise HTTPException(404, "Order not found.")
    table = session.get(models.Table, order.table_id) if order.table_id else None
    if (not _awaiting_prep_release(order) or _order_is_settled(order) or not table
            or not _live_round(session, order, table)
            or order.deleted_at or order.status == models.OrderStatus.cancelled
            or not (order.requires_hitpay or order.hitpay_checkout_started_at or order.staff_terminal_checkout)):
        raise HTTPException(409, "This bill cannot be switched to terminal payment.")
    tenant = session.get(models.Tenant, order.tenant_id)
    if not tenant:
        raise HTTPException(404, "Restaurant not found.")
    total_cents = calculate_order_totals(order.items, tenant=tenant, order=order).total_cents
    if total_cents <= 0:
        raise HTTPException(409, "This order has no amount due.")
    if not order.staff_terminal_checkout:
        cleanup = bool(order.hitpay_checkout_started_at)
        if cleanup:
            order.hitpay_checkout_superseded = True
            order.hitpay_checkout_url = None
            _track_retired_checkout(session, order)
        order.staff_terminal_checkout = True
        session.add(order)
        tenant_id, table_id, staff_id = order.tenant_id, order.table_id, current_user.id
        session.commit()
        if cleanup:
            background_tasks.add_task(_close_cancelled_hitpay_link, order_id)
        logger.info("Staff switched order to terminal: tenant=%s order=%s staff=%s", tenant_id, order_id, staff_id)
        publish_order_update(tenant_id, {"type": "payment_method_changed", "order_id": order_id}, table_id=table_id)
    return {"order_id": order_id, "total_cents": total_cents, "status": "terminal_ready"}


@app.put("/tables/{table_id}/counter-payment")
def record_counter_payment(
    table_id: int,
    payment: models.CounterBillPayment,
    current_user: Annotated[models.User, Depends(require_permission(Permission.ORDER_MARK_PAID))],
    session: Session = Depends(get_session),
) -> dict:
    """Settle exactly the QR counter rounds reviewed by the cashier, in one transaction."""
    tenant_id = current_user.tenant_id
    tenant = session.get(models.Tenant, tenant_id)
    table = session.exec(select(models.Table).where(
        models.Table.id == table_id, models.Table.tenant_id == tenant_id,
    ).with_for_update()).first()
    if not table or not _always_open(tenant):
        raise HTTPException(404, "Table not found.")
    expected = {part.order_id: part.total_cents for part in payment.orders}
    if len(expected) != len(payment.orders) or sum(expected.values()) != payment.expected_total_cents:
        raise HTTPException(409, "Review the selected orders and combined amount.")
    method = _normalize_order_payment_method(payment.payment_method)
    group = str(payment.checkout_id)
    orders = session.exec(select(models.Order).where(
        models.Order.tenant_id == tenant_id, models.Order.table_id == table_id,
        models.Order.id.in_(list(expected)) | (models.Order.counter_payment_group == group),
    ).order_by(models.Order.id).with_for_update().execution_options(populate_existing=True)).all()
    changed = "The selected bills changed. Check Receipts before collecting again."
    if {o.id for o in orders} != set(expected):
        raise HTTPException(409, changed)
    result = {"status": "paid", "order_ids": sorted(expected), "payment_method": method,
              "total_cents": payment.expected_total_cents, "checkout_id": group}
    if any(o.counter_payment_group for o in orders):
        if all(o.counter_payment_group == group and o.paid_at and o.payment_method == method
               and (o.refund_basis or {}).get("paid_cents") == expected[o.id] for o in orders):
            return {**result, "duplicate": True}
        raise HTTPException(409, changed)
    item_count = 0
    for order in orders:
        if (not _counter_payment_requested(order) or not order.prep_released_at
                or not _is_order_in_current_table_session(order, table) or order.deleted_at
                or order.staff_terminal_checkout or order.hitpay_checkout_started_at
                or order.hitpay_payment_request_id or order.hitpay_charge_id or order.staff_hold_rounds):
            raise HTTPException(409, changed)
        totals = calculate_order_totals(order.items, tenant=tenant, order=order)
        if totals.total_cents != expected[order.id] or totals.tip_cents:
            raise HTTPException(409, changed)
        item_count += sum(_order_item_is_active(i) for i in order.items)
    if item_count > MAX_RECEIPT_ITEMS:
        raise HTTPException(409, "Too many receipt lines. Select fewer orders for this payment.")

    paid_at = datetime.now(timezone.utc)
    for order in orders:
        order.counter_payment_group = group
        _apply_manual_tender(session, tenant, order, current_user, method, paid_at, None, 0)
    job = enqueue_customer_receipt(session, tenant=tenant, table=table, order=orders[0], combined_orders=orders)
    if not job or job.payload["total_cents"] != payment.expected_total_cents or len(job.payload["items"]) != item_count:
        session.rollback()
        raise HTTPException(409, changed)
    table_name = table.name
    session.commit()
    for oid in result["order_ids"]:
        publish_order_update(tenant_id, {
            "type": "order_paid", "order_id": oid, "table_name": table_name, "table_id": table_id,
            "prep_released": False, "payment_method": method,
        }, table_id=table_id)
    return result


@app.put("/orders/{order_id}/mark-paid")
def mark_order_paid(
    order_id: int,
    payment_data: models.OrderMarkPaid,
    current_user: Annotated[models.User, Depends(require_permission(Permission.ORDER_MARK_PAID))],
    session: Session = Depends(get_session)
) -> dict:
    """Mark order as paid manually (for cash/terminal payments)."""
    order = session.exec(
        select(models.Order).where(
            models.Order.id == order_id,
            models.Order.tenant_id == current_user.tenant_id
        ).with_for_update()
    ).first()
    
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    return _record_manual_payment(session, order, current_user, payment_data)


def _record_manual_payment(
    session: Session, order: models.Order, current_user: models.User, payment_data: models.OrderMarkPaid,
    *, alongside_qr_id: int | None = None,
) -> dict:
    order_id = order.id
    if order.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Order not found")
    if order.status == models.OrderStatus.paid or order.paid_at:
        raise HTTPException(status_code=400, detail="Order is already paid.")
    if order.status == models.OrderStatus.cancelled:
        raise HTTPException(status_code=400, detail="Cannot mark a cancelled order as paid.")
    method = _normalize_order_payment_method(payment_data.payment_method)
    if order.requires_hitpay and not order.staff_terminal_checkout:
        raise HTTPException(409, "This QR order must be paid through HitPay.")
    if order.payment_before_prep:
        if order.hitpay_checkout_started_at and not order.staff_terminal_checkout:
            raise HTTPException(status_code=409, detail="An online checkout is already in progress. Check it before collecting another payment.")
        if method not in {"cash", "terminal"}:
            raise HTTPException(status_code=400, detail="Only cash or confirmed terminal payments can be recorded manually.")
    
    tenant = session.get(models.Tenant, current_user.tenant_id)
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")
    if order.staff_terminal_checkout and method != "terminal":
        raise HTTPException(409, "Record the confirmed terminal payment for the current bill total.")
    expected = payment_data.expected_total_cents
    if order.payment_before_prep or order.staff_terminal_checkout or expected is not None:
        current_total = calculate_order_totals(order.items, tenant=tenant, order=order).total_cents
        if expected is None or expected != current_total:
            raise HTTPException(409, "Bill total changed. Refresh the bill and confirm the amount before taking payment.")
    tip_pct, tip_amt = _resolve_tip_for_mark_paid(
        session, tenant, order_id, payment_data
    )

    _apply_manual_tender(session, tenant, order, current_user, method, datetime.now(timezone.utc), tip_pct, tip_amt)
    table = session.get(models.Table, order.table_id) if order.table_id else None
    releasing_prep = _awaiting_prep_release(order)
    _release_paid_first_order(session, tenant, order, table, alongside_qr_id=alongside_qr_id)
    enqueue_customer_receipt(
        session,
        tenant=tenant,
        table=table,
        order=order,
    )
    session.commit()

    # Publish update
    publish_order_update(current_user.tenant_id, {
        "type": "order_paid",
        "order_id": order.id,
        "table_name": table.name if table else "Unknown",
        "prep_released": releasing_prep,
        "payment_method": order.payment_method
    }, table_id=order.table_id)

    return {
        "status": "paid",
        "order_id": order.id,
        "payment_method": order.payment_method,
        "paid_at": order.paid_at.isoformat(),
        "tip_percent_applied": order.tip_percent_applied,
        "tip_amount_cents": order.tip_amount_cents,
    }


def _apply_manual_tender(session: Session, tenant: models.Tenant, order: models.Order,
                         current_user: models.User, method: str, paid_at: datetime,
                         tip_pct: int | None, tip_amt: int) -> None:
    # Preserve bill_requested_at and the original per-order refund basis, even for grouped cash/card.
    order.status = models.OrderStatus.paid
    order.paid_at = paid_at
    order.paid_by_user_id = current_user.id
    order.payment_method = method
    order.tip_percent_applied = tip_pct
    order.tip_amount_cents = tip_amt or None
    order.tip_attributed_user_id = _effective_waiter_for_tip(session, order)
    if method in {"cash", "terminal"} and (order.payment_before_prep or verified_refunds_enabled(order.tenant_id)):
        snapshot_refund_basis(order, tenant, order.items)
    session.add(order)


@app.put("/orders/{order_id}/finish")
def finish_order(
    order_id: int,
    payment_data: models.OrderMarkPaid,
    current_user: Annotated[
        models.User,
        Depends(require_permission(Permission.ORDER_UPDATE_STATUS, Permission.ORDER_MARK_PAID)),
    ],
    session: Session = Depends(get_session),
) -> dict:
    """Mark all active line items as delivered and the order as paid in one step (fast checkout)."""
    order = session.exec(
        select(models.Order).where(
            models.Order.id == order_id,
            models.Order.tenant_id == current_user.tenant_id,
        ).with_for_update()
    ).first()

    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    if order.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Order not found")
    if order.status == models.OrderStatus.paid or order.paid_at:
        raise HTTPException(status_code=400, detail="Order is already paid.")
    if order.status == models.OrderStatus.cancelled:
        raise HTTPException(status_code=400, detail="Cannot finish a cancelled order.")
    if order.payment_before_prep:
        raise HTTPException(status_code=409, detail="Collect payment first, then mark items served when they are delivered.")

    tenant = session.get(models.Tenant, current_user.tenant_id)
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")
    tip_pct, tip_amt = _resolve_tip_for_mark_paid(
        session, tenant, order_id, payment_data
    )

    items = session.exec(select(models.OrderItem).where(models.OrderItem.order_id == order_id)).all()
    active_items = [item for item in items if not item.removed_by_customer]
    now = datetime.now(timezone.utc)
    for item in active_items:
        if item.status == models.OrderItemStatus.cancelled:
            continue
        if item.status != models.OrderItemStatus.delivered:
            item.status = models.OrderItemStatus.delivered
            item.status_updated_at = now
            item.delivered_by_user_id = current_user.id
            session.add(item)

    order.status = models.OrderStatus.paid
    order.paid_at = now
    order.paid_by_user_id = current_user.id
    order.payment_method = _normalize_order_payment_method(payment_data.payment_method)
    order.tip_percent_applied = tip_pct
    order.tip_amount_cents = tip_amt if tip_amt else None
    order.tip_attributed_user_id = _effective_waiter_for_tip(session, order)

    if order.payment_method in {"cash", "terminal"} and verified_refunds_enabled(order.tenant_id):
        snapshot_refund_basis(order, tenant, items)
    session.add(order)
    table = session.get(models.Table, order.table_id) if order.table_id else None
    enqueue_customer_receipt(
        session,
        tenant=tenant,
        table=table,
        order=order,
    )
    session.commit()

    publish_order_update(
        current_user.tenant_id,
        {
            "type": "order_paid",
            "order_id": order.id,
            "table_name": table.name if table else "Unknown",
            "payment_method": order.payment_method,
        },
        table_id=order.table_id,
    )

    return {
        "status": "paid",
        "order_id": order.id,
        "payment_method": order.payment_method,
        "paid_at": order.paid_at.isoformat(),
        "tip_percent_applied": order.tip_percent_applied,
        "tip_amount_cents": order.tip_amount_cents,
    }


@app.put("/orders/{order_id}/unmark-paid")
def unmark_order_paid(
    order_id: int,
    current_user: Annotated[models.User, Depends(require_permission(Permission.ORDER_MARK_PAID))],
    session: Session = Depends(get_session)
) -> dict:
    """Unmark order as paid (clear paid mark only; order status is restored from item statuses)."""
    order = session.exec(
        select(models.Order).where(
            models.Order.id == order_id,
            models.Order.tenant_id == current_user.tenant_id
        ).with_for_update()
    ).first()

    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    if order.refund_basis:
        raise HTTPException(409, "This payment has a recorded receipt snapshot. Use Receipts to refund it.")
    if order.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Order not found")
    if order.payment_before_prep:
        raise HTTPException(status_code=409, detail="Paid-first orders require the receipt correction workflow.")
    if order.status == models.OrderStatus.cancelled:
        raise HTTPException(status_code=400, detail="Cannot unmark a cancelled order.")
    if order.status != models.OrderStatus.paid and order.paid_at is None:
        raise HTTPException(status_code=400, detail="Order is not paid.")
    existing_adjustment = session.exec(
        select(models.ReceiptAdjustment).where(
            models.ReceiptAdjustment.tenant_id == current_user.tenant_id,
            models.ReceiptAdjustment.order_id == order_id,
        )
    ).first()
    if existing_adjustment:
        raise HTTPException(
            status_code=409,
            detail="A receipt with a refund or void cannot be marked unpaid.",
        )

    # Clear the paid mark only
    order.paid_at = None
    order.refund_basis = None
    order.paid_by_user_id = None
    order.payment_method = None
    order.tip_percent_applied = None
    order.tip_amount_cents = None
    order.tip_attributed_user_id = None
    # Restore workflow status from items (do not leave status as 'paid')
    items = session.exec(select(models.OrderItem).where(models.OrderItem.order_id == order_id)).all()
    order.status = compute_order_status_from_items(list(items))

    session.add(order)
    session.commit()

    table = session.exec(select(models.Table).where(models.Table.id == order.table_id)).first()
    publish_order_update(current_user.tenant_id, {
        "type": "status_update",
        "order_id": order.id,
        "table_name": table.name if table else "Unknown",
        "status": order.status.value
    }, table_id=order.table_id)

    return {"status": "unmarked", "order_id": order.id, "new_status": order.status.value}


@app.delete("/orders/{order_id}")
def delete_order(
    order_id: int,
    current_user: Annotated[models.User, Depends(require_permission(Permission.ORDER_DELETE))],
    session: Session = Depends(get_session)
) -> dict:
    """Soft-delete an order: remove from orders list and from book-keeping (reports). For test/cleanup."""
    order = session.exec(
        select(models.Order).where(
            models.Order.id == order_id,
            models.Order.tenant_id == current_user.tenant_id,
        ).with_for_update()
    ).first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    if order.payment_before_prep:
        raise HTTPException(status_code=409, detail="Paid-first orders must be cancelled or refunded, not deleted.")
    if order.deleted_at is not None:
        raise HTTPException(status_code=400, detail="Order is already deleted")
    if order.paid_at is not None or order.status == models.OrderStatus.paid:
        raise HTTPException(
            status_code=409,
            detail="Paid receipts cannot be deleted. Use the Receipts void workflow.",
        )

    order.deleted_at = datetime.now(timezone.utc)
    order.deleted_by_user_id = current_user.id
    order.table_id = None
    # Unlink from table so it no longer appears as active order
    tables = session.exec(
        select(models.Table).where(
            models.Table.tenant_id == current_user.tenant_id,
            models.Table.active_order_id == order_id,
        )
    ).all()
    for table in tables:
        table.active_order_id = None
        session.add(table)
    session.add(order)
    session.commit()
    return {"status": "deleted", "order_id": order.id}


def _active_receipt_items(session: Session, order_id: int) -> list[models.OrderItem]:
    return [
        item
        for item in session.exec(
            select(models.OrderItem).where(models.OrderItem.order_id == order_id)
        ).all()
        if not item.removed_by_customer
        and item.removed_by_user_id is None
        and item.status != models.OrderItemStatus.cancelled
    ]


def _remaining_receipt_total_cents(
    tenant: models.Tenant,
    order: models.Order,
    items: list[models.OrderItem],
) -> int:
    remaining_items: list[models.OrderItem] = []
    for item in items:
        remaining_quantity = max(
            0,
            int(item.quantity) - int(getattr(item, "refunded_quantity", 0) or 0),
        )
        if remaining_quantity <= 0:
            continue
        item_copy = copy(item)
        item_copy.quantity = remaining_quantity
        remaining_items.append(item_copy)
    return calculate_order_totals(
        remaining_items,
        tenant=tenant,
        order=order,
        tip_cents=int(order.tip_amount_cents or 0),
    ).total_cents


def _receipt_has_void(session: Session, tenant_id: int, order_id: int) -> bool:
    return session.exec(
        select(models.ReceiptAdjustment).where(
            models.ReceiptAdjustment.tenant_id == tenant_id,
            models.ReceiptAdjustment.order_id == order_id,
            models.ReceiptAdjustment.adjustment_type
            == models.ReceiptAdjustmentType.receipt_void,
        )
    ).first() is not None


@app.post("/receipts/{order_id}/items/{item_id}/refund")
def refund_receipt_item(
    order_id: int,
    item_id: int,
    body: models.ReceiptItemRefundRequest,
    current_user: Annotated[
        models.User, Depends(require_permission(Permission.RECEIPT_ADJUST))
    ],
    session: Session = Depends(get_session),
) -> dict:
    """Record an audited item refund without rewriting the original paid sale."""
    order = session.exec(
        select(models.Order).where(
            models.Order.id == order_id,
            models.Order.tenant_id == current_user.tenant_id,
            models.Order.deleted_at.is_(None),
        ).with_for_update()
    ).first()
    if not order:
        raise HTTPException(status_code=404, detail="Receipt not found")
    if verified_refunds_enabled(order.tenant_id) or session.exec(select(models.ReceiptRefund.id).where(
        models.ReceiptRefund.tenant_id == order.tenant_id, models.ReceiptRefund.order_id == order.id,
    )).first() is not None:
        raise HTTPException(409, "Use the verified refund workflow for this receipt.")
    if order.paid_at is None and order.status != models.OrderStatus.paid:
        raise HTTPException(status_code=409, detail="Only paid receipts can be refunded.")
    if _receipt_has_void(session, current_user.tenant_id, order_id):
        raise HTTPException(status_code=409, detail="This receipt has already been voided.")

    item = session.exec(
        select(models.OrderItem).where(
            models.OrderItem.id == item_id,
            models.OrderItem.order_id == order_id,
        )
    ).first()
    if not item or item.removed_by_customer or item.removed_by_user_id is not None:
        raise HTTPException(status_code=404, detail="Receipt item not found")

    refunded_quantity = int(getattr(item, "refunded_quantity", 0) or 0)
    refundable_quantity = max(0, int(item.quantity) - refunded_quantity)
    if body.quantity > refundable_quantity:
        raise HTTPException(
            status_code=409,
            detail=f"Only {refundable_quantity} unit(s) remain refundable.",
        )

    tenant = session.get(models.Tenant, current_user.tenant_id)
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")
    active_items = _active_receipt_items(session, order_id)
    before_cents = _remaining_receipt_total_cents(tenant, order, active_items)
    item.refunded_quantity = refunded_quantity + body.quantity
    after_cents = _remaining_receipt_total_cents(tenant, order, active_items)
    refund_cents = max(0, before_cents - after_cents)

    adjustment = models.ReceiptAdjustment(
        tenant_id=current_user.tenant_id,
        order_id=order_id,
        order_item_id=item_id,
        adjustment_type=models.ReceiptAdjustmentType.item_refund,
        quantity=body.quantity,
        amount_cents=refund_cents,
        reason=body.reason.strip(),
        created_by_user_id=current_user.id,
    )
    session.add(item)
    session.add(adjustment)
    session.commit()
    session.refresh(adjustment)

    publish_order_update(
        current_user.tenant_id,
        {
            "type": "receipt_item_refunded",
            "order_id": order_id,
            "item_id": item_id,
            "quantity": body.quantity,
            "amount_cents": refund_cents,
        },
        table_id=order.table_id,
    )
    return {
        "status": "item_refunded",
        "adjustment_id": adjustment.id,
        "order_id": order_id,
        "item_id": item_id,
        "quantity": body.quantity,
        "amount_cents": refund_cents,
        "remaining_receipt_cents": after_cents,
    }


@app.post("/receipts/{order_id}/void")
def void_receipt(
    order_id: int,
    body: models.ReceiptVoidRequest,
    current_user: Annotated[
        models.User, Depends(require_permission(Permission.RECEIPT_ADJUST))
    ],
    session: Session = Depends(get_session),
) -> dict:
    """Void a receipt and record the remaining paid value as an audited refund."""
    order = session.exec(
        select(models.Order).where(
            models.Order.id == order_id,
            models.Order.tenant_id == current_user.tenant_id,
            models.Order.deleted_at.is_(None),
        ).with_for_update()
    ).first()
    if not order:
        raise HTTPException(status_code=404, detail="Receipt not found")
    if _order_is_settled(order) and (
        verified_refunds_enabled(order.tenant_id) or session.exec(select(models.ReceiptRefund.id).where(
            models.ReceiptRefund.tenant_id == order.tenant_id, models.ReceiptRefund.order_id == order.id,
        )).first() is not None
    ):
        raise HTTPException(409, "Paid receipts must be refunded against the original payment, not voided.")
    if not _order_is_settled(order):
        _guard_frozen_paid_first_order(order)
    if _receipt_has_void(session, current_user.tenant_id, order_id):
        raise HTTPException(status_code=409, detail="This receipt has already been voided.")

    tenant = session.get(models.Tenant, current_user.tenant_id)
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")
    active_items = _active_receipt_items(session, order_id)
    was_paid = order.paid_at is not None or order.status == models.OrderStatus.paid
    void_amount_cents = (
        _remaining_receipt_total_cents(tenant, order, active_items) if was_paid else 0
    )
    if was_paid:
        for item in active_items:
            item.refunded_quantity = item.quantity
            session.add(item)

    adjustment = models.ReceiptAdjustment(
        tenant_id=current_user.tenant_id,
        order_id=order_id,
        adjustment_type=models.ReceiptAdjustmentType.receipt_void,
        amount_cents=void_amount_cents,
        reason=body.reason.strip(),
        created_by_user_id=current_user.id,
    )
    order.status = models.OrderStatus.cancelled
    order.cancelled_at = datetime.now(timezone.utc)
    order.cancelled_by = "staff"
    session.add(order)
    session.add(adjustment)
    session.commit()
    session.refresh(adjustment)

    publish_order_update(
        current_user.tenant_id,
        {
            "type": "receipt_voided",
            "order_id": order_id,
            "amount_cents": void_amount_cents,
        },
        table_id=order.table_id,
    )
    return {
        "status": "voided",
        "adjustment_id": adjustment.id,
        "order_id": order_id,
        "amount_cents": void_amount_cents,
        "payment_reversal_required": was_paid,
    }


@app.put("/orders/{order_id}/billing-customer")
def set_order_billing_customer(
    order_id: int,
    body: models.OrderBillingCustomerSet,
    current_user: Annotated[models.User, Depends(require_permission(Permission.ORDER_READ))],
    session: Session = Depends(get_session)
) -> dict:
    """Set or clear the billing customer for an order."""
    order = session.exec(
        select(models.Order).where(
            models.Order.id == order_id,
            models.Order.tenant_id == current_user.tenant_id
        )
    ).first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    if order.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Order not found")
    customer_id = body.billing_customer_id
    if customer_id is not None:
        customer = session.get(models.BillingCustomer, customer_id)
        if not customer or customer.tenant_id != current_user.tenant_id:
            raise HTTPException(status_code=404, detail="Billing customer not found")
    order.billing_customer_id = customer_id
    session.add(order)
    session.commit()
    return {"order_id": order.id, "billing_customer_id": order.billing_customer_id}


@app.get("/orders/{order_id}/fiscal-invoice")
def get_order_fiscal_invoice(
    order_id: int,
    current_user: Annotated[models.User, Depends(require_permission(Permission.ORDER_READ))],
    session: Session = Depends(get_session),
) -> dict:
    """Return persisted fiscal invoice metadata for an order (tenant-scoped)."""
    order = session.exec(
        select(models.Order).where(
            models.Order.id == order_id,
            models.Order.tenant_id == current_user.tenant_id,
        )
    ).first()
    if not order or order.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Order not found")
    fi = session.exec(
        select(models.FiscalInvoice).where(
            models.FiscalInvoice.tenant_id == current_user.tenant_id,
            models.FiscalInvoice.order_id == order.id,
        )
    ).first()
    if not fi:
        raise HTTPException(status_code=404, detail="Fiscal invoice not found")
    return fiscal_invoice_public_dict(fi)


@app.post("/orders/{order_id}/fiscal-invoice/issue")
def issue_order_fiscal_invoice(
    order_id: int,
    current_user: Annotated[models.User, Depends(require_permission(Permission.ORDER_READ))],
    session: Session = Depends(get_session),
) -> dict:
    """Issue or return existing fiscal invoice for an order (idempotent per order)."""
    tenant = session.exec(
        select(models.Tenant).where(models.Tenant.id == current_user.tenant_id)
    ).first()
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")
    order = session.exec(
        select(models.Order).where(
            models.Order.id == order_id,
            models.Order.tenant_id == current_user.tenant_id,
        )
    ).first()
    if not order or order.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Order not found")
    fi = issue_or_get_fiscal_invoice(session, tenant, order)
    session.commit()
    session.refresh(fi)
    return fiscal_invoice_public_dict(fi)


@app.put("/orders/{order_id}/staff-urgent")
def set_order_staff_urgent(
    order_id: int,
    body: models.OrderStaffUrgentUpdate,
    current_user: Annotated[models.User, Depends(require_permission(Permission.ORDER_UPDATE_STATUS))],
    session: Session = Depends(get_session),
) -> dict:
    """Mark or clear kitchen urgency (guest waiting for food)."""
    order = session.exec(
        select(models.Order).where(
            models.Order.id == order_id,
            models.Order.tenant_id == current_user.tenant_id,
        )
    ).first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    if order.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Order not found")
    if order.status in (models.OrderStatus.cancelled,):
        raise HTTPException(status_code=400, detail="Cannot change urgency on cancelled orders")

    order.staff_urgent = bool(body.urgent)
    session.add(order)
    session.commit()

    table = session.exec(
        select(models.Table).where(models.Table.id == order.table_id)
    ).first()
    publish_order_update(
        current_user.tenant_id,
        {
            "type": "order_urgent_updated",
            "order_id": order.id,
            "staff_urgent": order.staff_urgent,
            "table_name": table.name if table else None,
        },
        table_id=order.table_id,
    )
    return {"order_id": order.id, "staff_urgent": order.staff_urgent}


# ---------- Billing customers ----------


@app.get("/billing-customers")
def list_billing_customers(
    current_user: Annotated[models.User, Depends(require_permission(Permission.BILLING_CUSTOMER_READ))],
    search: str | None = Query(None, description="Search by name, company_name, tax_id, email"),
    session: Session = Depends(get_session)
) -> list[dict]:
    from sqlalchemy import or_
    if search and search.strip():
        term = f"%{search.strip()}%"
        q = select(models.BillingCustomer).where(
            models.BillingCustomer.tenant_id == current_user.tenant_id
        ).where(
            or_(
                models.BillingCustomer.name.ilike(term),
                models.BillingCustomer.company_name.ilike(term),
                models.BillingCustomer.tax_id.ilike(term),
                models.BillingCustomer.email.ilike(term),
            )
        ).order_by(models.BillingCustomer.name.asc())
    else:
        q = select(models.BillingCustomer).where(
            models.BillingCustomer.tenant_id == current_user.tenant_id
        ).order_by(models.BillingCustomer.name.asc())
    customers = session.exec(q).all()
    return [
        {
            "id": c.id,
            "name": c.name,
            "company_name": c.company_name,
            "tax_id": c.tax_id,
            "address": c.address,
            "email": c.email,
            "phone": c.phone,
            "birth_date": c.birth_date.isoformat() if c.birth_date else None,
            "created_at": c.created_at.isoformat(),
        }
        for c in customers
    ]


@app.post("/billing-customers")
def create_billing_customer(
    body: models.BillingCustomerCreate,
    current_user: Annotated[models.User, Depends(require_permission(Permission.BILLING_CUSTOMER_WRITE))],
    session: Session = Depends(get_session)
) -> dict:
    customer = models.BillingCustomer(
        tenant_id=current_user.tenant_id,
        name=body.name,
        company_name=body.company_name,
        tax_id=body.tax_id,
        address=body.address,
        email=body.email,
        phone=body.phone,
        birth_date=body.birth_date,
    )
    session.add(customer)
    session.commit()
    session.refresh(customer)
    return {
        "id": customer.id,
        "name": customer.name,
        "company_name": customer.company_name,
        "tax_id": customer.tax_id,
        "address": customer.address,
        "email": customer.email,
        "phone": customer.phone,
        "birth_date": customer.birth_date.isoformat() if customer.birth_date else None,
        "created_at": customer.created_at.isoformat(),
    }


@app.get("/billing-customers/{customer_id}")
def get_billing_customer(
    customer_id: int,
    current_user: Annotated[models.User, Depends(require_permission(Permission.BILLING_CUSTOMER_READ))],
    session: Session = Depends(get_session)
) -> dict:
    customer = session.exec(
        select(models.BillingCustomer).where(
            models.BillingCustomer.id == customer_id,
            models.BillingCustomer.tenant_id == current_user.tenant_id
        )
    ).first()
    if not customer:
        raise HTTPException(status_code=404, detail="Billing customer not found")
    return {
        "id": customer.id,
        "name": customer.name,
        "company_name": customer.company_name,
        "tax_id": customer.tax_id,
        "address": customer.address,
        "email": customer.email,
        "phone": customer.phone,
        "birth_date": customer.birth_date.isoformat() if customer.birth_date else None,
        "created_at": customer.created_at.isoformat(),
    }


@app.put("/billing-customers/{customer_id}")
def update_billing_customer(
    customer_id: int,
    body: models.BillingCustomerUpdate,
    current_user: Annotated[models.User, Depends(require_permission(Permission.BILLING_CUSTOMER_WRITE))],
    session: Session = Depends(get_session)
) -> dict:
    customer = session.exec(
        select(models.BillingCustomer).where(
            models.BillingCustomer.id == customer_id,
            models.BillingCustomer.tenant_id == current_user.tenant_id
        )
    ).first()
    if not customer:
        raise HTTPException(status_code=404, detail="Billing customer not found")
    if body.name is not None:
        customer.name = body.name
    if body.company_name is not None:
        customer.company_name = body.company_name
    if body.tax_id is not None:
        customer.tax_id = body.tax_id
    if body.address is not None:
        customer.address = body.address
    if body.email is not None:
        customer.email = body.email
    if body.phone is not None:
        customer.phone = body.phone
    _bc_upd = body.model_dump(exclude_unset=True)
    if "birth_date" in _bc_upd:
        customer.birth_date = _bc_upd["birth_date"]
    customer.updated_at = datetime.now(timezone.utc)
    session.add(customer)
    session.commit()
    session.refresh(customer)
    return {
        "id": customer.id,
        "name": customer.name,
        "company_name": customer.company_name,
        "tax_id": customer.tax_id,
        "address": customer.address,
        "email": customer.email,
        "phone": customer.phone,
        "birth_date": customer.birth_date.isoformat() if customer.birth_date else None,
        "created_at": customer.created_at.isoformat(),
    }


@app.delete("/billing-customers/{customer_id}")
def delete_billing_customer(
    customer_id: int,
    current_user: Annotated[models.User, Depends(require_permission(Permission.BILLING_CUSTOMER_WRITE))],
    session: Session = Depends(get_session)
) -> None:
    customer = session.exec(
        select(models.BillingCustomer).where(
            models.BillingCustomer.id == customer_id,
            models.BillingCustomer.tenant_id == current_user.tenant_id
        )
    ).first()
    if not customer:
        raise HTTPException(status_code=404, detail="Billing customer not found")
    session.delete(customer)
    session.commit()
    return None


@app.put("/orders/{order_id}/items/{item_id}/status")
def update_order_item_status(
    order_id: int,
    item_id: int,
    status_update: models.OrderItemStatusUpdate,
    current_user: Annotated[models.User, Depends(require_permission(Permission.ORDER_ITEM_STATUS))],
    session: Session = Depends(get_session)
) -> dict:
    """Update individual order item status (restaurant staff)."""
    serving_table = None
    if status_update.status == models.OrderItemStatus.delivered and _always_open(session.get(models.Tenant, current_user.tenant_id)):
        serving_table = session.exec(select(models.Table).join(models.Order, models.Order.table_id == models.Table.id).where(
            models.Table.tenant_id == current_user.tenant_id, models.Order.id == order_id,
        ).with_for_update(of=models.Table)).first()
    order = session.exec(
        select(models.Order).where(
            models.Order.id == order_id,
            models.Order.tenant_id == current_user.tenant_id
        ).with_for_update()
    ).first()
    
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    if order.payment_before_prep and (
        not order.prep_released_at or not (order.paid_at or _counter_payment_requested(order) or _staff_bill_held(order))
        or order.status == models.OrderStatus.cancelled or order.deleted_at
    ):
        raise HTTPException(status_code=409, detail="Preparation is unavailable until payment is confirmed.")
    if order.refund_basis and status_update.status == models.OrderItemStatus.cancelled:
        raise HTTPException(409, "Use Receipts to refund paid items. Notify the kitchen separately.")
    
    item = session.exec(
        select(models.OrderItem).where(
            models.OrderItem.id == item_id,
            models.OrderItem.order_id == order_id
        )
    ).first()
    
    if not item:
        raise HTTPException(status_code=404, detail="Order item not found")
    
    # Update item status
    old_status = item.status
    item.status = status_update.status
    item.status_updated_at = datetime.now(timezone.utc)
    
    # Track who prepared/delivered
    if status_update.status == models.OrderItemStatus.ready:
        item.prepared_by_user_id = status_update.user_id or current_user.id
    elif status_update.status == models.OrderItemStatus.delivered:
        item.delivered_by_user_id = status_update.user_id or current_user.id
    
    session.add(item)
    
    # Recompute order status from items
    all_items = session.exec(select(models.OrderItem).where(models.OrderItem.order_id == order_id)).all()
    if order.status not in [models.OrderStatus.paid, models.OrderStatus.cancelled]:
        order.status = compute_order_status_from_items(all_items)
    
    session.add(order)
    if serving_table and _is_order_in_current_table_session(order, serving_table):
        _finish_served_visit(session, serving_table)
    session.commit()
    
    # Publish update
    table = session.exec(select(models.Table).where(models.Table.id == order.table_id)).first()
    publish_order_update(current_user.tenant_id, {
        "type": "item_status_update",
        "order_id": order.id,
        "item_id": item.id,
        "old_status": old_status.value if hasattr(old_status, 'value') else str(old_status),
        "new_status": item.status.value,
        "status": order.status.value if hasattr(order.status, 'value') else str(order.status),  # Include computed order status
        "table_name": table.name if table else "Unknown"
    }, table_id=order.table_id)
    
    return {
        "status": "updated",
        "order_id": order.id,
        "item_id": item.id,
        "item_status": item.status.value,
        "order_status": order.status.value
    }


@app.put("/orders/{order_id}/items/{item_id}/reset-status")
def reset_item_status(
    order_id: int,
    item_id: int,
    current_user: Annotated[models.User, Depends(require_permission(Permission.ORDER_ITEM_STATUS))],
    session: Session = Depends(get_session)
) -> dict:
    """Reset item status from preparing to pending (restaurant staff only)."""
    order = session.exec(
        select(models.Order).where(
            models.Order.id == order_id,
            models.Order.tenant_id == current_user.tenant_id
        )
    ).first()
    
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    if _awaiting_prep_release(order):
        raise HTTPException(status_code=409, detail="Preparation is unavailable until payment is confirmed.")
    
    item = session.exec(
        select(models.OrderItem).where(
            models.OrderItem.id == item_id,
            models.OrderItem.order_id == order_id
        )
    ).first()
    
    if not item:
        raise HTTPException(status_code=404, detail="Order item not found")
    
    # Validation: Can only reset from preparing to pending
    if item.status != models.OrderItemStatus.preparing:
        raise HTTPException(
            status_code=400,
            detail=f"Cannot reset status from {item.status.value}. Only 'preparing' items can be reset to 'pending'."
        )
    
    # Reset status
    old_status = item.status
    item.status = models.OrderItemStatus.pending
    item.status_updated_at = datetime.now(timezone.utc)
    item.prepared_by_user_id = None  # Clear prepared_by since we're resetting
    
    session.add(item)
    
    # Recompute order status
    all_items = session.exec(select(models.OrderItem).where(models.OrderItem.order_id == order_id)).all()
    if order.status not in [models.OrderStatus.paid, models.OrderStatus.cancelled]:
        order.status = compute_order_status_from_items(all_items)
    
    session.add(order)
    session.commit()
    
    # Publish update
    table = session.exec(select(models.Table).where(models.Table.id == order.table_id)).first()
    publish_order_update(current_user.tenant_id, {
        "type": "item_status_update",
        "order_id": order.id,
        "item_id": item.id,
        "old_status": old_status.value,
        "new_status": item.status.value,
        "status": order.status.value,
        "table_name": table.name if table else "Unknown"
    }, table_id=order.table_id)
    
    return {
        "status": "reset",
        "order_id": order.id,
        "item_id": item.id,
        "old_status": old_status.value,
        "new_status": item.status.value,
        "order_status": order.status.value
    }


def _lock_paid_first_table_for_staff_edit(session: Session, order_id: int, tenant_id: int) -> models.Table | None:
    # Match the table -> order lock order used by customer edits and order submission.
    return session.exec(select(models.Table).join(models.Order, models.Order.table_id == models.Table.id).where(
        models.Order.id == order_id, models.Order.tenant_id == tenant_id,
        models.Order.payment_before_prep.is_(True), models.Table.tenant_id == tenant_id,
    ).with_for_update(of=models.Table)).first()


def _commit_staff_item_edit(session: Session, order: models.Order, items: list[models.OrderItem],
                            event: dict) -> int:
    # Staff auth shares this session. Snapshot the event under the order lock:
    # reading expired ORM fields after commit would hold another connection
    # throughout the background task that retires the old checkout.
    active = [i for i in items if _order_item_is_active(i)]
    total = _order_total_cents_for_items(session, order, active) if active else 0
    tenant_id, table_id = order.tenant_id, order.table_id
    table = session.get(models.Table, table_id) if table_id else None
    event.update(order_id=order.id, table_name=table.name if table else "Unknown", new_total_cents=total)
    session.add(order)
    session.commit()
    publish_order_update(tenant_id, event, table_id=table_id)
    return total


@app.put("/orders/{order_id}/items/{item_id}/cancel")
def cancel_order_item_staff(
    background_tasks: BackgroundTasks,
    order_id: int,
    item_id: int,
    cancel_data: models.OrderItemCancel,
    current_user: Annotated[models.User, Depends(require_permission(Permission.ORDER_CANCEL))],
    session: Session = Depends(get_session)
) -> dict:
    """Cancel order item (restaurant staff) - requires reason if item is ready."""
    table = _lock_paid_first_table_for_staff_edit(session, order_id, current_user.tenant_id)
    order = session.exec(
        select(models.Order).where(
            models.Order.id == order_id,
            models.Order.tenant_id == current_user.tenant_id
        ).with_for_update()
    ).first()
    
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    if order.refund_basis and _order_is_settled(order):
        raise HTTPException(409, "Paid receipt lines are fixed. Use Receipts to refund and notify the kitchen separately.")
    
    item = session.exec(
        select(models.OrderItem).where(
            models.OrderItem.id == item_id,
            models.OrderItem.order_id == order_id
        )
    ).first()
    
    if not item:
        raise HTTPException(status_code=404, detail="Order item not found")
    
    # Validation: Cannot cancel delivered items
    if item.status == models.OrderItemStatus.delivered:
        raise HTTPException(status_code=400, detail="Cannot cancel delivered items")
    
    # Validation: If item is ready, reason is required (for tax authorities)
    if item.status == models.OrderItemStatus.ready and not cancel_data.reason:
        raise HTTPException(
            status_code=400,
            detail="Reason is required when cancelling ready items (required for tax reporting)"
        )
    
    _close_hitpay_before_draft_change(session, order, table, background_tasks)
    # Cancel item (soft delete)
    item.removed_by_customer = False  # Removed by staff, not customer
    item.removed_by_user_id = current_user.id
    item.removed_at = datetime.now(timezone.utc)
    item.removed_reason = cancel_data.reason
    item.cancelled_reason = cancel_data.reason  # Store for tax reporting
    item.status = models.OrderItemStatus.cancelled
    
    session.add(item)
    
    # Recompute order status and total
    all_items = session.exec(select(models.OrderItem).where(models.OrderItem.order_id == order_id)).all()
    if order.status not in [models.OrderStatus.paid, models.OrderStatus.cancelled]:
        order.status = compute_order_status_from_items(all_items)
    _release_empty_paid_first_draft(session, order, table, all_items)
    
    new_total = _commit_staff_item_edit(session, order, all_items, {
        "type": "item_cancelled", "item_id": item_id, "cancelled_by": "staff",
    })
    
    return {
        "status": "item_cancelled",
        "order_id": order_id,
        "item_id": item_id,
        "new_total_cents": new_total
    }


@app.put("/orders/{order_id}/items/{item_id}")
def update_order_item_staff(
    background_tasks: BackgroundTasks,
    order_id: int,
    item_id: int,
    item_update: models.OrderItemStaffUpdate,
    current_user: Annotated[models.User, Depends(require_permission(Permission.ORDER_REMOVE_ITEM))],
    session: Session = Depends(get_session)
) -> dict:
    """Update order item (restaurant staff) - can modify any item except delivered."""
    table = _lock_paid_first_table_for_staff_edit(session, order_id, current_user.tenant_id)
    order = session.exec(
        select(models.Order).where(
            models.Order.id == order_id,
            models.Order.tenant_id == current_user.tenant_id
        ).with_for_update()
    ).first()
    
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    if order.paid_at is not None or order.status in (
        models.OrderStatus.paid,
        models.OrderStatus.cancelled,
    ):
        raise HTTPException(
            status_code=409,
            detail="Paid or voided receipt lines cannot be edited. Use the Receipts refund workflow.",
        )
    
    item = session.exec(
        select(models.OrderItem).where(
            models.OrderItem.id == item_id,
            models.OrderItem.order_id == order_id
        )
    ).first()
    
    if not item:
        raise HTTPException(status_code=404, detail="Order item not found")
    
    # Validation: Cannot modify delivered items
    if item.status == models.OrderItemStatus.delivered:
        raise HTTPException(status_code=400, detail="Cannot modify delivered items")
    
    normalized_modifiers = (validate_and_normalize_line_modifiers(item_update.line_modifiers)
                            if item_update.line_modifiers is not None else None)
    _close_hitpay_before_draft_change(session, order, table, background_tasks)
    # Update item
    if item_update.quantity is not None:
        if item_update.quantity <= 0:
            # Remove item (soft delete)
            item.removed_by_customer = False
            item.removed_by_user_id = current_user.id
            item.removed_at = datetime.now(timezone.utc)
            item.status = models.OrderItemStatus.cancelled
        else:
            item.quantity = item_update.quantity
            item.modified_by_user_id = current_user.id
            item.modified_at = datetime.now(timezone.utc)
    
    if item_update.notes is not None:
        item.notes = item_update.notes
        item.modified_by_user_id = current_user.id
        item.modified_at = datetime.now(timezone.utc)

    if normalized_modifiers is not None:
        norm_lm, lm_summary = normalized_modifiers
        item.line_modifiers = norm_lm
        item.line_modifiers_summary = lm_summary
        item.modified_by_user_id = current_user.id
        item.modified_at = datetime.now(timezone.utc)

    session.add(item)
    
    # Recompute order status and total
    all_items = session.exec(select(models.OrderItem).where(models.OrderItem.order_id == order_id)).all()
    if order.status not in [models.OrderStatus.paid, models.OrderStatus.cancelled]:
        order.status = compute_order_status_from_items(all_items)
    _release_empty_paid_first_draft(session, order, table, all_items)
    
    quantity = item.quantity
    new_total = _commit_staff_item_edit(session, order, all_items, {
        "type": "item_updated", "item_id": item_id, "new_quantity": quantity,
    })
    
    return {
        "status": "item_updated",
        "order_id": order_id,
        "item_id": item_id,
        "new_quantity": quantity,
        "new_total_cents": new_total
    }


@app.delete("/orders/{order_id}/items/{item_id}")
def remove_order_item_staff(
    background_tasks: BackgroundTasks,
    order_id: int,
    item_id: int,
    current_user: Annotated[models.User, Depends(require_permission(Permission.ORDER_REMOVE_ITEM))],
    reason: str | None = Query(None, description="Required reason when removing ready items"),
    session: Session = Depends(get_session)
) -> dict:
    """Remove order item (restaurant staff). Reason required for ready/delivered items (audit/tax)."""
    return _remove_unpaid_lines(session, background_tasks, current_user, order_id, reason, item_id=item_id)


def _table_draft_review(session: Session, tenant_id: int, table_id: int, *, lock: bool = False):
    """Review only unsubmitted rounds. A counter request or held bill is a real sale in progress."""
    table_query = select(models.Table).where(models.Table.id == table_id, models.Table.tenant_id == tenant_id)
    table = session.exec(table_query.with_for_update() if lock else table_query).first()
    if not table or not _always_open(session.get(models.Tenant, tenant_id)):
        raise HTTPException(404, "Table not found.")
    query = select(models.Order).where(
        models.Order.table_id == table_id, models.Order.tenant_id == tenant_id,
        models.Order.payment_before_prep.is_(True), models.Order.prep_released_at.is_(None),
        models.Order.bill_requested_at.is_(None), models.Order.deleted_at.is_(None),
        models.Order.paid_at.is_(None), models.Order.status == models.OrderStatus.pending,
        models.Order.hitpay_charge_id.is_(None),
    ).order_by(models.Order.id)
    if table.activated_at:
        query = query.where((models.Order.created_at >= table.activated_at) |
                            (models.Order.id == table.active_order_id))
    candidates = session.exec(query.with_for_update() if lock else query).all() if table.is_active else []
    drafts = []
    preview = []
    revisions = []
    for order in candidates:
        if order.refund_basis or order.staff_hold_rounds or order.counter_payment_group:
            continue
        lines = select(models.OrderItem).where(models.OrderItem.order_id == order.id).order_by(models.OrderItem.id)
        items = session.exec(lines.with_for_update() if lock else lines).all()
        active = [item for item in items if _order_item_is_active(item)]
        if not active or any(item.status != models.OrderItemStatus.pending for item in active):
            continue
        if session.exec(select(models.RetiredHitPayCheckout.reference).where(
            models.RetiredHitPayCheckout.order_id == order.id,
            models.RetiredHitPayCheckout.verified_paid_at.is_not(None),
        ).limit(1)).first():
            continue
        drafts.append((order, active))
        revisions.append((_draft_revision(order), order.hitpay_checkout_reference, order.hitpay_payment_request_id,
                          order.hitpay_checkout_started_at, order.staff_terminal_checkout))
        preview.append({"order_id": order.id, "quantity": sum(i.quantity for i in active),
                        "total_cents": _order_total_cents_for_items(session, order, active),
                        "online_checkout": bool(order.hitpay_checkout_started_at or order.hitpay_payment_request_id)})
    revision = hashlib.sha256(repr((tenant_id, table.id, table.activated_at, revisions, preview)).encode()).hexdigest()
    return table, drafts, {"revision": revision, "orders": preview}


@app.get("/tables/{table_id}/abandoned-carts")
def preview_table_drafts(
    table_id: int,
    current_user: Annotated[models.User, Depends(require_permission(Permission.ORDER_REMOVE_ITEM))],
    session: Session = Depends(get_session),
):
    return _table_draft_review(session, current_user.tenant_id, table_id)[2]


@app.post("/tables/{table_id}/abandoned-carts")
def clear_table_drafts(
    table_id: int, body: models.ClearTableDraftsRequest, background_tasks: BackgroundTasks,
    current_user: Annotated[models.User, Depends(require_permission(Permission.ORDER_REMOVE_ITEM))],
    session: Session = Depends(get_session),
):
    tenant_id = current_user.tenant_id
    table, drafts, preview = _table_draft_review(session, tenant_id, table_id, lock=True)
    if preview["revision"] != body.revision:
        raise HTTPException(409, "The carts changed. Review the table again before clearing.")
    ids = [order.id for order, _ in drafts]
    for order, items in drafts:
        _remove_unpaid_lines(session, background_tasks, current_user, order.id, "Abandoned cart · Clear Table",
                             expected_item_ids=[i.id for i in items], clearing_table=True)
    if ids:
        _finish_served_visit(session, table, automatic=True)
        name = table.name
        session.commit()
        for oid in ids:
            publish_order_update(tenant_id, {
                "type": "order_cancelled", "order_id": oid, "table_id": table_id,
                "table_name": name, "removed_by": "staff", "new_total_cents": 0,
            }, table_id=table_id)
    return {"cleared_order_ids": ids}


@app.post("/orders/{order_id}/clear-unpaid")
def clear_unpaid_order(
    background_tasks: BackgroundTasks,
    order_id: int,
    body: models.ClearUnpaidOrderRequest,
    current_user: Annotated[models.User, Depends(require_permission(Permission.ORDER_REMOVE_ITEM))],
    session: Session = Depends(get_session),
) -> dict:
    """Cancel the reviewed unpaid bill atomically. Never fall through to a paid void."""
    if len(body.reason.strip()) < 3:
        raise HTTPException(400, "Enter a reason for clearing the order.")
    return _remove_unpaid_lines(session, background_tasks, current_user, order_id, body.reason,
                                expected_item_ids=body.expected_item_ids)


def _remove_unpaid_lines(
    session: Session, background_tasks: BackgroundTasks, current_user: models.User,
    order_id: int, reason: str | None, *, item_id: int | None = None,
    expected_item_ids: list[int] | None = None, clearing_table: bool = False,
) -> dict:
    table = _lock_paid_first_table_for_staff_edit(session, order_id, current_user.tenant_id)
    order = session.exec(
        select(models.Order).where(
            models.Order.id == order_id,
            models.Order.tenant_id == current_user.tenant_id
        ).with_for_update()
    ).first()
    
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    if order.deleted_at or order.status == models.OrderStatus.cancelled:
        raise HTTPException(409, "This order has already been cleared. Refresh the bill.")
    if _order_is_settled(order) or order.hitpay_charge_id or order.refund_basis:
        raise HTTPException(
            status_code=409,
            detail="Paid or voided receipt lines cannot be removed. Use the Receipts refund workflow.",
        )
    all_items = session.exec(select(models.OrderItem).where(
        models.OrderItem.order_id == order_id
    ).order_by(models.OrderItem.id).with_for_update()).all()
    active = [i for i in all_items if _order_item_is_active(i)]
    if item_id is None and sorted(expected_item_ids or []) != [i.id for i in active]:
        raise HTTPException(409, "The bill changed. Review the latest items before clearing it.")
    removed = [i for i in active if item_id is None or i.id == item_id]
    if not removed:
        raise HTTPException(409, "This item is no longer on the bill. Refresh the order.")
    reason = (reason or "").strip()
    if not reason and any(i.status in (models.OrderItemStatus.ready, models.OrderItemStatus.delivered)
                          for i in removed):
        raise HTTPException(400, "Reason is required when removing ready or delivered items (for audit and tax reporting)")

    tenant = session.get(models.Tenant, order.tenant_id)
    if order.payment_before_prep:
        # Serialize with late confirmations for previously retired links.
        attempts = session.exec(select(models.RetiredHitPayCheckout).where(
            models.RetiredHitPayCheckout.order_id == order.id
        ).with_for_update()).all()
        if any(a.verified_paid_at for a in attempts):
            raise HTTPException(409, "HitPay received a payment on an earlier link. Review it before removing items.")
    if _staff_bill_held(order) or _counter_payment_requested(order) or (_awaiting_prep_release(order) and _always_open(tenant)):
        # Staff can remove a terminal handoff or an older guest's unpaid round.
        # Keep its old payment identity for reconciliation, never reuse the URL.
        if order.hitpay_checkout_started_at or order.hitpay_payment_request_id:
            reference = _archive_edited_hitpay_checkout(session, order)
            background_tasks.add_task(_close_archived_hitpay_link, reference)
    else:
        _close_hitpay_before_draft_change(session, order, table, background_tasks)

    now = datetime.now(timezone.utc)
    for item in removed:
        item.removed_by_customer = False
        item.removed_by_user_id = current_user.id
        item.removed_at = now
        item.removed_reason = item.cancelled_reason = reason or "Unpaid item removed by staff"
        item.status = models.OrderItemStatus.cancelled

    remaining = [i for i in active if _order_item_is_active(i)]
    if remaining:
        order.status = compute_order_status_from_items(remaining)
    else:
        order.status = models.OrderStatus.cancelled
        order.cancelled_at, order.cancelled_by = now, "staff"
        order.bill_requested_at = order.payment_method = order.session_id = None
        if not clearing_table and table and table.active_order_id == order.id:
            if _always_open(tenant):
                _finish_served_visit(session, table, automatic=True)
            else:
                table.active_order_id = None
    session.flush()
    revise_unpaid_print_queue(session, tenant, table, order, removed, empty=not remaining)
    if clearing_table:
        # The table action commits and publishes only after every reviewed order has succeeded.
        return {"order_id": order_id, "order_cancelled": True}
    event_type = "item_removed" if item_id is not None else "order_cancelled"
    new_total = _commit_staff_item_edit(session, order, all_items, {
        "type": event_type, "item_id": item_id, "removed_by": "staff",
    })
    
    return {
        "status": event_type,
        "order_cancelled": not remaining,
        "order_id": order_id,
        "removed_item_id": item_id,
        "new_total_cents": new_total
    }


# ============ ORDER MODIFICATION (Public - Customer) ============

@app.delete("/menu/{table_token}/order/{order_id}/items/{item_id}", responses={
    200: {"description": "Item removed; any prior checkout for a different total is retired."},
})
@limiter.limit(
    f"{getattr(settings, 'rate_limit_public_menu_per_minute', 30)}/minute"
)
def remove_order_item(
    request: Request,
    background_tasks: BackgroundTasks,
    table_token: str,
    order_id: int,
    item_id: int,
    session_id: str | None = Query(None, description="Session identifier for order validation"),
    reason: str | None = Query(None, description="Optional reason for removal"),
    qr_access: str | None = None,
    staff_access: str | None = None,
    session: Session = Depends(get_session, scope="function")
) -> dict:
    """Remove item from order (soft delete - customer)."""
    table = session.exec(select(models.Table).where(models.Table.token == table_token).with_for_update()).first()
    if not table:
        raise HTTPException(status_code=404, detail="Table not found")
    
    order = session.exec(
        select(models.Order).where(
            models.Order.id == order_id,
            models.Order.table_id == table.id
        ).with_for_update()
    ).first()
    
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    # Security: Validate that order belongs to this session
    # If order has a session_id, request must provide matching session_id
    if order.session_id and order.session_id != session_id:
        raise HTTPException(status_code=403, detail="Order does not belong to this session")
    
    item = session.exec(
        select(models.OrderItem).where(
            models.OrderItem.id == item_id,
            models.OrderItem.order_id == order_id
        )
    ).first()
    
    if not item:
        raise HTTPException(status_code=404, detail="Order item not found")
    if order.payment_before_prep:
        _require_customer_draft_access(session, table, order, qr_access, staff_access, session_id)
        if not _order_item_is_active(item) or item.status != models.OrderItemStatus.pending:
            raise HTTPException(409, "This item is no longer editable.")
    
    # Validation: Cannot remove items that are already being prepared or delivered
    if item.status in [models.OrderItemStatus.delivered, models.OrderItemStatus.preparing, models.OrderItemStatus.ready]:
        status_label = {
            models.OrderItemStatus.delivered: "delivered",
            models.OrderItemStatus.preparing: "being prepared",
            models.OrderItemStatus.ready: "ready"
        }.get(item.status, "in progress")
        raise HTTPException(
            status_code=400, 
            detail=f"Cannot remove items that are {status_label}. Only pending items can be removed."
        )
    
    # Retire checkout locally rather than holding an edited bill to its old amount.
    had_checkout = bool(order.payment_before_prep and order.hitpay_checkout_started_at)
    if had_checkout:
        order.hitpay_checkout_superseded = True
        order.hitpay_checkout_url = None
    # Soft delete: Mark as removed (NEVER actually delete)
    item.removed_by_customer = True
    item.removed_at = datetime.now(timezone.utc)
    item.removed_reason = reason
    item.status = models.OrderItemStatus.cancelled
    
    session.add(item)
    
    # Recompute order status and total
    all_items = session.exec(select(models.OrderItem).where(models.OrderItem.order_id == order_id)).all()
    if order.status not in [models.OrderStatus.paid, models.OrderStatus.cancelled]:
        order.status = compute_order_status_from_items(all_items)
    _release_empty_paid_first_draft(session, order, table, all_items)
    retired = None
    if had_checkout and order.status != models.OrderStatus.cancelled:
        retired = _archive_edited_hitpay_checkout(session, order)
    elif had_checkout:
        _track_retired_checkout(session, order)
    
    session.add(order)
    session.commit()
    if retired:
        background_tasks.add_task(_close_archived_hitpay_link, retired)
    elif had_checkout:
        background_tasks.add_task(_close_cancelled_hitpay_link, order_id)
    
    # Calculate new total (exclude removed items)
    active_items = [i for i in all_items if _order_item_is_active(i)]
    new_total = _order_total_cents_for_items(session, order, active_items)
    
    # Publish update
    publish_order_update(order.tenant_id, {
        "type": "item_removed",
        "order_id": order.id,
        "item_id": item.id,
        "table_name": table.name,
        "new_total_cents": new_total
    }, table_id=order.table_id)

    return JSONResponse(content={
        "status": "item_removed",
        "order_id": order.id,
        "removed_item_id": item.id,
        "new_total_cents": new_total,
        "items_remaining": len(active_items),
    })


@app.put("/menu/{table_token}/order/{order_id}/items/{item_id}")
@limiter.limit(
    f"{getattr(settings, 'rate_limit_public_menu_per_minute', 30)}/minute"
)
def update_order_item_quantity(
    background_tasks: BackgroundTasks,
    request: Request,
    table_token: str,
    order_id: int,
    item_id: int,
    item_update: models.OrderItemUpdate,
    session_id: str | None = Query(None, description="Session identifier for order validation"),
    qr_access: str | None = None,
    staff_access: str | None = None,
    session: Session = Depends(get_session, scope="function")
) -> dict:
    """Update order item quantity (customer)."""
    table = session.exec(select(models.Table).where(models.Table.token == table_token).with_for_update()).first()
    if not table:
        raise HTTPException(status_code=404, detail="Table not found")
    
    order = session.exec(
        select(models.Order).where(
            models.Order.id == order_id,
            models.Order.table_id == table.id
        ).with_for_update()
    ).first()
    
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    # Security: Validate that order belongs to this session
    # If order has a session_id, request must provide matching session_id
    if order.session_id and order.session_id != session_id:
        raise HTTPException(status_code=403, detail="Order does not belong to this session")
    
    item = session.exec(
        select(models.OrderItem).where(
            models.OrderItem.id == item_id,
            models.OrderItem.order_id == order_id
        )
    ).first()
    
    if not item:
        raise HTTPException(status_code=404, detail="Order item not found")
    if order.payment_before_prep:
        _require_customer_draft_access(session, table, order, qr_access, staff_access, session_id)
        if not _order_item_is_active(item) or item.status != models.OrderItemStatus.pending:
            raise HTTPException(409, "This item is no longer editable.")
    
    # Validation: Cannot modify items that are already being prepared or delivered
    if item.status in [models.OrderItemStatus.delivered, models.OrderItemStatus.preparing, models.OrderItemStatus.ready]:
        status_label = {
            models.OrderItemStatus.delivered: "delivered",
            models.OrderItemStatus.preparing: "being prepared",
            models.OrderItemStatus.ready: "ready"
        }.get(item.status, "in progress")
        raise HTTPException(
            status_code=400, 
            detail=f"Cannot modify items that are {status_label}. Only pending items can be modified."
        )
    
    if item_update.quantity == item.quantity:
        return {"status": "unchanged", "order_id": order.id, "item_id": item.id, "new_quantity": item.quantity}
    _close_hitpay_before_draft_change(session, order, table, background_tasks)
    # If quantity is 0, remove item (soft delete)
    if item_update.quantity <= 0:
        item.removed_by_customer = True
        item.removed_at = datetime.now(timezone.utc)
        item.status = models.OrderItemStatus.cancelled
    else:
        item.quantity = item_update.quantity
    
    session.add(item)
    
    # Recompute order status and total
    all_items = session.exec(select(models.OrderItem).where(models.OrderItem.order_id == order_id)).all()
    if order.status not in [models.OrderStatus.paid, models.OrderStatus.cancelled]:
        order.status = compute_order_status_from_items(all_items)
    _release_empty_paid_first_draft(session, order, table, all_items)
    
    session.add(order)
    session.commit()
    
    # Calculate new total (exclude items removed by customer OR staff)
    active_items = [i for i in all_items if not i.removed_by_customer and i.removed_by_user_id is None]
    new_total = _order_total_cents_for_items(session, order, active_items)
    
    # Publish update
    publish_order_update(order.tenant_id, {
        "type": "item_updated",
        "order_id": order.id,
        "item_id": item.id,
        "new_quantity": item.quantity,
        "table_name": table.name,
        "new_total_cents": new_total
    }, table_id=order.table_id)

    return JSONResponse(content={
        "status": "item_updated",
        "order_id": order.id,
        "item_id": item.id,
        "new_quantity": item.quantity,
        "new_total_cents": new_total,
    })


@app.delete("/menu/{table_token}/order/{order_id}", responses={
    409: {"description": "Order unchanged: payment completed or the round is no longer editable."},
})
@limiter.limit(
    f"{getattr(settings, 'rate_limit_public_menu_per_minute', 30)}/minute"
)
def cancel_order(
    request: Request,
    background_tasks: BackgroundTasks,
    table_token: str,
    order_id: int,
    session_id: str | None = Query(None, description="Session identifier for order validation"),
    qr_access: str | None = None,
    staff_access: str | None = None,
    session: Session = Depends(get_session, scope="function")
) -> dict:
    """Cancel entire order (soft delete - customer)."""
    table = session.exec(select(models.Table).where(models.Table.token == table_token).with_for_update()).first()
    if not table:
        raise HTTPException(status_code=404, detail="Table not found")
    
    order = session.exec(
        select(models.Order).where(
            models.Order.id == order_id,
            models.Order.table_id == table.id
        ).with_for_update()
    ).first()
    
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    if order.payment_before_prep:
        if order.status == models.OrderStatus.cancelled and order.tenant_id == table.tenant_id and _has_valid_table_access(
            table_token, staff_access=staff_access, qr_access=qr_access,
        ):
            return {"status": "order_cancelled", "order_id": order.id}
        _require_customer_draft_access(session, table, order, qr_access, staff_access, session_id)
    
    # Security: Validate that order belongs to this session
    # If order has a session_id, request must provide matching session_id
    if order.session_id and order.session_id != session_id:
        raise HTTPException(status_code=403, detail="Order does not belong to this session")
    
    # Validation: Cannot cancel if any items are being prepared, ready, or delivered
    items = session.exec(select(models.OrderItem).where(models.OrderItem.order_id == order_id)).all()
    active_items = [item for item in items if not item.removed_by_customer]
    in_progress_items = [
        item for item in active_items 
        if item.status in [models.OrderItemStatus.preparing, models.OrderItemStatus.ready, models.OrderItemStatus.delivered]
    ]
    if in_progress_items:
        statuses = [item.status.value for item in in_progress_items]
        if models.OrderItemStatus.delivered.value in statuses:
            raise HTTPException(status_code=400, detail="Cannot cancel order with delivered items")
        elif models.OrderItemStatus.ready.value in statuses:
            raise HTTPException(status_code=400, detail="Cannot cancel order with items that are ready. Only pending items can be cancelled.")
        else:
            raise HTTPException(status_code=400, detail="Cannot cancel order with items that are being prepared. Only pending items can be cancelled.")
    
    # Cancel service locally first. The customer is not trying to collect or
    # amend a payment; an offline provider must not hold their table open.
    close_hitpay_link = bool(order.payment_before_prep and order.hitpay_checkout_started_at)
    if close_hitpay_link:
        _track_retired_checkout(session, order)
    # Soft delete: Mark order and all items as cancelled
    order.status = models.OrderStatus.cancelled
    order.cancelled_at = datetime.now(timezone.utc)
    order.cancelled_by = "customer"
    order.session_id = None  # Prevent order reuse - new orders get new numbers
    
    for item in items:
        if not item.removed_by_customer:  # Only cancel items not already removed
            item.removed_by_customer = True
            item.removed_at = datetime.now(timezone.utc)
            item.status = models.OrderItemStatus.cancelled

    session.add(order)
    if _always_open(session.get(models.Tenant, table.tenant_id)):
        _finish_served_visit(session, table)
    elif table.active_order_id == order.id:
        table.active_order_id = None
        session.add(table)

    session.commit()
    if close_hitpay_link:
        background_tasks.add_task(_close_cancelled_hitpay_link, order_id)

    # Publish update
    publish_order_update(order.tenant_id, {
        "type": "order_cancelled",
        "order_id": order.id,
        "table_name": table.name,
        "cancelled_items": len(items)
    }, table_id=order.table_id)

    return JSONResponse(content={
        "status": "order_cancelled",
        "order_id": order.id,
        "cancelled_items": len(items),
    })


HITPAY_SANDBOX_API_BASE = "https://api.sandbox.hit-pay.com/v1"
HITPAY_LIVE_API_BASE = "https://api.hit-pay.com/v1"


def _resolve_tenant_payment_currency(tenant: models.Tenant) -> str:
    return "SGD"


def _hitpay_mode(tenant: models.Tenant | None) -> str:
    if tenant and tenant.is_demo:
        return "sandbox"
    tenant_has_key = bool(
        tenant and tenant.hitpay_api_key and tenant.hitpay_api_key.strip()
    )
    raw = (
        (tenant.hitpay_mode if tenant_has_key and tenant else None) or "sandbox"
    ).strip().lower()
    return "live" if raw == "live" else "sandbox"


def _tenant_hitpay_api_key(tenant: models.Tenant | None) -> str | None:
    """Return a tenant-owned key; only demos may use the shared sandbox fallback."""
    tenant_key = (tenant.hitpay_api_key or "").strip() if tenant else ""
    if tenant_key:
        return tenant_key
    if tenant and tenant.is_demo:
        fallback = (settings.hitpay_api_key or "").strip()
        return fallback or None
    return None


def _tenant_hitpay_webhook_salt(tenant: models.Tenant | None) -> str | None:
    """Return a tenant-owned salt; only demos may use the shared sandbox fallback."""
    tenant_salt = (tenant.hitpay_webhook_salt or "").strip() if tenant else ""
    if tenant_salt:
        return tenant_salt
    if tenant and tenant.is_demo:
        fallback = (settings.hitpay_webhook_salt or "").strip()
        return fallback or None
    return None


def _hitpay_api_base(mode: str) -> str:
    return HITPAY_LIVE_API_BASE if mode == "live" else HITPAY_SANDBOX_API_BASE


def _amount_cents_to_hitpay_amount(amount_cents: int) -> str:
    amount = (Decimal(int(amount_cents)) / Decimal(100)).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    return format(amount, "f")


def _hitpay_amount_to_cents(value: Any) -> int | None:
    if value is None:
        return None
    try:
        amount = Decimal(str(value).strip())
        if amount.is_finite():
            return int((amount * Decimal(100)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    except (InvalidOperation, ValueError):
        return None
    return None


def _frontend_base_url(request: Request) -> str | None:
    if settings.public_app_base_url:
        return settings.public_app_base_url.rstrip("/")
    return _request_base_url(request)


def _request_base_url(request: Request) -> str | None:
    origin = request.headers.get("origin")
    if origin and origin.startswith(("http://", "https://")):
        return origin.rstrip("/")
    host = request.headers.get("x-forwarded-host") or request.headers.get("host")
    if not host:
        return None
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme or "http"
    return f"{proto}://{host}".rstrip("/")


def _hitpay_headers(api_key: str, content_type: str = "application/json") -> dict[str, str]:
    return {
        "X-BUSINESS-API-KEY": api_key,
        "Content-Type": content_type,
        "Accept": "application/json",
        "X-Requested-With": "XMLHttpRequest",
    }


def _hitpay_safe_response_text(
    response: requests.Response | None,
    extra_secrets: tuple[str | None, ...] = (),
) -> str | None:
    if response is None:
        return None
    try:
        text = response.text or ""
    except Exception:
        return None
    if not text:
        return None
    for secret_value in (settings.hitpay_api_key, settings.hitpay_webhook_salt, *extra_secrets):
        if secret_value and isinstance(secret_value, str):
            text = text.replace(secret_value, "[redacted]")
    text = text.replace("\r", " ").replace("\n", " ").strip()
    return text[:600]


def _log_hitpay_request_exception(
    action: str,
    exc: requests.RequestException,
    *,
    api_key: str | None = None,
) -> None:
    response = getattr(exc, "response", None)
    logger.exception(
        "HitPay %s failed status=%s body=%s",
        action,
        getattr(response, "status_code", None),
        _hitpay_safe_response_text(response, (api_key,)),
    )


def _hitpay_checkout_reference(order: models.Order) -> str:
    return order.hitpay_checkout_reference or f"pos-order-{order.id}"


def _hitpay_create_payment_request(
    *,
    api_key: str,
    mode: str,
    amount_cents: int,
    currency: str,
    order: models.Order,
    table: models.Table,
    tenant: models.Tenant,
    redirect_url: str | None,
) -> dict:
    url = f"{_hitpay_api_base(mode)}/payment-requests"
    payload: dict[str, Any] = {
        "amount": _amount_cents_to_hitpay_amount(amount_cents),
        "currency": currency.upper(),
        "purpose": f"Order #{order.id} at {tenant.name} - {table.name}",
        "reference_number": _hitpay_checkout_reference(order),
        "allow_repeated_payments": "false",
    }
    if redirect_url:
        payload["redirect_url"] = redirect_url
    if order.customer_name:
        payload["name"] = order.customer_name

    if order.payment_before_prep:
        payload["expires_after"] = "15 mins"
        request_body = {"json": {**payload, "amount": float(payload["amount"])}, "headers": _hitpay_headers(api_key)}
    else:
        request_body = {"data": payload, "headers": _hitpay_headers(api_key, "application/x-www-form-urlencoded")}
    resp = requests.post(
        url,
        **request_body,
        timeout=15,
        allow_redirects=False,
    )
    resp.raise_for_status()
    try:
        data = resp.json()
    except ValueError as e:
        raise requests.RequestException(
            "Invalid JSON response from HitPay", response=resp
        ) from e
    if not isinstance(data, dict):
        raise requests.RequestException(
            "Invalid response from HitPay", response=resp
        )
    return data


def _hitpay_retrieve_payment_request(*, api_key: str, mode: str, request_id: str) -> dict:
    url = f"{_hitpay_api_base(mode)}/payment-requests/{quote(request_id, safe='')}"
    resp = requests.get(url, headers=_hitpay_headers(api_key), timeout=10)
    resp.raise_for_status()
    return resp.json()


def _hitpay_find_payment_request(*, api_key: str, mode: str, reference: str) -> str | None:
    """Only recover an exact, unique reference. Search absence is not proof of failure."""
    resp = requests.get(f"{_hitpay_api_base(mode)}/payment-requests", headers=_hitpay_headers(api_key),
                        params={"search": reference, "current_page": 1, "per_page": 100}, timeout=10)
    resp.raise_for_status()
    payload = resp.json()
    rows = payload.get("data") if isinstance(payload, dict) else payload
    if not isinstance(rows, list) or len(rows) >= 100:
        return None
    if isinstance(payload, dict):
        meta = payload.get("meta") if isinstance(payload.get("meta"), dict) else {}
        links = payload.get("links") if isinstance(payload.get("links"), dict) else {}
        if payload.get("next_page_url") or links.get("next") or str(payload.get("last_page", meta.get("last_page", 1))) != "1":
            return None
    matches = [row for row in rows if isinstance(row, dict) and row.get("reference_number") == reference]
    return str(matches[0]["id"]) if len(matches) == 1 and matches[0].get("id") else None


def _hitpay_create_validation_fields(exc: requests.RequestException) -> tuple[str, ...] | None:
    """Only a definitive validation response proves the create call did not succeed."""
    response = getattr(exc, "response", None)
    if response is None or response.status_code != 422:
        return None
    try:
        payload = response.json()
    except ValueError:
        return None
    if not isinstance(payload, dict) or payload.get("id") or payload.get("url"):
        return None
    errors = payload.get("errors")
    if not isinstance(errors, dict) or not errors:
        return None
    safe_fields = {"amount", "currency", "expires_after", "redirect_url", "reference_number", "payment_methods", "name"}
    return tuple(sorted(safe_fields.intersection(errors)))


def _hitpay_status_is_paid(data: dict[str, Any]) -> bool:
    status_value = str(data.get("status") or "").strip().lower()
    return status_value in {"completed", "succeeded", "paid"}


def _validate_hitpay_payment_matches_order(
    data: dict[str, Any],
    *,
    order: models.Order,
    total_cents: int,
    currency: str,
) -> None:
    reference_number = data.get("reference_number")
    if reference_number and str(reference_number) != f"pos-order-{order.id}":
        raise HTTPException(
            status_code=400,
            detail="HitPay payment mismatch: reference does not belong to this order",
        )

    paid_amount = _hitpay_amount_to_cents(data.get("amount"))
    if paid_amount is not None and paid_amount != total_cents:
        raise HTTPException(
            status_code=400,
            detail="HitPay payment amount does not match order total",
        )

    paid_currency = data.get("currency")
    if paid_currency and str(paid_currency).upper() != currency.upper():
        raise HTTPException(
            status_code=400,
            detail="HitPay payment currency does not match order currency",
        )


def _hitpay_signature_valid(raw_body: bytes, signature: str | None, salt: str) -> bool:
    if not signature:
        return False
    computed = hmac.new(salt.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(computed.lower(), signature.strip().lower())


def _mark_order_paid_from_provider(
    *,
    session: Session,
    tenant: models.Tenant,
    order: models.Order,
    table: models.Table | None,
    payment_method: str,
    provider_reference: str,
    provider_charge_id: str | None = None,
) -> None:
    if order.status == models.OrderStatus.paid and order.paid_at is not None:
        return

    order.status = models.OrderStatus.paid
    order.payment_method = _normalize_order_payment_method(payment_method)
    order.paid_at = datetime.now(timezone.utc)
    order.hitpay_charge_id = provider_charge_id
    order.hitpay_next_check_at = None
    if provider_charge_id and order.payment_method == "hitpay" and (order.payment_before_prep or verified_refunds_enabled(order.tenant_id)):
        snapshot_refund_basis(order, tenant, order.items, currency=_resolve_tenant_payment_currency(tenant),
                              provider_mode=_hitpay_mode(tenant))
    order.bill_requested_at = None
    paid_note = f"[PAID: {provider_reference}]"
    if paid_note not in (order.notes or ""):
        order.notes = f"{order.notes or ''}\n{paid_note}".strip()
    session.add(order)
    _release_paid_first_order(session, tenant, order, table)
    enqueue_customer_receipt(
        session,
        tenant=tenant,
        table=table,
        order=order,
    )
    session.commit()

    publish_order_update(
        order.tenant_id,
        {
            "type": "order_paid",
            "order_id": order.id,
            "table_name": table.name if table else None,
            "status": order.status.value,
            "payment_method": order.payment_method,
            "prep_released": order.payment_before_prep,
        },
        table_id=order.table_id,
    )


def _verify_paid_first_hitpay(session: Session, tenant: models.Tenant, order: models.Order) -> dict:
    """Webhook and browser return converge on the same provider-verified, locked round."""
    api_key = _tenant_hitpay_api_key(tenant)
    if not api_key or not order.hitpay_payment_request_id:
        raise HTTPException(status_code=409, detail="No linked online payment to verify.")
    try:
        payment = _hitpay_retrieve_payment_request(
            api_key=api_key, mode=_hitpay_mode(tenant), request_id=order.hitpay_payment_request_id,
        )
    except (requests.RequestException, ValueError) as exc:
        raise HTTPException(status_code=502, detail="Could not verify payment with HitPay. Do not collect again yet.") from exc
    if not isinstance(payment, dict) or str(payment.get("id") or "") != order.hitpay_payment_request_id:
        raise HTTPException(status_code=409, detail="The provider request does not match this order.")
    return payment


def _paid_first_hitpay_matches(payment: dict, tenant: models.Tenant, order: models.Order) -> bool:
    return not (
        payment.get("reference_number") != _hitpay_checkout_reference(order)
        or order.hitpay_expected_cents is None
        or _hitpay_amount_to_cents(payment.get("amount")) != order.hitpay_expected_cents
        or str(payment.get("currency") or "").upper() != order.hitpay_expected_currency
        or calculate_order_totals(order.items, tenant=tenant, order=order).total_cents != order.hitpay_expected_cents
    )


def _track_retired_checkout(session: Session, order: models.Order) -> models.RetiredHitPayCheckout:
    """Freeze the attempt under the order lock, before releasing the table or changing the bill."""
    order.hitpay_next_check_at = None
    reference = _hitpay_checkout_reference(order)
    attempt = session.get(models.RetiredHitPayCheckout, reference, with_for_update=True)
    if attempt is None:
        attempt = models.RetiredHitPayCheckout(
            reference=reference, order_id=order.id, request_id=order.hitpay_payment_request_id,
            expected_cents=order.hitpay_expected_cents, expected_currency=order.hitpay_expected_currency,
            next_check_at=datetime.now(timezone.utc) + timedelta(seconds=30),
        )
        session.add(attempt)
    elif attempt.order_id != order.id:
        raise HTTPException(409, "Checkout identity conflict.")
    elif not attempt.request_id and order.hitpay_payment_request_id:
        attempt.request_id = order.hitpay_payment_request_id
    return attempt


def _archive_edited_hitpay_checkout(session: Session, order: models.Order) -> str:
    reference = _track_retired_checkout(session, order).reference
    _reset_hitpay_checkout(order)
    return reference


def _archived_hitpay_payment_matches(payment: dict, attempt: models.RetiredHitPayCheckout, request_id: str) -> bool:
    return (
        payment.get("id") == request_id and payment.get("reference_number") == attempt.reference
        and attempt.request_id in (None, request_id)
        and attempt.expected_cents is not None and attempt.expected_cents > 0
        and bool(attempt.expected_currency)
        and _hitpay_amount_to_cents(payment.get("amount")) == attempt.expected_cents
        and str(payment.get("currency") or "").upper() == attempt.expected_currency
    )


def _record_archived_hitpay_payment(session: Session, attempt: models.RetiredHitPayCheckout,
                                    payment: dict, request_id: str, tenant_id: int) -> bool:
    # Store a review marker apart from settlement/refunds; replay never prints.
    attempt = session.get(models.RetiredHitPayCheckout, attempt.reference, populate_existing=True, with_for_update=True)
    if not (attempt and isinstance(payment, dict) and _hitpay_status_is_paid(payment)
            and _archived_hitpay_payment_matches(payment, attempt, request_id)):
        return False
    if not attempt.verified_paid_at:
        attempt.request_id = request_id
        attempt.verified_paid_at = datetime.now(timezone.utc)
        attempt.next_check_at = None
        payments = payment.get("payments")
        charges = [p for p in payments if isinstance(p, dict) and _hitpay_status_is_paid(p)] if isinstance(payments, list) else []
        if len(charges) == 1:
            try:
                captured = datetime.fromisoformat(str(charges[0].get("created_at")))
                if captured.tzinfo:
                    attempt.captured_at = captured.astimezone(timezone.utc)
            except ValueError:
                pass  # The verification time is the fallback, never the checkout creation time.
        session.add(attempt)
        session.commit()
        logger.warning("HitPay payment saved for staff review: tenant=%s order=%s", tenant_id, attempt.order_id)
    return True


def _close_archived_hitpay_link(reference: str) -> None:
    """Best effort only. Checkout at the revised price never waits for this."""
    with Session(engine) as session:
        attempt = session.get(models.RetiredHitPayCheckout, reference)
        order = session.get(models.Order, attempt.order_id) if attempt else None
        tenant = session.get(models.Tenant, order.tenant_id) if order else None
        api_key = _tenant_hitpay_api_key(tenant)
        if not attempt or not api_key or attempt.verified_paid_at:
            return
        mode = _hitpay_mode(tenant)
        # The request releases its connection before this task starts. Also
        # release the lookup connection while waiting for the provider; writes
        # below lock and re-read the attempt in case a webhook arrived first.
        tenant_id = tenant.id
        session.expunge(attempt)
        session.rollback()
        try:
            request_id = attempt.request_id or _hitpay_find_payment_request(api_key=api_key, mode=mode, reference=reference)
            if not request_id:
                return
            payment = _hitpay_retrieve_payment_request(api_key=api_key, mode=mode, request_id=request_id)
            if not isinstance(payment, dict) or not _archived_hitpay_payment_matches(payment, attempt, request_id):
                return
            if _hitpay_status_is_paid(payment):
                _record_archived_hitpay_payment(session, attempt, payment, request_id, tenant_id)
            elif _hitpay_closed_unpaid(payment) or (
                str(payment.get("status") or "").lower() in {"pending", "failed"}
                and ("payments" not in payment or _hitpay_no_unresolved_attempts(payment))
                and _hitpay_delete_incomplete_request(api_key=api_key, mode=mode, request_id=request_id)
            ):
                # Keep callback identity indefinitely even when closure succeeds.
                # Allow in-flight captures to settle before the next check.
                row = session.get(models.RetiredHitPayCheckout, reference, populate_existing=True, with_for_update=True)
                if row and not row.verified_paid_at:
                    row.next_check_at = datetime.now(timezone.utc) + timedelta(minutes=2)
                    session.commit()
        except (requests.RequestException, ValueError) as exc:
            logger.warning("Could not close retired HitPay link: order=%s reference=%s error=%s",
                           attempt.order_id, reference, type(exc).__name__)


def _verify_retired_checkout(session: Session, tenant: models.Tenant, attempt: models.RetiredHitPayCheckout,
                             request_id: str | None = None) -> bool:
    """Read-only provider lookup; never settle, refund, or re-open a retired order."""
    if attempt.verified_paid_at:
        return True
    key = _tenant_hitpay_api_key(tenant)
    if not key:
        raise HTTPException(502, "Could not verify the previous HitPay checkout.")
    mode = _hitpay_mode(tenant)
    try:
        request_id = request_id or attempt.request_id or _hitpay_find_payment_request(
            api_key=key, mode=mode, reference=attempt.reference)
        if not request_id:
            return False
        payment = _hitpay_retrieve_payment_request(api_key=key, mode=mode, request_id=request_id)
    except (requests.RequestException, ValueError) as exc:
        raise HTTPException(502, "Could not verify the previous HitPay checkout.") from exc
    return _record_archived_hitpay_payment(session, attempt, payment, request_id, tenant.id)


def _check_next_retired_checkout() -> bool:
    """Lease one due check across workers. Commit before network I/O, retry after crashes."""
    now = datetime.now(timezone.utc)
    retired = models.RetiredHitPayCheckout
    with Session(engine) as session:
        attempt = session.exec(select(retired).where(
            retired.next_check_at <= now, retired.verified_paid_at.is_(None),
        ).order_by(retired.next_check_at).limit(1).with_for_update(skip_locked=True)).first()
        if not attempt:
            return False
        age = now - _ensure_aware_utc(attempt.retired_at)
        delay = 60 if age < timedelta(minutes=20) else 1800 if age < timedelta(hours=3) else 21600
        reference = attempt.reference
        attempt.next_check_at = now + timedelta(seconds=delay)
        session.commit()
        order = session.get(models.Order, attempt.order_id)
        tenant = session.get(models.Tenant, order.tenant_id) if order else None
        if not tenant:
            return True
        # Release the connection while HitPay is responding. Verification locks
        # and reloads the attempt before writing, including on callback races.
        session.expunge(attempt)
        session.expunge(tenant)
        session.rollback()
        try:
            paid = _verify_retired_checkout(session, tenant, attempt)
        except HTTPException:
            logger.warning("HitPay review lookup failed for order %s", attempt.order_id)
            paid = False
        if not paid and age >= timedelta(hours=48):
            row = session.get(retired, reference, populate_existing=True, with_for_update=True)
            if row and not row.verified_paid_at:
                row.next_check_at = None
                session.commit()
        return True


_HITPAY_LEASE = timedelta(seconds=15)


def _claim_active_hitpay_checks(limit: int) -> list[tuple[int, str, datetime]]:
    """Lease across API processes; a restart cannot strand a pending payment."""
    now = datetime.now(timezone.utc)
    lease = now + _HITPAY_LEASE
    with Session(engine) as session:
        o = models.Order
        orders = session.exec(select(o).where(
            o.hitpay_next_check_at <= now, o.payment_before_prep.is_(True),
            o.hitpay_payment_request_id.is_not(None), o.hitpay_checkout_started_at.is_not(None),
            o.status == models.OrderStatus.pending, o.paid_at.is_(None), o.prep_released_at.is_(None),
            o.deleted_at.is_(None), o.hitpay_checkout_superseded.is_(False), o.staff_terminal_checkout.is_(False),
        ).order_by(o.hitpay_next_check_at, o.id).limit(limit).with_for_update(skip_locked=True)).all()
        checks = []
        for order in orders:
            order.hitpay_next_check_at = lease
            checks.append((order.id, order.hitpay_payment_request_id, lease))
        if checks:
            session.commit()
        return checks


def _check_active_hitpay(order_id: int, request_id: str, lease: datetime) -> None:
    """Read HitPay without holding a connection; re-lock and match the attempt before settlement."""
    started = lease - _HITPAY_LEASE
    with Session(engine) as session:
        order = session.get(models.Order, order_id)
        if not order or order.hitpay_next_check_at != lease or order.hitpay_payment_request_id != request_id:
            return
        tenant = session.get(models.Tenant, order.tenant_id)
        if not tenant:
            return
        reference = _hitpay_checkout_reference(order)
        session.expunge(order)
        session.expunge(tenant)
        session.rollback()
        delay = 1
        try:
            payment = _verify_paid_first_hitpay(session, tenant, order)
        except HTTPException as exc:
            payment = None
            response = getattr(exc.__cause__, "response", None)
            if getattr(response, "status_code", None) == 429:
                retry = response.headers.get("Retry-After", "")
                delay = max(1, min(300, int(retry))) if retry.isdigit() else 5
            logger.warning("HitPay check deferred: order=%s status=%s", order_id, getattr(response, "status_code", exc.status_code))

        current = session.get(models.Order, order_id, populate_existing=True, with_for_update=True)
        if (not current or current.hitpay_next_check_at != lease or current.hitpay_payment_request_id != request_id
                or current.tenant_id != tenant.id or _hitpay_checkout_reference(current) != reference
                or _order_is_settled(current) or current.status != models.OrderStatus.pending
                or current.deleted_at or current.staff_terminal_checkout or current.hitpay_checkout_superseded
                or not _awaiting_prep_release(current)):
            return
        if payment and _hitpay_status_is_paid(payment):
            live_tenant = session.get(models.Tenant, current.tenant_id)
            if (not live_tenant or _hitpay_mode(live_tenant) != _hitpay_mode(tenant)
                    or _tenant_hitpay_api_key(live_tenant) != _tenant_hitpay_api_key(tenant)):
                return
            table = session.get(models.Table, current.table_id) if current.table_id else None
            try:
                _settle_paid_first_hitpay(session, live_tenant, current, table, verified_payment=payment)
                logger.info("Active HitPay check confirmed order=%s", order_id)
                return
            except HTTPException as exc:
                # A completed request can precede its charge details. Never relax
                # the single-charge, currency, reference or order total checks.
                if isinstance(exc.detail, dict) and exc.detail.get("code") == "HITPAY_CAPTURED_FOR_REVIEW":
                    return
                # Never commit side effects from a partially failed kitchen release.
                session.rollback()
                current = session.get(models.Order, order_id, populate_existing=True, with_for_update=True)
                if not current or current.hitpay_next_check_at != lease:
                    return
                logger.warning("HitPay capture not yet matched: order=%s", order_id)
        age = started - _ensure_aware_utc(current.hitpay_checkout_started_at)
        # Hosted links last 15 minutes. Allow a settlement grace period, then
        # check less frequently for late captures instead of polling forever.
        if age >= timedelta(hours=48):
            current.hitpay_next_check_at = None
        else:
            if age >= timedelta(minutes=20) or (payment and _hitpay_closed_unpaid(payment)):
                delay = max(delay, 60 if age < timedelta(hours=1) else 1800)
            current.hitpay_next_check_at = started + timedelta(seconds=delay)
        session.commit()


async def _active_hitpay_loop() -> None:
    # Slow provider calls must not stall other tables or occupy the API's event loop.
    running = set()

    async def check(args):
        try:
            await asyncio.to_thread(_check_active_hitpay, *args)
        except Exception:
            logger.exception("Active HitPay check failed for order=%s", args[0])

    try:
        while True:
            try:
                if len(running) < 12:
                    for args in await asyncio.to_thread(_claim_active_hitpay_checks, 12 - len(running)):
                        task = asyncio.create_task(check(args))
                        running.add(task)
                        task.add_done_callback(running.discard)
            except Exception:
                logger.exception("Could not schedule active HitPay checks")
            await asyncio.sleep(0.2)
    finally:
        await asyncio.gather(*running, return_exceptions=True)


async def _hitpay_review_loop() -> None:
    while True:
        try:
            found = await asyncio.to_thread(_check_next_retired_checkout)
        except Exception:
            logger.exception("HitPay review worker could not process a checkout")
            found = False
        await asyncio.sleep(2 if found else 20)


def _review_response() -> HTTPException:
    return HTTPException(409, detail={
        "code": "HITPAY_CAPTURED_FOR_REVIEW",
        "message": "HitPay received your payment for an earlier order. Do not pay again. Show this to staff.",
    })


def _settle_paid_first_hitpay(session: Session, tenant: models.Tenant, order: models.Order, table: models.Table | None,
                             *, verified_payment: dict | None = None) -> dict:
    payment = verified_payment if verified_payment is not None else _verify_paid_first_hitpay(session, tenant, order)
    if not _hitpay_status_is_paid(payment):
        if _hitpay_closed_unpaid(payment):
            raise HTTPException(409, "This checkout has closed. Return to your order for the latest status.")
        raise HTTPException(409, detail={
            "code": "HITPAY_PENDING", "message": "Confirming your payment. Please do not pay again.",
        })
    if (order.staff_terminal_checkout or order.status == models.OrderStatus.cancelled or order.hitpay_checkout_superseded
            or order.deleted_at or not _live_round(session, order, table)):
        if _record_archived_hitpay_payment(session, _track_retired_checkout(session, order), payment,
                                           order.hitpay_payment_request_id, tenant.id):
            raise _review_response()
        raise HTTPException(409, "Payment amount, currency or reference needs reconciliation.")
    if not _paid_first_hitpay_matches(payment, tenant, order):
        raise HTTPException(status_code=409, detail="Payment amount, currency or reference needs reconciliation.")
    charges = payment.get("payments")
    successful = [p for p in charges if isinstance(p, dict) and p.get("id") and _hitpay_status_is_paid(p)] if isinstance(charges, list) else []
    if not successful and (charges is None or charges == []):
        raise HTTPException(409, detail={
            "code": "HITPAY_PENDING", "message": "Confirming your payment. Please do not pay again.",
        })
    if len(successful) != 1:
        raise HTTPException(status_code=409, detail="Could not identify a single completed charge. Reconcile in HitPay before preparing food.")
    charge = successful[0]
    if (charge.get("amount") is not None and _hitpay_amount_to_cents(charge["amount"]) != order.hitpay_expected_cents) or (
        charge.get("currency") and str(charge["currency"]).upper() != order.hitpay_expected_currency
    ):
        raise HTTPException(status_code=409, detail="The captured charge does not match this round.")
    _mark_order_paid_from_provider(
        session=session, tenant=tenant, order=order, table=table, payment_method="hitpay",
        provider_reference=f"HitPay {order.hitpay_payment_request_id}", provider_charge_id=str(charge["id"]),
    )
    return {"status": "paid", "order_id": order.id}


def _hitpay_closed_unpaid(payment: dict) -> bool:
    return (
        str(payment.get("status") or "").lower() in {"expired", "canceled", "cancelled", "inactive"}
        and _hitpay_no_unresolved_attempts(payment)
    )


def _hitpay_no_unresolved_attempts(payment: dict) -> bool:
    payments = payment.get("payments")
    return isinstance(payments, list) and all(
        isinstance(charge, dict) and str(charge.get("status") or "").lower() in {"failed", "canceled", "cancelled", "void"}
        for charge in payments
    )


def _close_cancelled_hitpay_link(order_id: int) -> None:
    with Session(engine) as session:
        order = session.get(models.Order, order_id)
        if not order or not (order.hitpay_checkout_superseded or order.status == models.OrderStatus.cancelled):
            return
        reference = _hitpay_checkout_reference(order)
    _close_archived_hitpay_link(reference)


def _hitpay_delete_incomplete_request(*, api_key: str, mode: str, request_id: str) -> bool:
    response = requests.delete(f"{_hitpay_api_base(mode)}/payment-requests/{quote(request_id, safe='')}",
                               headers=_hitpay_headers(api_key), timeout=10, allow_redirects=False)
    response.raise_for_status()
    outcome = response.json()
    return isinstance(outcome, dict) and outcome.get("success") is True


def _can_edit_guest_checkout(order: models.Order, table: models.Table, session_id: str | None,
                             staff_access: str | None) -> bool:
    if not order.payment_before_prep or not order.hitpay_checkout_started_at:
        return True
    if staff_access and _verify_staff_menu_token(table.token, staff_access):
        return True
    # Paid-first rounds are submitted in one cart. The table token alone is
    # shared by all guests; never expose the submitting browser's ID to them.
    owners = {i.added_by_session for i in order.items if i.added_by_session and _order_item_is_active(i)}
    return not owners or owners == {session_id}


def _require_customer_draft_access(session: Session, table: models.Table, order: models.Order, qr_access: str | None,
                                   staff_access: str | None, session_id: str | None) -> None:
    if not _has_valid_table_access(table.token, staff_access=staff_access, qr_access=qr_access):
        raise HTTPException(403, "Scan your table QR again to edit this order.")
    if (not _live_round(session, order, table)
            or order.deleted_at or order.status == models.OrderStatus.cancelled
            or order.staff_terminal_checkout or not _awaiting_prep_release(order) or _order_is_settled(order)):
        raise HTTPException(409, "This order is no longer editable.")
    if _always_open(session.get(models.Tenant, table.tenant_id)) and not _owns_round(order, session_id):
        raise HTTPException(403, "This order belongs to another guest.")
    if not _can_edit_guest_checkout(order, table, session_id, staff_access):
        raise HTTPException(409, "Checkout started on another device. Edit the order there or ask staff.")


def _release_empty_paid_first_draft(session: Session, order: models.Order, table: models.Table | None,
                                    items: list[models.OrderItem]) -> None:
    if not order.payment_before_prep or table is None:
        return
    if not any(_order_item_is_active(item) for item in items):
        order.status = models.OrderStatus.cancelled
        order.cancelled_at = datetime.now(timezone.utc)
        if _always_open(session.get(models.Tenant, table.tenant_id)):
            _finish_served_visit(session, table)
        elif table.active_order_id == order.id:
            table.active_order_id = None
            session.add(table)


def _close_hitpay_before_draft_change(session: Session, order: models.Order, table: models.Table | None,
                                      background_tasks: BackgroundTasks) -> None:
    """With the order locked, close its old amount at HitPay before saving edits."""
    if not order.payment_before_prep:
        return
    if (_order_is_settled(order) or not _awaiting_prep_release(order) or order.deleted_at or order.staff_terminal_checkout
            or order.status == models.OrderStatus.cancelled or not table or not table.is_active
            or not _live_round(session, order, table)):
        raise HTTPException(409, "This order is no longer editable.")
    if not order.hitpay_checkout_started_at:
        return
    if _always_open(session.get(models.Tenant, order.tenant_id)):
        reference = _archive_edited_hitpay_checkout(session, order)
        background_tasks.add_task(_close_archived_hitpay_link, reference)
        return
    if order.hitpay_checkout_superseded:
        raise _retired_hitpay_checkout_pending()
    not_closed = HTTPException(409, detail={
        "code": "HITPAY_LINK_NOT_CLOSED",
        "message": "The payment link could not be closed. Your order was not changed.",
    })
    tenant = session.get(models.Tenant, order.tenant_id)
    api_key = _tenant_hitpay_api_key(tenant)
    if not tenant or not api_key:
        raise not_closed
    mode = _hitpay_mode(tenant)
    try:
        request_id = order.hitpay_payment_request_id or _hitpay_find_payment_request(
            api_key=api_key, mode=mode, reference=_hitpay_checkout_reference(order),
        )
        if not request_id:
            logger.warning("HitPay order change could not locate request: order=%s", order.id)
            raise not_closed
        payment = _hitpay_retrieve_payment_request(api_key=api_key, mode=mode, request_id=request_id)
        if (not isinstance(payment, dict) or payment.get("id") != request_id
                or not _paid_first_hitpay_matches(payment, tenant, order)):
            logger.warning("HitPay order change could not match request: order=%s", order.id)
            raise not_closed
        if _hitpay_status_is_paid(payment):
            order.hitpay_payment_request_id = request_id
            try:
                _settle_paid_first_hitpay(session, tenant, order, table, verified_payment=payment)
            except HTTPException as exc:
                logger.warning("HitPay reported completed but could not settle order during edit: order=%s", order.id)
                raise not_closed from exc
            raise HTTPException(409, "Payment already completed. Your order was not changed.")
        if not _hitpay_closed_unpaid(payment):
            # HitPay's documented pending response can omit `payments`. For a
            # pending/failed link, let the provider's delete-incomplete operation
            # decide in that case. Never infer closure from the missing field.
            if (str(payment.get("status") or "").lower() not in {"pending", "failed"}
                    or ("payments" in payment and not _hitpay_no_unresolved_attempts(payment))):
                raise not_closed
            if not _hitpay_delete_incomplete_request(api_key=api_key, mode=mode, request_id=request_id):
                raise not_closed
    except (requests.RequestException, ValueError) as exc:
        logger.warning("HitPay could not close checkout before order change: order=%s status=%s",
                       order.id, getattr(getattr(exc, "response", None), "status_code", None))
        raise not_closed from exc
    _track_retired_checkout(session, order)
    _reset_hitpay_checkout(order)


def _reset_hitpay_checkout(order: models.Order) -> None:
    order.hitpay_next_check_at = None
    order.hitpay_checkout_reference = f"pos-order-{order.id}-{uuid4().hex}"
    order.hitpay_payment_request_id = None
    order.hitpay_checkout_url = None
    order.hitpay_checkout_started_at = None
    order.hitpay_expected_cents = None
    order.hitpay_expected_currency = None
    order.hitpay_checkout_superseded = False


def _retired_hitpay_checkout_pending() -> HTTPException:
    return HTTPException(409, detail={
        "code": "HITPAY_PREVIOUS_LINK_CLOSING",
        "message": "Your updated order is saved. Don’t use the old payment link. Try Pay with HitPay again shortly.",
    })


def _hitpay_hosted_checkout_url(value: Any, mode: str) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        url = urlsplit(value)
    except ValueError:
        return None
    suffix = "hit-pay.com" if mode == "live" else "sandbox.hit-pay.com"
    if url.scheme == "https" and url.netloc in {f"checkout.{suffix}", f"securecheckout.{suffix}"}:
        return value
    return None


def _paid_first_checkout_review(order: models.Order) -> HTTPException:
    return HTTPException(409, detail={
        "code": "HITPAY_PAYMENT_REVIEW",
        "message": f"We couldn’t confirm the payment status for order #{order.id}. Please don’t pay again. Ask staff to check HitPay.",
    })


def _recover_paid_first_checkout(session: Session, tenant: models.Tenant, order: models.Order, table: models.Table) -> dict:
    """Inspect or recover one provider request. Never create another here."""
    api_key = _tenant_hitpay_api_key(tenant)
    if not api_key:
        raise _paid_first_checkout_review(order)
    mode = _hitpay_mode(tenant)
    reference = _hitpay_checkout_reference(order)
    try:
        request_id = order.hitpay_payment_request_id or _hitpay_find_payment_request(
            api_key=api_key, mode=mode, reference=reference,
        )
        if not request_id:
            raise _paid_first_checkout_review(order)
        payment = _hitpay_retrieve_payment_request(api_key=api_key, mode=mode, request_id=request_id)
    except (requests.RequestException, ValueError) as exc:
        logger.warning("HitPay status lookup failed tenant=%s order=%s reference=%s status=%s",
                       tenant.id, order.id, reference, getattr(getattr(exc, "response", None), "status_code", None))
        raise _paid_first_checkout_review(order) from exc
    if (not isinstance(payment, dict) or str(payment.get("id") or "") != request_id
            or not _paid_first_hitpay_matches(payment, tenant, order)):
        raise _paid_first_checkout_review(order)
    # A refunded, successful, or in-flight charge cannot be retried as unpaid.
    if _hitpay_status_is_paid(payment):
        order.hitpay_payment_request_id = request_id
        return _settle_paid_first_hitpay(session, tenant, order, table, verified_payment=payment)
    if _hitpay_closed_unpaid(payment):
        order.hitpay_payment_request_id = request_id
        session.add(order)
        return {"status": "expired", "order_id": order.id}
    payments = payment.get("payments")
    if (str(payment.get("status") or "").lower() not in {"pending", "failed"}
            or (payments is not None and (not isinstance(payments, list) or any(
                not isinstance(charge, dict) or str(charge.get("status") or "").lower()
                not in {"failed", "canceled", "cancelled", "void"} for charge in payments
            )))):
        raise _paid_first_checkout_review(order)
    url = _hitpay_hosted_checkout_url(payment.get("url") or order.hitpay_checkout_url, mode)
    if not url:
        raise _paid_first_checkout_review(order)
    order.hitpay_payment_request_id = request_id
    order.hitpay_checkout_url = url
    if not order.hitpay_next_check_at:
        order.hitpay_next_check_at = datetime.now(timezone.utc) + timedelta(seconds=1)
    session.add(order)
    session.commit()
    return {"status": "payable", "checkout_url": url, "hitpay_payment_request_id": request_id, "order_id": order.id}


# ============ PAYMENTS (Public - for customer checkout) ============


@app.post("/orders/{order_id}/create-hitpay-payment-request", responses={
    200: {"description": "Checkout uses the revised bill without waiting for the retired payment link."},
})
@limiter.limit(f"{getattr(settings, 'rate_limit_payment_per_minute', 10)}/minute")
def create_hitpay_payment_request(
    request: Request,
    response: Response,
    background_tasks: BackgroundTasks,
    order_id: int,
    table_token: str,
    current_user: Annotated[
        models.User | None,
        Depends(security.get_current_user_optional),
    ],
    payment_request: HitPayPaymentRequestCreate | None = None,
    session: Session = Depends(get_session),
) -> dict:
    """Create a HitPay payment request and return the hosted checkout URL."""
    table = session.exec(
        select(models.Table).where(models.Table.token == table_token)
    ).first()
    if not table:
        raise HTTPException(status_code=404, detail="Invalid table")

    order = session.exec(
        select(models.Order).where(
            models.Order.id == order_id, models.Order.table_id == table.id
        ).with_for_update()
    ).first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")

    tenant = session.exec(
        select(models.Tenant).where(models.Tenant.id == order.tenant_id)
    ).first()
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")
    staff_checkout = bool(
        current_user
        and current_user.tenant_id == tenant.id
        and has_permission(current_user, Permission.ORDER_MARK_PAID)
    )
    if _always_open(tenant) and not staff_checkout and not _owns_round(order, payment_request.session_id if payment_request else None):
        raise HTTPException(403, "This bill belongs to another guest.")
    check_only = bool(payment_request and payment_request.check_only)
    if check_only and not staff_checkout:
        raise HTTPException(403, "Only authorized staff can check payment from POS.")
    if order.status == models.OrderStatus.paid or order.paid_at is not None:
        if order.payment_before_prep and order.tenant_id == table.tenant_id and (staff_checkout or (
            _is_order_in_current_table_session(order, table) and _has_valid_table_access(
            table_token, qr_access=payment_request.qr_access if payment_request else None,
            staff_access=payment_request.staff_access if payment_request else None,
        ))) and order.payment_method == "hitpay" and order.prep_released_at is not None:
            return {"status": "paid", "order_id": order.id}
        raise HTTPException(400, "Order is already paid")
    replacing_expired = False
    if order.payment_before_prep:
        if not staff_checkout and not _has_valid_table_access(
            table_token,
            qr_access=payment_request.qr_access if payment_request else None,
            staff_access=payment_request.staff_access if payment_request else None,
        ):
            raise HTTPException(status_code=403, detail="Scan your table QR again to start checkout.")
        if not _live_round(session, order, table) or order.deleted_at:
            raise HTTPException(status_code=409, detail="This round is not active for payment.")
        if order.staff_terminal_checkout:
            raise HTTPException(409, "Staff switched this bill to terminal payment. Do not pay online.")
        if _staff_bill_held(order) or _counter_payment_requested(order):
            if check_only:
                return {"status": "not_started", "order_id": order.id}
            raise HTTPException(409, "This bill is awaiting payment at the counter.")
        if order.hitpay_checkout_started_at and not order.hitpay_checkout_superseded:
            stored_url = _hitpay_hosted_checkout_url(order.hitpay_checkout_url, _hitpay_mode(tenant))
            if not check_only and not (payment_request and payment_request.refresh_link) and order.hitpay_payment_request_id and stored_url:
                return {"status": "payable", "checkout_url": stored_url,
                        "hitpay_payment_request_id": order.hitpay_payment_request_id, "order_id": order.id}
            recovered = _recover_paid_first_checkout(session, tenant, order, table)
            if check_only or recovered["status"] != "expired":
                if check_only:
                    return {"status": recovered["status"], "order_id": order.id}
                return recovered
            replacing_expired = True
    if check_only:
        return {"status": "not_started", "order_id": order.id}
    if not tenant.customer_online_payment_enabled and not staff_checkout:
        raise HTTPException(
            status_code=403,
            detail=("Online payment is currently unavailable." if order.payment_before_prep else "Online payment is currently unavailable. Please pay at the cashier."),
        )
    items = session.exec(select(models.OrderItem).where(models.OrderItem.order_id == order_id)).all()
    total_cents = calculate_order_totals(items, tenant=tenant, order=order).total_cents
    if total_cents <= 0:
        raise HTTPException(status_code=400, detail="Order has no items")

    hitpay_api_key = _tenant_hitpay_api_key(tenant)
    if not hitpay_api_key:
        raise HTTPException(
            status_code=400, detail="HitPay is not configured for this tenant"
        )

    redirect_path = (
        payment_request.redirect_path.strip()
        if payment_request
        and isinstance(payment_request.redirect_path, str)
        and payment_request.redirect_path.strip()
        else None
    )
    redirect_url: str | None = None
    if redirect_path:
        if order.payment_before_prep and not staff_checkout:
            raise HTTPException(status_code=403, detail="Only staff can use a POS checkout return.")
        if not redirect_path.startswith("/pos"):
            raise HTTPException(status_code=400, detail="redirect_path must target /pos")
        request_base = _request_base_url(request)
        redirect_url = f"{request_base}{redirect_path}" if request_base else None
    else:
        frontend_base = _frontend_base_url(request)
        redirect_url = (
            f"{frontend_base}/menu/{table_token}/payment-success?order_id={order_id}&provider=hitpay"
            if frontend_base
            else None
        )
    currency = _resolve_tenant_payment_currency(tenant)
    # Only a fresh provider call consumes the hourly allowance. The route's
    # minute limit still applies to every request, including retries.
    throttle_checkout_creation(request, order_id, _draft_revision(order) if order.payment_before_prep else "legacy")
    retired_reference = None
    if order.payment_before_prep:
        # Also recover previously edited bills that were left on the old hold.
        if order.hitpay_checkout_superseded or replacing_expired:
            retired_reference = _archive_edited_hitpay_checkout(session, order)
        # Persist the unknown-attempt guard before any provider call. If the
        # call times out or the process dies, fail closed instead of issuing a second link.
        order.hitpay_checkout_started_at = datetime.now(timezone.utc)
        order.hitpay_expected_cents = total_cents
        order.hitpay_expected_currency = currency.upper()
        order.hitpay_payment_request_id = None
        order.hitpay_checkout_url = None
        session.add(order)
        session.commit()
    attempt_started = order.hitpay_checkout_started_at
    attempt_reference = _hitpay_checkout_reference(order)
    if order.payment_before_prep and redirect_url:
        parts = urlsplit(redirect_url)
        query = [(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True) if key != "checkout"]
        redirect_url = urlunsplit(parts._replace(query=urlencode([*query, ("checkout", attempt_reference)])))

    try:
        hitpay_request = _hitpay_create_payment_request(
            api_key=hitpay_api_key,
            mode=_hitpay_mode(tenant),
            amount_cents=total_cents,
            currency=currency,
            order=order,
            table=table,
            tenant=tenant,
            redirect_url=redirect_url,
        )
    except requests.RequestException as e:
        if order.payment_before_prep:
            invalid_fields = _hitpay_create_validation_fields(e)
            logger.warning("HitPay checkout create failed tenant=%s order=%s reference=%s status=%s error=%s validation_fields=%s",
                           tenant.id, order_id, attempt_reference,
                           getattr(getattr(e, "response", None), "status_code", None), type(e).__name__, invalid_fields)
            if invalid_fields is not None:
                locked = session.get(models.Order, order_id, populate_existing=True, with_for_update=True)
                if (locked and _hitpay_checkout_reference(locked) == attempt_reference and locked.hitpay_checkout_started_at == attempt_started
                        and not locked.hitpay_payment_request_id and not locked.paid_at):
                    _reset_hitpay_checkout(locked)
                    session.add(locked)
                    session.commit()
                    raise HTTPException(502, detail={"code": "HITPAY_REQUEST_REJECTED", "message":
                        f"HitPay rejected checkout for order #{order_id}. Ask staff to check the payment setup before retrying."}) from e
            raise _paid_first_checkout_review(order) from e
        _log_hitpay_request_exception(
            "create payment request", e, api_key=hitpay_api_key
        )
        raise HTTPException(status_code=502, detail="HitPay request failed") from e

    hitpay_id = hitpay_request.get("id")
    checkout_url = hitpay_request.get("url")
    if order.payment_before_prep:
        order = session.get(models.Order, order_id, populate_existing=True, with_for_update=True)
        if _hitpay_checkout_reference(order) != attempt_reference:
            retired = session.get(models.RetiredHitPayCheckout, attempt_reference, with_for_update=True)
            if retired and hitpay_id and not retired.request_id:
                retired.request_id = str(hitpay_id)
                session.add(retired)
                session.commit()
                _close_archived_hitpay_link(attempt_reference)
            raise HTTPException(409, "Your order changed. Select Pay with HitPay to open checkout for the new total.")
        if order.status == models.OrderStatus.cancelled or order.hitpay_checkout_superseded:
            # Creation was already in flight when the customer removed items.
            # Keep its ID for reconciliation, but never return a payable URL.
            if order.hitpay_checkout_started_at == attempt_started:
                if hitpay_id and not order.hitpay_payment_request_id:
                    order.hitpay_payment_request_id = str(hitpay_id)
                    _track_retired_checkout(session, order)
                    session.add(order)
                session.commit()
                _close_cancelled_hitpay_link(order_id)
            if order.status == models.OrderStatus.cancelled:
                raise HTTPException(409, "This order was cancelled.")
            if order.staff_terminal_checkout:
                raise HTTPException(409, "Staff switched this bill to terminal payment. Do not pay online.")
            raise _retired_hitpay_checkout_pending()
        if order.paid_at and order.payment_method == "hitpay" and order.prep_released_at:
            return {"status": "paid", "order_id": order_id}
        checkout_url = _hitpay_hosted_checkout_url(checkout_url, _hitpay_mode(tenant))
        if not hitpay_id or not checkout_url:
            raise _paid_first_checkout_review(order)
        if order.hitpay_checkout_started_at != attempt_started or (order.hitpay_payment_request_id and order.hitpay_payment_request_id != str(hitpay_id)):
            raise _paid_first_checkout_review(order)
    if not hitpay_id or not checkout_url:
        raise HTTPException(
            status_code=502,
            detail="Invalid response from HitPay (missing id or url)",
        )

    order.hitpay_payment_request_id = str(hitpay_id)
    if order.payment_before_prep:
        order.hitpay_checkout_url = str(checkout_url)
        order.hitpay_next_check_at = datetime.now(timezone.utc) + timedelta(seconds=1)
    session.add(order)
    session.commit()
    if retired_reference and not replacing_expired:
        background_tasks.add_task(_close_archived_hitpay_link, retired_reference)

    return {
        "checkout_url": checkout_url,
        "hitpay_payment_request_id": str(hitpay_id),
        "order_id": order_id,
    }


@app.get("/orders/{order_id}/hitpay-status")
@limiter.limit("120/minute", key_func=_rate_limit_key_payment_order)
def hitpay_status(request: Request, response: Response, order_id: int, table_token: str,
                  checkout: str = Query(min_length=1, max_length=100), session: Session = Depends(get_session)) -> dict:
    """No provider call, creation, or settlement. Only expose this exact return's state."""
    response.headers["Cache-Control"] = "no-store"
    order = session.exec(select(models.Order).join(models.Table, models.Table.id == models.Order.table_id).where(
        models.Order.id == order_id, models.Order.payment_before_prep.is_(True),
        models.Table.token == table_token, models.Table.tenant_id == models.Order.tenant_id,
    )).first()
    if not order:
        raise HTTPException(404, "Order not found")
    retired = session.get(models.RetiredHitPayCheckout, checkout)
    if retired and retired.order_id == order_id and retired.verified_paid_at:
        raise _review_response()
    if (checkout != _hitpay_checkout_reference(order) or retired or order.staff_terminal_checkout
            or order.deleted_at or order.status == models.OrderStatus.cancelled or order.hitpay_checkout_superseded
            or not order.hitpay_payment_request_id):
        raise HTTPException(409, "Checkout changed. Please check with staff before paying again.")
    if order.paid_at and order.payment_method == "hitpay" and order.hitpay_charge_id and order.prep_released_at:
        return {"status": "paid", "order_id": order_id}
    if _order_is_settled(order) or not order.hitpay_next_check_at:
        raise HTTPException(409, "Please check with staff before paying again.")
    return {"status": "pending", "order_id": order_id}


@app.post("/orders/{order_id}/confirm-hitpay-payment")
@limiter.limit(f"{getattr(settings, 'rate_limit_payment_per_minute', 10)}/minute")
@limiter.limit(
    f"{getattr(settings, 'rate_limit_payment_per_order_per_hour', 3)}/hour",
    key_func=_rate_limit_key_payment_order,
)
def confirm_hitpay_payment(
    request: Request,
    response: Response,
    order_id: int,
    table_token: str,
    session: Session = Depends(get_session),
    checkout: str | None = Query(None, max_length=100),
) -> dict:
    """Verify a HitPay payment request is completed and mark our order as paid."""
    table = session.exec(
        select(models.Table).where(models.Table.token == table_token)
    ).first()
    if not table:
        raise HTTPException(status_code=404, detail="Invalid table")

    order = session.exec(
        select(models.Order).where(
            models.Order.id == order_id, models.Order.table_id == table.id
        ).with_for_update()
    ).first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")

    if order.payment_before_prep:
        reference = checkout or _hitpay_checkout_reference(order)
        attempt = session.get(models.RetiredHitPayCheckout, reference)
        if attempt and attempt.order_id == order.id and (checkout or not order.staff_terminal_checkout):
            tenant = session.get(models.Tenant, order.tenant_id)
            if tenant and _verify_retired_checkout(session, tenant, attempt):
                raise _review_response()
            raise HTTPException(409, "This checkout is no longer current. Do not use the old link.")
        if order.staff_terminal_checkout:
            raise HTTPException(409, "Staff switched this bill to terminal payment. Do not pay online.")
        if checkout and checkout != _hitpay_checkout_reference(order):
            raise HTTPException(409, "This checkout was replaced. Return to your order for the latest payment status.")
        # Redirects generated before checkout references were included cannot
        # safely confirm a newer amount on behalf of an older link.
        if not checkout and session.exec(select(models.RetiredHitPayCheckout.reference).where(
            models.RetiredHitPayCheckout.order_id == order_id,
        ).limit(1)).first():
            raise HTTPException(409, "Return to your order for the latest payment status.")

    if order.status == models.OrderStatus.paid and order.paid_at is not None:
        return {
            "status": "paid",
            "order_id": order.id,
            "already_paid": True,
            "payment_method": order.payment_method,
        }

    if not order.hitpay_payment_request_id:
        raise HTTPException(
            status_code=400,
            detail="No HitPay payment request linked; create a HitPay checkout first",
        )

    tenant = session.exec(
        select(models.Tenant).where(models.Tenant.id == order.tenant_id)
    ).first()
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")
    if order.payment_before_prep:
        return _settle_paid_first_hitpay(session, tenant, order, table)

    hitpay_api_key = _tenant_hitpay_api_key(tenant)
    if not hitpay_api_key:
        raise HTTPException(
            status_code=400, detail="HitPay is not configured for this tenant"
        )

    try:
        hitpay_request = _hitpay_retrieve_payment_request(
            api_key=hitpay_api_key,
            mode=_hitpay_mode(tenant),
            request_id=order.hitpay_payment_request_id,
        )
    except requests.RequestException as e:
        _log_hitpay_request_exception(
            "retrieve payment request", e, api_key=hitpay_api_key
        )
        raise HTTPException(status_code=502, detail="HitPay request failed") from e

    if not _hitpay_status_is_paid(hitpay_request):
        state = hitpay_request.get("status") or "unknown"
        raise HTTPException(
            status_code=400,
            detail=f"HitPay payment request not completed (status: {state})",
        )

    items = session.exec(
        select(models.OrderItem).where(models.OrderItem.order_id == order_id)
    ).all()
    total_cents = calculate_order_totals(items, tenant=tenant, order=order).total_cents
    currency = _resolve_tenant_payment_currency(tenant)
    _validate_hitpay_payment_matches_order(
        hitpay_request,
        order=order,
        total_cents=total_cents,
        currency=currency,
    )

    _mark_order_paid_from_provider(
        session=session,
        tenant=tenant,
        order=order,
        table=table,
        payment_method="hitpay",
        provider_reference=f"HitPay {order.hitpay_payment_request_id}",
    )

    return {"status": "paid", "order_id": order.id}


@app.post("/payments/hitpay/webhook")
async def hitpay_webhook(
    request: Request,
    session: Session = Depends(get_session),
) -> dict:
    """Receive HitPay payment-request webhooks and mark orders paid after HMAC validation."""
    raw_body = await request.body()
    try:
        payload = json.loads(raw_body.decode("utf-8") or "{}")
    except json.JSONDecodeError as e:
        raise HTTPException(status_code=400, detail="Invalid JSON payload") from e

    request_id = (
        payload.get("id")
        or payload.get("payment_request_id")
        or (payload.get("payment_request") or {}).get("id")
    )
    if not request_id:
        raise HTTPException(status_code=400, detail="Missing HitPay payment request id")
    request_id = str(request_id)

    reference_number = str(payload.get("reference_number") or "")
    retired = session.exec(select(models.RetiredHitPayCheckout).where(
        models.RetiredHitPayCheckout.request_id == request_id,
    )).first() or (session.get(models.RetiredHitPayCheckout, reference_number) if reference_number else None)
    order = session.get(models.Order, retired.order_id, with_for_update=True) if retired else session.exec(
        select(models.Order).where(models.Order.hitpay_payment_request_id == request_id).with_for_update()
    ).first()
    if not order:
        metadata = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
        order_ref = str(metadata.get("order_id") or "")
        if not order_ref and reference_number.startswith("pos-order-"):
            order_ref = reference_number.removeprefix("pos-order-").split("-", 1)[0]
        if order_ref.isdigit():
            order = session.get(models.Order, int(order_ref), with_for_update=True)

    if not order:
        # Do not let unauthenticated webhook callers enumerate valid HitPay request IDs.
        # A real HitPay retry for an unknown request is still safely ignored.
        return {"status": "ignored"}

    tenant = session.get(models.Tenant, order.tenant_id)
    if not tenant:
        raise HTTPException(status_code=404, detail="Tenant not found")

    salt = _tenant_hitpay_webhook_salt(tenant)
    if not salt:
        raise HTTPException(status_code=400, detail="HitPay webhook salt is not configured")

    if not _hitpay_signature_valid(raw_body, request.headers.get("Hitpay-Signature"), salt):
        raise HTTPException(status_code=401, detail="Invalid HitPay webhook signature")

    event_type = (request.headers.get("Hitpay-Event-Type") or "").strip().lower()
    event_object = (request.headers.get("Hitpay-Event-Object") or "").strip().lower()
    should_mark_paid = (
        _hitpay_status_is_paid(payload)
        or event_type == "payment_request.completed"
        or (event_object == "payment_request" and event_type == "completed")
    )
    if not should_mark_paid:
        return {"status": "ignored", "order_id": order.id}

    if not retired and order.payment_before_prep and request_id != order.hitpay_payment_request_id:
        # An edit may have committed while this callback waited for the order lock.
        retired = session.exec(select(models.RetiredHitPayCheckout).where(
            models.RetiredHitPayCheckout.order_id == order.id,
            models.RetiredHitPayCheckout.request_id == request_id,
        )).first() or (session.get(models.RetiredHitPayCheckout, reference_number) if reference_number else None)
    if retired:
        if retired.order_id != order.id or retired.request_id not in (None, request_id):
            return {"status": "ignored"}
        if _verify_retired_checkout(session, tenant, retired, request_id):
            return {"status": "manual_review", "order_id": order.id}
        return {"status": "ignored"}

    if order.payment_before_prep:
        if order.staff_terminal_checkout or order.status == models.OrderStatus.cancelled or order.hitpay_checkout_superseded:
            # Pre-upgrade cancelled links may still be on the order itself.
            if request_id != order.hitpay_payment_request_id and (
                order.hitpay_payment_request_id or not order.hitpay_checkout_started_at
                or reference_number != _hitpay_checkout_reference(order)
            ):
                return {"status": "ignored"}
            if _verify_retired_checkout(session, tenant, _track_retired_checkout(session, order), request_id):
                return {"status": "manual_review", "order_id": order.id}
            return {"status": "ignored"}
        if order.prep_released_at is not None and order.paid_at is not None:
            if request_id == order.hitpay_payment_request_id:
                return {"status": "paid", "order_id": order.id}
            logger.warning("HitPay completion for a different request after settlement: order=%s", order.id)
            return {"status": "ignored"}
        if request_id != order.hitpay_payment_request_id:
            if order.hitpay_payment_request_id or not order.hitpay_checkout_started_at:
                logger.warning("HitPay completion outside current checkout: order=%s", order.id)
                return {"status": "ignored"}
            if str(payload.get("reference_number") or "") != _hitpay_checkout_reference(order):
                logger.warning("HitPay completion reference differs from current checkout: order=%s", order.id)
                return {"status": "ignored"}
            # Never settle on webhook contents alone: retrieve this ID using this tenant's key.
            order.hitpay_payment_request_id = request_id
        table = session.get(models.Table, order.table_id) if order.table_id else None
        return _settle_paid_first_hitpay(session, tenant, order, table)

    items = session.exec(
        select(models.OrderItem).where(models.OrderItem.order_id == order.id)
    ).all()
    total_cents = calculate_order_totals(items, tenant=tenant, order=order).total_cents
    _validate_hitpay_payment_matches_order(
        payload,
        order=order,
        total_cents=total_cents,
        currency=_resolve_tenant_payment_currency(tenant),
    )

    table = session.get(models.Table, order.table_id) if order.table_id else None
    _mark_order_paid_from_provider(
        session=session,
        tenant=tenant,
        order=order,
        table=table,
        payment_method="hitpay",
        provider_reference=f"HitPay {request_id}",
    )
    return {"status": "paid", "order_id": order.id}
