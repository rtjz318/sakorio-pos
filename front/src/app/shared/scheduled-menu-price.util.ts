import type { ScheduledMenuPrice } from '../services/api.service';

export function withEffectiveMenuPrice<T extends ScheduledMenuPrice & { price_cents: number }>(product: T): T {
  return product.effective_price_cents == null
    ? product
    : { ...product, price_cents: product.effective_price_cents };
}

export function isMenuPriceChanged(err: unknown): boolean {
  const response = err as { status?: number; error?: { detail?: { code?: string } } } | null;
  return response?.status === 409 && response.error?.detail?.code === 'MENU_PRICE_CHANGED';
}

/** Ask the server again at its next boundary; never price from the device clock. */
export class MenuPriceBoundaryRefresh {
  private timer: ReturnType<typeof setTimeout> | undefined;
  private destroyed = false;

  schedule(products: readonly ScheduledMenuPrice[], refresh: () => void): void {
    this.cancel();
    if (this.destroyed) return;
    const delays = products.map((p) => p.price_refresh_after_ms).filter(
      (ms): ms is number => ms != null && Number.isFinite(ms) && ms > 0,
    );
    if (delays.length) this.timer = setTimeout(refresh, Math.min(...delays) + 250);
  }

  cancel(): void {
    clearTimeout(this.timer);
    this.timer = undefined;
  }

  destroy(): void {
    this.cancel();
    this.destroyed = true;
  }
}
