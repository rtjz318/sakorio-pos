import { afterNextRender, Component, ElementRef, effect, inject, Injector, signal, computed, OnInit, OnDestroy, HostListener, viewChild } from '@angular/core';
import { DomSanitizer, SafeResourceUrl, SafeStyle } from '@angular/platform-browser';
import { FormsModule } from '@angular/forms';
import { CommonModule, SlicePipe } from '@angular/common';
import { ActivatedRoute } from '@angular/router';
import { retry, throwError, timer } from 'rxjs';
import { ApiService, Product, ProductQuestion, OrderItemCreate } from '../services/api.service';
import { AudioService } from '../services/audio.service';
import { environment } from '../../environments/environment';
import { FocusFirstInputDirective } from '../shared/focus-first-input.directive';
import { LanguagePickerComponent } from '../shared/language-picker.component';
import { TranslateModule, TranslateService } from '@ngx-translate/core';
import { getSubcategoryLabel as resolveSubcategoryLabel } from '../shared/product-subcategory-label.util';
import { isMenuPriceChanged, MenuPriceBoundaryRefresh } from '../shared/scheduled-menu-price.util';
import { cheapestDrinksFirst } from '../shared/drink-menu-order.util';
import { SizeReviewComponent } from '../shared/size-review.component';
import {
  effectiveProductPriceCents,
  expiredSize,
  refreshSizeAnswer,
  questionChoiceOptions,
  questionOptionPriceCents,
} from '../shared/product-customization-price.util';

interface CartItem {
  cartLineId?: number;
  unavailable?: boolean;
  product: Product;
  quantity: number;
  /** Answers to product questions: { question_id: value } */
  customization_answers?: Record<string, string | number | string[]>;
  /** From API after order placed */
  customization_summary?: string | null;
  status?: string;  // Item status from backend
  itemId?: number;  // Backend item ID for editing
}

interface PlacedOrder {
  revision?: string;
  id: number;
  items: CartItem[];
  total: number;
  subtotal?: number;
  serviceChargePercent?: number;
  serviceCharge?: number;
  tax?: number;
  status: string;
  paymentBeforePrep?: boolean;
  counterPaymentRequested?: boolean;
  onlineCheckoutStarted?: boolean;
  canEditCheckout?: boolean;
  staffTerminalCheckout?: boolean;
}

interface MenuCategoryGroup {
  category: string;
  products: Product[];
}

@Component({
  selector: 'app-menu',
  standalone: true,
  imports: [CommonModule, FormsModule, FocusFirstInputDirective, LanguagePickerComponent, TranslateModule, SlicePipe, SizeReviewComponent],
  templateUrl: './menu.component.html',
  styleUrl: './menu.component.scss'
})
export class MenuComponent implements OnInit, OnDestroy {
  private injector = inject(Injector);
  private route = inject(ActivatedRoute);
  private api = inject(ApiService);
  private audio = inject(AudioService);
  private sanitizer = inject(DomSanitizer);
  private translate = inject(TranslateService);

  // Core state
  loading = signal(true);
  error = signal(false);
  errorTitle = signal('Menu unavailable');
  errorMessage = signal('This table menu link is not available right now.');
  tableClosed = signal(false);
  closedTableName = signal('');
  closedTenantName = signal('');
  closedTenantLogo = signal<string | null>(null);
  closedTenantId = signal<number | null>(null);
  products = signal<Product[]>([]);
  filteredProducts = signal<Product[]>([]);
  selectedCategory = signal<string | null>(null);
  selectedSubcategory = signal<string | null>(null);
  availableCategories = signal<string[]>([]);
  availableSubcategories = signal<string[]>([]);
  menuSearch = signal('');

  // Tenant info
  tenantName = signal('');
  tableName = signal('');
  tenantLogo = signal<string | null>(null);
  tenantDescription = signal<string | null>(null);
  tenantPhone = signal<string | null>(null);
  tenantWhatsapp = signal<string | null>(null);
  tenantAddress = signal<string | null>(null);
  tenantWebsite = signal<string | null>(null);
  tenantCurrency = signal<string>('$');
  tenantCurrencyCode = signal<string>('SGD');
  immediatePaymentRequired = signal(false);
  serviceChargePercent = signal(0);
  pricesIncludeTax = signal(true);
  defaultTaxRatePercent = signal(0);
  tenantPublicBackgroundColor = signal<string | null>(null);
  tenantHitPayConfigured = signal(false);
  customerOnlinePaymentEnabled = signal(true);
  paymentBeforePrep = signal(false);
  unpaidRoundExists = (order: PlacedOrder) => !!order.paymentBeforePrep;
  tenantHeaderBackgroundFilename = signal<string | null>(null);

  // Cart & Orders
  private nextCartLineId = 0;
  cart = signal<CartItem[]>([]);
  expiredSize = expiredSize;
  needsReview = computed(() => this.cart().some(i =>
    i.unavailable || expiredSize(i.product.questions, i.customization_answers)));
  private alwaysOpen = false;
  private locationCheckEnabled = true;
  editingDraft = signal<{ id: number; revision: string } | null>(null);
  submitting = signal(false);
  placedOrders = signal<PlacedOrder[]>([]);
  showSuccessToast = signal(false);
  lastOrderId = signal(0);
  ordersExpanded = signal(true);
  menuExpanded = signal(true);

  // Product details toggles (legacy)
  showIngredientsFor = signal<number | null>(null);
  showDescriptionFor = signal<number | null>(null);

  // New UI state
  isScrolled = signal(false);
  cartExpanded = signal(false);
  private cartReviewTitle = viewChild<ElementRef<HTMLElement>>('cartReviewTitle');
  private cartShortcut = viewChild<ElementRef<HTMLButtonElement>>('cartShortcut');
  private menuScrollBeforeCart = 0;
  /** Product ids in cart — grid/featured cards get a light “in cart” background. */
  productIdsInCart = computed(() => {
    const ids = new Set<number>();
    for (const line of this.cart()) {
      const id = line.product.id;
      if (id != null) ids.add(id);
    }
    return ids;
  });
  /** Brief highlight on the menu card after add (same pattern as cart line flash). */
  justAddedProductIds = signal<Set<number>>(new Set());
  /** Brief highlight for a specific cart line (product + customization key). */
  justAddedCartKeys = signal<Set<string>>(new Set());
  selectedProduct = signal<Product | null>(null);
  /** When set, show modal to collect product question answers before adding to cart */
  productToAddWithQuestions = signal<Product | null>(null);
  /** Collected answers for productToAddWithQuestions (question_id -> value) */
  customizationAnswersForm = signal<Record<string, string | number | string[]>>({});
  customizationAttempted = signal(false);
  private customizationDialog = viewChild<ElementRef<HTMLDialogElement>>('customizationDialog');
  private showCustomizationDialog = effect(() => {
    const dialog = this.customizationDialog()?.nativeElement;
    if (dialog && !dialog.open) dialog.showModal();
  });
  customizationPrice = computed(() => {
    const product = this.productToAddWithQuestions();
    return product ? effectiveProductPriceCents(product.price_cents, product.questions, this.customizationAnswersForm()) : 0;
  });

  // Customer identity
  customerName = signal('');
  showNameModal = signal(false);
  nameInputValue = '';

  // Table session
  tableIsActive = signal(true);  // Default true for backward compatibility

  // Payment options
  showPaymentOptions = signal(false);
  paymentOptionsStep = signal<'choose' | 'success'>('choose');
  paymentRequestSending = signal(false);
  hitPayCheckoutError = signal<string | null>(null);
  orderEditError = signal<string | null>(null);
  hitPayConfirmedOrder = signal<number | null>(null);
  paymentRequestSuccess = signal(false);

  paymentAmount = signal(0);
  private currentOrderId = 0;

  // Internal
  private tableToken = '';
  private tenantId = 0;
  private ws: WebSocket | null = null;
  private sessionId = '';
  private visitStartedAt?: string;
  /** Captured before this component creates any new local session state. */
  private hadStoredCustomerStateOnInit = false;
  /** When set (from staff link), PIN is not required; sent with getMenu and submitOrder. */
  private staffAccess: string | null = null;
  private pendingSubmission: { fingerprint: string; key: string } | null = null;
  /** Permanent signed bearer credential embedded in the printed table QR. */
  private qrAccess: string | null = null;

