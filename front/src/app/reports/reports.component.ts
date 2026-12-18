/**
 * Sales & Revenue Reports
 *
 * Date range, summary, by product/category/table/waiter.
 * Simple catchy CSS charts; export CSV/Excel.
 */
import {
  Component,
  inject,
  signal,
  computed,
  OnInit,
  HostListener,
  ViewChild,
  ElementRef,
} from '@angular/core';
import { CommonModule } from '@angular/common';
import { HttpErrorResponse } from '@angular/common/http';
import { FormsModule } from '@angular/forms';
import { RouterLink } from '@angular/router';
import { forkJoin } from 'rxjs';
import { SidebarComponent } from '../shared/sidebar.component';
import { HitPayReviewsComponent } from '../shared/hitpay-reviews.component';
import {
  ApiService,
  AttendancePaySummary,
  CanvasTable,
  Order,
  ReportHours,
  SalesReport,
  User,
  WorkSession,
  workSessionNetWorkSeconds,
} from '../services/api.service';
import { ApiErrorMessageService } from '../services/api-error-message.service';
import { PermissionService } from '../services/permission.service';
import { TranslateModule, TranslateService } from '@ngx-translate/core';
import { LanguageService } from '../services/language.service';
import { intlLocaleFromTranslate } from '../shared/intl-locale';
import { currencySymbolFromIsoCode } from '../shared/currency-symbol';

type ServicePeriod = 'All day' | 'Lunch' | 'Dinner' | 'Custom';

export type ReportsDatePreset =
  | 'today'
  | 'last7'
  | 'thisWeek'
  | 'thisMonth'
  | 'previousMonth';

@Component({
  selector: 'app-reports',
  standalone: true,
  imports: [CommonModule, FormsModule, RouterLink, SidebarComponent, TranslateModule, HitPayReviewsComponent],
  templateUrl: './reports.component.html',
  styleUrl: './reports.component.scss',
})
export class ReportsComponent implements OnInit {
  private api = inject(ApiService);
  private translate = inject(TranslateService);
  private languageService = inject(LanguageService);
  private permissions = inject(PermissionService);
  private apiErr = inject(ApiErrorMessageService);

  report = signal<SalesReport | null>(null);
  loading = signal(true);
  error = signal<string | null>(null);
  exporting = signal(false);
  exportFeedback = signal<{ type: 'success' | 'error'; message: string } | null>(null);
  workSessions = signal<WorkSession[]>([]);
  workSessionsLoading = signal(false);
  workSessionsError = signal<string | null>(null);
  workSessionsLive = signal<WorkSession[]>([]);
  workSessionsLiveLoading = signal(false);
  workSessionsLiveError = signal<string | null>(null);
  attendancePaySummary = signal<AttendancePaySummary[]>([]);
  attendancePaySummaryLoading = signal(false);
  attendancePaySummaryError = signal<string | null>(null);
  attendancePhotoLoadingKey = signal<string | null>(null);
  attendancePhotoError = signal<string | null>(null);
  attendancePayrollTotals = computed(() => {
    return this.attendancePaySummary().reduce(
      (totals, row) => ({
        completedSessions: totals.completedSessions + row.completed_sessions,
        openSessions: totals.openSessions + row.open_sessions,
        workedMinutes: totals.workedMinutes + row.worked_minutes,
        estimatedPayCents: totals.estimatedPayCents + row.estimated_pay_cents,
        missingPhotos:
          totals.missingPhotos + row.missing_clock_in_photos + row.missing_clock_out_photos,
      }),
      { completedSessions: 0, openSessions: 0, workedMinutes: 0, estimatedPayCents: 0, missingPhotos: 0 },
    );
  });
  /** Modal: correct clock-in/out (report:read). */
  workSessionAdjustOpen = signal(false);
  workSessionAdjustTarget = signal<WorkSession | null>(null);
  workSessionAdjustStartedLocal = signal('');
  workSessionAdjustEndedLocal = signal('');
  workSessionAdjustNote = signal('');
  workSessionAdjustSaving = signal(false);
  workSessionAdjustError = signal<string | null>(null);
  /** `YYYY-MM` for monthly attendance Excel (calendar month, local). */
  attendanceExcelMonth = signal('');
  attendanceExcelExporting = signal(false);
  attendanceRegistroExporting = signal(false);
  attendanceExcelError = signal<string | null>(null);
  attendanceExcelStaffUsers = signal<User[]>([]);
  /** Empty = all tenant staff with data; non-empty = filter export to these user IDs. */
  attendanceExcelStaffFilterIds: number[] = [];
  /** Collapsible staff filter panel (replaces native multi-select). */
  attendanceExcelStaffPanelOpen = signal(false);
  attendanceExcelStaffSearch = signal('');
  closeoutTables = signal<CanvasTable[]>([]);
  closeoutOrders = signal<Order[]>([]);
  closeoutLoading = signal(false);
  closeoutError = signal<string | null>(null);
  activeCloseoutTables = computed(() =>
    this.closeoutTables().filter((table) => !!table.is_active || !!table.active_order_id),
  );
  clearableCloseoutTables = computed(() =>
    this.activeCloseoutTables().filter((table) => {
      const paymentState = String(table.payment_status || '').toLowerCase();
      const order = table.active_order_id
        ? this.closeoutOrders().find((candidate) => candidate.id === table.active_order_id)
        : null;
      return paymentState === 'paid' || (!!order && this.closeoutOrderPaid(order));
    }),
  );
  unpaidCloseoutOrders = computed(() =>
    this.closeoutOrders().filter((order) => this.closeoutOrderUnpaid(order)),
  );
  kitchenBacklogOrders = computed(() => {
    const activeStatuses = new Set(['pending', 'preparing', 'ready', 'partially_delivered']);
    return this.closeoutOrders().filter((order) =>
      activeStatuses.has(String(order.status || '').toLowerCase()),
    );
  });
  filteredAttendanceExcelStaffUsers = computed(() => {
    const q = this.attendanceExcelStaffSearch().trim().toLowerCase();
    const users = this.attendanceExcelStaffUsers();
    if (!q) return users;
    return users.filter((u) => {
      const n = (u.full_name || '').toLowerCase();
      const e = (u.email || '').toLowerCase();
      return n.includes(q) || e.includes(q);
    });
  });

