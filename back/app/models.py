from datetime import date, datetime, time, timezone
from enum import Enum
import secrets
from typing import Any, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, StrictInt, field_validator
from sqlalchemy import JSON, Column, Date, DateTime, Enum as SAEnum, LargeBinary, Text, Time, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, UUID as PGUUID
from sqlmodel import Field, Relationship, SQLModel


def _json_column(*, nullable: bool = True) -> Column:
    """Use JSONB on PostgreSQL while keeping focused SQLite unit tests portable."""
    return Column(JSON().with_variant(JSONB(), "postgresql"), nullable=nullable)


# ============ TAX / GST ============


class Tax(SQLModel, table=True):
    """
    Per-tenant tax rates (e.g. GST 9%, GST 0%) with validity period.
    Tenant settings decide whether menu prices include tax. Used for invoice
    breakdown, payment totals, and reporting.
    """
    __tablename__ = "tax"
    id: int | None = Field(default=None, primary_key=True)
    tenant_id: int = Field(foreign_key="tenant.id", index=True)
    name: str = Field(max_length=128)  # e.g. "GST 9%", "GST 0%"
    rate_percent: int = Field()  # 0, 10, 21
    valid_from: date = Field(sa_column=Column(Date, nullable=False))
    valid_to: date | None = Field(default=None, sa_column=Column(Date, nullable=True))
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class TaxCreate(SQLModel):
    """Create a tax rate (e.g. GST 9%, GST 0%)."""
    name: str = Field(max_length=128)
    rate_percent: int = Field(ge=0, le=100)
    valid_from: date
    valid_to: date | None = None


class TaxUpdate(SQLModel):
    """Update tax (e.g. set valid_to when rate changes)."""
    name: str | None = None
    rate_percent: int | None = Field(default=None, ge=0, le=100)
    valid_from: date | None = None
    valid_to: date | None = None


class OrderStatus(str, Enum):
    pending = "pending"
    preparing = "preparing"
    ready = "ready"
    partially_delivered = "partially_delivered"  # Some items delivered, some not
    paid = "paid"
    completed = "completed"
    cancelled = "cancelled"


class BusinessType(str, Enum):
    restaurant = "restaurant"
    bar = "bar"
    cafe = "cafe"
    retail = "retail"
    service = "service"
    other = "other"


class UserRole(str, Enum):
    owner = "owner"
    admin = "admin"
    kitchen = "kitchen"
    bartender = "bartender"  # Prepares drinks and beverages
    waiter = "waiter"
    receptionist = "receptionist"
    courier = "courier"  # Delivery driver – tenant-scoped, dedicated courier portal
    provider = "provider"  # Product provider (supplier) – no tenant, has provider_id


class Tenant(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(index=True)
    # Demo tenants are visually marked and may only use the shared sandbox payment
    # fallback. Production tenants must provide their own payment credentials.
    is_demo: bool = Field(default=False, index=True)
    # Controls discovery on the public restaurant picker. Direct tenant URLs
    # remain available so archived demos can still be opened deliberately.
    is_publicly_listed: bool = Field(default=True, index=True)
    require_payment_before_prep: bool = False
    print_restaurant_receipt_copy: bool = False
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    # Business Profile Fields
    business_type: BusinessType | None = Field(default=None)
    description: str | None = None
    phone: str | None = None
    whatsapp: str | None = None
    email: str | None = None
    address: str | None = None
    website: str | None = None
    tax_id: str | None = None  # Tax ID / VAT number (e.g. DE123456789)
    cif: str | None = None  # Tax identifier (Singapore context: UEN/GST registration number)
    ccc: str | None = None  # Optional payroll/account reference for attendance exports
    logo_filename: str | None = None  # Stored in uploads/{tenant_id}/logo/
    header_background_filename: str | None = None  # Stored in uploads/{tenant_id}/header/
    # Public-facing pages (book, menu, reservation view): background color as hex (e.g. #1E22AA for RAL5002 Azul)
    public_background_color: str | None = None
    opening_hours: str | None = (
        None  # JSON string: {"monday": {"open": "09:00", "close": "22:00", "closed": false}, ...}
    )
    immediate_payment_required: bool = Field(
        default=False
    )  # Require immediate payment for orders

    # Currency: store ISO 4217 code internally; frontend derives symbol via Intl.
    # Keep `currency` (symbol) for backward compatibility.
    currency_code: str | None = Field(
        default=None
    )  # ISO 4217, e.g. SGD, USD, MXN, INR, CNY, TWD
    currency: str | None = Field(default=None)  # Legacy symbol ($, $, etc.)

    # Default UI language for this tenant (e.g. en, es, ca, de, zh-CN, hi)
    default_language: str | None = Field(default=None)

    # IANA timezone for this tenant (e.g. Asia/Singapore)
    timezone: str | None = Field(default=None)

    # ISO 3166-1 alpha-2 (e.g. SG, IN); used for contract-template presets and similar locale rules
    country_code: str | None = Field(default=None, max_length=2)

    hitpay_api_key: str | None = Field(
        default=None
    )  # HitPay Business API key for hosted checkout
    hitpay_webhook_salt: str | None = Field(
        default=None
    )  # HitPay webhook salt for HMAC-SHA256 validation
    hitpay_mode: str | None = Field(
        default="sandbox", max_length=16
    )  # "sandbox" or "live"
    lunch_specials_enabled: bool | None = None  # NULL: not enrolled
    force_lunch: bool = False
    lunch_stir_fry_day: date | None = Field(default=None, sa_column=Column(Date, nullable=True))
    lunch_override_until: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    customer_online_payment_enabled: bool = Field(
        default=True
    )  # Staff-controlled switch for customer QR self-payment

    # Inventory Management (commented out - migration not applied)
    # inventory_tracking_enabled: bool = Field(
    #     default=False
    # )  # Enable auto-deduction on orders

    # Location verification for GPS-based order validation
    latitude: float | None = Field(default=None)
    longitude: float | None = Field(default=None)
    location_radius_meters: int = Field(default=100)  # Default 100m radius
    location_check_enabled: bool = Field(default=False)

    # Per-tenant SMTP / email (optional; fallback to global config.env)
    smtp_host: str | None = Field(default=None)
    smtp_port: int | None = Field(default=None)
    smtp_use_tls: bool | None = Field(default=None)
    smtp_user: str | None = Field(default=None)
    smtp_password: str | None = Field(default=None)
    email_from: str | None = Field(default=None)
    email_from_name: str | None = Field(default=None)
    # Reservation confirmation email (plain text with {{placeholders}} incl. reservation_link_block_html,
    # restaurant_contact_block_html; see reservation_email_template.py)
    reservation_confirmation_email_subject: str | None = Field(default=None)
    reservation_confirmation_email_body: str | None = Field(default=None)

    # Working plan: notify owner when staff update the schedule
    working_plan_updated_at: datetime | None = Field(default=None)
    working_plan_owner_seen_at: datetime | None = Field(default=None)

    # Reservation options: pre-payment (discounted on meal), policies, reminders
    reservation_prepayment_cents: int | None = Field(default=None)
    reservation_prepayment_text: str | None = Field(
        default=None
    )  # Shown inside {{prepayment_notice}}; use {{prepayment_text}} alone only without {{prepayment_notice}} (see reservation_email_template.py)
    reservation_cancellation_policy: str | None = Field(default=None)
    reservation_arrival_tolerance_minutes: int | None = Field(default=None)  # e.g. 15
    # Planning: average seated session length; used to free tables for later reservation slots (null = legacy same-day block)
    reservation_average_table_turn_minutes: int | None = Field(default=None)
    # Interval between bookable start times on public grid (null or unset = 15 minutes)
    reservation_slot_minutes: int | None = Field(default=None)
    # When set (>0), caps total guests per time slot to min(physical reservable seats, this value).
    reservation_max_guests_per_slot: int | None = Field(default=None)
    # Tables kept out of reservation pool so walk-ins can be seated (smallest tables dropped first from pool)
    reservation_walk_in_tables_reserved: int = Field(default=0)
    reservation_dress_code: str | None = Field(default=None)
    reservation_reminder_24h_enabled: bool = Field(default=False)
    reservation_reminder_2h_enabled: bool = Field(default=False)

    # Public feedback page: optional "Write a review" link (Google Business Profile / Maps)
    public_google_review_url: str | None = Field(default=None, max_length=2048)
    # Public pages: optional Google Maps place or directions URL (Share link from Maps)
    public_google_maps_url: str | None = Field(default=None, max_length=2048)
    # Public pages: optional OpenStreetMap URL (share link from openstreetmap.org)
    public_openstreetmap_url: str | None = Field(default=None, max_length=2048)
    # Public pages: optional legal document URLs (fallback: PUBLIC_* in config.env)
    public_terms_of_service_url: str | None = Field(default=None, max_length=2048)
    public_privacy_policy_url: str | None = Field(default=None, max_length=2048)

    # Kitchen/Bar display: wait-time thresholds (minutes) for card color (green -> yellow -> orange -> red)
    kitchen_display_timer_yellow_minutes: int | None = Field(default=5)
    kitchen_display_timer_orange_minutes: int | None = Field(default=10)
    kitchen_display_timer_red_minutes: int | None = Field(default=15)

    # POS checkout: up to 4 tip percentages (e.g. 5,10,15,20); empty list disables tips; null = legacy default in API
    tip_preset_percents: list | None = Field(default=None, sa_column=_json_column())
    # Tax/GST rate (0-100) applied to tip amount for invoice breakdown.
    tip_tax_rate_percent: int | None = Field(default=0)
    # POS: "preset" = tip from tip_preset_percents; "overpayment" = staff enters amount paid, tip = difference (see OrderMarkPaid)
    tip_entry_mode: str = Field(default="preset", max_length=32)

    # Default tax/GST applied system-wide when product has no tax override.
    default_tax_id: int | None = Field(default=None, foreign_key="tax.id", index=True)
    # Billing additions applied after the advertised menu subtotal.
    service_charge_percent: int = Field(default=0, ge=0, le=100)
    prices_include_tax: bool = Field(default=True)

    # KDS: unmapped products fall back to these prep stations (by category route)
    default_kitchen_station_id: int | None = Field(
        default=None, foreign_key="kitchen_station.id", index=True
    )
    default_bar_station_id: int | None = Field(
        default=None, foreign_key="kitchen_station.id", index=True
    )

    # Staff app: JSONB stores only disabled module keys; see tenant_ui_modules.resolve_tenant_ui_modules
    ui_modules: dict | None = Field(default=None, sa_column=_json_column())

    # Tenant-defined subcategory names per category (merged into GET /catalog/categories)
    custom_subcategories: dict | None = Field(
        default=None, sa_column=_json_column()
    )

    # Staff clock-in: venue QR secret (hex digest of HMAC-SHA256); null = QR not required for clock actions
    clock_qr_token_hash: str | None = Field(default=None, max_length=128)
    # Fernet ciphertext of the plain token (same secret as hash pepper); enables admin re-download in Settings
    clock_qr_token_encrypted: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    # When clock QR is active, optionally require GPS within tenant latitude/longitude + location_radius_meters
    clock_qr_location_verify: bool = Field(default=False)

    # Optional server-side fiscal invoicing metadata.
    fiscal_mode: str = Field(default="off", max_length=16)  # off | test | live
    fiscal_invoice_series: str = Field(default="VF", max_length=32)
    fiscal_invoice_next_number: int = Field(default=1)
    fiscal_aeat_api_secret: str | None = Field(default=None, max_length=512)

    users: list["User"] = Relationship(back_populates="tenant")


class User(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    email: str = Field(unique=True, index=True)
    hashed_password: str
    full_name: str | None = None
    token_version: int = Field(default=0)  # Increment to invalidate all tokens
    # DB type is user_role (migrations); SQLAlchemy default would be userrole — bind explicitly.
    role: UserRole = Field(
        default=UserRole.waiter,
        sa_column=Column(
            SAEnum(
                UserRole,
                name="user_role",
                native_enum=True,
                create_type=False,
                values_callable=lambda cls: [m.value for m in cls],
            ),
            nullable=False,
        ),
    )

    tenant_id: int | None = Field(default=None, foreign_key="tenant.id")
    tenant: Tenant | None = Relationship(back_populates="users")

    # Provider users: tenant_id is None, provider_id set; they manage provider catalog
    provider_id: int | None = Field(default=None, foreign_key="provider.id", index=True)

    # Optional TOTP (one-time password) for two-factor authentication
    otp_secret: str | None = Field(default=None, exclude=True)  # Never serialized in API responses
    otp_enabled: bool = Field(default=False)
    employee_number: str | None = Field(default=None, max_length=64)
    job_title: str | None = Field(default=None, max_length=128)
    phone: str | None = Field(default=None, max_length=32)
    hourly_rate_cents: int = Field(default=0, ge=0)
    employment_start_date: date | None = Field(default=None, sa_column=Column(Date, nullable=True))
    profile_completed_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), nullable=True),
    )


