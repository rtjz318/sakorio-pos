# Rate Limiting – Production Readiness

Rate limiting is implemented per the [ROADMAP](../../ROADMAP.md) (tanjunnan0101/pos). This doc covers production checklist and behaviour.

## What is implemented

- **Global:** 100 requests/minute per client IP (configurable).
- **Password login** `POST /token`: 5 failed attempts per 15 minutes per normalized sign-in email and client IP. Successful logins do not count toward that limit, and different staff on the same Wi-Fi do not share it. The general per-IP burst ceiling still applies to this endpoint. **OTP verification** `POST /token/otp` retains its existing separate per-IP limit.
- **Register** `POST /register`, `POST /register/provider`: 3 per hour per IP.
- **HitPay**: the 10/minute IP limit remains on both create and confirm routes. The hourly creation limit (default 3 per IP per order) counts new provider requests, not reads of saved links. For pay-before-prep orders it is scoped to the server-calculated basket revision, so editing the order does not inherit an exhausted allowance. Confirmation retains its separate per-order hourly limit.
- **Public menu & discovery** (unauthenticated): table menus, order submission, order history, call-waiter, request-payment, item edits, cancellations, public discovery and table validation use `RATE_LIMIT_PUBLIC_MENU_PER_MINUTE` (default 30 per minute per IP per URL path).
- **Current order** `GET /menu/{table_token}/order`: 30 reads/minute per guest session and IP on the table path, plus an aggregate IP cap on that path (the higher of the global and public menu settings, default 100/minute). Anonymous readers without a session share one reader bucket. This does not grant access to other guests’ orders.
- **Guest feedback** (anonymous): `POST /public/tenants/{tenant_id}/guest-feedback`: **15 submissions/hour per IP** (`RATE_LIMIT_GUEST_FEEDBACK_PER_HOUR`).
- **Password reset**: `POST /password-reset/request`, `POST /password-reset/confirm`: **5/hour per IP** (`RATE_LIMIT_PASSWORD_RESET_PER_HOUR`).
- **Uploads** (authenticated, per user): `POST /tenant/logo`, `POST /products/{id}/image`, `POST /provider/products/{id}/image`: **10 uploads per hour per user**.
- **Admin/management** (authenticated, per user): `GET/PUT /tenant/settings`, `GET/POST/PUT/DELETE /tables` (and table activate/close/regenerate-pin/assign-waiter), `GET/POST /providers`, `GET /providers/{id}`, **`/inventory/*`**, **`/reports/*`** (including attendance Excel exports), **`/staff-contracts/*`**, **`/staff-contract-templates/*`**, **`GET /tenant/data-export`**, **`POST /tenant/purge`**, `GET /tenant/guest-feedback`: **30 requests/minute per user** (`RATE_LIMIT_ADMIN_PER_MINUTE`). Same pattern applies to other authenticated management routes declared in `main.py` that use the admin limiter.
- **Storage:** Redis (shared across instances). In-memory fallback if Redis is down (per-instance limits).
- **Client IP:** Taken from `X-Forwarded-For` (first IP) when present, else `request.client.host`. Ensure your reverse proxy (HAProxy, nginx) sets `X-Forwarded-For` so limits are per end-user, not per proxy.
- **Per-user key:** For upload and admin limits, the key is derived from the JWT (tenant_id or provider_id + sub) when present; no database lookup.
- **Logging:** Each 429 is logged (path, method, client key) for security monitoring.
- **Response:** HTTP 429 with `Retry-After`. SlowAPI limits also return `X-RateLimit-*` headers.

## Production checklist

- [ ] **Redis:** Backend has `REDIS_URL` (or `RATE_LIMIT_REDIS_URL`) so rate limits are shared across instances. Without Redis, each instance has its own in-memory limit (weaker under load balancer).
- [ ] **Proxy:** Reverse proxy sends `X-Forwarded-For` (e.g. HAProxy `option forwardfor`). Otherwise all traffic is counted under the proxy IP and legitimate users can be blocked together.
- [ ] **Env (optional):** Set in `config.env` or environment:
  - `RATE_LIMIT_ENABLED=true` (default)
  - `RATE_LIMIT_GLOBAL_PER_MINUTE=100`
  - `RATE_LIMIT_LOGIN_PER_15MIN=5`
  - `RATE_LIMIT_REGISTER_PER_HOUR=3`
  - `RATE_LIMIT_PAYMENT_PER_MINUTE=10`
  - `RATE_LIMIT_PAYMENT_PER_ORDER_PER_HOUR=3`
  - `RATE_LIMIT_PUBLIC_MENU_PER_MINUTE=30`
  - `RATE_LIMIT_UPLOAD_PER_HOUR=10`
  - `RATE_LIMIT_ADMIN_PER_MINUTE=30`
- [ ] **Monitoring:** Grep logs for "Rate limit exceeded" to detect abuse or tune limits.
- [ ] **Disable if needed:** Set `RATE_LIMIT_ENABLED=false` to turn off (e.g. debugging); limits are then no-ops.

## Tests

- **API test:** `npm run test:rate-limit --prefix front` (or `node front/scripts/test-rate-limit.mjs`). Requires a running test app and Redis. Asserts the sixth wrong password for the same identity and IP is throttled; the register quota is still shared per IP. Run the register checks only on disposable test data.
- **Smoke:** Normal Puppeteer flows (landing, register page, demo-data with login) should still pass; rate limits allow normal single-request usage.

## Not implemented (future)

- CAPTCHA after failed logins.
- Per-tenant or stricter per-user limits for other authenticated endpoints (e.g. catalog 60/min); global and endpoint-specific limits above cover the roadmap priorities.