  @ViewChild('attendanceStaffDropdownRoot') attendanceStaffDropdownRoot?: ElementRef<HTMLElement>;
  fromDate = signal('');
  toDate = signal('');
  readonly periods: ServicePeriod[] = ['All day', 'Lunch', 'Dinner', 'Custom'];
  readonly times = Array.from({ length: 96 }, (_, i) =>
    String(Math.floor(i / 4)).padStart(2, '0') + ':' + String(i % 4 * 15).padStart(2, '0'));
  readonly endTimes = [...this.times.slice(1), '24:00'];
  period = signal<ServicePeriod>('All day');
  fromTime = signal('10:30');
  toTime = signal('17:30');
  hours = computed<ReportHours | undefined>(() => {
    const start = this.report()?.lunch_start ?? '10:30';
    const end = this.report()?.lunch_end ?? '17:30';
    switch (this.period()) {
      case 'Lunch': return { from_time: start, to_time: end };
      case 'Dinner': return { from_time: end, to_time: start };
      case 'Custom': return { from_time: this.fromTime(), to_time: this.toTime() };
      default: return undefined;
    }
  });
  filterError = computed(() => {
    if (!this.fromDate() || !this.toDate()) return 'Select both dates.';
    if (this.fromDate() > this.toDate()) return 'End date must be on or after start date.';
    const hours = this.hours();
    if (hours && hours.from_time === hours.to_time) return 'Choose different times or select All day.';
    return '';
  });
  filtersChanged = computed(() => {
    const r = this.report();
    return !r || r.from_date !== this.fromDate() || r.to_date !== this.toDate() ||
      (r.from_time ?? undefined) !== this.hours()?.from_time ||
      (r.to_time ?? undefined) !== this.hours()?.to_time;
  });
  exportDisabled = computed(() => this.exporting() || this.loading() || !!this.error() || this.filtersChanged());

  clockLabel(value: string): string {
    if (value === '24:00') return 'Midnight (end)';
    const h = Number(value.slice(0, 2));
    return `${h % 12 || 12}:${value.slice(3)} ${h < 12 ? 'am' : 'pm'}`;
  }

  hoursLabel(from?: string | null, to?: string | null): string {
    if (!from || !to) return 'All day';
    return from > to
      ? `Before ${this.clockLabel(to)} or from ${this.clockLabel(from)}`
      : `${this.clockLabel(from)} – ${this.clockLabel(to)}`;
  }

  choosePeriod(period: ServicePeriod): void {
    this.period.set(period);
    if (period !== 'Custom') this.loadReport();
  }
  currency = signal('$');
  currencyCode = signal<string | null>(null);
  activeReportSection = signal('reports-summary');

  maxBarValue = computed(() => {
    const r = this.report();
    if (!r) return 1;
    const dailyMax = r.summary.daily.length
      ? Math.max(...r.summary.daily.map((d) => d.revenue_cents))
      : 0;
    const productMax = r.by_product.length
      ? Math.max(...r.by_product.map((p) => p.revenue_cents))
      : 0;
    return Math.max(1, dailyMax, productMax);
  });

  totalProductQuantity = computed(() => {
    const r = this.report();
    if (!r?.by_product?.length) return 0;
    return r.by_product.reduce((sum, p) => sum + p.quantity, 0);
  });

  totalCategoryQuantity = computed(() => {
    const r = this.report();
    if (!r?.by_category?.length) return 0;
    return r.by_category.reduce((sum, c) => sum + c.quantity, 0);
  });

  totalCollectedByPaymentMethod = computed(() => {
    const r = this.report();
    if (!r?.by_payment_method?.length) return r?.summary.total_collected_cents ?? 0;
    return r.by_payment_method.reduce((sum, row) => sum + (row.collected_cents ?? row.revenue_cents), 0);
  });

  /** Bumps when UI language changes so currency/date formatting refreshes. */
  private reportIntlRevision = signal(0);