class PasswordResetToken(SQLModel, table=True):
    """Single-use token for self-service password reset (raw token is emailed; only hash is stored)."""

    __tablename__ = "password_reset_token"

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id", index=True)
    token_hash: str = Field(max_length=64, index=True)
    expires_at: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False))
    used_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )


class TenantMixin(SQLModel):
    tenant_id: int = Field(foreign_key="tenant.id")


class KitchenStation(SQLModel, table=True):
    """Prep station for kitchen/bar KDS views and optional ticket split (per product mapping)."""

    __tablename__ = "kitchen_station"
    id: int | None = Field(default=None, primary_key=True)
    tenant_id: int = Field(foreign_key="tenant.id", index=True)
    name: str = Field(max_length=128)
    sort_order: int = Field(default=0)
    # Which full-screen KDS route lists this station: /kitchen vs /bar
    display_route: str = Field(default="kitchen", max_length=16)


class KitchenStationCreate(SQLModel):
    name: str = Field(max_length=128)
    sort_order: int = 0
    display_route: str = Field(default="kitchen", max_length=16)


class KitchenStationUpdate(SQLModel):
    name: str | None = Field(default=None, max_length=128)
    sort_order: int | None = None
    display_route: str | None = Field(default=None, max_length=16)


class KitchenStationDefaultsUpdate(SQLModel):
    default_kitchen_station_id: int | None = None
    default_bar_station_id: int | None = None


class PrintJobStatus(str, Enum):
    pending = "pending"
    leased = "leased"
    completed = "completed"
    failed = "failed"


class PrinterAgent(SQLModel, table=True):
    """A tenant-scoped local bridge that can reach an on-premise receipt printer."""

    __tablename__ = "printer_agent"
    id: int | None = Field(default=None, primary_key=True)
    tenant_id: int = Field(foreign_key="tenant.id", index=True)
    name: str = Field(max_length=128)
    token_hash: str = Field(max_length=64, unique=True, index=True)
    kitchen_station_id: int | None = Field(
        default=None, foreign_key="kitchen_station.id", index=True
    )
    device_type: str = Field(default="local_agent", max_length=32, index=True)
    transport: str = Field(default="network", max_length=32, index=True)
    app_version: str | None = Field(default=None, max_length=64)
    receives_customer_receipts: bool = Field(default=False, index=True)
    active: bool = Field(default=True, index=True)
    last_seen_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )


class PrintJob(SQLModel, table=True):
    """Durable receipt work leased by a local printer agent with retry support."""

    __tablename__ = "print_job"
    id: int | None = Field(default=None, primary_key=True)
    tenant_id: int = Field(foreign_key="tenant.id", index=True)
    order_id: int = Field(foreign_key="order.id", index=True)
    kitchen_station_id: int | None = Field(
        default=None, foreign_key="kitchen_station.id", index=True
    )
    job_type: str = Field(default="kitchen_receipt", max_length=32, index=True)
    held_for_review: bool = Field(default=False)
    dedupe_key: str = Field(max_length=160, unique=True, index=True)
    payload: dict = Field(default_factory=dict, sa_column=_json_column(nullable=False))
    status: PrintJobStatus = Field(
        default=PrintJobStatus.pending,
        sa_column=Column(
            SAEnum(
                PrintJobStatus,
                name="print_job_status",
                native_enum=True,
                create_type=False,
                values_callable=lambda cls: [member.value for member in cls],
            ),
            nullable=False,
            index=True,
        ),
    )
    attempts: int = Field(default=0)
    available_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )
    lease_token: str | None = Field(default=None, max_length=64, index=True)
    leased_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    lease_expires_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    completed_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    failed_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    last_error: str | None = Field(default=None, max_length=1000)
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )


class Product(TenantMixin, table=True):
    id: int | None = Field(default=None, primary_key=True)
    name: str
    price_cents: int
    cost_cents: int | None = None  # Cost price for profit calculation
    description: str | None = None
    image_filename: str | None = None  # Stored in uploads/{tenant_id}/products/
    ingredients: str | None = None  # Comma-separated list
    category: str | None = Field(
        default=None, index=True
    )  # Main category: "Starters", "Main Course", "Desserts", "Beverages", "Sides"
    subcategory: str | None = Field(
        default=None, index=True
    )  # Subcategory: "Red Wine", "Appetizers", etc.
    tax_id: int | None = Field(default=None, foreign_key="tax.id", index=True)  # Override default tax
    # Availability window: customer-facing menu shows product only when today is in [available_from, available_until]
    available_from: date | None = Field(default=None, sa_column=Column(Date, nullable=True))
    available_until: date | None = Field(default=None, sa_column=Column(Date, nullable=True))
    kitchen_station_id: int | None = Field(
        default=None, foreign_key="kitchen_station.id", index=True
    )


class ProductQuestionType(str, Enum):
    """Type of product customization question."""
    choice = "choice"   # Single choice from options (e.g. Rare, Medium, Well done)
    scale = "scale"     # Numeric scale (e.g. spiciness 1-10)
    text = "text"       # Free text (e.g. personal note)


class ProductQuestion(TenantMixin, table=True):
    """
    Optional question/customization attached to a product (e.g. meat doneness, spice level).
    Linked to Product so it applies to both legacy products and products linked from TenantProduct.
    """
    __tablename__ = "product_question"
    id: int | None = Field(default=None, primary_key=True)
    product_id: int = Field(foreign_key="product.id", index=True)
    type: ProductQuestionType = Field(index=True)
    label: str = Field(max_length=256)  # e.g. "How would you like your meat?"
    # JSON: choice = list of strings OR {"choices": [...], "multi": bool,
    # "prices_cents": {"Choice": 150}}; scale = {"min", "max"}; text = null
    options: dict | list | None = Field(default=None, sa_column=_json_column())
    sort_order: int = Field(default=0)
    required: bool = Field(default=False)


class ProductQuestionCreate(SQLModel):
    """Create a product customization question."""
    type: ProductQuestionType
    label: str = Field(max_length=256)
    # choice: list of strings or {choices, multi, prices_cents}; scale: {min, max}
    options: dict | list | None = None
    sort_order: int = 0
    required: bool = False


class ProductQuestionUpdate(SQLModel):
    """Partial update for a product customization question (staff)."""

    type: ProductQuestionType | None = None
    label: str | None = Field(default=None, max_length=256)
    options: dict | list | None = None
    sort_order: int | None = None
    required: bool | None = None


class ProductQuestionReorder(SQLModel):
    """Set display order for all questions of a product (staff)."""

    question_ids: list[int]


# ============ PROVIDER & CATALOG SYSTEM ============


class Provider(SQLModel, table=True):
    """Product providers (wine suppliers, food distributors, etc.).
    When tenant_id is set, the provider is owned by that tenant (personal provider);
    only that tenant can add products to it. When tenant_id is None, it is a global
    provider (self-registered or platform); only provider users manage its products."""

    id: int | None = Field(default=None, primary_key=True)
    tenant_id: int | None = Field(
        default=None, foreign_key="tenant.id", index=True
    )  # If set, tenant-owned (personal) provider
    name: str = Field(index=True)  # Unique per tenant: (tenant_id, name)
    token: str = Field(
        default_factory=lambda: str(uuid4()), unique=True, index=True
    )  # Unique hash for secure URL access
    url: str | None = None
    api_endpoint: str | None = None
    is_active: bool = Field(default=True, index=True)
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    # Company / contact details (from registration or profile update)
    full_company_name: str | None = None
    address: str | None = None
    tax_number: str | None = None  # VAT ID / tax number
    phone: str | None = None
    email: str | None = None  # Company contact email
    bank_iban: str | None = None
    bank_bic: str | None = None
    bank_name: str | None = None
    bank_account_holder: str | None = None


