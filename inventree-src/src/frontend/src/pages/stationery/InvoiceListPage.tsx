import { Stack } from '@mantine/core';
import { useQuery } from '@tanstack/react-query';

import { api } from '../../App';
import { InvoiceTable, type InvoiceRow } from '../../tables/stationery/InvoiceTable';

/**
 * Receivables list as a panel of the Sales page. New Sale lives in the Sales
 * page header (a credit sale creates an invoice and refreshes this list).
 */
export function InvoiceListPanel() {
  const query = useQuery({
    queryKey: ['stationery-invoice-list'],
    queryFn: async () => {
      const response = await api.get<InvoiceRow[]>(
        '/plugin/stationerysales/invoices/'
      );
      // Defensive guard: a non-array body renders an empty table, not a crash.
      return Array.isArray(response.data) ? response.data : [];
    }
  });

  return (
    <Stack>
      <InvoiceTable
        records={query.data ?? []}
        loading={query.isFetching}
        showCustomer
      />
    </Stack>
  );
}

export default InvoiceListPanel;