  ngOnInit() {
    const today = this.startOfLocalDay(new Date());
    this.fromDate.set(this.fmtDate(today));
    this.toDate.set(this.fmtDate(today));
    this.loadTenantCurrency();
    this.loadReport(true);
    const now = new Date();
    this.attendanceExcelMonth.set(
      `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}`,
    );
    this.translate.onLangChange.subscribe(() => this.reportIntlRevision.update((n) => n + 1));
    if (typeof window !== 'undefined' && window.location.hash) {
      const id = window.location.hash.replace(/^#/, '');
      if (id) {
        this.activeReportSection.set(id);
        window.setTimeout(() => this.scrollReportSectionIntoView(id, false), 150);
      }
    }
    if (this.canViewAttendance()) {
      this.api.getUsers().subscribe({
        next: (users) => {
          const list = users
            .filter((u): u is User & { id: number } => u.id != null && Number.isFinite(u.id))
            .sort((a, b) =>
              (a.full_name || a.email || '').localeCompare(b.full_name || b.email || '', undefined, {
                sensitivity: 'base',
              }),
            );
          this.attendanceExcelStaffUsers.set(list);
        },
        error: () => {},
      });
    }
  }

  jumpToReportSection(id: string): void {
    if (typeof document === 'undefined') return;
    this.activeReportSection.set(id);
    this.scrollReportSectionIntoView(id, true);
  }

  private scrollReportSectionIntoView(id: string, updateHash: boolean): void {
    if (typeof document === 'undefined') return;
    const section = document.getElementById(id);
    if (!section) return;
    section.scrollIntoView({ behavior: 'smooth', block: 'start' });
    if (!section.hasAttribute('tabindex')) {
      section.setAttribute('tabindex', '-1');
    }
    window.setTimeout(() => section.focus({ preventScroll: true }), 250);
    if (updateHash && typeof window !== 'undefined') {
      const nextUrl = `${window.location.pathname}${window.location.search}#${id}`;
      if (window.history?.pushState) {
        window.history.pushState(null, '', nextUrl);
      } else {
        window.location.hash = id;
      }
    }
  }

  /** Local calendar date as `YYYY-MM-DD` (not UTC midnight from `toISOString`). */
  private fmtDate(d: Date): string {
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, '0');
    const day = String(d.getDate()).padStart(2, '0');
    return `${y}-${m}-${day}`;
  }

  private startOfLocalDay(d: Date): Date {
    return new Date(d.getFullYear(), d.getMonth(), d.getDate());
  }

  private addLocalDays(d: Date, delta: number): Date {
    return new Date(d.getFullYear(), d.getMonth(), d.getDate() + delta);
  }

  /** Monday (local) as first day of the ISO-style week containing `ref`. */
  private mondayOfWeekContaining(ref: Date): Date {
    const s = this.startOfLocalDay(ref);
    const dow = s.getDay();
    const delta = dow === 0 ? -6 : 1 - dow;
    return this.addLocalDays(s, delta);
  }

  private restaurantToday(): Date {
    const timeZone = this.report()?.timezone;
    if (!timeZone) return this.startOfLocalDay(new Date());
    const local = new Intl.DateTimeFormat('en-CA', {
      timeZone, year: 'numeric', month: '2-digit', day: '2-digit',
    }).formatToParts(new Date());
    const part = (name: string) => Number(local.find(p => p.type === name)?.value);
    return new Date(part('year'), part('month') - 1, part('day'));
  }

  applyDatePreset(preset: ReportsDatePreset): void {
    const today = this.restaurantToday();
    let from: Date;
    let to: Date;
    switch (preset) {
      case 'today':
        from = today;
        to = today;
        break;
      case 'last7':
        from = this.addLocalDays(today, -6);
        to = today;
        break;
      case 'thisWeek': {
        const mon = this.mondayOfWeekContaining(today);
        from = mon;
        to = this.addLocalDays(mon, 6);
        break;
      }
      case 'thisMonth':
        from = new Date(today.getFullYear(), today.getMonth(), 1);
        to = new Date(today.getFullYear(), today.getMonth() + 1, 0);
        break;
      case 'previousMonth': {
        const firstThisMonth = new Date(today.getFullYear(), today.getMonth(), 1);
        const lastPrev = this.addLocalDays(firstThisMonth, -1);
        from = new Date(lastPrev.getFullYear(), lastPrev.getMonth(), 1);
        to = lastPrev;
        break;
      }
      default:
        return;
    }
    this.fromDate.set(this.fmtDate(from));
    this.toDate.set(this.fmtDate(to));
    this.loadReport();
  }

  private loadTenantCurrency() {
    this.api.getTenantSettings().subscribe({
      next: (s) => {
        const code = s.currency_code || null;
        this.currencyCode.set(code);
        if (code) {
          this.currency.set(currencySymbolFromIsoCode(this.translate, code));
        } else {
          this.currency.set(s.currency || '$');
        }
      },
    });
  }

  loadReport(initial = false) {
    const from = this.fromDate();
    const to = this.toDate();
    if (this.filterError()) return;
    const hours = this.hours();
    this.loading.set(true);
    this.error.set(null);
    this.exportFeedback.set(null);
    this.api.getSalesReports(from, to, hours).subscribe({
      next: (data) => {
        if (hours && (data.from_time !== hours.from_time || data.to_time !== hours.to_time)) {
          this.report.set(null);
          this.error.set('Time filtering is unavailable on this server. Select All day or update the server.');
          this.loading.set(false);
          return;
        }
        this.report.set(data);
        // A staff device can be in a different calendar day from the restaurant.
        if (initial && this.fmtDate(this.restaurantToday()) !== from) {
          this.applyDatePreset('today');
          return;
        }
        this.loading.set(false);
        this.loadCloseoutSnapshot();
        this.loadWorkSessions();
      },
      error: (err) => {
        this.report.set(null);
        this.error.set(err?.message || 'Failed to load report');
        this.loading.set(false);
        this.loadCloseoutSnapshot();
        this.loadWorkSessions();
      },
    });
  }