class ProductCatalog(SQLModel, table=True):
    """
    Normalized product catalog - same product from different providers links here.
    This is the master product list that restaurants browse.
    """

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(index=True)
    description: str | None = None
    category: str | None = Field(index=True)  # e.g., "Wine", "Food", "Beverage"
    subcategory: str | None = Field(index=True)  # e.g., "Red Wine", "Appetizer"
    barcode: str | None = Field(index=True)  # For product matching across providers
    brand: str | None = None
    # Metadata for matching products across providers
    normalized_name: str | None = Field(
        index=True
    )  # Lowercased, normalized for matching
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class ProviderProduct(SQLModel, table=True):
    """
    Provider-specific product data (prices, images, availability).
    Same ProductCatalog item can have multiple ProviderProduct entries.
    """

    id: int | None = Field(default=None, primary_key=True)
    catalog_id: int = Field(
        foreign_key="productcatalog.id", index=True
    )  # Links to normalized product
    provider_id: int = Field(foreign_key="provider.id", index=True)
    external_id: str = Field(index=True)  # ID from provider's system
    name: str  # Provider's name for this product (may differ from catalog)
    price_cents: int | None = None  # Provider's price
    image_url: str | None = None  # Original remote URL
    image_filename: str | None = (
        None  # Local filename stored in uploads/providers/{provider_id}/products/
    )
    availability: bool = Field(default=True, index=True)
    # Additional provider-specific metadata
    country: str | None = None
    region: str | None = None
    grape_variety: str | None = None  # For wines
    volume_ml: int | None = None  # For beverages
    unit: str | None = None  # e.g., "bottle", "case", "kg"
    wine_category_id: str | None = (
        None  # Category ID from provider API (e.g., "18010" for Red Wine, "18011" for White Wine)
    )
    # Detailed wine information
    detailed_description: str | None = None  # Full detailed description from provider
    wine_style: str | None = None  # e.g., "Afrutados", "Crianza", etc.
    vintage: int | None = None  # Vintage year (anada)
    winery: str | None = None  # Winery/Bodega name
    aromas: str | None = None  # Aromas/flavors (comma-separated)
    elaboration: str | None = None  # Elaboration details (e.g., "Inox", "Barrica")
    # Timestamps for sync
    last_synced_at: datetime | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class TenantProduct(SQLModel, table=True):
    """
    Restaurant's selected products with their own pricing.
    Links tenant's Product to ProductCatalog, optionally to a specific ProviderProduct.
    """

    id: int | None = Field(default=None, primary_key=True)
    tenant_id: int = Field(foreign_key="tenant.id", index=True)
    catalog_id: int = Field(foreign_key="productcatalog.id", index=True)
    provider_product_id: int | None = Field(
        default=None, foreign_key="providerproduct.id", index=True
    )
    # Link to existing Product table for backward compatibility
    product_id: int | None = Field(default=None, foreign_key="product.id", index=True)
    # Restaurant's own data
    name: str  # Restaurant can customize the name
    price_cents: int  # Restaurant's selling price (can add markup)
    cost_cents: int | None = None  # Cost price for profit calculation
    image_filename: str | None = None  # Restaurant's own image
    ingredients: str | None = None
    is_active: bool = Field(default=True, index=True)
    tax_id: int | None = Field(default=None, foreign_key="tax.id", index=True)  # Override default tax
    # Availability window: customer-facing menu shows product only when today is in [available_from, available_until]
    available_from: date | None = Field(default=None, sa_column=Column(Date, nullable=True))
    available_until: date | None = Field(default=None, sa_column=Column(Date, nullable=True))
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class Floor(TenantMixin, table=True):
    """Restaurant floor/zone for canvas layout (e.g., Main Floor, Terrace, VIP)"""

    id: int | None = Field(default=None, primary_key=True)
    name: str  # e.g., "Main Floor", "Terrace"
    sort_order: int = Field(default=0)
    is_active: bool = Field(default=True, index=True)  # False = hidden from public booking zones
    # indoor | outdoor | any — used with reservation seating_preference (terrace ↔ outdoor)
    seating_zone: str = Field(default="any", max_length=16)
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    # Default waiter for tables on this floor (fallback when table has no explicit assignment)
    default_waiter_id: int | None = Field(default=None, foreign_key="user.id")


class TableGroup(TenantMixin, table=True):
    """Logical merge of N physical tables (same party, shared capacity rules)."""

    __tablename__ = "table_group"
    id: int | None = Field(default=None, primary_key=True)
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class Table(TenantMixin, table=True):
    id: int | None = Field(default=None, primary_key=True)
    name: str  # e.g., "Table 5"
    token: str = Field(default_factory=lambda: str(uuid4()), unique=True, index=True)
    # Canvas layout properties
    floor_id: int | None = Field(default=None, foreign_key="floor.id")
    x_position: float = Field(default=0)
    y_position: float = Field(default=0)
    rotation: float = Field(default=0)
    shape: str = Field(default="rectangle")  # rectangle, circle, oval
    width: float = Field(default=100)
    height: float = Field(default=60)
    seat_count: int = Field(default=4)
    table_group_id: int | None = Field(default=None, foreign_key="table_group.id", index=True)

    # Waiter assignment (overrides floor-level default)
    assigned_waiter_id: int | None = Field(default=None, foreign_key="user.id")

    # Legacy table session PIN field; public customer ordering no longer requires it.
    order_pin: str | None = Field(default=None)
    is_active: bool = Field(default=False, index=True)  # Whether table is accepting orders
    active_order_id: int | None = Field(default=None)  # Current shared order for this table
    activated_at: datetime | None = Field(default=None)  # When table was activated


class Shift(TenantMixin, table=True):
    """Working plan: who is scheduled to work on which date and time slot (kitchen, bar, waiters)."""
    __tablename__ = "shift"
    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id")
    shift_date: date = Field(sa_column=Column(Date, nullable=False))
    start_time: time = Field(sa_column=Column(Time, nullable=False))
    end_time: time = Field(sa_column=Column(Time, nullable=False))
    label: str | None = Field(default=None, max_length=64)
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class WorkSession(TenantMixin, table=True):
    """Recorded clock-in/out times for tenant staff (payroll / attendance); not the planned working plan."""

    __tablename__ = "work_session"
    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id", index=True)
    shift_id: int | None = Field(default=None, foreign_key="shift.id", index=True)
    started_at: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False))
    ended_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    start_ip: str | None = Field(default=None, max_length=45)
    end_ip: str | None = Field(default=None, max_length=45)
    # When set (and session still open), staff is on break; active work timer pauses until break ends
    break_started_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    source: str = Field(default="self_clock", max_length=32, index=True)
    client_request_id: str | None = Field(default=None, max_length=96)


class WorkSessionPhoto(TenantMixin, table=True):
    """Private, compressed camera proof captured during clock-in or clock-out."""

    __tablename__ = "work_session_photo"
    __table_args__ = (UniqueConstraint("work_session_id", "proof_type", name="uq_work_session_photo_type"),)
    id: int | None = Field(default=None, primary_key=True)
    work_session_id: int = Field(foreign_key="work_session.id", index=True)
    user_id: int = Field(foreign_key="user.id", index=True)
    proof_type: str = Field(max_length=16, index=True)
    captured_at: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False))
    content_type: str = Field(default="image/jpeg", max_length=64)
    image_data: bytes = Field(sa_column=Column(LargeBinary, nullable=False))
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )


class WorkSessionBreak(TenantMixin, table=True):
    """One break interval within an open or closed work session (audit / payroll)."""

    __tablename__ = "work_session_break"
    id: int | None = Field(default=None, primary_key=True)
    work_session_id: int = Field(foreign_key="work_session.id", index=True)
    started_at: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False))
    ended_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))


class WorkSessionAdjustment(TenantMixin, table=True):
    """Owner/admin manual edit of clock times (audit trail)."""

    __tablename__ = "work_session_adjustment"
    id: int | None = Field(default=None, primary_key=True)
    work_session_id: int = Field(foreign_key="work_session.id", index=True)
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    actor_user_id: int | None = Field(default=None, foreign_key="user.id", index=True)
    note: str = Field(default="")
    previous_started_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    previous_ended_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    new_started_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    new_ended_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))


class StaffLeaveRecord(TenantMixin, table=True):
    """Simple staff leave/MC ledger row used by Timetable coverage planning."""

    __tablename__ = "staff_leave_record"
    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id", index=True)
    kind: str = Field(default="annual_leave", max_length=32, index=True)
    date_from: date = Field(sa_column=Column(Date, nullable=False))
    date_to: date = Field(sa_column=Column(Date, nullable=False))
    days: float = Field(default=1.0)
    status: str = Field(default="approved", max_length=32, index=True)
    notes: str | None = Field(default=None, max_length=500)
    created_by_user_id: int | None = Field(default=None, foreign_key="user.id", index=True)
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class ReservationStatus(str, Enum):
    booked = "booked"
    seated = "seated"
    finished = "finished"
    cancelled = "cancelled"
    no_show = "no_show"


class ReservationSource(str, Enum):
    public = "public"
    staff = "staff"
    queue = "queue"


class GuestQueueStatus(str, Enum):
    waiting = "waiting"
    notified = "notified"
    seated = "seated"
    completed = "completed"
    converted_to_reservation = "converted_to_reservation"
    cancelled = "cancelled"
    no_show = "no_show"
    expired = "expired"


class GuestQueueSource(str, Enum):
    walk_in = "walk_in"
    phone = "phone"
    web_waitlist = "web_waitlist"
    staff_manual = "staff_manual"


