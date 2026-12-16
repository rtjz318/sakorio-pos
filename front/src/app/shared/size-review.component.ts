import { Component, input, output } from '@angular/core';
import { ProductQuestion } from '../services/api.service';
import { questionChoiceOptions, questionOptionPriceCents } from './product-customization-price.util';

@Component({
  selector: 'app-size-review',
  standalone: true,
  template: `
    <strong role="status">Menu changed. Choose a noodle size:</strong>
    <div>
      @for (option of choices(question()); track option) {
        <button type="button" (click)="selectSize.emit(option)">
          {{ option }}
          @if (price(question(), option); as cents) { +S&#36;{{ (cents / 100).toFixed(2) }} }
        </button>
      }
    </div>
  `,
  styles: [`
    :host { display: block; margin-block: .4rem; font-size: .85rem; }
    div { display: flex; flex-wrap: wrap; gap: .35rem; margin-top: .25rem; }
    button { background: #fff3e3; color: #733200; border: 1px solid #de9b53;
      padding: .45rem .6rem; min-height: 44px; border-radius: .55rem; cursor: pointer; }
  `],
})
export class SizeReviewComponent {
  question = input.required<ProductQuestion>();
  selectSize = output<string>();
  choices = questionChoiceOptions;
  price = questionOptionPriceCents;
}