  // Computed
  tableGreeting = computed(() => {
    const name = this.customerName();
    const table = this.tableName();
    if (name) {
      return `Hey, ${name}! · ${table}`;
    }
    return table;
  });

  isPaid = computed(() => {
    const orders = this.placedOrders();
    if (orders.length === 0) return false;
    return orders[0].status === 'paid';
  });

  featuredProducts = computed(() => {
    const products = this.products();
    if (this.tenantId === 3 && this.tenantName().trim().toLowerCase() === 'morinaga ramen izakaya') {
      // Use only dishes returned for this service. Never substitute a spicy or special variant.
      return ['M1', 'R7', 'R3', 'T1']
        .map(code => products.find(p => p.name.trim().toUpperCase().startsWith(code + ' ')))
        .filter((p): p is Product => !!p);
    }
    return products.filter(p => p.image_filename).slice(0, 6);
  });

  groupedFilteredProducts = computed<MenuCategoryGroup[]>(() => {
    const groups = new Map<string, Product[]>();
    for (const product of this.filteredProducts()) {
      const category = product.category?.trim() || 'Menu';
      const existing = groups.get(category);
      if (existing) {
        existing.push(product);
      } else {
        groups.set(category, [product]);
      }
    }
    return Array.from(groups.entries()).map(([category, products]) => ({ category, products }));
  });

  // Listen for scroll to update sticky nav state
  @HostListener('window:scroll')
  onScroll() {
    this.isScrolled.set(window.scrollY > 200);
  }

  ngOnInit() {
    this.tableToken = this.route.snapshot.params['token'];
    this.staffAccess =
      this.route.snapshot.queryParams['staff_access'] ??
      (typeof window !== 'undefined' && window.location.search
        ? new URLSearchParams(window.location.search).get('staff_access')
        : null) ??
      null;
    this.qrAccess =
      this.route.snapshot.queryParams['qr_access'] ??
      (typeof window !== 'undefined' && window.location.search
        ? new URLSearchParams(window.location.search).get('qr_access')
        : null) ??
      null;
    this.initializeSession();
    this.loadMenu();
    this.loadStoredOrders();
  }

  @HostListener('window:pageshow', ['$event'])
  onPageShow(event: PageTransitionEvent) {
    // A browser may restore the exact "redirecting" state on Back from HitPay.
    if (!event.persisted) return;
    this.paymentRequestSending.set(false);
    this.showPaymentOptions.set(false);
    this.hitPayCheckoutError.set(null);
    this.loadMenu();
    this.loadStoredOrders();
  }

  ngOnDestroy() {
    this.priceBoundary.destroy();
    this.ws?.close();
  }

  // ============================================
  // SESSION & CUSTOMER NAME
  // ============================================
  private initializeSession() {
    const sessionKey = `session_${this.tableToken}`;
    this.hadStoredCustomerStateOnInit = Boolean(
      localStorage.getItem(sessionKey)
      || localStorage.getItem(`customer_name_${this.tableToken}`)
      || localStorage.getItem(`orders_${this.tableToken}`)
      || localStorage.getItem(`active_order_${this.tableToken}`)
      || localStorage.getItem(`table_session_started_${this.tableToken}`)
    );

    let sessionId = localStorage.getItem(sessionKey);

    if (!sessionId) {
      sessionId = this.generateUUID();
      localStorage.setItem(sessionKey, sessionId);
    }
    this.sessionId = sessionId;
  }

  /**
   * Remove every piece of customer-specific state tied to the reusable table QR.
   * Table tokens are permanent, while dining sessions are not.
   */
  private clearCustomerSession(startFresh: boolean) {
    this.pendingSubmission = null;
    localStorage.removeItem(`session_${this.tableToken}`);
    localStorage.removeItem(`customer_name_${this.tableToken}`);
    localStorage.removeItem(`orders_${this.tableToken}`);
    localStorage.removeItem(`active_order_${this.tableToken}`);
    localStorage.removeItem(`table_session_started_${this.tableToken}`);

    this.sessionId = '';
    this.customerName.set('');
    this.nameInputValue = '';
    this.cart.set([]);
    this.editingDraft.set(null);
    this.placedOrders.set([]);
    this.lastOrderId.set(0);
    this.cartExpanded.set(false);
    this.selectedProduct.set(null);
    this.productToAddWithQuestions.set(null);
    this.customizationAnswersForm.set({});
    this.currentOrderId = 0;
    this.paymentAmount.set(0);
    this.showPaymentOptions.set(false);
    this.paymentOptionsStep.set('choose');
    this.paymentRequestSending.set(false);
    this.hitPayCheckoutError.set(null);
    this.orderEditError.set(null);
    this.hitPayConfirmedOrder.set(null);
    this.paymentRequestSuccess.set(false);

    if (startFresh) {
      const newSessionId = this.generateUUID();
      localStorage.setItem(`session_${this.tableToken}`, newSessionId);
      this.sessionId = newSessionId;
      this.showNameModal.set(false);
    } else {
      this.showNameModal.set(false);
    }
  }

  private cachedOrderMatches(orderId: string): boolean {
    const stored = localStorage.getItem(`orders_${this.tableToken}`);
    if (!stored) return false;
    try {
      const orders: Array<{ id?: number }> = JSON.parse(stored);
      return orders.some(order => String(order.id) === orderId);
    } catch {
      return false;
    }
  }

  /**
   * The activation timestamp is the authoritative dining-session boundary.
   * On the first deployment of this marker, retain a local identity only when
   * its cached active order proves it belongs to the current live table session.
   */
  private reconcileTableSession(data: {
    active_order_id?: number | null;
    table_session_started_at?: string | null;
  }) {
    const markerKey = `table_session_started_${this.tableToken}`;
    const activeOrderKey = `active_order_${this.tableToken}`;
    const storedMarker = localStorage.getItem(markerKey);
    const currentMarker = data.table_session_started_at || null;
    const storedOrderId = localStorage.getItem(activeOrderKey);
    const currentOrderId = data.active_order_id ? String(data.active_order_id) : null;

    let shouldReset = !!this.visitStartedAt && this.visitStartedAt !== currentMarker;
    this.visitStartedAt = currentMarker ?? undefined;
    if (currentMarker && storedMarker) {
      shouldReset ||= currentMarker !== storedMarker;
    } else if (currentMarker && !storedMarker && this.hadStoredCustomerStateOnInit) {
      const provenCurrentParty = Boolean(
        currentOrderId
        && (storedOrderId === currentOrderId || this.cachedOrderMatches(currentOrderId))
      );
      shouldReset ||= !provenCurrentParty;
    } else if (!currentMarker && currentOrderId && storedOrderId) {
      // Backward-compatible protection for old rows without activated_at.
      shouldReset ||= storedOrderId !== currentOrderId;
    }

    if (shouldReset) {
      this.clearCustomerSession(true);
    }

    if (currentMarker) {
      localStorage.setItem(markerKey, currentMarker);
    }
    if (currentOrderId) {
      localStorage.setItem(activeOrderKey, currentOrderId);
    } else {
      localStorage.removeItem(activeOrderKey);
    }
  }

  private generateUUID(): string {
    if (crypto.randomUUID) return crypto.randomUUID();
    return Array.from(crypto.getRandomValues(new Uint8Array(16)), byte =>
      byte.toString(16).padStart(2, '0')).join('');
  }

  skipName() {
    this.showNameModal.set(false);
    this.nameInputValue = '';
  }

  promptName() {
    this.nameInputValue = this.customerName();
    this.showNameModal.set(true);
  }

  confirmName() {
    const name = this.nameInputValue.trim();
    if (name) {
      this.customerName.set(name);
      localStorage.setItem(`customer_name_${this.tableToken}`, name);
    }
    this.showNameModal.set(false);
    this.nameInputValue = '';
  }

  // ============================================
  // MENU LOADING
  // ============================================
  private readonly priceBoundary = new MenuPriceBoundaryRefresh();