  loadCloseoutSnapshot(): void {
    this.closeoutLoading.set(true);
    this.closeoutError.set(null);
    forkJoin({
      tables: this.api.getTablesWithStatus(),
      orders: this.api.getOrders(false),
    }).subscribe({
      next: ({ tables, orders }) => {
        this.closeoutTables.set(tables);
        this.closeoutOrders.set(orders);
        this.closeoutLoading.set(false);
      },
      error: () => {
        this.closeoutTables.set([]);
        this.closeoutOrders.set([]);
        this.closeoutLoading.set(false);
        this.closeoutError.set('Could not load the live table and bill closeout state. Refresh before cash-up.');
      },
    });
  }

  closeoutOrderPaid(order: Order): boolean {
    return !!order.paid_at || String(order.status || '').toLowerCase() === 'paid';
  }

  closeoutOrderUnpaid(order: Order): boolean {
    const status = String(order.status || '').toLowerCase();
    if (this.closeoutOrderPaid(order) || status.includes('cancel')) return false;
    return this.closeoutOrderBelongsToCurrentService(order);
  }

  closeoutOrderBelongsToCurrentService(order: Order): boolean {
    if (order.table_id == null) return true;
    if (order.is_current_table_session === true) return true;
    return !!order.table_is_active && order.table_active_order_id != null && order.table_active_order_id === order.id;
  }

  canViewAttendance(): boolean {
    return this.permissions.hasPermission(this.api.getCurrentUser(), 'report:read');
  }

  @HostListener('document:click', ['$event'])
  onAttendanceStaffDocumentClick(ev: MouseEvent): void {
    if (!this.attendanceExcelStaffPanelOpen()) return;
    const root = this.attendanceStaffDropdownRoot?.nativeElement;
    if (root && !root.contains(ev.target as Node)) {
      this.attendanceExcelStaffPanelOpen.set(false);
      this.attendanceExcelStaffSearch.set('');
    }
  }

  @HostListener('document:keydown', ['$event'])
  onAttendanceStaffDocumentKeydown(ev: KeyboardEvent): void {
    if (ev.key === 'Escape' && this.attendanceExcelStaffPanelOpen()) {
      this.attendanceExcelStaffPanelOpen.set(false);
      this.attendanceExcelStaffSearch.set('');
    }
  }

  toggleAttendanceStaffPanel(): void {
    const next = !this.attendanceExcelStaffPanelOpen();
    this.attendanceExcelStaffPanelOpen.set(next);
    if (!next) {
      this.attendanceExcelStaffSearch.set('');
    }
  }

  onAttendanceStaffTriggerKeydown(ev: KeyboardEvent): void {
    if (ev.key === 'Enter' || ev.key === ' ') {
      ev.preventDefault();
      this.toggleAttendanceStaffPanel();
    }
  }

  toggleAttendanceStaffFilter(id: number | undefined, ev?: Event): void {
    ev?.stopPropagation();
    if (id == null || !Number.isFinite(id)) return;
    const cur = [...this.attendanceExcelStaffFilterIds];
    const i = cur.indexOf(id);
    if (i >= 0) {
      cur.splice(i, 1);
    } else {
      cur.push(id);
    }
    cur.sort((a, b) => a - b);
    this.attendanceExcelStaffFilterIds = cur;
    this.attendanceExcelError.set(null);
  }

  isAttendanceStaffFilterSelected(id: number | undefined): boolean {
    if (id == null || !Number.isFinite(id)) return false;
    return this.attendanceExcelStaffFilterIds.includes(id);
  }

  attendanceExcelSingleStaffLabel(): string {
    const ids = this.attendanceExcelStaffFilterIds;
    if (ids.length !== 1) return '';
    const u = this.attendanceExcelStaffUsers().find((x) => x.id === ids[0]);
    return (u?.full_name || u?.email || String(ids[0])).trim();
  }

  downloadAttendanceExcel(): void {
    if (!this.canViewAttendance()) return;
    const ym = (this.attendanceExcelMonth() || '').trim();
    const m = /^(\d{4})-(\d{2})$/.exec(ym);
    if (!m) {
      this.attendanceExcelError.set(this.translate.instant('REPORTS.ATTENDANCE_EXCEL_INVALID_MONTH'));
      return;
    }
    const year = parseInt(m[1], 10);
    const month = parseInt(m[2], 10);
    this.attendanceExcelExporting.set(true);
    this.attendanceExcelError.set(null);
    const staffIds =
      this.attendanceExcelStaffFilterIds.length > 0 ? this.attendanceExcelStaffFilterIds : undefined;
    this.api.getReportsAttendanceExcel(year, month, staffIds).subscribe({
      next: (blob) => {
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = `attendance_${year}_${String(month).padStart(2, '0')}.xlsx`;
        document.body.appendChild(a);
        a.click();
        a.remove();
        window.setTimeout(() => URL.revokeObjectURL(url), 60_000);
        this.attendanceExcelExporting.set(false);
      },
      error: (err: HttpErrorResponse) => {
        this.attendanceExcelExporting.set(false);
        if (err.status === 404) {
          this.attendanceExcelError.set(this.translate.instant('REPORTS.ATTENDANCE_EXCEL_NO_DATA'));
          return;
        }
        const body = err.error;
        if (body instanceof Blob) {
          body
            .text()
            .then((text) => {
              try {
                const parsed = JSON.parse(text) as { detail?: unknown };
                const d = parsed?.detail;
                this.attendanceExcelError.set(
                  typeof d === 'string' && d.trim()
                    ? d
                    : this.translate.instant('REPORTS.ATTENDANCE_EXCEL_ERROR'),
                );
              } catch {
                this.attendanceExcelError.set(this.translate.instant('REPORTS.ATTENDANCE_EXCEL_ERROR'));
              }
            })
            .catch(() =>
              this.attendanceExcelError.set(this.translate.instant('REPORTS.ATTENDANCE_EXCEL_ERROR')),
            );
          return;
        }
        this.attendanceExcelError.set(
          this.apiErr.fromHttpError(err, 'REPORTS.ATTENDANCE_EXCEL_ERROR'),
        );
      },
    });
  }

