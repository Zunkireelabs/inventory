import type { PanelType } from '@lib/types/Panel';

/**
 * Stationery: which InvenTree panels (left-menu tabs / index tabs) are shown.
 *
 * Panels not listed for a page are HIDDEN, not removed: the code is untouched,
 * and they are still reachable by URL (this is not a permission control).
 * To bring a panel back, add its name to the page's list. To switch all
 * hiding off, set STATIONERY_HIDING_ENABLED to false.
 *
 * Page files only call filterPanels(page, panels) (or isPanelHidden).
 */
export const STATIONERY_HIDING_ENABLED = true;

export const STATIONERY_VISIBLE_PANELS: Record<string, string[]> = {
  // Product (part) detail page
  part: ['details', 'stock', 'pricing', 'attachments', 'notes'],
  // Company page, used for customers (and suppliers)
  company: ['details', 'receivables', 'contacts', 'addresses'],
  // Stock location page
  location: [
    'details',
    'sublocations',
    'stock-items',
    'transfer-stock',
    'transfer-orders'
  ],
  // Stock item page
  stockitem: ['details', 'tracking'],
  // Purchasing index. The first visible panel is the one the page opens on:
  // New Purchase is first in the page's panel list.
  purchasing: ['new-purchase', 'purchase-history', 'suppliers'],
  // Sales index (Customers first, then Receivables)
  sales: ['customers', 'receivables']
};

export function isPanelHidden(page: string, name: string): boolean {
  if (!STATIONERY_HIDING_ENABLED) return false;
  const visible = STATIONERY_VISIBLE_PANELS[page];
  return !!visible && !visible.includes(name);
}

/** Mark every panel not allowed for this page as hidden. */
export function filterPanels<T extends Pick<PanelType, 'name' | 'hidden'>>(
  page: string,
  panels: T[]
): T[] {
  return panels.map((panel) =>
    isPanelHidden(page, panel.name) ? { ...panel, hidden: true } : panel
  );
}

/**
 * Add/Edit Product form: only these fields are shown. New products are always
 * saleable and purchaseable (sent as hidden defaults), never trackable/BOM etc.
 */
export const STATIONERY_PART_FORM_FIELDS = [
  'name',
  'category',
  'units',
  'description',
  'active',
  'duplicate'
];

export function filterPartFormFields(fields: Record<string, any>, create: boolean) {
  if (!STATIONERY_HIDING_ENABLED) return fields;
  const out: Record<string, any> = {};
  for (const key of STATIONERY_PART_FORM_FIELDS) {
    if (fields[key] !== undefined) out[key] = fields[key];
  }
  if (create) {
    out.salable = { value: true, hidden: true };
    out.purchaseable = { value: true, hidden: true };
  }
  return out;
}

/** Stock Items table: columns forced hidden, and the "order parts" cart button. */
export const STATIONERY_HIDDEN_STOCK_COLUMNS = [
  'part_detail.IPN',
  'batch',
  'status',
  'stock_value',
  'creation_date',
  'updated',
  'stocktake_date'
];

export function isStockColumnHidden(accessor: string): boolean {
  return (
    STATIONERY_HIDING_ENABLED &&
    STATIONERY_HIDDEN_STOCK_COLUMNS.includes(accessor)
  );
}

export const STATIONERY_HIDE_STOCK_ORDER_BUTTON = STATIONERY_HIDING_ENABLED;

/**
 * Product Details: only these fields are shown (allow-list). Everything else
 * (locked, template, assembly, component, testable, trackable, virtual,
 * purchaseable, subscribed, IPN, revision, keywords, link, ...) is hidden.
 */
export const STATIONERY_VISIBLE_PART_FIELDS = [
  'name',
  'description',
  'category',
  'units',
  'total_in_stock',
  'unallocated_stock',
  'active',
  'salable',
  'creation_date'
];

export function filterPartDetailFields<T extends { name?: string }>(
  fields: T[]
): T[] {
  if (!STATIONERY_HIDING_ENABLED) return fields;
  return fields.filter(
    (f) => !f.name || STATIONERY_VISIBLE_PART_FIELDS.includes(f.name)
  );
}

/**
 * Product Pricing tab: the sale and internal price-break tables are read-only
 * (no add / edit / delete). The shop's selling price is the quantity-1 break,
 * managed by the Selling units card and purchase entry; extra quantity breaks
 * have no effect in New Sale, and deleting the quantity-1 break would wipe a
 * product's price. The tables and chart stay visible.
 */
export const STATIONERY_PRICE_BREAKS_READ_ONLY = STATIONERY_HIDING_ENABLED;