  loadMenu(repriceCart = false) {
    this.api.getMenu(
      this.tableToken,
      this.staffAccess ?? undefined,
      this.qrAccess ?? undefined,
    ).subscribe({
      next: data => {
        const productsWithSource = data.products.map((product: Product) => ({
          ...product,
          _source: product._source || 'unknown'
        }));
        this.tenantId = data.tenant_id;
        this.products.set(cheapestDrinksFirst(data.tenant_id, productsWithSource, p => p.price_cents));
        this.priceBoundary.schedule(productsWithSource, () => this.loadMenu());
        const refreshed = (old: Product) => productsWithSource.find(product =>
          product.id === old.id && product._source === old._source);
        this.cart.update(lines => lines.map(line => {
          const product = refreshed(line.product);
          return { ...line, product: product ?? line.product, unavailable: !product };
        }));
        const detail = this.selectedProduct();
        if (detail && !refreshed(detail)) this.closeProductDetail();
        else if (detail) this.selectedProduct.set(refreshed(detail)!);
        const editing = this.productToAddWithQuestions();
        if (editing && !refreshed(editing)) this.cancelQuestionsModal();
        else if (editing) this.productToAddWithQuestions.set(refreshed(editing)!);
        this.customizationAnswersForm.update(a => refreshSizeAnswer(this.productToAddWithQuestions()?.questions, a));
        if (repriceCart) this.openCartReview();
        this.tenantName.set(data.tenant_name);
        this.tableName.set(data.table_name);

        this.connectWebSocket();

        const categories = new Set<string>();
        productsWithSource.forEach((product: Product) => {
          if (product.category) {
            categories.add(product.category);
          }
        });
        this.availableCategories.set(Array.from(categories).sort());
        const selected = this.selectedCategory();
        if (selected && !categories.has(selected)) {
          this.selectedCategory.set(null);
          this.selectedSubcategory.set(null);
        }

        this.updateSubcategories(this.selectedCategory());
        this.applyFilter(this.selectedCategory(), this.selectedSubcategory());

        if (data.tenant_logo && data.tenant_id) {
          this.tenantLogo.set(`${environment.apiUrl}/uploads/${data.tenant_id}/logo/${data.tenant_logo}`);
        }

        this.tenantDescription.set(data.tenant_description || null);
        this.tenantPhone.set(data.tenant_phone || null);
        this.tenantWhatsapp.set(data.tenant_whatsapp || null);
        this.tenantAddress.set(data.tenant_address || null);
        this.tenantWebsite.set(data.tenant_website || null);
        const code = (data.tenant_currency_code || 'SGD').toUpperCase();
        this.tenantCurrencyCode.set(code);
        this.tenantCurrency.set(data.tenant_currency || '$');
        this.immediatePaymentRequired.set(data.tenant_immediate_payment_required || false);
        this.serviceChargePercent.set(Number(data.tenant_service_charge_percent || 0));
        this.pricesIncludeTax.set(data.tenant_prices_include_tax !== false);
        this.defaultTaxRatePercent.set(Number(data.tenant_default_tax_rate_percent || 0));
        this.tenantPublicBackgroundColor.set(data.tenant_public_background_color ?? null);
        this.tenantHeaderBackgroundFilename.set(data.tenant_header_background_filename ?? null);

        this.tenantHitPayConfigured.set(!!data.tenant_hitpay_configured);
        this.paymentBeforePrep.set(!!data.tenant_payment_before_prep);
        this.customerOnlinePaymentEnabled.set(
          data.tenant_customer_online_payment_enabled !== false,
        );

        // Table session status
        this.tableIsActive.set(data.table_is_active !== false);  // Default true for backward compatibility
        this.alwaysOpen = !!data.always_open;
        this.locationCheckEnabled = data.tenant_location_check_enabled !== false;
        if (!this.alwaysOpen) this.reconcileTableSession(data);

        this.loading.set(false);
      },
      error: (err) => {
        if (err.status === 403 && err.error?.detail?.code === 'TABLE_CLOSED') {
          const detail = err.error.detail;
          this.clearCustomerSession(false);
          this.tableClosed.set(true);
          this.closedTableName.set(detail.table_name || '');
          this.closedTenantName.set(detail.tenant_name || '');
          this.closedTenantId.set(detail.tenant_id || null);
          this.tenantPublicBackgroundColor.set(detail.tenant_public_background_color ?? null);
          this.tenantHeaderBackgroundFilename.set(detail.tenant_header_background_filename ?? null);
          if (detail.tenant_logo && detail.tenant_id) {
            this.closedTenantLogo.set(
              `${environment.apiUrl}/uploads/${detail.tenant_id}/logo/${detail.tenant_logo}`
            );
          }
        } else if (err.status === 409 && err.error?.detail?.code === 'TABLE_SESSION_STALE') {
          this.clearCustomerSession(false);
          this.errorTitle.set('Table reset required');
          this.errorMessage.set(
            err.error.detail.message ||
              'This table was left open from an earlier visit. Please ask staff to review the bill, then close and reset the table.',
          );
          this.error.set(true);
        } else {
          this.errorTitle.set('Menu link not available');
          if (err.status === 404) {
            this.errorMessage.set(
              'This QR link is not active for a current table session. Please ask our staff to reopen the table or scan a fresh QR code.',
            );
          } else if (err.status === 403) {
            this.errorMessage.set(
              'This table session is not open for ordering right now. Please ask our staff to activate QR ordering for your table.',
            );
          } else {
            this.errorMessage.set(
              'We could not load this menu. Please refresh once, or ask our staff to open a fresh table QR.',
            );
          }
          this.error.set(true);
        }
        this.loading.set(false);
      }
    });
  }

  // ============================================
  // WEBSOCKET
  // ============================================
  connectWebSocket() {
    if (this.ws || !this.tableToken) return;
    
    let wsUrl = environment.wsUrl;
    // Handle relative URLs (e.g. '/ws')
    if (wsUrl.startsWith('/')) {
      const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
      wsUrl = `${protocol}//${window.location.host}${wsUrl}`;
    }
    // Handle absolute HTTP URLs
    else if (wsUrl.startsWith('http')) {
      wsUrl = wsUrl.replace(/^http/, 'ws').replace(/^https/, 'wss');
    }

    // environment.wsUrl already includes /ws, so we just append the path
    // If environment.wsUrl is absolute (e.g. ws://host:port/ws), it works
    // If it was relative, we fixed it above
    this.ws = new WebSocket(`${wsUrl}/table/${this.tableToken}`);
    this.ws.onmessage = (event) => {
      try {
        const data = JSON.parse(event.data);
        if (this.alwaysOpen && data.order_id && !this.placedOrders().some(o => o.id === data.order_id)) return;
        if (this.alwaysOpen && (data.type === 'table_closed' || data.type === 'order_paid')) {
          this.loadStoredOrders();
          return;
        }
        if (data.type === 'table_closed') {
          // Staff has closed this table -- show the closed screen
          this.clearCustomerSession(false);
          this.tableIsActive.set(false);
          this.tableClosed.set(true);
          this.closedTenantName.set(this.tenantName());
          this.closedTenantLogo.set(this.tenantLogo());
          this.closedTableName.set(this.tableName());
          // Clear stored session data for this table
          this.ws?.close();
          return;
        } else if (data.type === 'status_update') {
          this.audio.playCustomerStatusChange();
          this.placedOrders.update(orders => orders.map(o => o.id === data.order_id ? { ...o, status: data.status } : o));
          this.saveOrders();
          this.loadStoredOrders();
        } else if (data.type === 'item_status_update') {
          this.audio.playCustomerStatusChange();
          if (data.status) {
            this.placedOrders.update(orders =>
              orders.map(o => o.id === data.order_id ? { ...o, status: data.status } : o)
            );
          }
          this.loadStoredOrders();
        } else if (data.type === 'lunch_specials_changed') {
          this.loadMenu();
        } else if (data.type === 'customer_online_payment_changed') {
          this.customerOnlinePaymentEnabled.set(data.enabled === true);
        } else if (data.type === 'payment_method_changed') {
          this.showPaymentOptions.set(false);
          this.loadStoredOrders();
        } else if (data.type === 'item_removed' || data.type === 'item_updated' || data.type === 'order_cancelled' || data.type === 'items_added' || data.type === 'new_order') {
          this.audio.playCustomerOrderChange();
          this.loadStoredOrders();
        }
      } catch { }
    };
    this.ws.onclose = () => {
      this.ws = null;
      setTimeout(() => this.connectWebSocket(), 5000);
    };
  }