  downloadAttendanceRegistroHorarioExcel(): void {
    if (!this.canViewAttendance()) return;
    const ym = (this.attendanceExcelMonth() || '').trim();
    const m = /^(\d{4})-(\d{2})$/.exec(ym);
    if (!m) {
      this.attendanceExcelError.set(this.translate.instant('REPORTS.ATTENDANCE_EXCEL_INVALID_MONTH'));
      return;
    }
    const year = parseInt(m[1], 10);
    const month = parseInt(m[2], 10);
    this.attendanceRegistroExporting.set(true);
    this.attendanceExcelError.set(null);
    const staffIds =
      this.attendanceExcelStaffFilterIds.length > 0 ? this.attendanceExcelStaffFilterIds : undefined;
    this.api.getReportsAttendanceRegistroHorarioExcel(year, month, staffIds).subscribe({
      next: (blob) => {
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = `registro_horario_${year}_${String(month).padStart(2, '0')}.xlsx`;
        document.body.appendChild(a);
        a.click();
        a.remove();
        window.setTimeout(() => URL.revokeObjectURL(url), 60_000);
        this.attendanceRegistroExporting.set(false);
      },
      error: (err: HttpErrorResponse) => {
        this.attendanceRegistroExporting.set(false);
        if (err.status === 404) {
          this.attendanceExcelError.set(this.translate.instant('REPORTS.ATTENDANCE_REGISTRO_HORARIO_NO_DATA'));
          return;
        }
        const body = err.error;
        if (body instanceof Blob) {
          body
            .text()
            .then((text) => {
              try {
                const parsed = JSON.parse(text) as { detail?: unknown };
                const d = parsed?.detail;
                this.attendanceExcelError.set(
                  typeof d === 'string' && d.trim()
                    ? d
                    : this.translate.instant('REPORTS.ATTENDANCE_REGISTRO_HORARIO_ERROR'),
                );
              } catch {
                this.attendanceExcelError.set(
                  this.translate.instant('REPORTS.ATTENDANCE_REGISTRO_HORARIO_ERROR'),
                );
              }
            })
            .catch(() =>
              this.attendanceExcelError.set(
                this.translate.instant('REPORTS.ATTENDANCE_REGISTRO_HORARIO_ERROR'),
              ),
            );
          return;
        }
        this.attendanceExcelError.set(
          this.apiErr.fromHttpError(err, 'REPORTS.ATTENDANCE_REGISTRO_HORARIO_ERROR'),
        );
      },
    });
  }

  loadWorkSessions(): void {
    if (!this.canViewAttendance()) {
      this.workSessions.set([]);
      this.workSessionsLive.set([]);
      this.attendancePaySummary.set([]);
      return;
    }
    const from = this.fromDate();
    const to = this.toDate();
    if (!from || !to) return;
    this.workSessionsLoading.set(true);
    this.workSessionsError.set(null);
    this.api.getReportWorkSessions(from, to).subscribe({
      next: (rows) => {
        this.workSessions.set(rows);
        this.workSessionsLoading.set(false);
      },
      error: () => {
        this.workSessions.set([]);
        this.workSessionsLoading.set(false);
        this.workSessionsError.set('Failed to load attendance');
      },
    });
    this.loadWorkSessionsLive();
    this.loadAttendancePaySummary();
  }

  loadAttendancePaySummary(): void {
    const from = this.fromDate();
    const to = this.toDate();
    if (!from || !to || !this.canViewAttendance()) return;
    this.attendancePaySummaryLoading.set(true);
    this.attendancePaySummaryError.set(null);
    this.api.getAttendancePaySummary(from, to).subscribe({
      next: (rows) => {
        this.attendancePaySummary.set(rows);
        this.attendancePaySummaryLoading.set(false);
      },
      error: (err: HttpErrorResponse) => {
        this.attendancePaySummary.set([]);
        this.attendancePaySummaryLoading.set(false);
        this.attendancePaySummaryError.set(
          this.apiErr.fromHttpError(err, 'Unable to load payroll summary.'),
        );
      },
    });
  }

  formatAttendanceMinutes(minutes: number): string {
    const safeMinutes = Math.max(0, Math.round(minutes || 0));
    const hours = Math.floor(safeMinutes / 60);
    const remainder = safeMinutes % 60;
    return `${hours}h ${String(remainder).padStart(2, '0')}m`;
  }

  attendancePhotoKey(row: WorkSession, proofType: 'clock_in' | 'clock_out'): string {
    return `${row.id}:${proofType}`;
  }

  openAttendancePhoto(row: WorkSession, proofType: 'clock_in' | 'clock_out'): void {
    const key = this.attendancePhotoKey(row, proofType);
    if (this.attendancePhotoLoadingKey()) return;
    const previewWindow = window.open('', '_blank', 'noopener,noreferrer');
    this.attendancePhotoLoadingKey.set(key);
    this.attendancePhotoError.set(null);
    this.api.getUserWorkSessionPhoto(row.user_id, row.id, proofType).subscribe({
      next: (blob) => {
        const url = URL.createObjectURL(blob);
        if (previewWindow) {
          previewWindow.location.href = url;
        } else {
          window.open(url, '_blank', 'noopener,noreferrer');
        }
        window.setTimeout(() => URL.revokeObjectURL(url), 60_000);
        this.attendancePhotoLoadingKey.set(null);
      },
      error: (err: HttpErrorResponse) => {
        previewWindow?.close();
        this.attendancePhotoLoadingKey.set(null);
        this.attendancePhotoError.set(
          this.apiErr.fromHttpError(err, 'Unable to open attendance photo.'),
        );
      },
    });
  }

