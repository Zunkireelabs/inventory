import { t } from '@lingui/core/macro';
import { Group, Modal, Paper, Stack, Table, Text, Title } from '@mantine/core';
import { useQuery } from '@tanstack/react-query';
import { DataTable, type DataTableColumn } from 'mantine-datatable';
import { useState } from 'react';

import { api } from '../../App';
import { formatMoney, formatQty } from './format';

const PURCHASES_URL = '/plugin/stationerysales/purchases/';

type PurchaseRow = {
  id: number;
  date: string;
  location_name: string;
  supplier_name: string;
  bill_number: string;
  note: string;
  line_count: number;
  total_pieces: string;
  total_cost: string;
  lines?: {
    id: number;
    part_name: string;
    unit_name: string;
    pieces_per_unit: string;
    quantity: string;
    pieces: string;
    cost_per_unit: string;
    cost_per_piece: string;
    total_cost: string;
    selling_price: string | null;
  }[];
};

function PurchaseDetail({
  id,
  onClose
}: Readonly<{ id: number | null; onClose: () => void }>) {
  const query = useQuery({
    queryKey: ['stationery-purchase-history', 'detail', id],
    queryFn: async () =>
      (await api.get(`${PURCHASES_URL}${id}/`)).data as PurchaseRow,
    enabled: id !== null
  });
  const p = query.data;
  return (
    <Modal
      opened={id !== null}
      onClose={onClose}
      size='xl'
      title={t`Purchase ${p?.date ?? ''}`}
    >
      {p && (
        <Stack gap='sm'>
          <Group gap='xl'>
            <Text size='sm'>
              {t`Location`}: <b>{p.location_name}</b>
            </Text>
            <Text size='sm'>
              {t`Supplier`}: <b>{p.supplier_name || '-'}</b>
            </Text>
            <Text size='sm'>
              {t`Bill number`}: <b>{p.bill_number || '-'}</b>
            </Text>
          </Group>
          {p.note && <Text size='sm'>{p.note}</Text>}
          <Table.ScrollContainer minWidth={560}>
            <Table withTableBorder verticalSpacing='xs'>
              <Table.Thead>
                <Table.Tr>
                  <Table.Th>{t`Product`}</Table.Th>
                  <Table.Th>{t`Quantity`}</Table.Th>
                  <Table.Th>{t`Cost per unit`}</Table.Th>
                  <Table.Th>{t`Pieces added`}</Table.Th>
                  <Table.Th>{t`Cost per piece`}</Table.Th>
                  <Table.Th>{t`Total`}</Table.Th>
                </Table.Tr>
              </Table.Thead>
              <Table.Tbody>
                {(p.lines ?? []).map((ln) => (
                  <Table.Tr key={ln.id}>
                    <Table.Td>{ln.part_name}</Table.Td>
                    <Table.Td>
                      {formatQty(ln.quantity)} {ln.unit_name}
                    </Table.Td>
                    <Table.Td>{formatMoney(ln.cost_per_unit)}</Table.Td>
                    <Table.Td>{formatQty(ln.pieces)}</Table.Td>
                    <Table.Td>{formatMoney(ln.cost_per_piece)}</Table.Td>
                    <Table.Td>{formatMoney(ln.total_cost)}</Table.Td>
                  </Table.Tr>
                ))}
              </Table.Tbody>
            </Table>
          </Table.ScrollContainer>
          <Text size='sm' ta='right'>
            {t`Total`}: <b>{formatMoney(p.total_cost)}</b>
          </Text>
        </Stack>
      )}
    </Modal>
  );
}

/** Purchase history: newest first, view only (no edit or delete). */
export default function PurchaseHistory() {
  const [openId, setOpenId] = useState<number | null>(null);
  const query = useQuery({
    queryKey: ['stationery-purchase-history', 'list'],
    queryFn: async () => {
      const data = (await api.get(PURCHASES_URL)).data;
      return (Array.isArray(data) ? data : []) as PurchaseRow[];
    }
  });

  const columns: DataTableColumn<PurchaseRow>[] = [
    { accessor: 'date', title: t`Date` },
    {
      accessor: 'supplier_name',
      title: t`Supplier`,
      render: (r) => r.supplier_name || '-'
    },
    {
      accessor: 'bill_number',
      title: t`Bill number`,
      render: (r) => r.bill_number || '-'
    },
    { accessor: 'line_count', title: t`Lines`, textAlign: 'right' },
    {
      accessor: 'total_pieces',
      title: t`Pieces`,
      textAlign: 'right',
      render: (r) => formatQty(r.total_pieces)
    },
    {
      accessor: 'total_cost',
      title: t`Total`,
      textAlign: 'right',
      render: (r) => formatMoney(r.total_cost)
    }
  ];

  return (
    <Paper p='md' withBorder>
      <Stack gap='sm'>
        <Title order={4}>{t`Purchase History`}</Title>
        <DataTable
          withTableBorder
          minHeight={140}
          records={query.data ?? []}
          fetching={query.isFetching}
          columns={columns}
          onRowClick={({ record }) => setOpenId(record.id)}
          noRecordsText={t`No purchases yet`}
        />
      </Stack>
      <PurchaseDetail id={openId} onClose={() => setOpenId(null)} />
    </Paper>
  );
}