  saveOrders() {
    localStorage.setItem(`orders_${this.tableToken}`, JSON.stringify(this.placedOrders()));
  }

  // ============================================
  // CATEGORY FILTERING
  // ============================================
  selectCategory(category: string | null) {
    this.selectedCategory.set(category);
    this.selectedSubcategory.set(null);
    this.updateSubcategories(category);
    this.applyFilter(category, null);
    // Scroll to top of products section
    window.scrollTo({ top: 0, behavior: 'smooth' });
  }

  selectSubcategory(subcategoryCode: string | null) {
    this.selectedSubcategory.set(subcategoryCode);
    this.applyFilter(this.selectedCategory(), subcategoryCode);
  }

  updateMenuSearch(value: string) {
    this.menuSearch.set(value || '');
    this.applyFilter(this.selectedCategory(), this.selectedSubcategory());
  }

  clearMenuSearch() {
    this.menuSearch.set('');
    this.applyFilter(this.selectedCategory(), this.selectedSubcategory());
  }

  scrollMenuToTop() {
    window.scrollTo({ top: 0, behavior: 'smooth' });
  }

  updateSubcategories(category: string | null) {
    if (!category) {
      this.availableSubcategories.set([]);
      return;
    }

    const subcategoryCodes = new Set<string>();

    this.products().forEach((product: Product) => {
      if (product.category === category) {
        if (product.subcategory_codes && product.subcategory_codes.length > 0) {
          product.subcategory_codes.forEach(code => subcategoryCodes.add(code));
        } else {
          if (product.subcategory) {
            const wineTypeCode = this.getWineTypeCodeFromString(product.wine_type || product.subcategory);
            if (wineTypeCode) {
              subcategoryCodes.add(wineTypeCode);
            }
            if (product.subcategory.includes('Wine by Glass')) {
              subcategoryCodes.add('WINE_BY_GLASS');
            }
            const otherCodes = this.extractOtherSubcategoryCodes(product.subcategory);
            otherCodes.forEach(code => subcategoryCodes.add(code));
          }
        }
      }
    });

    const orderedCodes = [
      'WINE_RED', 'WINE_WHITE', 'WINE_SPARKLING', 'WINE_ROSE', 'WINE_SWEET', 'WINE_FORTIFIED',
      'HOT_DRINKS', 'COLD_DRINKS', 'ALCOHOLIC', 'NON_ALCOHOLIC', 'BEER', 'COCKTAILS', 'SOFT_DRINKS',
      'APPETIZERS', 'SALADS', 'SOUPS', 'BREAD_DIPS',
      'MEAT', 'FISH', 'POULTRY', 'VEGETARIAN', 'VEGAN', 'PASTA', 'RICE', 'PIZZA',
      'CAKES', 'ICE_CREAM', 'FRUIT', 'CHEESE',
      'VEGETABLES', 'POTATOES', 'BREAD',
      'WINE_BY_GLASS'
    ];

    const subcategories: string[] = [];
    orderedCodes.forEach(code => {
      if (subcategoryCodes.has(code)) {
        subcategories.push(code);
      }
    });

    this.availableSubcategories.set(subcategories);
  }

  extractOtherSubcategoryCodes(subcategory: string): string[] {
    const codes: string[] = [];
    const subcatLower = subcategory.toLowerCase();

    if (subcategory === 'Appetizers' || subcatLower.includes('appetizers')) codes.push('APPETIZERS');
    if (subcategory === 'Salads' || subcatLower.includes('salads')) codes.push('SALADS');
    if (subcategory === 'Soups' || subcatLower.includes('soups')) codes.push('SOUPS');
    if (subcategory === 'Bread & Dips' || (subcatLower.includes('bread') && subcatLower.includes('dips'))) codes.push('BREAD_DIPS');
    if (subcategory === 'Meat') codes.push('MEAT');
    if (subcategory === 'Fish') codes.push('FISH');
    if (subcategory === 'Poultry') codes.push('POULTRY');
    if (subcategory === 'Vegetarian') codes.push('VEGETARIAN');
    if (subcategory === 'Vegan') codes.push('VEGAN');
    if (subcategory === 'Pasta') codes.push('PASTA');
    if (subcategory === 'Rice') codes.push('RICE');
    if (subcategory === 'Pizza') codes.push('PIZZA');
    if (subcategory === 'Cakes') codes.push('CAKES');
    if (subcategory === 'Ice Cream') codes.push('ICE_CREAM');
    if (subcategory === 'Fruit') codes.push('FRUIT');
    if (subcategory === 'Cheese') codes.push('CHEESE');
    if (subcategory === 'Hot Drinks') codes.push('HOT_DRINKS');
    if (subcategory === 'Cold Drinks') codes.push('COLD_DRINKS');
    if (subcategory === 'Alcoholic') codes.push('ALCOHOLIC');
    if (subcategory === 'Non-Alcoholic') codes.push('NON_ALCOHOLIC');
    if (subcategory === 'Beer') codes.push('BEER');
    if (subcategory === 'Cocktails') codes.push('COCKTAILS');
    if (subcategory === 'Soft Drinks') codes.push('SOFT_DRINKS');
    if (subcategory === 'Vegetables') codes.push('VEGETABLES');
    if (subcategory === 'Potatoes') codes.push('POTATOES');
    if (subcategory === 'Bread') codes.push('BREAD');

    return codes;
  }

  getWineTypeCodeFromString(wineType: string | undefined): string | null {
    if (!wineType) return null;
    if (wineType === 'Red Wine') return 'WINE_RED';
    if (wineType === 'White Wine') return 'WINE_WHITE';
    if (wineType === 'Sparkling Wine') return 'WINE_SPARKLING';
    if (wineType === 'Rosé Wine') return 'WINE_ROSE';
    if (wineType === 'Sweet Wine') return 'WINE_SWEET';
    if (wineType === 'Fortified Wine') return 'WINE_FORTIFIED';
    return null;
  }

  applyFilter(category: string | null, subcategoryCode: string | null) {
    let filtered = this.products();

    if (category) {
      filtered = filtered.filter(p => p.category === category);
    }

    if (subcategoryCode) {
      if (subcategoryCode === 'WINE_BY_GLASS') {
        filtered = filtered.filter(p =>
          p.subcategory_codes?.includes('WINE_BY_GLASS') ||
          (p.subcategory && p.subcategory.includes('Wine by Glass'))
        );
      } else {
        filtered = filtered.filter(p => {
          if (p.subcategory_codes && p.subcategory_codes.includes(subcategoryCode)) {
            return true;
          }
          const wineTypeCode = this.getWineTypeCodeFromString(p.wine_type);
          return wineTypeCode === subcategoryCode;
        });
      }
    }

    const query = this.menuSearch().trim().toLowerCase();
    if (query) {
      filtered = filtered.filter(p => {
        const haystack = [
          p.name,
          p.category,
          p.subcategory,
          p.description,
          p.detailed_description,
          p.ingredients,
          p.winery,
          p.country,
          p.region,
        ]
          .filter(Boolean)
          .join(' ')
          .toLowerCase();
        return haystack.includes(query);
      });
    }

    filtered = filtered.map(p => ({
      ...p,
      _source: p._source || 'unknown'
    }));

    this.filteredProducts.set(filtered);
  }

  getSubcategoryLabel(subcategoryCode: string): string {
    return resolveSubcategoryLabel(subcategoryCode, this.translate);
  }

