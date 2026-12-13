"""Server clock and explicit eligibility for Morinaga's lunch drinks."""

from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from .settings import settings

_SINGAPORE = ZoneInfo("Asia/Singapore")
_START = time(10)
_END = time(16)
_REGULAR_CENTS = 280
_LUNCH_CENTS = 200
_DRINKS = frozenset({"oolong tea", "green tea", "coca-cola", "coca-cola zero", "sprite", "bottled water"})


@dataclass(frozen=True)
class LunchMenuPrice:
    effective_cents: int
    refresh_after_ms: int

    def presentation(self) -> dict[str, int]:
        return {
            "effective_price_cents": self.effective_cents,
            "regular_price_cents": _REGULAR_CENTS,
            "price_refresh_after_ms": self.refresh_after_ms,
        }


def lunch_menu_price(
    tenant_id: int, product_name: str | None, base_cents: int | None, now: datetime
) -> LunchMenuPrice | None:
    # The launch manifest uses these exact canonical names. The base price guard
    # prevents silently overriding an operator's deliberate future price change.
    if (
        tenant_id != settings.morinaga_lunch_pricing_tenant_id
        or base_cents != _REGULAR_CENTS
        or (product_name or "").strip().casefold() not in _DRINKS
    ):
        return None

    local = now.astimezone(_SINGAPORE)
    during_lunch = _START <= local.time() < _END
    if local.time() < _START:
        boundary = datetime.combine(local.date(), _START, _SINGAPORE)
    elif during_lunch:
        boundary = datetime.combine(local.date(), _END, _SINGAPORE)
    else:
        boundary = datetime.combine(local.date() + timedelta(days=1), _START, _SINGAPORE)
    remaining = boundary.astimezone(timezone.utc) - now
    # Round up to prevent a client request being scheduled just before the boundary.
    remaining_ms = (remaining // timedelta(microseconds=1) + 999) // 1000
    return LunchMenuPrice(_LUNCH_CENTS if during_lunch else _REGULAR_CENTS, remaining_ms)
