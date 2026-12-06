import { t } from '@lingui/core/macro';
import { SimpleGrid } from '@mantine/core';
import { DateInput, type DateValue } from '@mantine/dates';

/**
 * date_from/date_to filter, matching the API contract of all three
 * stationery reporting endpoints exactly (ISO YYYY-MM-DD, both optional).
 */
export function ReportDateRangeFilter({
  dateFrom,
  dateTo,
  onDateFromChange,
  onDateToChange
}: Readonly<{
  dateFrom: DateValue;
  dateTo: DateValue;
  onDateFromChange: (value: DateValue) => void;
  onDateToChange: (value: DateValue) => void;
}>) {
  return (
    <SimpleGrid cols={{ base: 1, xs: 2 }} spacing='sm'>
      <DateInput
        label={t`From`}
        value={dateFrom}
        onChange={onDateFromChange}
        clearable
        maxDate={dateTo ?? undefined}
      />
      <DateInput
        label={t`To`}
        value={dateTo}
        onChange={onDateToChange}
        clearable
        minDate={dateFrom ?? undefined}
      />
    </SimpleGrid>
  );
}

/** Format a Mantine DateValue as the ISO YYYY-MM-DD string the API expects. */
export function formatDateParam(value: DateValue): string | undefined {
  if (!value) {
    return undefined;
  }
  if (typeof value === 'string') {
    return value.slice(0, 10);
  }
  // a Date: use its local calendar day (toISOString would shift it by the UTC offset)
  return `${value.getFullYear()}-${String(value.getMonth() + 1).padStart(2, '0')}-${String(value.getDate()).padStart(2, '0')}`;
}