  // ============================================
  // CATEGORY ICONS (for sticky nav)
  // ============================================
  getCategoryIcon(category: string): string {
    const safeIcons: Record<string, string> = {
      'Starters': '\u{1F957}',
      'Main Course': '\u{1F35D}',
      'Desserts': '\u{1F370}',
      'Beverages': '\u{1F377}',
      'Sides': '\u{1F954}',
      'Wine': '\u{1F377}',
      'Appetizers': '\u{1F957}',
      'Entrees': '\u{1F356}',
      'Pasta': '\u{1F35D}',
      'Pizza': '\u{1F355}',
      'Seafood': '\u{1F990}',
      'Meat': '\u{1F969}',
      'Salads': '\u{1F957}',
      'Soups': '\u{1F372}',
      'Coffee': '\u{2615}',
      'Tea': '\u{1F375}',
    };
    return safeIcons[category] || '\u{1F37D}\u{FE0F}';

    /* Legacy mojibake values retained below only to minimize the migration diff.
    const icons: Record<string, string> = {
      'Starters': 'ðŸ¥—',
      'Main Course': 'ðŸ',
      'Desserts': 'ðŸ°',
      'Beverages': 'ðŸ·',
      'Sides': 'ðŸ¥”',
      'Wine': 'ðŸ·',
      'Appetizers': 'ðŸ¥—',
      'Entrees': 'ðŸ–',
      'Pasta': 'ðŸ',
      'Pizza': 'ðŸ•',
      'Seafood': 'ðŸ¦',
      'Meat': 'ðŸ¥©',
      'Salads': 'ðŸ¥—',
      'Soups': 'ðŸ²',
      'Coffee': 'â˜•',
      'Tea': 'ðŸµ',
    };
    return icons[category] || 'ðŸ½ï¸';
    */
  }

  // ============================================
  // PRODUCT HELPERS
  // ============================================
  /** Safe URL for tenant logo (needed for SVG, which Angular may block in img src). */
  getLogoSafeUrl(url: string | null): SafeResourceUrl | null {
    if (!url) return null;
    return this.sanitizer.bypassSecurityTrustResourceUrl(url);
  }

  headerBackgroundStyle(): SafeStyle | null {
    const fn = this.tenantHeaderBackgroundFilename();
    if (!fn || !this.tenantId) return null;
    const url = this.api.getTenantHeaderBackgroundUrl(fn, this.tenantId);
    return url ? this.sanitizer.bypassSecurityTrustStyle('url("' + url + '")') : null;
  }

  /** Build WhatsApp wa.me link from phone string (e.g. +65 8123 4567 -> https://wa.me/6581234567). */
  getWhatsAppUrl(phone: string): string {
    const digits = (phone || '').replace(/\D/g, '');
    return `https://wa.me/${digits}`;
  }

  getProductImageUrl(product: Product): string | null {
    if (!product.image_filename || !product.tenant_id) return null;
    if (product.image_filename.startsWith('providers/')) {
      return `${environment.apiUrl}/uploads/${product.image_filename}`;
    } else {
      return `${environment.apiUrl}/uploads/${product.tenant_id}/products/${product.image_filename}`;
    }
  }

  getProductKey(product: Product, customizationAnswers?: Record<string, string | number | string[]>): string {
    if (!product) return 'null-product';
    const source = product._source || 'unknown';
    const id = product.id ?? 'no-id';
    const name = product.name || 'no-name';
    const price = product.price_cents ?? 0;
    const answersKey = customizationAnswers && Object.keys(customizationAnswers).length > 0
      ? JSON.stringify(customizationAnswers)
      : '';
    return `${source}-${id}-${name}-${price}${answersKey ? '-' + answersKey : ''}`;
  }

  getWineTypeClass(wineType: string): string {
    const type = wineType.toLowerCase();
    if (type.includes('red')) return 'red';
    if (type.includes('white')) return 'white';
    if (type.includes('sparkling')) return 'sparkling';
    if (type.includes('rosé') || type.includes('rose')) return 'rose';
    if (type.includes('sweet')) return 'sweet';
    if (type.includes('fortified')) return 'fortified';
    return 'other';
  }

  getWineTypeLabel(wineType: string): string {
    if (wineType.includes('Red')) return 'Tinto';
    if (wineType.includes('White')) return 'Blanco';
    if (wineType.includes('Sparkling')) return 'Espumoso';
    if (wineType.includes('Rosé') || wineType.includes('Rose')) return 'Rosado';
    if (wineType.includes('Sweet')) return 'Dulce';
    if (wineType.includes('Fortified')) return 'Generoso';
    return wineType;
  }

  // ============================================
  // DIETARY INFO HELPERS
  // ============================================
  hasDietaryInfo(product: Product): boolean {
    return this.isVegetarian(product) || this.isVegan(product) || this.isGlutenFree(product);
  }

  isVegetarian(product: Product): boolean {
    const ingredients = product.ingredients?.toLowerCase() || '';
    const subcategory = product.subcategory?.toLowerCase() || '';
    return subcategory.includes('vegetarian') ||
      ingredients.includes('vegetariano') ||
      ingredients.includes('vegetarian');
  }

  isVegan(product: Product): boolean {
    const ingredients = product.ingredients?.toLowerCase() || '';
    const subcategory = product.subcategory?.toLowerCase() || '';
    return subcategory.includes('vegan') ||
      ingredients.includes('vegano') ||
      ingredients.includes('vegan');
  }

  isGlutenFree(product: Product): boolean {
    const ingredients = product.ingredients?.toLowerCase() || '';
    return ingredients.includes('sin gluten') ||
      ingredients.includes('gluten-free') ||
      ingredients.includes('gluten free');
  }

  // ============================================
  // PRODUCT DETAIL (legacy toggles + new modal)
  // ============================================
  toggleIngredients(productId: number) {
    this.showIngredientsFor.update(current => current === productId ? null : productId);
  }

  toggleDescription(productId: number) {
    this.showDescriptionFor.update(current => current === productId ? null : productId);
  }

  openProductDetail(product: Product) {
    this.selectedProduct.set(product);
    document.body.style.overflow = 'hidden';
  }

  closeProductDetail() {
    this.selectedProduct.set(null);
    document.body.style.overflow = '';
  }

  @HostListener('document:keydown.escape')
  onEscapeKey(): void {
    if (this.productToAddWithQuestions()) return;
    if (this.selectedProduct()) {
      this.closeProductDetail();
    } else if (this.cartExpanded() && !this.showPaymentOptions()) {
      this.closeCartReview();
    }
  }

  // ============================================
  // CART OPERATIONS
  // ============================================
  openCartReview(): void {
    if (this.cartExpanded() || !this.cart().length) return;
    this.menuScrollBeforeCart = window.scrollY;
    this.cartExpanded.set(true);
    afterNextRender(() => {
      this.cartReviewTitle()?.nativeElement.focus({ preventScroll: true });
      window.scrollTo({ top: 0, behavior: 'instant' });
    }, { injector: this.injector });
  }

  closeCartReview(): void {
    if (!this.cartExpanded()) return;
    this.cartExpanded.set(false);
    afterNextRender(() => {
      window.scrollTo({ top: this.menuScrollBeforeCart, behavior: 'instant' });
      this.cartShortcut()?.nativeElement.focus({ preventScroll: true });
    }, { injector: this.injector });
  }

  editDraft(order: PlacedOrder, review = true) {
    if (!order.revision || !this.canCancelOrder(order) || order.counterPaymentRequested ||
        this.paymentRequestSending() || this.editingDraft()) return;
    const restored = order.items.map(line => {
      const matches = this.products().filter(p => p.name === line.product.name);
      const product = matches.find(p => p.id === line.product.id) ?? (matches.length === 1 ? matches[0] : undefined);
      return { cartLineId: ++this.nextCartLineId, product: product ?? line.product,
        unavailable: !product, quantity: line.quantity, customization_answers: line.customization_answers };
    });
    this.editingDraft.set({ id: order.id, revision: order.revision });
    this.cart.update(lines => [...restored, ...lines]);
    if (review) this.openCartReview();
  }