  loadWorkSessionsLive(): void {
    if (!this.canViewAttendance()) {
      this.workSessionsLive.set([]);
      return;
    }
    this.workSessionsLiveLoading.set(true);
    this.workSessionsLiveError.set(null);
    this.api.getReportWorkSessionsLive().subscribe({
      next: (rows) => {
        this.workSessionsLive.set(rows);
        this.workSessionsLiveLoading.set(false);
      },
      error: () => {
        this.workSessionsLive.set([]);
        this.workSessionsLiveLoading.set(false);
        this.workSessionsLiveError.set('Failed to load live attendance');
      },
    });
  }

  formatWorkSessionDt(iso: string | null): string {
    if (!iso) return '—';
    const d = new Date(iso);
    return isNaN(d.getTime()) ? iso : d.toLocaleString();
  }

  formatWorkSessionDuration(row: WorkSession): string {
    if (!row.ended_at) {
      const om = row.open_duration_minutes;
      if (om != null && om >= 0) {
        const h = Math.floor(om / 60);
        const m = om % 60;
        if (h > 0) return `${h}h ${m}m`;
        return `${m}m`;
      }
      const sec = workSessionNetWorkSeconds(row);
      const mins = Math.max(0, Math.floor(sec / 60));
      const h = Math.floor(mins / 60);
      const m = mins % 60;
      if (h > 0) return `${h}h ${m}m`;
      return `${m}m`;
    }
    if (row.duration_minutes != null && row.duration_minutes >= 0) {
      const h = Math.floor(row.duration_minutes / 60);
      const m = row.duration_minutes % 60;
      if (h > 0) return `${h}h ${m}m`;
      return `${m}m`;
    }
    return '—';
  }

  liveAttendanceStatus(row: WorkSession): string {
    if (row.on_break) {
      return this.translate.instant('REPORTS.WORK_SESSIONS_STATUS_BREAK');
    }
    return this.translate.instant('REPORTS.WORK_SESSIONS_STATUS_WORKING');
  }

  openWorkSessionAdjust(row: WorkSession): void {
    if (!this.canViewAttendance()) return;
    this.workSessionAdjustTarget.set(row);
    this.workSessionAdjustStartedLocal.set(this.isoToDatetimeLocalValue(row.started_at));
    this.workSessionAdjustEndedLocal.set(row.ended_at ? this.isoToDatetimeLocalValue(row.ended_at) : '');
    this.workSessionAdjustNote.set('');
    this.workSessionAdjustError.set(null);
    this.workSessionAdjustOpen.set(true);
  }

  closeWorkSessionAdjust(): void {
    if (this.workSessionAdjustSaving()) return;
    this.workSessionAdjustOpen.set(false);
    this.workSessionAdjustTarget.set(null);
    this.workSessionAdjustError.set(null);
  }

  submitWorkSessionAdjust(): void {
    const row = this.workSessionAdjustTarget();
    if (!row) return;
    const startLocal = (this.workSessionAdjustStartedLocal() || '').trim();
    const endLocal = (this.workSessionAdjustEndedLocal() || '').trim();
    const startIso = this.datetimeLocalToUtcIso(startLocal);
    if (!startIso) {
      this.workSessionAdjustError.set(this.translate.instant('REPORTS.WORK_SESSION_ADJUST_INVALID_START'));
      return;
    }
    let endIso: string | null = null;
    if (endLocal) {
      endIso = this.datetimeLocalToUtcIso(endLocal);
      if (!endIso) {
        this.workSessionAdjustError.set(this.translate.instant('REPORTS.WORK_SESSION_ADJUST_INVALID_END'));
        return;
      }
      if (new Date(endIso).getTime() < new Date(startIso).getTime()) {
        this.workSessionAdjustError.set(this.translate.instant('REPORTS.WORK_SESSION_ADJUST_INVALID_RANGE'));
        return;
      }
    }
    const body: { note: string; started_at: string; ended_at?: string | null } = {
      note: (this.workSessionAdjustNote() || '').trim(),
      started_at: startIso,
    };
    if (endIso) {
      body.ended_at = endIso;
    }
    this.workSessionAdjustSaving.set(true);
    this.workSessionAdjustError.set(null);
    this.api.postReportWorkSessionAdjust(row.id, body).subscribe({
      next: () => {
        this.workSessionAdjustSaving.set(false);
        this.closeWorkSessionAdjust();
        this.loadWorkSessions();
      },
      error: (err: HttpErrorResponse) => {
        this.workSessionAdjustSaving.set(false);
        this.workSessionAdjustError.set(
          this.apiErr.fromHttpError(err, 'REPORTS.WORK_SESSION_ADJUST_ERROR'),
        );
      },
    });
  }

  /** `datetime-local` value in the user’s local timezone from an API ISO timestamp. */
  private isoToDatetimeLocalValue(iso: string): string {
    const d = new Date(iso);
    if (isNaN(d.getTime())) return '';
    const pad = (n: number) => String(n).padStart(2, '0');
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
  }

