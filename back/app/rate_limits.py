"""
Central SlowAPI rate limiter and key helpers.

Used by main.py and APIRouter modules so included routes get the same limits as top-level routes.
"""

from __future__ import annotations

import logging
import os
from functools import lru_cache
from hashlib import sha256
from math import ceil
from time import time

from fastapi import HTTPException, Request
from limits import RateLimitItemPerHour, RateLimitItemPerMinute
from limits.errors import StorageError
from limits.storage import MemoryStorage, storage_from_string
from limits.strategies import FixedWindowRateLimiter

from .settings import settings

logger = logging.getLogger(__name__)

try:
    from slowapi import Limiter, _rate_limit_exceeded_handler
    from slowapi.errors import RateLimitExceeded

    _SLOWAPI_AVAILABLE = True
except ImportError:
    _SLOWAPI_AVAILABLE = False
    Limiter = None  # type: ignore[misc, assignment]
    RateLimitExceeded = None  # type: ignore[misc, assignment]
    _rate_limit_exceeded_handler = None  # type: ignore[misc, assignment]


def rate_limit_redis_url() -> str:
    """Redis URL for optional custom rate-limit store and manual counters."""
    u = (settings.rate_limit_redis_url or os.getenv("REDIS_URL", "redis://localhost:6379")).strip()
    return u or "redis://localhost:6379"


def rate_limit_key(request: Request) -> str:
    """Client IP for rate limiting: X-Forwarded-For (first hop) when behind proxy, else client host."""
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    if request.client:
        return request.client.host
    return "unknown"


def rate_limit_key_user(request: Request) -> str:
    """Per-user rate limit key when authenticated, else IP (for upload/admin limits)."""
    from . import security

    user_key = security.get_rate_limit_user_key(request)
    return user_key if user_key else rate_limit_key(request)


@lru_cache(maxsize=1)
def _window_store() -> FixedWindowRateLimiter:
    return FixedWindowRateLimiter(storage_from_string(
        rate_limit_redis_url(), wrap_exceptions=True,
        socket_connect_timeout=1.0, socket_timeout=1.0,
    ))


_window_fallback = FixedWindowRateLimiter(MemoryStorage())


def throttle_checkout_creation(request: Request, order_id: int, revision: str) -> None:
    """Count actual link creations for the server-priced basket, not saved-link reads."""
    limit = settings.rate_limit_payment_per_order_per_hour
    if not settings.rate_limit_enabled or limit <= 0:
        return
    window = RateLimitItemPerHour(limit, namespace="sakorio-checkout-create")
    key = (rate_limit_key(request), str(order_id), revision)

    def check(store: FixedWindowRateLimiter) -> int | None:
        if store.hit(window, *key):
            return None
        return max(1, ceil(store.get_window_stats(window, *key).reset_time - time()))

    try:
        retry_after = check(_window_store())
    except StorageError:
        retry_after = check(_window_fallback)
    if retry_after is not None:
        raise HTTPException(429, "Too many new payment links for this bill. Please try again later.",
                            headers={"Retry-After": str(retry_after)})


def throttle_password_login(request: Request, username: str, *, failed: bool = False) -> None:
    """Throttle wrong passwords for this login identity and IP, not everyone on its Wi-Fi."""
    limit = settings.rate_limit_login_per_15min
    if not settings.rate_limit_enabled or limit <= 0:
        return
    window = RateLimitItemPerMinute(limit, 15, namespace="sakorio-password-failures")
    # Keep usernames out of rate-limit storage. Share the counter across portal/tenant selectors.
    identity = sha256(username.strip().casefold().encode()).hexdigest()
    key = (rate_limit_key(request), identity)

    def check(store: FixedWindowRateLimiter) -> int | None:
        if failed:
            store.hit(window, *key)
        elif not store.test(window, *key):
            return max(1, ceil(store.get_window_stats(window, *key).reset_time - time()))
        return None

    try:
        retry_after = check(_window_store())
    except StorageError:
        retry_after = check(_window_fallback)
    if retry_after is not None:
        logger.warning("Password login failure limit exceeded for client=%s", key[0])
        raise HTTPException(
            status_code=429,
            detail="Too many login attempts. Please try again later.",
            headers={"Retry-After": str(retry_after)},
        )


def table_menu_key(request: Request) -> str:
    """One busy table must not consume every table's Wi-Fi allowance."""
    token = request.path_params.get("table_token", "")
    return f"menu:{rate_limit_key(request)}:{sha256(token.encode()).hexdigest()}"


def current_order_reader_key(request: Request) -> str:
    """Separate diners on a shared QR and Wi-Fi without storing guest tokens."""
    guest = request.query_params.get("session_id", "")
    return f"reader:{rate_limit_key(request)}:{sha256(guest.encode()).hexdigest()}"


def rate_limit_key_payment_order(request: Request) -> str:
    """Per-order per-IP key for payment attempt limits (e.g. 3/hour per order)."""
    parts = request.url.path.rstrip("/").split("/")
    order_id = "0"
    for i, p in enumerate(parts):
        if p == "orders" and i + 1 < len(parts) and parts[i + 1].isdigit():
            order_id = parts[i + 1]
            break
    return f"po:{order_id}:{rate_limit_key(request)}"


def rate_limit_exceeded_handler_log(request: Request, exc: "RateLimitExceeded"):
    """Log rate limit violations then return 429 (for security monitoring)."""
    logger.warning(
        "Rate limit exceeded: path=%s method=%s client=%s",
        request.url.path,
        request.method,
        rate_limit_key(request),
    )
    if _rate_limit_exceeded_handler is None:
        raise exc
    return _rate_limit_exceeded_handler(request, exc)


class _NoOpLimiter:
    """No-op limiter when slowapi is not installed; allows same decorator pattern."""

    @staticmethod
    def limit(*args, **kwargs):
        def decorator(f):
            return f

        return decorator


if _SLOWAPI_AVAILABLE and Limiter is not None:
    _storage_uri = settings.rate_limit_redis_url or os.getenv("REDIS_URL", "redis://localhost:6379")
    _global_limit = f"{settings.rate_limit_global_per_minute}/minute"
    limiter = Limiter(
        key_func=rate_limit_key,
        default_limits=[_global_limit],
        storage_uri=_storage_uri,
        enabled=settings.rate_limit_enabled,
        headers_enabled=True,
        swallow_errors=True,
        in_memory_fallback_enabled=True,
        in_memory_fallback=[_global_limit],
    )
else:
    limiter = _NoOpLimiter()


def register_rate_limit_exception_handler(app) -> None:
    """Attach SlowAPI exception handler and app.state.limiter when SlowAPI is available."""
    if _SLOWAPI_AVAILABLE and RateLimitExceeded is not None:
        app.state.limiter = limiter
        app.add_exception_handler(RateLimitExceeded, rate_limit_exceeded_handler_log)


def admin_user_limit():
    """Authenticated admin/management routes (per-user key, falls back to IP)."""
    return limiter.limit(
        f"{getattr(settings, 'rate_limit_admin_per_minute', 30)}/minute",
        key_func=rate_limit_key_user,
    )


def public_menu_ip_limit():
    """Unauthenticated public endpoints (booking, menu discovery, etc.) — per IP."""
    return limiter.limit(
        f"{getattr(settings, 'rate_limit_public_menu_per_minute', 30)}/minute",
        key_func=rate_limit_key,
    )


# Backwards-compatible names for main.py decorators (same functions as historic module-level defs)
_rate_limit_key = rate_limit_key
_rate_limit_key_user = rate_limit_key_user
_rate_limit_key_payment_order = rate_limit_key_payment_order