  addToCart(product: Product, customizationAnswers?: Record<string, string | number | string[]>) {
    const draft = this.placedOrders()[0];
    if (draft?.revision && !this.editingDraft()) this.editDraft(draft, false);
    const productKey = this.getProductKey(product, customizationAnswers);
    this.cart.update(items => {
      const existing = items.find(i => this.getProductKey(i.product, i.customization_answers) === productKey);
      if (existing) {
        return items.map(i => i === existing ? { ...i, quantity: i.quantity + 1 } : i);
      }
      return [...items, { cartLineId: ++this.nextCartLineId, product, quantity: 1, customization_answers: customizationAnswers }];
    });
    this.flashProductAdded(product, productKey);
  }

  /** Open questions modal for a product that has customization questions. */
  addToCartWithQuestions(product: Product) {
    if (product.questions && product.questions.length > 0) {
      this.customizationAnswersForm.set(Object.fromEntries(product.questions.flatMap(question => {
        if (question.type === 'scale' && question.options && 'min' in question.options) {
          const { min, max } = question.options;
          return [[question.id, Math.round((min + max) / 2)]];
        }
        return [];
      })));
      this.customizationAttempted.set(false);
      this.productToAddWithQuestions.set(product);
      return;
    }
    this.addToCart(product);
  }

  setCustomizationAnswer(questionId: number, value: string | number) {
    this.customizationAnswersForm.update(prev => ({ ...prev, [questionId]: value }));
  }

  /** Multi-select choice: toggle one option; keeps sorted unique list. */
  toggleMultiChoiceAnswer(questionId: number, option: string, checked: boolean): void {
    this.customizationAnswersForm.update(prev => {
      const cur = prev[questionId];
      let arr = Array.isArray(cur) ? [...cur] : [];
      if (checked) {
        if (!arr.includes(option)) arr.push(option);
      } else {
        arr = arr.filter(x => x !== option);
      }
      arr.sort();
      return { ...prev, [questionId]: arr };
    });
  }

  isMultiChoiceQuestion(q: ProductQuestion): boolean {
    return q.type === 'choice' && !!q.multi;
  }

  getChoiceOptions(q: ProductQuestion): string[] {
    return questionChoiceOptions(q);
  }

  choicePrice(product: Product, question: ProductQuestion, option: string): string {
    const surcharge = questionOptionPriceCents(question, option);
    if (question.required && !question.multi && this.getChoiceOptions(question).some(choice => questionOptionPriceCents(question, choice) > 0)) {
      return this.formatPrice(product.price_cents + surcharge);
    }
    return surcharge ? `+${this.formatPrice(surcharge)}` : '';
  }

  changeCartSize(item: CartItem, question: ProductQuestion, option: string) {
    const answers = { ...item.customization_answers, [question.id]: option };
    this.cart.update(lines => lines.map(line => line === item
      ? { ...line, customization_answers: answers } : line));
  }

  getCartItemUnitPrice(item: CartItem): number {
    return effectiveProductPriceCents(
      item.product.price_cents,
      item.product.questions,
      item.customization_answers,
    );
  }

  isMultiOptionChecked(questionId: number, option: string): boolean {
    const cur = this.customizationAnswersForm()[questionId];
    return Array.isArray(cur) && cur.includes(option);
  }

  customizationMissing(question: ProductQuestion): boolean {
    if (!question.required) return false;
    const answer = this.customizationAnswersForm()[question.id];
    if (Array.isArray(answer)) return answer.length === 0;
    return answer == null || (typeof answer === 'string' && !answer.trim());
  }

  confirmAddWithQuestions() {
    const product = this.productToAddWithQuestions();
    if (!product) return;
    this.customizationAttempted.set(true);
    const missing = product.questions?.find(question => this.customizationMissing(question));
    if (missing) {
      this.customizationDialog()?.nativeElement.querySelector<HTMLElement>(
        `#modifier-${missing.id} input, #modifier-${missing.id} textarea`,
      )?.focus();
      return;
    }
    const answers = Object.fromEntries(Object.entries(this.customizationAnswersForm()).filter(([, value]) =>
      typeof value === 'string' ? !!value.trim() : !Array.isArray(value) || value.length > 0,
    ));
    this.addToCart(product, Object.keys(answers).length ? answers : undefined);
    this.cancelQuestionsModal();
    if (this.selectedProduct()?.id === product.id) {
      this.closeProductDetail();
    }
  }

  cancelQuestionsModal() {
    this.customizationDialog()?.nativeElement.close();
    this.productToAddWithQuestions.set(null);
    this.customizationAnswersForm.set({});
  }

  /** Add to cart from product detail sheet; close detail if no questions. */
  addToCartFromDetail() {
    const product = this.selectedProduct();
    if (!product) return;
    this.addToCartWithQuestions(product);
    if (!product.questions?.length) {
      this.closeProductDetail();
    }
  }

  incrementItem(item: CartItem) {
    const productKey = this.getProductKey(item.product, item.customization_answers);
    this.cart.update(items => items.map(i => i === item ? { ...i, quantity: i.quantity + 1 } : i));
    this.flashProductAdded(item.product, productKey);
  }

  decrementItem(item: CartItem) {
    if (item.quantity <= 1) {
      this.cart.update(items => items.filter(i => i !== item));
      if (!this.cart().length) {
        this.closeCartReview();
        const previous = this.editingDraft();
        this.editingDraft.set(null);
        if (previous) this.cancelOrder(previous.id);
      }
    } else {
      this.cart.update(items => items.map(i => i === item ? { ...i, quantity: i.quantity - 1 } : i));
    }
  }

  isProductInMenuCart(product: Product): boolean {
    const id = product.id;
    if (id == null) return false;
    return this.productIdsInCart().has(id);
  }

  isProductJustAdded(product: Product): boolean {
    const id = product.id;
    if (id == null) return false;
    return this.justAddedProductIds().has(id);
  }

  isCartLineJustAdded(item: CartItem): boolean {
    return this.justAddedCartKeys().has(this.getProductKey(item.product, item.customization_answers));
  }

  /** Subtle tint while in cart + short pulse when quantity changes from the menu. */
  private flashProductAdded(product: Product, cartLineKey: string): void {
    const pid = product.id;
    if (pid != null) {
      this.justAddedProductIds.update(s => new Set(s).add(pid));
      setTimeout(() => {
        this.justAddedProductIds.update(s => {
          const next = new Set(s);
          next.delete(pid);
          return next;
        });
      }, 1200);
    }
    this.justAddedCartKeys.update(s => new Set(s).add(cartLineKey));
    setTimeout(() => {
      this.justAddedCartKeys.update(s => {
        const next = new Set(s);
        next.delete(cartLineKey);
        return next;
      });
    }, 1200);
  }

  getTotalItems(): number {
    return this.cart().reduce((sum, item) => sum + item.quantity, 0);
  }

  getSubtotal(): number {
    return this.cart().reduce((sum, item) => sum + this.getCartItemUnitPrice(item) * item.quantity, 0);
  }

  getServiceCharge(): number {
    return Math.round(this.getSubtotal() * this.serviceChargePercent() / 100);
  }

  getTax(): number {
    if (this.pricesIncludeTax()) return 0;
    // Match the cashier and order_pricing: round each line and service charge separately.
    const tax = (cents: number) => Math.round(cents * this.defaultTaxRatePercent() / 100);
    return this.cart().reduce(
      (sum, item) => sum + tax(this.getCartItemUnitPrice(item) * item.quantity),
      tax(this.getServiceCharge()),
    );
  }

  getTotal(): number {
    return this.getSubtotal() + this.getServiceCharge() + this.getTax();
  }

  formatPrice(priceCents: number): string {
    const currencyCode = this.tenantCurrencyCode() || 'SGD';
    const locale = navigator.language || 'en-US';
    return new Intl.NumberFormat(locale, {
      style: 'currency',
      currency: currencyCode,
      currencyDisplay: 'symbol',
    }).format(priceCents / 100);
  }

  sortItems(items: CartItem[]): CartItem[] {
    return [...items].sort((a, b) => {
      if (a.itemId && b.itemId) {
        return b.itemId - a.itemId;
      }
      if (a.itemId && !b.itemId) return -1;
      if (!a.itemId && b.itemId) return 1;
      return 0;
    });
  }