  /** Parse `datetime-local` as local civil time → UTC ISO for the API. */
  private datetimeLocalToUtcIso(localValue: string): string | null {
    const d = new Date(localValue);
    if (isNaN(d.getTime())) return null;
    return d.toISOString();
  }

  formatCurrency(cents: number): string {
    void this.reportIntlRevision();
    const code = this.currencyCode();
    const locale = intlLocaleFromTranslate(this.translate);
    if (code) {
      return new Intl.NumberFormat(locale, {
        style: 'currency',
        currency: code,
        currencyDisplay: 'symbol',
      }).format(cents / 100);
    }
    return `${this.currency()}${(cents / 100).toFixed(2)}`;
  }

  formatShortDate(iso: string): string {
    void this.reportIntlRevision();
    const d = new Date(iso.length === 10 ? iso + 'T00:00:00' : iso);
    return d.toLocaleDateString(intlLocaleFromTranslate(this.translate), {
      month: 'short',
      day: 'numeric',
    });
  }

  getReservationSourceLabel(source: string): string {
    if (source === 'public') return this.translate.instant('REPORTS.RESERVATIONS_SOURCE_PUBLIC');
    if (source === 'staff') return this.translate.instant('REPORTS.RESERVATIONS_SOURCE_STAFF');
    return source;
  }

  getReservationStatusLabel(status: string): string {
    const key = `RESERVATIONS.STATUS_${status.toUpperCase().replace(/-/g, '_')}`;
    const t = this.translate.instant(key);
    return t !== key ? t : status;
  }

  getQueueSourceLabel(source: string): string {
    switch ((source || '').trim().toLowerCase()) {
      case 'walk_in':
        return 'Walk-in';
      case 'phone':
        return 'Phone';
      case 'web_waitlist':
        return 'Web waitlist';
      case 'staff_manual':
        return 'Staff';
      default:
        return source ? source.replace(/_/g, ' ') : 'Unknown';
    }
  }

  getQueueStatusLabel(status: string): string {
    switch ((status || '').trim().toLowerCase()) {
      case 'waiting':
        return 'Waiting';
      case 'notified':
        return 'Notified';
      case 'seated':
        return 'Seated';
      case 'completed':
        return 'Completed';
      case 'converted_to_reservation':
        return 'Converted';
      case 'cancelled':
        return 'Cancelled';
      case 'no_show':
        return 'No-show';
      case 'expired':
        return 'Expired';
      default:
        return status ? status.replace(/_/g, ' ') : 'Unknown';
    }
  }

  formatMinutes(value: number | null | undefined): string {
    if (!Number.isFinite(value as number)) return '0 min';
    const rounded = Math.max(0, Math.round(Number(value)));
    return `${rounded} min`;
  }

  formatMoney(cents: number | null | undefined): string {
    const value = Number(cents || 0);
    const code = this.currencyCode();
    if (code) {
      return new Intl.NumberFormat(this.translate.currentLang || this.translate.defaultLang || 'en', {
        style: 'currency',
        currency: code,
        currencyDisplay: 'symbol',
      }).format(value / 100);
    }
    return `${this.currency()}${(value / 100).toFixed(2)}`;
  }

  queueDailyPeakCount(): number {
    const daily = this.report()?.queue?.daily ?? [];
    if (!daily.length) return 0;
    return Math.max(...daily.map((day) => day.count || 0), 0);
  }

  queueDailyBarWidth(count: number): string {
    const peak = this.queueDailyPeakCount();
    if (peak <= 0) return '0%';
    return `${Math.min(100, (Math.max(0, count) / peak) * 100)}%`;
  }

  queueDailySeatRate(day: { count: number; seated_count: number }): string {
    if (!day.count || day.count <= 0) return '0% seated';
    return `${Math.round((day.seated_count / day.count) * 100)}% seated`;
  }

  getPaymentMethodLabel(method: string): string {
    const normalized = (method || '').trim().toLowerCase();
    const keyMap: Record<string, string> = {
      hitpay: 'REPORTS.PAYMENT_METHOD_HITPAY',
      terminal: 'REPORTS.PAYMENT_METHOD_TERMINAL',
      cash: 'REPORTS.PAYMENT_METHOD_CASH',
      other: 'REPORTS.PAYMENT_METHOD_OTHER',
    };
    const key = keyMap[normalized];
    if (key) {
      const translated = this.translate.instant(key);
      if (translated !== key) return translated;
    }
    switch (normalized) {
      case 'hitpay':
        return 'HitPay';
      case 'terminal':
        return 'Terminal';
      case 'cash':
        return 'Cash';
      default:
        return normalized ? normalized.replace(/_/g, ' ') : 'Other';
    }
  }

  paymentMethodShareWidth(collectedCents: number): string {
    const total = this.totalCollectedByPaymentMethod();
    if (total <= 0) return '0%';
    return `${Math.min(100, (collectedCents / total) * 100)}%`;
  }

  /** Backend keys rows by (product_id, product_name); tracking by id alone duplicates NG0955. */
  trackByProductRow(p: SalesReport['by_product'][number]): string {
    return `${p.product_id}\u0000${p.product_name}`;
  }

  barWidth(cents: number): string {
    const max = this.maxBarValue();
    if (max <= 0) return '0%';
    return `${Math.min(100, (cents / max) * 100)}%`;
  }

  /** SVG chart dimensions (content area; padding for labels). */
  readonly chartPad = { left: 44, right: 12, top: 12, bottom: 28 };
  readonly chartWidth = 520;
  readonly chartHeight = 200;

