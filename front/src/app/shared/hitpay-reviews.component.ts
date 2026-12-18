import { Component, input } from '@angular/core';
import { CurrencyPipe } from '@angular/common';
import { TranslatePipe } from '@ngx-translate/core';
import { HitPayReview } from '../services/api.service';

@Component({
  selector: 'app-hitpay-reviews',
  standalone: true,
  imports: [CurrencyPipe, TranslatePipe],
  template: `
    @if (reviews().length) {
      <section role="status" data-testid="hitpay-reviews">
        <strong>{{ 'HITPAY_REVIEW.TITLE' | translate }} ({{ reviews().length }})</strong>
        <p>{{ 'HITPAY_REVIEW.GUIDANCE' | translate }}</p>
        @for (row of reviews(); track row.reference) {
          <article>
            <div>
              <b>{{ row.table_name }} · #{{ row.order_id }}</b>
              <small>{{ (row.time_is_verification ? 'HITPAY_REVIEW.VERIFIED' : 'PAYMENTS.PAID') | translate }} · {{ row.local_time }}</small>
              <small>{{ row.reference }}</small>
            </div>
            <b>{{ row.amount_cents / 100 | currency:row.currency:'code':'1.2-2' }}</b>
          </article>
        }
      </section>
    }
  `,
  styles: [`
    :host { display: contents; }
    section { margin: 0 0 1rem; background: #fffbeb; color: #713f12; border: 1px solid #e4ad47;
              border-radius: 1rem; padding: 1rem; line-height: 1.45; }
    p { margin: .25rem 0 .65rem; font-size: .93rem; }
    article { display: flex; justify-content: space-between; align-items: baseline;
              gap: .75rem; border-top: 1px solid #edd498; padding: .65rem 0 .15rem; }
    article > b { white-space: nowrap; font-variant-numeric: tabular-nums; }
    small { display: block; overflow-wrap: anywhere; }
  `],
})
export class HitPayReviewsComponent {
  readonly reviews = input.required<HitPayReview[]>();
}