  // ============================================
  // ORDER SUBMISSION
  // ============================================
  submitOrder() {
    if (this.submitting() || this.needsReview()) {
      return;
    }
    if (this.paymentBeforePrep() &&
        ((this.customerOnlinePaymentEnabled() && !this.tenantHitPayConfigured()) ||
         (!this.editingDraft() && this.placedOrders().some(this.unpaidRoundExists)))) return;

    // Check if table is active
    if (!this.tableIsActive()) {
      alert('This table is not accepting orders. Please ask staff for assistance.');
      return;
    }

    if (this.cart().length === 0) {
      alert('Add at least one item before placing the order.');
      return;
    }

    this.submitting.set(true);

    // Proceed with order submission
    this.doSubmitOrder();
  }

  private async doSubmitOrder() {
    // Capture the visit with the cart, before waiting for location permission.
    const visit = this.visitStartedAt;
    const editing = this.editingDraft();
    const counter = this.alwaysOpen && this.paymentBeforePrep() && !this.customerOnlinePaymentEnabled();
    const items: OrderItemCreate[] = this.cart().map(item => ({
      product_id: item.product.id!,
      quantity: item.quantity,
      source: item.product._source || undefined,
      expected_base_price_cents: item.product.effective_price_cents == null
        ? undefined : item.product.price_cents,
      customization_answers: item.customization_answers && Object.keys(item.customization_answers).length > 0 ? item.customization_answers : undefined
    }));

    // Try to get location (optional, non-blocking)
    let latitude: number | null = null;
    let longitude: number | null = null;

    try {
      if (this.locationCheckEnabled && 'geolocation' in navigator) {
        const position = await new Promise<GeolocationPosition>((resolve, reject) => {
          navigator.geolocation.getCurrentPosition(resolve, reject, {
            timeout: 5000,
            maximumAge: 60000
          });
        });
        latitude = position.coords.latitude;
        longitude = position.coords.longitude;
      }
    } catch {
      // Location denied or unavailable - continue without it
    }

    if (visit !== this.visitStartedAt || !this.tableIsActive()) {
      this.submitting.set(false);
      return;
    }
    // Only retry the order save, never a charge. The server deduplicates the
    // same key within this visit even if the first response was lost.
    const fingerprint = JSON.stringify([this.tableToken, visit, this.sessionId, items, editing, counter]);
    if (this.pendingSubmission?.fingerprint !== fingerprint) {
      this.pendingSubmission = { fingerprint, key: this.generateUUID() };
    }
    const submission = this.pendingSubmission;
    const interrupted = (status: number) => [0, 502, 503, 504].includes(status);
    this.api.submitOrder(this.tableToken, {
      items,
      counter_checkout: counter || undefined,
      replace_order_id: editing?.id,
      replace_revision: editing?.revision,
      session_id: this.sessionId,
      table_session_started_at: visit,
      idempotency_key: submission.key,
      staff_access: this.staffAccess ?? undefined,
      qr_access: this.qrAccess ?? undefined,
      latitude,
      longitude
    }).pipe(retry({
      count: 1,
      delay: err => this.paymentBeforePrep() && (visit || this.alwaysOpen) && interrupted(err.status)
        ? timer(350) : throwError(() => err),
    })).subscribe({
      next: (response: any) => {
        if (this.pendingSubmission !== submission) {
          this.submitting.set(false);
          return;
        }
        const orderId = response.order_id;

        if (response.session_id && response.session_id !== this.sessionId) {
          console.warn('Session ID mismatch - order may belong to different session');
        }

        this.cart.set([]);
        this.cartExpanded.set(false);
        this.editingDraft.set(null);
        this.lastOrderId.set(orderId);
        const paidFirst = this.paymentBeforePrep() || response.payment_before_prep;
        if (paidFirst) this.paymentBeforePrep.set(true);
        if (!paidFirst) {
          this.showSuccessToast.set(true);
          setTimeout(() => this.showSuccessToast.set(false), 3000);
        }
        this.ordersExpanded.set(true);
        this.submitting.set(false);
        this.pendingSubmission = null;

        if (counter && response.counter_checkout) {
          this.placedOrders.set([]);
          this.saveOrders();
          this.showPaymentOptions.set(true);
          this.paymentOptionsStep.set('success');
          this.paymentRequestSuccess.set(true);
          return;
        }
        this.loadStoredOrders(paidFirst || this.immediatePaymentRequired() ? orderId : undefined);
      },
      error: (err) => {
        this.submitting.set(false);
        if (this.pendingSubmission !== submission) return;
        if (this.paymentBeforePrep() && interrupted(err.status)) {
          alert('Connection interrupted. Reconnect and retry this cart to recover your order.');
          return;
        }
        this.pendingSubmission = null;
        const detail = err.error?.detail;
        if (detail?.code === 'CART_CHANGED') {
          this.editingDraft.set(null);
          this.cart.set([]);
          this.closeCartReview();
          this.loadStoredOrders();
        } else if (detail?.code === 'TABLE_VISIT_CHANGED') {
          this.clearCustomerSession(true);
          this.loadMenu(true);
        } else if (isMenuPriceChanged(err)) this.loadMenu(true);
        const errorMsg = typeof detail === 'string'
          ? detail
          : detail?.message || 'Failed to place order.';

        if (errorMsg.includes('active') || errorMsg.includes('accepting')) {
          alert('This table is not accepting orders. Please ask staff for assistance.');
        } else {
          alert(errorMsg);
        }
      }
    });
  }

  // ============================================
  // ORDER MANAGEMENT
  // ============================================
  getStatusLabel(status: string): string {
    const labels: Record<string, string> = {
      pending: 'Pending',
      preparing: 'Preparing',
      ready: 'Ready',
      partially_delivered: 'Partially Delivered',
      paid: 'Paid',
      completed: 'Done',
      cancelled: 'Cancelled'
    };
    return labels[status] || status;
  }

  /**
   * Human-readable customization for cart / active order row.
   * Prefer API snapshot when present (placed items).
   */
  formatCustomizationSummary(
    answers: Record<string, string | number | string[]> | undefined,
    summary?: string | null
  ): string {
    const s = summary?.trim();
    if (s) return s;
    if (!answers || Object.keys(answers).length === 0) return '';
    const parts: string[] = [];
    for (const v of Object.values(answers)) {
      if (Array.isArray(v)) parts.push(v.join(', '));
      else parts.push(String(v));
    }
    return parts.join(' · ');
  }

  getItemStatusLabel(status: string): string {
    const labels: Record<string, string> = {
      pending: 'Pending',
      preparing: 'Preparing',
      ready: 'Ready',
      delivered: 'Delivered',
      cancelled: 'Cancelled'
    };
    return labels[status] || status;
  }

  getSortedOrderItems(items: CartItem[]): CartItem[] {
    return this.sortItems(items);
  }

  // ============================================
  // ORDER STORAGE
  // ============================================
  loadStoredOrders(checkoutOrderId?: number, afterLoad?: () => void) {
    // Permanent QR tables return this guest's round, not the last order at the table.
    this.api.getCurrentOrder(
      this.tableToken,
      this.sessionId,
      this.staffAccess ?? undefined,
      this.qrAccess ?? undefined,
    ).subscribe({
      next: (response) => {
        if (response.order && response.order.items?.length > 0) {
          const activeItems = response.order.items.filter((item: any) => !item.removed_by_customer);
          const order: PlacedOrder = {
            id: response.order.id,
            items: this.sortItems(activeItems.map((item: any) => ({
              product: {
                id: item.product_id,
                name: item.product_name,
                price_cents: item.price_cents
              } as Product,
              quantity: item.quantity,
              customization_answers: item.customization_answers || undefined,
              customization_summary: item.customization_summary ?? undefined,
              status: item.status,
              itemId: item.id
            } as CartItem))),
            revision: response.order.revision,
            total: response.order.total_cents,
            subtotal: response.order.subtotal_cents,
            serviceChargePercent: response.order.service_charge_percent,
            serviceCharge: response.order.service_charge_cents,
            tax: response.order.tax_cents,
            status: response.order.status,
            paymentBeforePrep: !!response.order.payment_before_prep,
            counterPaymentRequested: !!response.order.counter_payment_requested,
            onlineCheckoutStarted: !!response.order.online_checkout_started,
            canEditCheckout: response.order.can_edit_checkout !== false,
            staffTerminalCheckout: !!response.order.staff_terminal_checkout,
          };
          this.placedOrders.set([order]);
          if (order.paymentBeforePrep) this.paymentBeforePrep.set(true);
          // The first tap can beat the lookup when returning from hosted checkout.
          if (!checkoutOrderId && !this.submitting() && this.cart().length) this.editDraft(order, false);
          this.saveOrders();
          if (order.id === checkoutOrderId) this.startCheckout(order);
        } else {
          // No active order with items -- clear displayed orders
          this.placedOrders.set([]);
          this.saveOrders();
        }
        afterLoad?.();
      },
      error: () => {
        this.loadFromLocalStorageFallback();
        afterLoad?.();
      }
    });
  }