  /** Revenue-over-time: polyline points for SVG (x,y from daily data). */
  revenueChartPoints(): string {
    const r = this.report();
    if (!r?.summary.daily?.length) return '';
    const daily = r.summary.daily;
    const maxRev = Math.max(1, ...daily.map((d) => d.revenue_cents));
    const w = this.chartWidth - this.chartPad.left - this.chartPad.right;
    const h = this.chartHeight - this.chartPad.top - this.chartPad.bottom;
    const points = daily.map((d, i) => {
      const x = this.chartPad.left + (i / (daily.length - 1 || 1)) * w;
      const y = this.chartPad.top + h - (d.revenue_cents / maxRev) * h;
      return `${x},${y}`;
    });
    return points.join(' ');
  }

  /** Revenue-over-time: area path (fill under the line). */
  revenueChartAreaPath(): string {
    const r = this.report();
    if (!r?.summary.daily?.length) return '';
    const daily = r.summary.daily;
    const maxRev = Math.max(1, ...daily.map((d) => d.revenue_cents));
    const w = this.chartWidth - this.chartPad.left - this.chartPad.right;
    const h = this.chartHeight - this.chartPad.top - this.chartPad.bottom;
    const baseY = this.chartPad.top + h;
    const firstX = this.chartPad.left;
    const lastX = this.chartPad.left + w;
    const points = daily.map((d, i) => {
      const x = this.chartPad.left + (i / (daily.length - 1 || 1)) * w;
      const y = this.chartPad.top + h - (d.revenue_cents / maxRev) * h;
      return `${x},${y}`;
    });
    return `M ${firstX},${baseY} L ${points.join(' L ')} L ${lastX},${baseY} Z`;
  }

  /** Y-axis ticks for revenue chart (0, ~50%, 100% of max). */
  revenueChartYLabels(): { value: number; y: number }[] {
    const r = this.report();
    if (!r?.summary.daily?.length) return [];
    const maxRev = Math.max(1, ...r.summary.daily.map((d) => d.revenue_cents));
    const h = this.chartHeight - this.chartPad.top - this.chartPad.bottom;
    return [
      { value: maxRev, y: this.chartPad.top },
      { value: Math.round(maxRev / 2), y: this.chartPad.top + h / 2 },
      { value: 0, y: this.chartPad.top + h },
    ];
  }

  /** X-axis date labels (first, middle, last) for revenue chart. */
  revenueChartXLabels(): { date: string; x: number }[] {
    const r = this.report();
    if (!r?.summary.daily?.length) return [];
    const daily = r.summary.daily;
    const w = this.chartWidth - this.chartPad.left - this.chartPad.right;
    const indices = daily.length === 1 ? [0] : [0, Math.floor((daily.length - 1) / 2), daily.length - 1];
    return indices.map((i) => ({
      date: this.formatShortDate(daily[i].date),
      x: this.chartPad.left + (i / (daily.length - 1 || 1)) * w,
    }));
  }

  /** Format value as percentage of total (e.g. "12.3%" or "0%"). */
  formatPct(value: number, total: number): string {
    if (total <= 0) return '0%';
    const pct = (value / total) * 100;
    return pct >= 100 ? '100%' : pct <= 0 ? '0%' : `${pct.toFixed(1)}%`;
  }

  exportCSV() {
    this.export('csv', 'summary');
  }

  exportPaymentCSV() {
    this.export('csv', 'payment');
  }

  exportExcel() {
    if (this.exportDisabled()) return;
    this.exporting.set(true);
    this.exportFeedback.set(null);
    const from = this.fromDate();
    const to = this.toDate();
    const file = `pos2-sales-${from}-${to}${this.exportHoursSuffix()}.xlsx`;
    this.api.getReportsExport(from, to, 'xlsx', 'summary', this.languageService.getLanguage(), this.hours()).subscribe({
      next: (blob) => {
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = file;
        document.body.appendChild(a);
        a.click();
        a.remove();
        window.setTimeout(() => URL.revokeObjectURL(url), 60_000);
        this.exporting.set(false);
        this.exportFeedback.set({
          type: 'success',
          message: `Excel export started: ${file}`,
        });
      },
      error: (err) => {
        this.exporting.set(false);
        this.exportFeedback.set({
          type: 'error',
          message: this.apiErr.fromHttpError(err, 'Excel export failed. Please try again.'),
        });
      },
    });
  }

  private exportHoursSuffix(): string {
    const hours = this.hours();
    return hours ? `-${hours.from_time}-${hours.to_time}`.replaceAll(':', '') : '';
  }

  private export(format: 'csv' | 'xlsx', report: string) {
    if (this.exportDisabled()) return;
    if (format === 'xlsx') {
      this.exportExcel();
      return;
    }
    this.exporting.set(true);
    this.exportFeedback.set(null);
    const from = this.fromDate();
    const to = this.toDate();
    const file = `pos2-sales-${report}-${from}-${to}${this.exportHoursSuffix()}.csv`;
    this.api.getReportsExport(from, to, 'csv', report, this.languageService.getLanguage(), this.hours()).subscribe({
      next: (blob) => {
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = file;
        document.body.appendChild(a);
        a.click();
        a.remove();
        window.setTimeout(() => URL.revokeObjectURL(url), 60_000);
        this.exporting.set(false);
        this.exportFeedback.set({
          type: 'success',
          message: `CSV export started: ${file}`,
        });
      },
      error: (err) => {
        this.exporting.set(false);
        this.exportFeedback.set({
          type: 'error',
          message: this.apiErr.fromHttpError(err, 'CSV export failed. Please try again.'),
        });
      },
    });
  }
}
