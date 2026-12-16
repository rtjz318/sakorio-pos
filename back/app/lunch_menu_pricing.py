"""Server clock and explicit eligibility for Morinaga's lunch drinks."""

from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from . import models
from .settings import settings

_SINGAPORE = ZoneInfo("Asia/Singapore")
_START = time(10, 30)
_END = time(16)
_ALCOHOL = {"beer", "whisky", "shochu", "shochu cocktail", "plum wine", "sake", "fruit liquor & wine"}


def lunch_setting(tenant: models.Tenant | None) -> bool | None:
    if tenant is None:
        return None
    if tenant.lunch_specials_enabled is not None:
        return tenant.lunch_specials_enabled
    if tenant.id is not None and tenant.id == settings.morinaga_lunch_pricing_tenant_id:
        return True
    return None


@dataclass(frozen=True)
class LunchMenuPrice:
    regular_cents: int
    effective_cents: int
    refresh_after_ms: int

    def presentation(self) -> dict[str, int]:
        return {
            "effective_price_cents": self.effective_cents,
            "regular_price_cents": self.regular_cents,
            "price_refresh_after_ms": self.refresh_after_ms,
        }


    def options(self, options: dict | list | None) -> dict | list | None:
        # Bottle prices are stored as increments over a glass. Offset the glass
        # reduction on both the displayed choices and the trusted order calculation.
        discount = self.regular_cents - self.effective_cents
        if not discount or not isinstance(options, dict) or self.effective_cents != 780:
            return options
        prices = options.get("prices_cents")
        if not isinstance(prices, dict):
            return options
        adjusted = dict(prices)
        for label, delta in prices.items():
            if label.strip().casefold().startswith("bottle") and isinstance(delta, int):
                adjusted[label] = delta + discount
        return {**options, "prices_cents": adjusted}

    def questions(self, questions: list[dict]) -> list[dict]:
        return [{**q, "options": self.options(q.get("options"))} for q in questions]


def lunch_menu_price(
    tenant: models.Tenant | None, product: models.Product | models.ProductCatalog | None,
    base_cents: int | None, now: datetime,
) -> LunchMenuPrice | None:
    if not lunch_setting(tenant) or not product or base_cents is None:
        return None
    if (product.category or "").strip().casefold() != "drinks":
        return None
    group = (product.subcategory or "").strip().casefold()
    if group == "soft drinks" and base_cents >= 200:
        offer = 200
    elif group in _ALCOHOL and 900 <= base_cents <= 1100:
        offer = 780
    else:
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
    return LunchMenuPrice(base_cents, offer if during_lunch else base_cents, remaining_ms)
