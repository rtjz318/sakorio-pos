import { Component, DestroyRef, inject, OnInit, signal } from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { catchError, exhaustMap, filter, of, take, throwError, timeout, timer } from 'rxjs';
import { ActivatedRoute, RouterLink } from '@angular/router';
import { ApiService } from '../services/api.service';
import { TranslateModule } from '@ngx-translate/core';

@Component({
  selector: 'app-payment-success',
  standalone: true,
  imports: [RouterLink, TranslateModule],
  template: `
    <div class="payment-success-page">
      @if (loading()) {
        <p role="status">{{ 'HITPAY_REVIEW.CONFIRMING' | translate }}</p>
        @if (delayed()) {
          <p>#{{ orderNumber }} · {{ 'HITPAY_REVIEW.DELAYED' | translate }}</p>
        }
      } @else if (reviewOrder()) {
        <h1>HitPay · #{{ reviewOrder() }}</h1>
        <p role="alert">{{ 'HITPAY_REVIEW.RETURN' | translate }}</p>
        <a [routerLink]="['/menu', tableToken()]" [queryParams]="menuQuery()">{{ 'MENU.BACK_TO_MENU' | translate }}</a>
      } @else if (error()) {
        <p class="error">{{ errorMessage() }}</p>
        <a [routerLink]="['/menu', tableToken()]" [queryParams]="menuQuery()">{{ 'COMMON.BACK' | translate }}</a>
      } @else if (paymentState() === 'cancelled') {
        <h1>Payment not completed</h1>
        <p>Your HitPay checkout was cancelled or left unpaid. Your order is still open.</p>
        <a [routerLink]="['/menu', tableToken()]" [queryParams]="menuQuery()" class="btn btn-primary">Back to payment options</a>
      } @else if (paymentState() === 'failed') {
        <h1>Payment needs attention</h1>
        <p>HitPay returned an unsuccessful payment status. Please retry or ask staff for help.</p>
        <a [routerLink]="['/menu', tableToken()]" [queryParams]="menuQuery()" class="btn btn-primary">Back to payment options</a>
      } @else {
        <h1>{{ 'PAYMENTS.SUCCESS_TITLE' | translate }}</h1>
        <p>{{ 'PAYMENTS.SUCCESS_MESSAGE' | translate }}</p>
        <a [routerLink]="['/menu', tableToken()]" [queryParams]="menuQuery()" class="btn btn-primary">{{ 'MENU.BACK_TO_MENU' | translate }}</a>
      }
    </div>
  `,
  styles: [
    `
      .payment-success-page {
        min-height: 60vh;
        display: flex;
        flex-direction: column;
        align-items: center;
        justify-content: center;
        padding: 1.5rem;
        text-align: center;
      }
      .payment-success-page h1 { margin-bottom: 0.5rem; }
      .payment-success-page p { margin-bottom: 1rem; }
      .payment-success-page .error { color: var(--color-error, #c00); }
      .payment-success-page a { margin-top: 0.5rem; }
    `,
  ],
})
export class PaymentSuccessComponent implements OnInit {
  private route = inject(ActivatedRoute);
  private api = inject(ApiService);
  private destroyRef = inject(DestroyRef);
  orderNumber = 0;
  delayed = signal(false);

  loading = signal(true);
  error = signal(false);
  reviewOrder = signal<number | null>(null);
  errorMessage = signal('');
  tableToken = signal('');
  menuQuery = signal<{ qr_access?: string; staff_access?: string }>({});
  paymentState = signal<'success' | 'cancelled' | 'failed'>('success');

  ngOnInit() {
    const token = this.route.snapshot.paramMap.get('token');
    const orderId = this.route.snapshot.queryParamMap.get('order_id');
    if (!token || !orderId) {
      this.error.set(true);
      this.errorMessage.set('Missing table or order.');
      this.loading.set(false);
      return;
    }
    this.tableToken.set(token);
    try {
      const stored = typeof window === 'undefined' ? null : sessionStorage.getItem(`hitpay-return:${token}`);
      if (stored) {
        const access = JSON.parse(stored);
        this.menuQuery.set({
          qr_access: typeof access.qr_access === 'string' ? access.qr_access : undefined,
          staff_access: typeof access.staff_access === 'string' ? access.staff_access : undefined,
        });
      }
    } catch { /* The printed QR can reopen the menu if browser storage is unavailable. */ }
    const returnStatus = (this.route.snapshot.queryParamMap.get('status') || '').trim().toLowerCase();
    const successfulStatuses = new Set(['', 'completed', 'complete', 'success', 'succeeded', 'paid', 'pending', 'processing']);
    if (!successfulStatuses.has(returnStatus)) {
      const cancelledStatuses = new Set(['cancelled', 'canceled', 'cancel', 'abandoned']);
      this.paymentState.set(cancelledStatuses.has(returnStatus) ? 'cancelled' : 'failed');
      this.loading.set(false);
      return;
    }
    const orderIdNum = parseInt(orderId!, 10);
    if (Number.isNaN(orderIdNum)) {
      this.error.set(true);
      this.errorMessage.set('Invalid order.');
      this.loading.set(false);
      return;
    }
    const checkout = this.route.snapshot.queryParamMap.get('checkout');
    this.orderNumber = orderIdNum;
    const temporary = (err: any) => err.status === 0 || err.status === 429 || err.status >= 500 || err.name === 'TimeoutError';
    // Submit a confirmation once. Subsequent reads never create a link or call HitPay.
    this.api.confirmHitPayPayment(orderIdNum, token, checkout).pipe(
      timeout(12000),
      catchError(err => {
        if (!checkout || !(temporary(err) || err.error?.detail?.code === 'HITPAY_PENDING'
            || err.error?.detail === 'HitPay has not confirmed payment. No kitchen ticket has been released.')) {
          return throwError(() => err);
        }
        return timer(1000, 1000).pipe(
          take(1200),
          exhaustMap(() => this.api.hitPayStatus(orderIdNum, token, checkout).pipe(
            timeout(5000),
            catchError(error => temporary(error) ? of(null) : throwError(() => error)),
          )),
          filter(result => result?.status === 'paid' && result.order_id === orderIdNum),
          take(1),
        );
      }),
      takeUntilDestroyed(this.destroyRef),
    ).subscribe({
      next: result => {
        if (result?.status !== 'paid' || result.order_id !== orderIdNum) {
          this.error.set(true);
          this.errorMessage.set('Please check with staff before paying again.');
        }
        this.loading.set(false);
      },
      complete: () => {
        if (this.loading() && !this.destroyRef.destroyed) {
          this.error.set(true);
          this.errorMessage.set('Please check with staff before paying again.');
          this.loading.set(false);
        }
      },
      error: (err) => {
        this.error.set(true);
        const detail = err.error?.detail;
        if (detail?.code === 'HITPAY_CAPTURED_FOR_REVIEW') this.reviewOrder.set(orderIdNum);
        this.errorMessage.set(typeof detail === 'string' ? detail : detail?.message || 'Payment confirmation failed.');
        this.loading.set(false);
      },
    });
    timer(15000).pipe(takeUntilDestroyed(this.destroyRef)).subscribe(() => this.delayed.set(true));
  }
}