class Reservation(TenantMixin, table=True):
    """Table reservation: booked -> (optional) seated at table -> finished or cancelled."""
    __tablename__ = "reservation"
    id: int | None = Field(default=None, primary_key=True)
    customer_name: str
    customer_phone: str
    customer_email: str | None = Field(default=None, index=True)
    reservation_date: date = Field(sa_column=Column(Date, nullable=False))
    reservation_time: time = Field(sa_column=Column(Time, nullable=False))
    party_size: int
    status: ReservationStatus = Field(default=ReservationStatus.booked, index=True)
    table_id: int | None = Field(default=None, foreign_key="table.id")
    seated_at: datetime | None = Field(default=None)  # UTC when staff seated party (turn-time capacity)
    token: str | None = Field(default=None, unique=True, index=True)
    source: ReservationSource = Field(default=ReservationSource.public, index=True)
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    # Notes: reservation notes (this visit, e.g. baby stroller); customer profile (e.g. allergies); owner/internal
    client_notes: str | None = Field(default=None)  # Reservation notes (e.g. "We will arrive with a baby stroller")
    customer_notes: str | None = Field(default=None)  # Customer profile notes (e.g. "Allergic to nuts")
    owner_notes: str | None = Field(default=None)
    delay_notice: str | None = Field(default=None)  # Customer-notified delay (e.g. "We will arrive 1 hour late")
    # Client technical info (who created the reservation): IP, user-agent, fingerprint, screen
    client_ip: str | None = Field(default=None, max_length=45)
    client_user_agent: str | None = Field(default=None, max_length=512)
    client_fingerprint: str | None = Field(default=None, max_length=256)
    client_screen_width: int | None = Field(default=None)
    client_screen_height: int | None = Field(default=None)
    # When each reminder was sent (by staff or by heartbeat); null = not sent yet
    reminder_24h_sent_at: datetime | None = Field(default=None)
    reminder_2h_sent_at: datetime | None = Field(default=None)
    # Booking preferences (public / staff): lunch vs dinner when opening hours have a break; seating; allergies
    service_type: str | None = Field(default=None, max_length=16)  # lunch | dinner
    seating_preference: str | None = Field(default=None, max_length=32)  # indoor | terrace | no_preference
    allergies_has: bool = Field(default=False)
    allergies_detail: str | None = Field(default=None)
    preferred_floor_id: int | None = Field(default=None, foreign_key="floor.id")
    # BCP 47-ish tag from booking request (?lang= / Accept-Language); overrides tenant default_language for emails
    locale: str | None = Field(default=None, max_length=16)


class GuestQueueEntry(TenantMixin, table=True):
    """Walk-in or waitlist entry that can later be seated or converted to a reservation."""

    __tablename__ = "guest_queue_entry"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "service_date",
            "queue_number",
            name="uq_guest_queue_tenant_service_number",
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    service_date: date | None = Field(
        default=None,
        sa_column=Column(Date, nullable=True, index=True),
    )
    queue_number: int | None = Field(default=None, ge=1, index=True)
    status_version: int = Field(default=1, ge=1)
    public_token: str = Field(
        default_factory=lambda: secrets.token_urlsafe(24),
        max_length=64,
        unique=True,
        index=True,
    )
    customer_name: str
    customer_phone: str | None = Field(default=None, max_length=64, index=True)
    party_size: int
    quoted_wait_minutes: int | None = Field(default=None)
    status: GuestQueueStatus = Field(default=GuestQueueStatus.waiting, index=True)
    source: GuestQueueSource = Field(default=GuestQueueSource.staff_manual, index=True)
    requested_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc), index=True)
    notified_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    arrived_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    seated_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    completed_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    preferred_floor_id: int | None = Field(default=None, foreign_key="floor.id", index=True)
    preferred_table_size: int | None = Field(default=None)
    notes: str | None = Field(default=None)
    linked_reservation_id: int | None = Field(default=None, foreign_key="reservation.id", index=True)
    seated_table_id: int | None = Field(default=None, foreign_key="table.id", index=True)
    seated_order_id: int | None = Field(default=None, foreign_key="order.id", index=True)
    cancel_reason: str | None = Field(default=None)
    created_by_user_id: int | None = Field(default=None, foreign_key="user.id", index=True)
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class GuestQueueCounter(SQLModel, table=True):
    """Atomic tenant-local daily counter used to allocate restaurant queue numbers."""

    __tablename__ = "guest_queue_counter"

    tenant_id: int = Field(foreign_key="tenant.id", primary_key=True)
    service_date: date = Field(sa_column=Column(Date, primary_key=True, nullable=False))
    next_number: int = Field(default=1, ge=1)
    updated_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )


class GuestFeedback(TenantMixin, table=True):
    """Anonymous guest feedback submitted from the public /feedback/:tenantId page."""

    __tablename__ = "guest_feedback"
    id: int | None = Field(default=None, primary_key=True)
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    rating: int = Field(ge=1, le=5)
    comment: str | None = None
    contact_name: str | None = Field(default=None, max_length=200)
    contact_email: str | None = Field(default=None, max_length=320)
    contact_phone: str | None = Field(default=None, max_length=40)
    reservation_id: int | None = Field(default=None, foreign_key="reservation.id")
    client_ip: str | None = Field(default=None, max_length=45)
    client_user_agent: str | None = Field(default=None, max_length=512)


class BillingCustomer(TenantMixin, table=True):
    """Customer registered for tax invoicing. Company details for printing invoices."""
    __tablename__ = "billing_customer"
    id: int | None = Field(default=None, primary_key=True)
    tenant_id: int = Field(foreign_key="tenant.id", index=True)
    name: str = Field(index=True)  # Contact or company name
    company_name: str | None = Field(default=None, index=True)  # Legal / company name for invoice
    tax_id: str | None = Field(default=None, index=True)  # CIF / NIF / VAT number
    address: str | None = None
    email: str | None = Field(default=None, index=True)
    phone: str | None = None
    birth_date: date | None = Field(default=None, sa_column=Column(Date, nullable=True))
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    orders: list["Order"] = Relationship(back_populates="billing_customer")


class FiscalInvoice(SQLModel, table=True):
    """Server-issued fiscal document row for an order."""

    __tablename__ = "fiscal_invoice"

    id: int | None = Field(default=None, primary_key=True)
    tenant_id: int = Field(foreign_key="tenant.id", index=True)
    order_id: int = Field(foreign_key="order.id", index=True)
    series: str = Field(max_length=32)
    doc_number: int = Field()
    full_number: str = Field(max_length=64)
    mode: str = Field(max_length=16)
    status: str = Field(default="issued", max_length=32)
    issued_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    request_payload: dict | None = Field(default=None, sa_column=_json_column())
    response_payload: dict | None = Field(default=None, sa_column=_json_column())
    verification_qr_content: str = Field(default="", sa_column=Column(Text, nullable=False))
    verification_text: str = Field(default="", sa_column=Column(Text, nullable=False))


class Order(TenantMixin, table=True):
    id: int | None = Field(default=None, primary_key=True)
    # Null when soft-deleted and unlinked, or legacy cleanup; active orders always have a table.
    table_id: int | None = Field(default=None, foreign_key="table.id")
    status: OrderStatus = Field(default=OrderStatus.pending)
    notes: str | None = None  # General order notes
    session_id: str | None = Field(default=None, index=True)  # Unique session identifier per browser
    customer_name: str | None = Field(default=None, index=True)  # Optional customer name for restaurant staff
    billing_customer_id: int | None = Field(default=None, foreign_key="billing_customer.id", index=True)
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    
    # Cancellation tracking
    cancelled_at: datetime | None = None
    cancelled_by: str | None = None  # 'customer' or 'staff'
    
    # Customer requested bill / card terminal (public menu); idempotent timestamp
    bill_requested_at: datetime | None = None

    # Last successful QR/POS table-session submission key. This gives duplicate-tap
    # protection without changing the one-live-bill-per-table model.
    last_submission_key: str | None = Field(default=None, max_length=128, index=True)
    last_submission_at: datetime | None = None
    staff_hold_rounds: dict[str, str] | None = Field(default=None, sa_column=_json_column())
    counter_payment_group: str | None = Field(default=None, max_length=36)

    # Payment tracking
    paid_at: datetime | None = None
    paid_by_user_id: int | None = None  # Who marked it as paid (staff)
    payment_method: str | None = None  # 'hitpay', 'cash', 'terminal', etc.
    hitpay_payment_request_id: str | None = Field(default=None, index=True)
    payment_before_prep: bool = False
    requires_hitpay: bool = False
    prep_released_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True)))
    hitpay_checkout_started_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True)))
    hitpay_next_check_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True)))
    hitpay_checkout_url: str | None = None
    hitpay_checkout_reference: str | None = None
    hitpay_checkout_superseded: bool = False
    staff_terminal_checkout: bool = False
    hitpay_expected_cents: int | None = None
    hitpay_expected_currency: str | None = None
    hitpay_charge_id: str | None = None
    refund_basis: dict | None = Field(default=None, sa_column=_json_column())
    tip_percent_applied: int | None = None  # Preset % charged as tip when staff marked paid (null = no tip)
    tip_amount_cents: int | None = None  # Tip amount in cents (gross; VAT split uses tenant tip_tax_rate_percent)
    tip_attributed_user_id: int | None = Field(default=None, foreign_key="user.id")
    # Immutable billing-rule snapshot. Null means a legacy order: no service
    # charge and tax-inclusive menu prices.
    service_charge_percent_applied: int | None = None
    prices_include_tax_applied: bool | None = None

    # Location verification tracking
    location_verified: bool | None = Field(default=None)  # None=not checked, True=inside, False=outside
    flagged_for_review: bool = Field(default=False)  # Order needs staff attention
    flag_reason: str | None = Field(default=None)  # Why order was flagged

    # Soft delete: exclude from orders list and book-keeping (e.g. test orders)
    deleted_at: datetime | None = Field(default=None)  # When marked as deleted
    deleted_by_user_id: int | None = Field(default=None, foreign_key="user.id")  # Who deleted it

    # Waiter marked urgent — guest is waiting for food (kitchen/bar display)
    staff_urgent: bool = Field(default=False, index=True)

    # Third-party delivery marketplaces (orders may omit table_id; kitchen uses same Order/OrderItem flow)
    delivery_integration_id: int | None = Field(
        default=None, foreign_key="delivery_marketplace_integration.id", index=True
    )
    external_order_ref: str | None = Field(default=None, max_length=256, index=True)
    
    items: list["OrderItem"] = Relationship(back_populates="order")
    billing_customer: BillingCustomer | None = Relationship(back_populates="orders")


