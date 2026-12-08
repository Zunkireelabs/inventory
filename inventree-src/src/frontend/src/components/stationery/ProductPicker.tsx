import { t } from '@lingui/core/macro';
import { Select, Text } from '@mantine/core';
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import { useEffect, useState } from 'react';

import { api } from '../../App';

type StockItemOption = {
  value: string;
  label: string;
  quantity: number;
  partName: string;
  partId: number | null;
  costPerBaseUnit: number | null;
  baseUnit: string;
};

/**
 * Stock-item typeahead for the New Sale form — shows current stock level
 * inline in the dropdown so staff see availability before submitting, not
 * after a rejected request. Debounced search against the existing
 * /api/stock/ endpoint (no new API).
 */
export function ProductPicker({
  value,
  onChange
}: Readonly<{
  value: number | null;
  onChange: (
    stockItemId: number | null,
    stockQuantity: number | null,
    partName: string | null,
    partId: number | null,
    costPerBaseUnit: number | null,
    baseUnit: string
  ) => void;
}>) {
  const [search, setSearch] = useState('');
  const [debounced, setDebounced] = useState('');

  useEffect(() => {
    const handle = setTimeout(() => setDebounced(search), 300);
    return () => clearTimeout(handle);
  }, [search]);

  const query = useQuery({
    queryKey: ['stationery-stock-picker', debounced],
    queryFn: async () => {
      const response = await api.get('/api/stock/', {
        params: { search: debounced || undefined, part_detail: true, limit: 20 }
      });
      const items = response.data.results ?? response.data;
      return items.map((item: any) => {
        const partName = item.part_detail?.name ?? t`Unknown`;
        return {
          value: String(item.pk),
          label: `${partName} — ${item.quantity} in stock`,
          quantity: item.quantity,
          partName,
          partId: item.part_detail?.pk ?? item.part ?? null,
          baseUnit: item.part_detail?.units || t`pcs`,
          costPerBaseUnit:
            item.purchase_price === null || item.purchase_price === undefined
              ? null
              : Number(item.purchase_price)
        };
      }) as StockItemOption[];
    },
    // See CustomerPicker for why this is needed — avoids the options list
    // (and modal) flashing empty between debounced keystrokes.
    placeholderData: keepPreviousData
  });

  const options = query.data ?? [];

  return (
    <Select
      label={t`Product`}
      placeholder={t`Search for a product...`}
      autoComplete='off'
      searchable
      searchValue={search}
      onSearchChange={setSearch}
      data={options.map((o) => ({ value: o.value, label: o.label }))}
      value={value ? String(value) : null}
      onChange={(val) => {
        const selected = options.find((o) => o.value === val);
        onChange(
          val ? Number(val) : null,
          selected?.quantity ?? null,
          selected?.partName ?? null,
          selected?.partId ?? null,
          selected?.costPerBaseUnit ?? null,
          selected?.baseUnit ?? t`pcs`
        );
      }}
      nothingFoundMessage={
        query.isFetching ? t`Searching...` : t`No products found`
      }
      required
    />
  );
}

type SaleProductOption = {
  value: string;
  label: string;
  quantity: number;
  partName: string;
  partId: number;
  costPerBaseUnit: number | null;
  baseUnit: string;
};

/**
 * Product typeahead for the New Sale form: one line per product with the
 * total in stock across all locations (the server picks which stock a sale
 * takes: the default sale location first, then the rest). The small text
 * under the name shows where the stock is, e.g. "Shop 20, Warehouse 50".
 */
export function SaleProductPicker({
  value,
  onChange
}: Readonly<{
  value: number | null;
  onChange: (
    partId: number | null,
    totalQuantity: number | null,
    partName: string | null,
    costPerBaseUnit: number | null,
    baseUnit: string
  ) => void;
}>) {
  const [search, setSearch] = useState('');
  const [debounced, setDebounced] = useState('');
  // Once a product is picked the box shows its label ("Pen — 70 in stock");
  // that text is not a search, so re-opening the list must show all products.
  const [pickedLabel, setPickedLabel] = useState<string | null>(null);

  useEffect(() => {
    const handle = setTimeout(() => setDebounced(search), 300);
    return () => clearTimeout(handle);
  }, [search]);

  const query = useQuery({
    queryKey: ['stationery-sale-products', debounced === pickedLabel ? '' : debounced],
    queryFn: async () => {
      const response = await api.get('/plugin/stationerysales/sale-products/', {
        params: {
          search: debounced && debounced !== pickedLabel ? debounced : undefined,
          limit: 20
        }
      });
      return response.data.map((row: any) => {
        const partName: string = row.name;
        const total = Number(row.total_quantity);
        const where = row.breakdown
          .map((b: any) => `${b.location} ${Number(b.quantity)}`)
          .join(', ');
        return {
          value: String(row.part_id),
          label:
            row.breakdown.length > 1
              ? `${t`${partName} — ${total} in stock`} (${where})`
              : t`${partName} — ${total} in stock`,
          quantity: total,
          partName,
          partId: row.part_id,
          baseUnit: row.units || t`pcs`,
          costPerBaseUnit:
            row.cost_per_piece === null || row.cost_per_piece === undefined
              ? null
              : Number(row.cost_per_piece)
        };
      }) as SaleProductOption[];
    },
    placeholderData: keepPreviousData
  });

  const options = query.data ?? [];

  return (
    <Select
      label={t`Product`}
      placeholder={t`Search for a product...`}
      autoComplete='off'
      searchable
      searchValue={search}
      onSearchChange={setSearch}
      data={options.map((o) => ({ value: o.value, label: o.label }))}
      value={value ? String(value) : null}
      onChange={(val) => {
        const selected = options.find((o) => o.value === val);
        setPickedLabel(selected?.label ?? null);
        onChange(
          val ? Number(val) : null,
          selected?.quantity ?? null,
          selected?.partName ?? null,
          selected?.costPerBaseUnit ?? null,
          selected?.baseUnit ?? t`pcs`
        );
      }}
      nothingFoundMessage={
        query.isFetching ? t`Searching...` : t`No products found`
      }
      required
    />
  );
}

export function StockAvailabilityHint({
  quantity,
  baseUnit = 'pcs',
  unitName,
  unitFactor = 1,
  requested
}: Readonly<{
  quantity: number | null;
  baseUnit?: string;
  unitName?: string | null;
  unitFactor?: number;
  // quantity the cashier typed, in the chosen unit
  requested?: number | '';
}>) {
  if (quantity === null) return null;
  const inUnits = unitFactor > 1 ? Math.floor(quantity / unitFactor) : null;
  const rest = unitFactor > 1 ? quantity - (inUnits ?? 0) * unitFactor : 0;
  const tooMany =
    typeof requested === 'number' && requested * unitFactor > quantity;

  let text = quantity > 0 ? t`${quantity} ${baseUnit} in stock` : t`Out of stock`;
  if (quantity > 0 && inUnits !== null && unitName) {
    const unitLabel = inUnits === 1 ? unitName : `${unitName}s`;
    text += rest
      ? ` (= ${inUnits} ${unitLabel} + ${rest} ${baseUnit})`
      : ` (= ${inUnits} ${unitLabel})`;
  }
  if (tooMany) text += ` — ${t`not enough stock`}`;

  return (
    <Text size='xs' c={quantity > 0 && !tooMany ? 'dimmed' : 'red'}>
      {text}
    </Text>
  );
}
