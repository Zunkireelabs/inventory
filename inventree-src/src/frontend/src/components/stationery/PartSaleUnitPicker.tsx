import { t } from '@lingui/core/macro';
import { Select } from '@mantine/core';
import { useQuery } from '@tanstack/react-query';
import { useEffect } from 'react';

import { api } from '../../App';

type SaleUnitOption = {
  value: string;
  label: string;
  conversionFactor: number;
  isDefault: boolean;
  price: number | null;
};

/**
 * Lets the cashier choose which unit this line's quantity/price are in
 * (e.g. "packet" = 6 base units), once a product is selected. Unselected
 * (no PartSaleUnit rows for this part, or nothing picked) means "base
 * unit" — identical to today's behaviour, no conversion applied.
 */
export function PartSaleUnitPicker({
  partId,
  value,
  onChange
}: Readonly<{
  partId: number | null;
  value: number | null;
  // price is the unit's configured selling price (null if none); callers use
  // it to prefill Unit Value, which the cashier can still change.
  onChange: (
    saleUnitId: number | null,
    price: number | null,
    conversionFactor: number,
    unitName: string | null
  ) => void;
}>) {
  const query = useQuery({
    queryKey: ['stationery-sale-unit-picker', partId],
    queryFn: async () => {
      const response = await api.get('/plugin/stationerysales/sale-units/', {
        params: { part_id: partId }
      });
      return response.data.map((u: any) => ({
        value: String(u.id),
        label: u.name,
        conversionFactor: Number(u.conversion_factor),
        isDefault: u.is_default,
        price: u.price === null || u.price === undefined ? null : Number(u.price)
      })) as SaleUnitOption[];
    },
    enabled: !!partId
  });

  const options = query.data ?? [];

  // Pick the default sale unit automatically when the product changes and
  // has one configured — the cashier can still override it.
  useEffect(() => {
    if (!partId) {
      onChange(null, null, 1, null);
      return;
    }
    const defaultOption = options.find((o) => o.isDefault);
    if (defaultOption && value === null) {
      onChange(
        Number(defaultOption.value),
        defaultOption.price,
        defaultOption.conversionFactor,
        defaultOption.label
      );
    }
    // Only re-run when the product (and therefore its unit list) changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [partId, options.length]);

  if (!partId || options.length === 0) return null;

  return (
    <Select
      label={t`Unit`}
      placeholder={t`Base unit`}
      clearable
      data={options.map((o) => ({
        value: o.value,
        label:
          o.price === null
            ? `${o.label} (${o.conversionFactor})`
            : `${o.label} (${o.conversionFactor}) — ${o.price}`
      }))}
      value={value ? String(value) : null}
      onChange={(val) =>
        onChange(
          val ? Number(val) : null,
          val ? (options.find((o) => o.value === val)?.price ?? null) : null,
          val ? (options.find((o) => o.value === val)?.conversionFactor ?? 1) : 1,
          val ? (options.find((o) => o.value === val)?.label ?? null) : null
        )
      }
    />
  );
}