class RetiredHitPayCheckout(SQLModel, table=True):
    __tablename__ = "retired_hitpay_checkout"

    reference: str = Field(primary_key=True)
    order_id: int = Field(foreign_key="order.id", ondelete="CASCADE", index=True)
    request_id: str | None = Field(default=None, index=True)
    expected_cents: int | None = None
    expected_currency: str | None = None
    verified_paid_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True)))
    captured_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True)))
    retired_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc),
                                 sa_column=Column(DateTime(timezone=True), nullable=False))
    next_check_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), index=True))


class ReceiptAdjustmentType(str, Enum):
    item_refund = "item_refund"
    receipt_void = "receipt_void"


class ReceiptAdjustment(TenantMixin, table=True):
    """Immutable accounting audit row for a paid-receipt correction."""

    id: int | None = Field(default=None, primary_key=True)
    order_id: int = Field(foreign_key="order.id", index=True)
    order_item_id: int | None = Field(default=None, foreign_key="orderitem.id", index=True)
    adjustment_type: ReceiptAdjustmentType = Field(index=True)
    quantity: int | None = Field(default=None)
    amount_cents: int = Field(default=0, ge=0)
    reason: str = Field(max_length=500)
    created_by_user_id: int | None = Field(default=None, foreign_key="user.id")
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc), index=True)


class ReceiptRefund(TenantMixin, table=True):
    """Durable money-movement intent. Only success creates accounting adjustments."""

    __tablename__ = "receiptrefund"
    id: int | None = Field(default=None, primary_key=True)
    order_id: int = Field(foreign_key="order.id", index=True)
    request_key: str = Field(max_length=36)
    state: str = Field(max_length=32)
    tender: str = Field(max_length=16)
    currency: str = Field(max_length=3)
    payment_id: str | None = Field(default=None, max_length=64)
    provider_mode: str | None = Field(default=None, max_length=16)
    provider_refund_id: str | None = Field(default=None, max_length=64)
    manual_reference: str | None = Field(default=None, max_length=120)
    order_item_id: int | None = Field(default=None, foreign_key="orderitem.id")
    quantity: int | None = Field(default=None)
    allocation: dict = Field(sa_column=_json_column(nullable=False))
    amount_cents: int
    reason: str = Field(max_length=500)
    note: str | None = Field(default=None, max_length=500)
    created_by_user_id: int = Field(foreign_key="user.id")
    resolved_by_user_id: int | None = Field(default=None, foreign_key="user.id")
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc), sa_column=Column(DateTime(timezone=True), nullable=False))
    resolved_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True)))


class OrderItemStatus(str, Enum):
    pending = "pending"
    preparing = "preparing"
    ready = "ready"
    delivered = "delivered"
    cancelled = "cancelled"


