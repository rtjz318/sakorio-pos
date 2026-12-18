import type { PublicTenantMenuCategory, PublicTenantMenuProduct } from '../services/api.service';

type MenuItem = {
  category?: string | null;
  name: string;
  regular_price_cents?: number;
  regularPriceCents?: number;
};

function isDrink(item: MenuItem): boolean {
  return item.category?.trim().toLowerCase() === 'drinks';
}

/** Sort only Morinaga's drink slots, leaving food in its original order even in All. */
export function cheapestDrinksFirst<T extends MenuItem>(
  tenantId: number | undefined,
  items: T[],
  displayedCents: (item: T) => number,
): T[] {
  if (tenantId !== 3) return items;
  const drinks = items.filter(isDrink);
  if (drinks.length < 2) return items;
  // Lunch can make several different crossed-out prices equal. Keep those ascending too.
  const regular = (item: T) => item.regular_price_cents ?? item.regularPriceCents ?? displayedCents(item);
  drinks.sort((a, b) =>
    displayedCents(a) - displayedCents(b) || regular(a) - regular(b) || a.name.localeCompare(b.name));
  let next = 0;
  return items.map(item => isDrink(item) ? drinks[next++] : item);
}

/** The browse menu splits Drinks by type. Give it the same single list as QR ordering. */
export function publicMenuSections(tenantId: number, sections: PublicTenantMenuCategory[]) {
  if (tenantId !== 3) return sections;
  const drinks: PublicTenantMenuProduct[] = [];
  const drinkSection = { id: 'drinks', name: 'Drinks', products: drinks };
  const result: PublicTenantMenuCategory[] = [];
  for (const section of sections) {
    const beverages = section.products.filter(isDrink);
    if (!beverages.length) {
      result.push(section);
      continue;
    }
    if (!drinks.length) result.push(drinkSection);
    drinks.push(...beverages);
    const food = section.products.filter(item => !isDrink(item));
    if (food.length) result.push({ ...section, products: food });
  }
  drinkSection.products = cheapestDrinksFirst(tenantId, drinks, item => item.price_cents);
  return result;
}