  private loadFromLocalStorageFallback() {
    const stored = localStorage.getItem(`orders_${this.tableToken}`);
    if (stored) {
      try {
        const orders: PlacedOrder[] = JSON.parse(stored);
        const activeOrders = orders.filter(o => o.status !== 'paid' && o.status !== 'completed');
        activeOrders.forEach(o => o.items = this.sortItems(o.items));
        this.placedOrders.set(activeOrders);
        if (activeOrders.length !== orders.length) {
          this.saveOrders();
        }
      } catch { }
    }
  }

  canCancelOrder(order: PlacedOrder): boolean {
    // Can cancel if order is pending and has no items in preparing/ready/delivered status
    if (order.counterPaymentRequested || order.canEditCheckout === false || order.staffTerminalCheckout || order.status === 'paid' || order.status === 'completed' || order.status === 'cancelled') {
      return false;
    }
    // Check if any items are being prepared, ready, or delivered
    const hasNonPendingItems = order.items.some(item =>
      item.status === 'preparing' || item.status === 'ready' || item.status === 'delivered'
    );
    return !hasNonPendingItems;
  }

  cancelOrder(orderId: number) {
    if (this.paymentRequestSending()) return;
    if (!confirm('Are you sure you want to cancel this entire order?')) {
      return;
    }

    this.paymentRequestSending.set(true);
    this.orderEditError.set(null);
    this.api.cancelOrder(this.tableToken, orderId, this.sessionId, this.qrAccess ?? undefined, this.staffAccess ?? undefined).subscribe({
      next: () => {
        this.placedOrders.update(orders => orders.filter(order => order.id !== orderId));
        this.saveOrders();
        this.finishOrderEdit();
      },
      error: (err) => this.finishOrderEdit(err.error?.detail ?? 'Could not cancel this order.'),
    });
  }

  removeItemFromOrder(orderId: number, itemId: number) {
    if (this.paymentRequestSending()) return;
    this.paymentRequestSending.set(true);
    this.orderEditError.set(null);
    this.api.removeOrderItem(this.tableToken, orderId, itemId, this.sessionId, undefined,
      this.qrAccess ?? undefined, this.staffAccess ?? undefined).subscribe({
      next: () => this.finishOrderEdit(),
      error: (err) => this.finishOrderEdit(err.error?.detail ?? 'Could not remove this item.'),
    });
  }

  updateItemQuantity(orderId: number, itemId: number, quantity: number) {
    if (this.paymentRequestSending()) return;
    if (quantity <= 0) {
      alert('Quantity must be at least 1');
      return;
    }
    this.paymentRequestSending.set(true);
    this.orderEditError.set(null);
    this.api.updateOrderItemQuantity(this.tableToken, orderId, itemId, quantity, this.sessionId,
      this.qrAccess ?? undefined, this.staffAccess ?? undefined).subscribe({
      next: () => this.finishOrderEdit(),
      error: (err) => this.finishOrderEdit(err.error?.detail ?? 'Could not update this item.'),
    });
  }

  private finishOrderEdit(detail?: string | { message?: string }): void {
    this.orderEditError.set(typeof detail === 'string' ? detail : detail?.message ?? null);
    this.loadStoredOrders(undefined, () => this.paymentRequestSending.set(false));
  }

  // ============================================
  // PAYMENT
  // ============================================
  startCheckout(order: PlacedOrder) {
    this.currentOrderId = order.id;
    this.paymentAmount.set(order.total);
    this.paymentOptionsStep.set(order.counterPaymentRequested ? 'success' : 'choose');
    this.paymentRequestSuccess.set(false);
    this.hitPayCheckoutError.set(null);
    this.showPaymentOptions.set(true);
    if (order.paymentBeforePrep && !order.counterPaymentRequested) {
      if (order.onlineCheckoutStarted || this.customerOnlinePaymentEnabled()) {
        this.selectPayHitPay();
      } else {
        this.payAtCashier();
      }
    }
  }

  // --- Payment options handlers ---

  selectPayOnline() {
    this.selectPayHitPay();
  }

  selectPayHitPay(refreshLink = false) {
    if (!this.currentOrderId || !this.tableToken || this.paymentRequestSending()) return;
    if (!this.customerOnlinePaymentEnabled() && !this.hasExistingHitPayCheckout()) {
      if (!this.paymentBeforePrep()) {
        alert('Online payment is currently unavailable. Please pay at the cashier.');
      }
      return;
    }
    this.paymentRequestSending.set(true);
    this.hitPayCheckoutError.set(null);
    this.api.createHitPayPaymentRequest(this.currentOrderId, this.tableToken, null, {
      qrAccess: this.qrAccess, staffAccess: this.staffAccess, refreshLink, sessionId: this.sessionId,
    }).subscribe({
      next: (res) => {
        if (res.status === 'paid') {
          this.hitPayConfirmedOrder.set(res.order_id);
          this.paymentRequestSending.set(false);
          this.showPaymentOptions.set(false);
          this.loadStoredOrders();
        } else if (res.checkout_url) {
          try {
            sessionStorage.setItem(`hitpay-return:${this.tableToken}`, JSON.stringify({
              qr_access: this.qrAccess, staff_access: this.staffAccess,
            }));
          } catch { /* Checkout still works if browser storage is unavailable. */ }
          window.location.href = res.checkout_url;
        } else {
          this.paymentRequestSending.set(false);
          this.hitPayCheckoutError.set('Could not confirm the payment status. Please don’t pay again until staff checks HitPay.');
        }
      },
      error: (err) => {
        this.paymentRequestSending.set(false);
        const detail = err.error?.detail;
        this.hitPayCheckoutError.set(typeof detail === 'string' ? detail : detail?.message ||
          'Could not confirm the payment status. Please don’t pay again until staff checks HitPay.');
        if (this.paymentBeforePrep()) this.loadStoredOrders();
      },
    });
  }

  hasExistingHitPayCheckout(): boolean {
    return this.placedOrders().some(order => order.id === this.currentOrderId && order.onlineCheckoutStarted);
  }

  payAtCashier() {
    if (this.paymentBeforePrep() && (this.customerOnlinePaymentEnabled() || this.hasExistingHitPayCheckout())) return;
    if (!this.currentOrderId || !this.tableToken || this.paymentRequestSending()) return;
    this.paymentRequestSending.set(true);
    this.hitPayCheckoutError.set(null);

    this.api.requestPayment(
      this.tableToken,
      this.currentOrderId,
      'card_terminal',
      undefined,
      this.staffAccess ?? undefined,
      this.qrAccess ?? undefined,
      this.sessionId,
    ).subscribe({
      next: () => {
        this.paymentRequestSending.set(false);
        this.paymentOptionsStep.set('success');
        this.paymentRequestSuccess.set(true);
        this.loadStoredOrders();
      },
      error: (err) => {
        this.paymentRequestSending.set(false);
        const detail = err.error?.detail;
        this.hitPayCheckoutError.set(typeof detail === 'string' ? detail : detail?.message || 'Failed to request payment.');
        this.loadMenu();
      }
    });
  }

  closePaymentOptions() {
    this.showPaymentOptions.set(false);
  }

}