class OrderItem(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    order_id: int = Field(foreign_key="order.id")
    # Staff open items exist only on the bill, without a catalogue record.
    product_id: int | None = Field(default=None, foreign_key="product.id")
    product_name: str  # Snapshot of product name at order time
    quantity: int
    price_cents: int  # Snapshot of price at order time (tax-inclusive)
    cost_cents: int | None = None  # Snapshot of cost at order time for profit
    notes: str | None = None  # Item-specific notes (e.g., "no onions")
    # Structured answers to product questions: {"question_id": value} (value: str for choice/text, int for scale, list[str] for multi choice)
    customization_answers: dict | None = Field(default=None, sa_column=_json_column())
    # Human-readable snapshot at order time: "Q1: A · Q2: B, C" (kitchen / invoices)
    customization_summary: str | None = Field(default=None, max_length=1024)
    # Pizza-style modifiers: {"remove": [...], "add": [...], "substitute": [{"from","to"}, ...]}
    line_modifiers: dict | None = Field(default=None, sa_column=_json_column())
    line_modifiers_summary: str | None = Field(default=None, max_length=1024)
    # Tax snapshot at order time for invoice breakdown
    tax_id: int | None = Field(default=None, foreign_key="tax.id", index=True)
    tax_rate_percent: int | None = None  # e.g. 10, 21, 0
    tax_amount_cents: int | None = None  # Total tax for this line (quantity * unit_tax)
    
    # Item-level status tracking
    status: OrderItemStatus = Field(default=OrderItemStatus.pending, index=True)
    status_updated_at: datetime | None = None
    prepared_by_user_id: int | None = None  # Who marked it as ready
    delivered_by_user_id: int | None = None  # Who delivered it
    
    # Soft delete fields (NEVER actually delete)
    removed_by_customer: bool = Field(default=False, index=True)
    removed_at: datetime | None = None
    removed_reason: str | None = None
    removed_by_user_id: int | None = None  # If removed by staff
    
    # Audit fields for modifications
    modified_by_user_id: int | None = None  # Who modified this item (staff)
    modified_at: datetime | None = None  # When was it modified
    cancelled_reason: str | None = None  # Required when cancelling ready items (for tax authorities)
    # Quantity already refunded through the audited Receipts workflow. The
    # original ordered quantity and price remain immutable for traceability.
    refunded_quantity: int = Field(default=0, ge=0)

    # Session tracking and location flagging
    added_by_session: str | None = Field(default=None)  # Which browser session added this item
    location_flagged: bool = Field(default=False)  # Item was added from suspicious location
    
    order: Order = Relationship(back_populates="items")


# Request/Response Models
class UserRegister(SQLModel):
    tenant_name: str
    email: str
    password: str
    full_name: str | None = None


class UserCreate(SQLModel):
    """Model for creating a new user within a tenant (by admin/owner)."""
    email: str
    password: str
    full_name: str | None = None
    role: UserRole = UserRole.waiter
    job_title: str | None = Field(default=None, max_length=128)
    phone: str | None = Field(default=None, max_length=32)
    hourly_rate_cents: int = Field(default=0, ge=0)
    employment_start_date: date | None = None


class UserUpdate(SQLModel):
    """Model for updating an existing user."""
    email: str | None = None
    full_name: str | None = None
    role: UserRole | None = None
    password: str | None = None  # Optional: only update if provided
    # Required (non-empty) when password is set: authenticates the caller before changing a password.
    actor_current_password: str | None = None
    job_title: str | None = None
    phone: str | None = None
    hourly_rate_cents: int | None = Field(default=None, ge=0)
    employment_start_date: date | None = None


class UserResponse(SQLModel):
    """Operational staff response. Compensation fields must never be added here."""
    id: int
    email: str
    full_name: str | None = None
    role: UserRole
    tenant_id: int | None = None
    provider_id: int | None = None
    employee_number: str | None = None
    job_title: str | None = None
    phone: str | None = None
    employment_start_date: date | None = None
    profile_completed_at: datetime | None = None


class PayrollUserResponse(UserResponse):
    """Owner/admin-only staff response containing compensation data."""

    hourly_rate_cents: int = 0


class StaffProfileUpdate(SQLModel):
    """Fields an employee may maintain on their own attendance profile."""

    full_name: str = Field(min_length=2, max_length=255)
    phone: str | None = Field(default=None, max_length=32)
    job_title: str | None = Field(default=None, max_length=128)


class ProductUpdate(SQLModel):
    name: str | None = None
    price_cents: int | None = None
    cost_cents: int | None = None
    ingredients: str | None = None
    category: str | None = None
    subcategory: str | None = None
    tax_id: int | None = None  # Override default tax; null = use tenant default
    available_from: date | None = None
    available_until: date | None = None
    kitchen_station_id: int | None = None  # null = clear mapping


class TableCreate(SQLModel):
    name: str
    floor_id: int | None = None


class TableUpdate(SQLModel):
    name: str | None = None
    floor_id: int | None = None
    x_position: float | None = None
    y_position: float | None = None
    rotation: float | None = None
    shape: str | None = None
    width: float | None = None
    height: float | None = None
    seat_count: int | None = None
    assigned_waiter_id: int | None = None


class TableGroupCreate(SQLModel):
    table_ids: list[int]


class TableMoveBill(SQLModel):
    target_table_id: int
    reason: str | None = Field(default=None, max_length=240)


class ReservationCreate(SQLModel):
    customer_name: str
    customer_phone: str
    customer_email: str | None = None
    reservation_date: str  # YYYY-MM-DD
    reservation_time: str  # HH:MM or HH:MM:SS
    party_size: int
    tenant_id: int | None = None  # Required only for public (no auth); staff ignore
    client_notes: str | None = None  # Reservation notes (e.g. baby stroller)
    customer_notes: str | None = None  # Customer profile (e.g. allergies)
    # Optional client technical info (sent by public booking form)
    client_fingerprint: str | None = None
    client_screen_width: int | None = None
    client_screen_height: int | None = None
    service_type: str | None = None  # lunch | dinner
    seating_preference: str | None = None  # indoor | terrace | no_preference
    allergies_has: bool | None = None
    allergies_detail: str | None = None
    preferred_floor_id: int | None = None


class ReservationUpdate(SQLModel):
    customer_name: str | None = None
    customer_phone: str | None = None
    customer_email: str | None = None
    reservation_date: str | None = None
    reservation_time: str | None = None
    party_size: int | None = None
    client_notes: str | None = None
    customer_notes: str | None = None
    owner_notes: str | None = None
    delay_notice: str | None = Field(default=None, max_length=500)
    service_type: str | None = None
    seating_preference: str | None = None
    allergies_has: bool | None = None
    allergies_detail: str | None = None
    preferred_floor_id: int | None = None


class ReservationStatusUpdate(SQLModel):
    status: ReservationStatus


class ReservationSeat(SQLModel):
    table_id: int


class GuestQueueCreate(SQLModel):
    customer_name: str
    customer_phone: str | None = None
    party_size: int = Field(ge=1, le=50)
    quoted_wait_minutes: int | None = Field(default=None, ge=0, le=1440)
    preferred_floor_id: int | None = None
    preferred_table_size: int | None = Field(default=None, ge=1, le=50)
    linked_reservation_id: int | None = None
    notes: str | None = None
    source: GuestQueueSource = GuestQueueSource.staff_manual
    arrived_now: bool = True


class PublicGuestQueueCreate(SQLModel):
    customer_name: str = Field(min_length=2, max_length=120)
    customer_phone: str = Field(min_length=6, max_length=64)
    party_size: int = Field(ge=1, le=20)
    preferred_floor_id: int | None = None
    notes: str | None = Field(default=None, max_length=500)


class GuestQueueUpdate(SQLModel):
    customer_name: str | None = None
    customer_phone: str | None = None
    party_size: int | None = Field(default=None, ge=1, le=50)
    quoted_wait_minutes: int | None = Field(default=None, ge=0, le=1440)
    preferred_floor_id: int | None = None
    preferred_table_size: int | None = Field(default=None, ge=1, le=50)
    notes: str | None = None
    source: GuestQueueSource | None = None
    cancel_reason: str | None = None


class GuestQueueStatusUpdate(SQLModel):
    status: GuestQueueStatus
    reason: str | None = None


class GuestQueueSeat(SQLModel):
    table_id: int


class GuestQueueConvertToReservation(SQLModel):
    reservation_date: str  # YYYY-MM-DD
    reservation_time: str  # HH:MM or HH:MM:SS
    customer_email: str | None = None
    client_notes: str | None = None
    customer_notes: str | None = None
    service_type: str | None = None
    seating_preference: str | None = None


class GuestFeedbackCreate(SQLModel):
    """Public POST body for /public/tenants/{id}/guest-feedback."""

    rating: int = Field(ge=1, le=5)
    comment: str | None = None
    contact_name: str | None = Field(default=None, max_length=200)
    contact_email: str | None = Field(default=None, max_length=320)
    contact_phone: str | None = Field(default=None, max_length=40)
    reservation_token: str | None = Field(default=None, max_length=128)


class PublicReservationCreate(SQLModel):
    """Public booking: tenant_id required. Staff use ReservationCreate (no tenant_id)."""
    tenant_id: int
    customer_name: str
    customer_phone: str
    customer_email: str | None = None
    reservation_date: str
    reservation_time: str
    party_size: int
    client_notes: str | None = None
    customer_notes: str | None = None
    client_fingerprint: str | None = None
    client_screen_width: int | None = None
    client_screen_height: int | None = None
    service_type: str | None = None
    seating_preference: str | None = None
    allergies_has: bool | None = None
    allergies_detail: str | None = None
    preferred_floor_id: int | None = None


class PublicReservationUpdate(SQLModel):
    """Public update by token: delay notice, reservation notes, customer notes (only when status is booked)."""
    delay_notice: str | None = Field(default=None, max_length=500)
    client_notes: str | None = None
    customer_notes: str | None = None


class FloorCreate(SQLModel):
    name: str
    sort_order: int | None = None
    is_active: bool | None = None
    seating_zone: str | None = None  # indoor | outdoor | any


class FloorUpdate(SQLModel):
    name: str | None = None
    sort_order: int | None = None
    default_waiter_id: int | None = None
    is_active: bool | None = None
    seating_zone: str | None = None


class ShiftCreate(SQLModel):
    user_id: int
    date: str  # YYYY-MM-DD
    start_time: str  # HH:MM or HH:MM:SS
    end_time: str  # HH:MM or HH:MM:SS
    label: str | None = None


class ShiftUpdate(SQLModel):
    user_id: int | None = None
    date: str | None = None  # YYYY-MM-DD
    start_time: str | None = None
    end_time: str | None = None
    label: str | None = None


class ShiftBulkCreate(SQLModel):
    """Create the same shift on many days in a month (e.g. Mon–Fri). Weekdays use JS convention: 0=Sunday .. 6=Saturday."""

    user_id: int
    year: int = Field(ge=2000, le=2100)
    month: int = Field(ge=1, le=12)
    weekdays: list[int] = Field(min_length=1)
    start_time: str
    end_time: str
    label: str | None = None
    skip_days_with_existing_shift: bool = True


class ShiftWeekCopy(SQLModel):
    """Copy all shifts from one ISO week (Mon–Sun) to another; week starts must be Mondays (YYYY-MM-DD)."""

    source_week_start: str
    target_week_start: str
    skip_days_with_existing_shift: bool = True


class StaffLeaveRecordCreate(SQLModel):
    user_id: int
    kind: str = Field(default="annual_leave", max_length=32)
    date_from: str
    date_to: str
    days: float = Field(default=1.0, ge=0.5, le=365)
    status: str = Field(default="approved", max_length=32)
    notes: str | None = Field(default=None, max_length=500)


class OrderItemCreate(SQLModel):
    product_id: int
    quantity: int
    notes: str | None = None
    source: str | None = None  # "tenant_product" or "product" to distinguish between TenantProduct and legacy Product
    expected_base_price_cents: int | None = Field(default=None, ge=0)  # An acknowledgement, never a price override
    # Values: str | int | list[str] (multi-select choice), etc.
    customization_answers: dict[str, Any] | None = None  # {"question_id": value}
    # Structured remove/add/substitute (validated in API); optional extra on top of product questions
    line_modifiers: dict[str, Any] | None = None

    @field_validator("source")
    @classmethod
    def catalog_source_only(cls, value):
        if value == "open_item":
            raise ValueError("Open items require a staff checkout")
        return value


class OrderCreate(SQLModel):
    counter_checkout: bool = False
    replace_order_id: int | None = None
    replace_revision: str | None = Field(default=None, max_length=64)
    table_session_started_at: datetime | None = None
    items: list[OrderItemCreate]
    notes: str | None = None
    session_id: str | None = None  # Session identifier for order isolation
    idempotency_key: str | None = Field(default=None, max_length=128)
    customer_name: str | None = None  # Optional customer name
    staff_access: str | None = None  # Staff link token for opening public menu from staff UI
    qr_access: str | None = None  # Signed credential from the permanent printed table QR
    latitude: float | None = None  # Optional GPS latitude for location verification
    longitude: float | None = None  # Optional GPS longitude for location verification


class StaffOpenItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: Literal["open_item"]
    name: str
    price_cents: StrictInt = Field(ge=1, le=999999)
    quantity: StrictInt = Field(ge=1, le=999)
    notes: str | None = Field(default=None, max_length=160)

    @field_validator("name")
    @classmethod
    def printable_name(cls, value: str) -> str:
        name = value.strip()
        if not name or len(name) > 80 or not name.isprintable():
            raise ValueError("Enter a single-line item name of up to 80 characters")
        return name


class StaffTableOrder(OrderCreate):
    """Internal order data, constructed only after authenticating a staff request."""
    items: list[OrderItemCreate | StaffOpenItem]


class StaffOrderCreate(SQLModel):
    table_id: int
    items: list[OrderItemCreate | StaffOpenItem]
    notes: str | None = None
    customer_name: str | None = None
    latitude: float | None = None
    longitude: float | None = None


class StaffDinnerRound(StaffOrderCreate):
    round_id: UUID
    bill_id: int | None = Field(default=None, gt=0)


class SeparateStaffCheckout(StaffOrderCreate):
    qr_order_id: int
    checkout_id: UUID
    payment_method: str
    expected_total_cents: int


class OrderStatusUpdate(SQLModel):
    status: OrderStatus


class OrderItemStatusUpdate(SQLModel):
    status: OrderItemStatus
    user_id: int | None = None  # Optional: who made the change


class OrderItemRemove(SQLModel):
    reason: str | None = None  # Optional reason for removal


class OrderItemUpdate(SQLModel):
    quantity: int


class OrderItemCancel(SQLModel):
    reason: str  # Required reason when cancelling ready items (for tax authorities)


class CounterBillPart(SQLModel):
    order_id: int = Field(gt=0)
    total_cents: StrictInt = Field(gt=0)


class CounterBillPayment(SQLModel):
    checkout_id: UUID
    payment_method: Literal["cash", "card_terminal", "terminal"]
    expected_total_cents: StrictInt = Field(gt=0)
    orders: list[CounterBillPart] = Field(min_length=2, max_length=100)


class OrderMarkPaid(SQLModel):
    payment_method: str = "cash"  # 'cash', 'terminal', 'hitpay', etc.
    expected_total_cents: int | None = None
    tip_percent: int | None = None  # 0 or omitted = no tip; otherwise must be in tenant tip_preset_percents
    # When tenant tip_entry_mode is "overpayment": required explicit tip in cents (0 = no tip)
    tip_amount_cents: int | None = None
    # Optional: amount charged on card/terminal (cents); must be >= subtotal + tip when set
    amount_paid_cents: int | None = None


class TableCloseOptions(SQLModel):
    confirm_served: bool = False


class OrderBillingCustomerSet(SQLModel):
    """Set or clear the billing customer (Factura) for an order."""
    billing_customer_id: int | None = None


class OrderStaffUrgentUpdate(SQLModel):
    """Mark or clear kitchen urgency (guest waiting for food)."""
    urgent: bool


class ReceiptItemRefundRequest(SQLModel):
    quantity: int = Field(ge=1)
    reason: str = Field(min_length=3, max_length=500)


class ReceiptVoidRequest(SQLModel):
    reason: str = Field(min_length=3, max_length=500)


class ClearTableDraftsRequest(SQLModel):
    revision: str = Field(min_length=64, max_length=64)


class ClearUnpaidOrderRequest(SQLModel):
    reason: str = Field(min_length=3, max_length=500)
    expected_item_ids: list[int] = Field(min_length=1)


class BillingCustomerCreate(SQLModel):
    name: str
    company_name: str | None = None
    tax_id: str | None = None
    address: str | None = None
    email: str | None = None
    phone: str | None = None
    birth_date: date | None = None


class BillingCustomerUpdate(SQLModel):
    name: str | None = None
    company_name: str | None = None
    tax_id: str | None = None
    address: str | None = None
    email: str | None = None
    phone: str | None = None
    birth_date: date | None = None


class OrderItemStaffUpdate(SQLModel):
    quantity: int | None = None
    notes: str | None = None
    line_modifiers: dict[str, Any] | None = None


class TenantUpdate(SQLModel):
    name: str | None = None
    business_type: BusinessType | None = None
    description: str | None = None
    phone: str | None = None
    whatsapp: str | None = None
    email: str | None = None
    address: str | None = None
    website: str | None = None
    tax_id: str | None = None
    cif: str | None = None
    ccc: str | None = None
    opening_hours: str | None = None  # JSON string
    immediate_payment_required: bool | None = None

    # Preferred configuration: ISO 4217 currency code.
    currency_code: str | None = None

    # Legacy symbol (still accepted, but currency_code is used for formatting).
    currency: str | None = None

    default_language: str | None = None
    timezone: str | None = None
    country_code: str | None = Field(default=None, max_length=2)

    default_tax_id: int | None = None  # FK to tax.id; system-wide default tax/GST.
    service_charge_percent: int | None = Field(default=None, ge=0, le=100)
    prices_include_tax: bool | None = None

    hitpay_api_key: str | None = None
    hitpay_webhook_salt: str | None = None
    hitpay_mode: str | None = None
    customer_online_payment_enabled: bool | None = None
    # inventory_tracking_enabled: bool | None = None  # Commented out - migration not applied

    # Location verification settings
    latitude: float | None = None
    longitude: float | None = None
    location_radius_meters: int | None = None
    location_check_enabled: bool | None = None

    # When staff clock QR is enabled, optionally require GPS at venue for clock actions
    clock_qr_location_verify: bool | None = None

    # Per-tenant SMTP / email (optional; fallback to global config)
    smtp_host: str | None = None
    smtp_port: int | None = None
    smtp_use_tls: bool | None = None
    smtp_user: str | None = None
    smtp_password: str | None = None
    email_from: str | None = None
    email_from_name: str | None = None
    reservation_confirmation_email_subject: str | None = None
    reservation_confirmation_email_body: str | None = None

    # Public-facing pages background color (hex, e.g. #1E22AA for RAL5002 Azul)
    public_background_color: str | None = None

    # Reservation options (pre-payment, policies, reminders)
    reservation_prepayment_cents: int | None = None
    reservation_prepayment_text: str | None = None
    reservation_cancellation_policy: str | None = None
    reservation_arrival_tolerance_minutes: int | None = None
    reservation_average_table_turn_minutes: int | None = None
    reservation_slot_minutes: int | None = None
    reservation_max_guests_per_slot: int | None = None
    reservation_walk_in_tables_reserved: int | None = None
    reservation_dress_code: str | None = None
    reservation_reminder_24h_enabled: bool | None = None
    reservation_reminder_2h_enabled: bool | None = None

    # Public Google / Maps review link (shown on feedback thank-you page)
    public_google_review_url: str | None = None
    # Google Maps place or directions URL (book, reservation view, feedback)
    public_google_maps_url: str | None = None
    public_openstreetmap_url: str | None = None
    public_terms_of_service_url: str | None = None
    public_privacy_policy_url: str | None = None

    # Kitchen/Bar display timer thresholds (minutes)
    kitchen_display_timer_yellow_minutes: int | None = None
    kitchen_display_timer_orange_minutes: int | None = None
    kitchen_display_timer_red_minutes: int | None = None

    # Staff UI: show/hide sidebar, dashboard tiles, and routes per module
    ui_modules: dict[str, bool] | None = None

    # POS tips: up to 4 percentages (0–100 each); empty list disables tip buttons
    tip_preset_percents: list | None = None
    tip_tax_rate_percent: int | None = Field(default=None, ge=0, le=100)
    tip_entry_mode: str | None = None  # "preset" | "overpayment"

    # Optional fiscal invoicing settings
    fiscal_mode: str | None = Field(default=None, max_length=16)
    fiscal_invoice_series: str | None = Field(default=None, max_length=32)
    fiscal_aeat_api_secret: str | None = Field(default=None, max_length=512)


class TenantProductCreate(SQLModel):
    catalog_id: int
    provider_product_id: int | None = None
    name: str | None = None
    price_cents: int | None = None
    cost_cents: int | None = None
    available_from: date | None = None
    available_until: date | None = None


class ProviderCreate(SQLModel):
    """Body for tenant creating a personal provider (name required; optional contact)."""

    name: str
    url: str | None = None
    full_company_name: str | None = None
    address: str | None = None
    tax_number: str | None = None
    phone: str | None = None
    email: str | None = None


class PersonalProviderUpdate(SQLModel):
    """Partial update for a tenant-owned provider (Settings / staff API)."""

    name: str | None = None
    url: str | None = None
    full_company_name: str | None = None
    address: str | None = None
    tax_number: str | None = None
    phone: str | None = None
    email: str | None = None
    is_active: bool | None = None


class ProviderRegister(SQLModel):
    """Body for provider self-registration."""
    provider_name: str
    email: str
    password: str
    full_name: str | None = None
    full_company_name: str | None = None
    address: str | None = None
    tax_number: str | None = None
    phone: str | None = None
    bank_iban: str | None = None
    bank_bic: str | None = None
    bank_name: str | None = None
    bank_account_holder: str | None = None


class ProviderUpdate(SQLModel):
    """Body for provider profile update (company details)."""
    full_company_name: str | None = None
    address: str | None = None
    tax_number: str | None = None
    phone: str | None = None
    email: str | None = None
    bank_iban: str | None = None
    bank_bic: str | None = None
    bank_name: str | None = None
    bank_account_holder: str | None = None


class ProviderProductCreate(SQLModel):
    """Create a provider product: link to existing catalog item or create new catalog + product."""
    catalog_id: int | None = None  # If set, link to existing catalog item
    # For new catalog item (when catalog_id is None):
    name: str  # Product name (used for catalog and provider product)
    category: str | None = None
    subcategory: str | None = None
    description: str | None = None
    brand: str | None = None
    barcode: str | None = None
    # Provider product fields
    external_id: str = ""  # Provider's own ID
    price_cents: int | None = None
    availability: bool = True
    country: str | None = None
    region: str | None = None
    grape_variety: str | None = None
    volume_ml: int | None = None
    unit: str | None = None
    detailed_description: str | None = None
    wine_style: str | None = None
    vintage: int | None = None
    winery: str | None = None
    aromas: str | None = None
    elaboration: str | None = None


class ProviderProductUpdate(SQLModel):
    """Partial update for provider product."""
    name: str | None = None
    price_cents: int | None = None
    availability: bool | None = None
    country: str | None = None
    region: str | None = None
    grape_variety: str | None = None
    volume_ml: int | None = None
    unit: str | None = None
    detailed_description: str | None = None
    wine_style: str | None = None
    vintage: int | None = None
    winery: str | None = None
    aromas: str | None = None
    elaboration: str | None = None


class TenantProductUpdate(SQLModel):
    name: str | None = None
    price_cents: int | None = None
    cost_cents: int | None = None
    is_active: bool | None = None
    tax_id: int | None = None  # Override default tax; null = use tenant default
    available_from: date | None = None
    available_until: date | None = None


class I18nText(SQLModel, table=True):
    """Generic translated text storage.

    - `tenant_id` NULL: global/base translations (seeded).
    - `tenant_id` set: tenant overrides.
    """

    id: int | None = Field(default=None, primary_key=True)
    tenant_id: int | None = Field(default=None, foreign_key="tenant.id", index=True)

    entity_type: str = Field(index=True)  # e.g. "tenant", "product", "product_catalog"
    entity_id: int = Field(index=True)
    field: str = Field(index=True)  # e.g. "name", "description"
    lang: str = Field(index=True)  # e.g. "en", "es", "zh-CN"

    text: str


# ============ STAFF CONTRACTS (HR / legal metadata; files via API only) ============


class StaffContractKind(str, Enum):
    employee = "employee"
    freelancer = "freelancer"


class StaffContractStatus(str, Enum):
    draft = "draft"
    pending_signature = "pending_signature"
    active = "active"
    expired = "expired"
    superseded = "superseded"


class StaffContractPaymentStructure(str, Enum):
    """Employee payroll vs freelancer invoicing (tax handling differs by jurisdiction)."""

    payroll = "payroll"
    invoice = "invoice"


class StaffContract(SQLModel, table=True):
    __tablename__ = "staff_contract"

    id: int | None = Field(default=None, primary_key=True)
    tenant_id: int = Field(foreign_key="tenant.id", index=True)
    contract_group_id: UUID = Field(sa_column=Column(PGUUID(as_uuid=True), nullable=False, index=True))
    version: int = Field(default=1, ge=1)
    subject_user_id: int = Field(foreign_key="user.id", index=True)
    kind: StaffContractKind = Field(
        sa_column=Column(
            SAEnum(
                StaffContractKind,
                name="staff_contract_kind",
                native_enum=True,
                create_type=False,
                values_callable=lambda cls: [m.value for m in cls],
            ),
            nullable=False,
        ),
    )
    status: StaffContractStatus = Field(
        default=StaffContractStatus.draft,
        sa_column=Column(
            SAEnum(
                StaffContractStatus,
                name="staff_contract_status",
                native_enum=True,
                create_type=False,
                values_callable=lambda cls: [m.value for m in cls],
            ),
            nullable=False,
        ),
    )
    role_title: str = Field(default="", max_length=256)
    start_date: date | None = Field(default=None, sa_column=Column(Date, nullable=True))
    end_date: date | None = Field(default=None, sa_column=Column(Date, nullable=True))
    compensation_summary: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    tax_identifier_subject: str | None = Field(default=None, max_length=128)
    payment_structure: StaffContractPaymentStructure = Field(
        default=StaffContractPaymentStructure.payroll,
        sa_column=Column(
            SAEnum(
                StaffContractPaymentStructure,
                name="staff_contract_payment_structure",
                native_enum=True,
                create_type=False,
                values_callable=lambda cls: [m.value for m in cls],
            ),
            nullable=False,
        ),
    )
    payment_terms: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    jurisdiction_note: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    template_key: str | None = Field(default=None, max_length=64)
    notes_internal: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    document_filename: str | None = Field(default=None, max_length=512)
    document_uploaded_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=True)
    )
    created_by_user_id: int | None = Field(default=None, foreign_key="user.id")
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )
    updated_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )


