"""Server clock and explicit eligibility for Morinaga's lunch specials."""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Literal
from zoneinfo import ZoneInfo

from . import models
from .kitchen_stations_util import DRY_NOODLE_CATEGORIES
from .settings import settings

_SINGAPORE = ZoneInfo("Asia/Singapore")
LUNCH_START = time(10, 30)
LUNCH_END = time(17, 30)
_IZAKAYA_CODES = {"D1", "D2", "D3", "D4", "D6", "D7"}
_ALCOHOL = {"beer", "whisky", "shochu", "shochu cocktail", "plum wine", "sake", "fruit liquor & wine"}


def lunch_setting(tenant: models.Tenant | None) -> bool | None:
    if tenant is None:
        return None
    if tenant.lunch_specials_enabled is not None:
        return tenant.lunch_specials_enabled
    if tenant.id is not None and tenant.id == settings.morinaga_lunch_pricing_tenant_id:
        return True
    return None


LunchMode = Literal["auto", "force_lunch", "force_dinner"]


def lunch_mode(tenant: models.Tenant | None) -> LunchMode | None:
    """Manual modes persist. Only Auto consults the Singapore service clock."""
    enabled = lunch_setting(tenant)
    if tenant is None or enabled is None:
        return None
    if not enabled:
        return "force_dinner"
    return "force_lunch" if tenant.force_lunch else "auto"


def lunch_active(mode: LunchMode | None, now: datetime) -> bool:
    return mode == "force_lunch" or (
        mode == "auto" and LUNCH_START <= now.astimezone(_SINGAPORE).time() < LUNCH_END
    )


def lunch_menu_active(tenant: models.Tenant | None, now: datetime) -> bool:
    """Only Morinaga's menu has the photographed Izakaya selection."""
    return bool(tenant and tenant.id == 3 and not tenant.is_demo
                and tenant.name.strip().casefold() == "morinaga ramen izakaya"
                and lunch_active(lunch_mode(tenant), now))


def singapore_day(now: datetime) -> date:
    return now.astimezone(_SINGAPORE).date()


def lunch_category(category: str | None, name: str | None, *, stir_fry: bool = False) -> str | None:
    """Project existing products into lunch sections without copying or changing them."""
    section = (category or "").strip().casefold()
    if stir_fry and section == "stir fried menu":
        return "Stir Fried Menu"
    if section in DRY_NOODLE_CATEGORIES or section in {"ramen", "drinks", "rice category"}:
        return category
    dish = (name or "").strip()
    # The merged Rice section also contains dinner-only fried rice.
    if section == "rice" and dish.casefold() in {"rice", "half rice"}:
        return "Rice"
    code = dish.partition(" ")[0].upper()
    if section == "izakaya menu" and (code in _IZAKAYA_CODES or dish.casefold() == "aburi chashu (seared)"):
        return "Izakaya Menu"
    if section == "deep fried menu" and code in {"C1", "C3"}:
        return "Izakaya Menu"
    return None


@dataclass(frozen=True)
class LunchMenuPrice:
    regular_cents: int
    effective_cents: int
    refresh_after_ms: int
    noodle_lunch: bool | None = None

    def presentation(self) -> dict[str, int]:
        if self.noodle_lunch is not None:
            # The bowl's base price never changes. Only the size choices do.
            return {"price_refresh_after_ms": self.refresh_after_ms}
        return {
            "effective_price_cents": self.effective_cents,
            "regular_price_cents": self.regular_cents,
            "price_refresh_after_ms": self.refresh_after_ms,
        }

    def is_noodle_size(self, options: dict | list | None, label: str) -> bool:
        choices = options.get("choices") if isinstance(options, dict) else options
        return self.noodle_lunch is not None and (
            label.strip().casefold() == "noodle size" or choices == ["Regular", "Large", "Extra Large"]
        )

    def options(self, options: dict | list | None, label: str) -> dict | list | None:
        if self.noodle_lunch is not None:
            if not self.is_noodle_size(options, label):
                return options
            prices = ({"Regular": 0, "Free Upsize": 0} if self.noodle_lunch
                      else {"Regular": 0, "Large": 100, "Extra Large": 200})
            return {"choices": list(prices), "multi": False, "prices_cents": prices}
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
        result = []
        for q in questions:
            options = q.get("options")
            item = {**q, "options": self.options(options, q["label"])}
            if self.is_noodle_size(options, q["label"]):
                item.update(scheduled_size=True, required=True, multi=False)
            result.append(item)
        return result


def lunch_menu_price(
    tenant: models.Tenant | None, product: models.Product | models.ProductCatalog | None,
    base_cents: int | None, now: datetime,
) -> LunchMenuPrice | None:
    mode = lunch_mode(tenant)
    if mode is None or not product or base_cents is None:
        return None
    category = (product.category or "").strip().casefold()
    group = (product.subcategory or "").strip().casefold()
    noodle = category == "ramen" or (
        category in DRY_NOODLE_CATEGORIES and tenant.id == 3
        and not tenant.is_demo and tenant.name.strip().casefold() == "morinaga ramen izakaya"
    )
    if noodle:
        offer = base_cents
    elif mode == "force_dinner" or category != "drinks":
        return None
    elif group == "soft drinks" and base_cents >= 200:
        offer = 200
    elif group in _ALCOHOL and 900 <= base_cents <= 1100:
        offer = 780
    else:
        return None

    local = now.astimezone(_SINGAPORE)
    during_lunch = lunch_active(mode, now)
    if local.time() < LUNCH_START:
        boundary = datetime.combine(local.date(), LUNCH_START, _SINGAPORE)
    elif local.time() < LUNCH_END:
        boundary = datetime.combine(local.date(), LUNCH_END, _SINGAPORE)
    else:
        boundary = datetime.combine(local.date() + timedelta(days=1), LUNCH_START, _SINGAPORE)
    if tenant.lunch_stir_fry_day == local.date():
        # Refresh open tablets and QR menus even when Force Lunch stays on overnight.
        boundary = min(boundary, datetime.combine(local.date() + timedelta(days=1), time.min, _SINGAPORE))
    remaining = boundary.astimezone(timezone.utc) - now
    # Round up to prevent a client request being scheduled just before the boundary.
    remaining_ms = (remaining // timedelta(microseconds=1) + 999) // 1000
    return LunchMenuPrice(base_cents, offer if during_lunch else base_cents, remaining_ms,
                          during_lunch if noodle else None)