class StaffContractCreate(SQLModel):
    subject_user_id: int
    kind: StaffContractKind
    status: StaffContractStatus = StaffContractStatus.draft
    role_title: str = Field(default="", max_length=256)
    start_date: date | None = None
    end_date: date | None = None
    compensation_summary: str | None = None
    tax_identifier_subject: str | None = Field(default=None, max_length=128)
    payment_structure: StaffContractPaymentStructure | None = None
    payment_terms: str | None = None
    jurisdiction_note: str | None = None
    template_key: str | None = Field(default=None, max_length=64)
    notes_internal: str | None = None


class StaffContractUpdate(SQLModel):
    kind: StaffContractKind | None = None
    status: StaffContractStatus | None = None
    role_title: str | None = Field(default=None, max_length=256)
    start_date: date | None = None
    end_date: date | None = None
    compensation_summary: str | None = None
    tax_identifier_subject: str | None = Field(default=None, max_length=128)
    payment_structure: StaffContractPaymentStructure | None = None
    payment_terms: str | None = None
    jurisdiction_note: str | None = None
    template_key: str | None = Field(default=None, max_length=64)
    notes_internal: str | None = None


class StaffContractRead(SQLModel):
    """API shape; sensitive fields omitted by router when caller is not management."""

    id: int
    tenant_id: int
    contract_group_id: str
    version: int
    subject_user_id: int
    subject_email: str | None = None
    subject_full_name: str | None = None
    kind: StaffContractKind
    status: StaffContractStatus
    role_title: str
    start_date: date | None
    end_date: date | None
    compensation_summary: str | None
    tax_identifier_subject: str | None = None
    payment_structure: StaffContractPaymentStructure
    payment_terms: str | None
    jurisdiction_note: str | None
    template_key: str | None
    notes_internal: str | None = None
    has_document: bool = False
    document_uploaded_at: datetime | None = None
    created_by_user_id: int | None
    created_at: datetime
    updated_at: datetime


class StaffContractTemplate(SQLModel, table=True):
    """Per-tenant contract document body with {{placeholders}}; key matches staff_contract.template_key."""

    __tablename__ = "staff_contract_template"
    __table_args__ = (UniqueConstraint("tenant_id", "template_key", name="uq_staff_contract_template_tenant_key"),)

    id: int | None = Field(default=None, primary_key=True)
    tenant_id: int = Field(foreign_key="tenant.id", index=True)
    template_key: str = Field(max_length=64)
    name: str = Field(max_length=256)
    body: str = Field(default="", sa_column=Column(Text, nullable=False))
    # BCP 47 language tag (e.g. es, en-IN); optional for legacy rows
    locale: str | None = Field(default=None, max_length=16)
    kind: StaffContractKind | None = Field(
        default=None,
        sa_column=Column(
            SAEnum(
                StaffContractKind,
                name="staff_contract_kind",
                native_enum=True,
                create_type=False,
                values_callable=lambda cls: [m.value for m in cls],
            ),
            nullable=True,
        ),
    )
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )
    updated_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )


class StaffContractTemplateCreate(SQLModel):
    template_key: str = Field(max_length=64, min_length=1)
    name: str = Field(max_length=256, min_length=1)
    body: str = ""
    locale: str | None = Field(default=None, max_length=16)
    kind: StaffContractKind | None = None


class StaffContractTemplateUpdate(SQLModel):
    name: str | None = Field(default=None, max_length=256)
    body: str | None = None
    locale: str | None = Field(default=None, max_length=16)
    kind: StaffContractKind | None = None


class StaffContractTemplateRead(SQLModel):
    id: int
    tenant_id: int
    template_key: str
    name: str
    body: str
    locale: str | None = None
    kind: StaffContractKind | None = None
    created_at: datetime
    updated_at: datetime


class StaffContractTemplatePreset(SQLModel, table=True):
    """System-wide contract template catalog (region + locale); copied into tenant templates on import."""

    __tablename__ = "staff_contract_template_preset"

    id: int | None = Field(default=None, primary_key=True)
    region_code: str = Field(max_length=8)
    locale: str = Field(max_length=16)
    template_key: str = Field(max_length=64)
    name: str = Field(max_length=256)
    body: str = Field(default="", sa_column=Column(Text, nullable=False))
    kind: StaffContractKind | None = Field(
        default=None,
        sa_column=Column(
            SAEnum(
                StaffContractKind,
                name="staff_contract_kind",
                native_enum=True,
                create_type=False,
                values_callable=lambda cls: [m.value for m in cls],
            ),
            nullable=True,
        ),
    )
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )
    updated_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )


class StaffContractTemplatePresetRead(SQLModel):
    id: int
    region_code: str
    locale: str
    template_key: str
    name: str
    body: str
    kind: StaffContractKind | None = None
    relevance: str  # e.g. region_language, region, global_language, global, other


class StaffContractTemplateImportPreset(SQLModel):
    preset_id: int = Field(ge=1)
    template_key: str | None = Field(default=None, max_length=64)


# ============ OPENING HOURS SCHEDULE (baseline + date overrides) ============


class OpeningHoursBaselineSchedule(SQLModel, table=True):
    """Weekly opening-hours JSON that applies from effective_from onward until a later baseline."""

    __tablename__ = "opening_hours_baseline_schedule"

    id: int | None = Field(default=None, primary_key=True)
    tenant_id: int = Field(foreign_key="tenant.id", index=True)
    effective_from: date = Field(sa_column=Column(Date, nullable=False))
    opening_hours: str = Field(sa_column=Column(Text, nullable=False))
    note: str | None = Field(default=None, max_length=512)
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class OpeningHoursDateOverride(SQLModel, table=True):
    """Closed day/range or alternate weekly-pattern hours between date_from and date_to (inclusive)."""

    __tablename__ = "opening_hours_date_override"

    id: int | None = Field(default=None, primary_key=True)
    tenant_id: int = Field(foreign_key="tenant.id", index=True)
    date_from: date = Field(sa_column=Column(Date, nullable=False))
    date_to: date = Field(sa_column=Column(Date, nullable=False))
    closed: bool = Field(default=False)
    opening_hours: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    note: str | None = Field(default=None, max_length=512)
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class OpeningHoursBaselineCreate(SQLModel):
    effective_from: date
    opening_hours: str = Field(min_length=2)
    note: str | None = Field(default=None, max_length=512)


class OpeningHoursOverrideCreate(SQLModel):
    date_from: date
    date_to: date
    closed: bool = Field(default=False)
    opening_hours: str | None = None
    note: str | None = Field(default=None, max_length=512)


# ============ DELIVERY MARKETPLACE INTEGRATIONS ============


class DeliveryMarketplaceIntegration(SQLModel, table=True):
    """Per-tenant connection to a delivery brand (credentials encrypted at rest)."""

    __tablename__ = "delivery_marketplace_integration"

    id: int | None = Field(default=None, primary_key=True)
    tenant_id: int = Field(foreign_key="tenant.id", index=True)
    provider_key: str = Field(max_length=64, index=True)
    connection_status: str = Field(default="disconnected", max_length=32)
    credentials_encrypted: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    external_store_id: str | None = Field(default=None, max_length=256)
    enabled: bool = Field(default=False)
    webhook_ingest_token: str = Field(max_length=64, unique=True, index=True)
    last_test_at: datetime | None = None
    last_test_ok: bool | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class DeliveryCatalogMapping(SQLModel, table=True):
    """Maps external menu SKU to POS product for a given integration."""

    __tablename__ = "delivery_catalog_mapping"

    id: int | None = Field(default=None, primary_key=True)
    tenant_id: int = Field(foreign_key="tenant.id", index=True)
    integration_id: int = Field(foreign_key="delivery_marketplace_integration.id", index=True)
    external_item_id: str = Field(max_length=256)
    product_id: int | None = Field(default=None, foreign_key="product.id")
    notes: str | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class DeliveryIntegrationEventLog(SQLModel, table=True):
    """Inbound webhook/API trail and mapping failures (no raw secrets)."""

    __tablename__ = "delivery_integration_event_log"

    id: int | None = Field(default=None, primary_key=True)
    tenant_id: int = Field(foreign_key="tenant.id", index=True)
    integration_id: int | None = Field(
        default=None, foreign_key="delivery_marketplace_integration.id", index=True
    )
    provider_key: str = Field(max_length=64)
    event_type: str = Field(max_length=64)
    summary: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    detail: dict | None = Field(default=None, sa_column=_json_column())
    success: bool = Field(default=True)
    error_message: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class DeliveryIntegrationUpsert(SQLModel):
    provider_key: str = Field(max_length=64)
    enabled: bool = False
    external_store_id: str | None = Field(default=None, max_length=256)
    credentials: dict | None = None  # replaced server-side; never echoed back


class DeliveryCatalogMappingWrite(SQLModel):
    external_item_id: str = Field(max_length=256)
    product_id: int | None = None
    notes: str | None = None


# ============ SOCIAL MARKETING (OAuth + scheduled posts) ============


class SocialOauthState(SQLModel, table=True):
    """Short-lived CSRF/state row for OAuth redirect flows."""

    __tablename__ = "social_oauth_state"

    state: str = Field(primary_key=True, max_length=64)
    tenant_id: int = Field(foreign_key="tenant.id", index=True)
    user_id: int = Field(foreign_key="user.id", index=True)
    provider_key: str = Field(max_length=32)
    redirect_uri: str = Field(default="", sa_column=Column(Text, nullable=False))
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class SocialConnection(SQLModel, table=True):
    """Per-tenant provider connection (tokens encrypted at rest)."""

    __tablename__ = "social_connection"

    id: int | None = Field(default=None, primary_key=True)
    tenant_id: int = Field(foreign_key="tenant.id", index=True)
    provider_key: str = Field(max_length=32, index=True)
    connection_status: str = Field(default="disconnected", max_length=32)
    oauth_payload_encrypted: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    meta_page_id: str | None = Field(default=None, max_length=64)
    meta_page_name: str | None = Field(default=None, max_length=512)
    instagram_account_id: str | None = Field(default=None, max_length=64)
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class SocialPost(SQLModel, table=True):
    """Composed marketing post (image + caption) with schedule time."""

    __tablename__ = "social_post"

    id: int | None = Field(default=None, primary_key=True)
    tenant_id: int = Field(foreign_key="tenant.id", index=True)
    caption: str = Field(default="", sa_column=Column(Text, nullable=False))
    image_filename: str = Field(max_length=256)
    schedule_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )
    status: str = Field(default="queued", max_length=32)
    error_message: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    created_by_user_id: int | None = Field(default=None, foreign_key="user.id")
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class SocialPostTarget(SQLModel, table=True):
    """One row per outbound channel (Meta Page, Instagram Business, …)."""

    __tablename__ = "social_post_target"

    id: int | None = Field(default=None, primary_key=True)
    social_post_id: int = Field(foreign_key="social_post.id", index=True)
    channel_key: str = Field(max_length=64)
    status: str = Field(default="pending", max_length=32)
    external_id: str | None = Field(default=None, max_length=256)
    error_message: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
