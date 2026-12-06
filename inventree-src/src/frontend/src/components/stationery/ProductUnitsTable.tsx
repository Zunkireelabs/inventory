import { t } from '@lingui/core/macro';
import {
  ActionIcon,
  Alert,
  Button,
  Group,
  NumberInput,
  Paper,
  Stack,
  Table,
  Text,
  TextInput,
  Title
} from '@mantine/core';
import { modals } from '@mantine/modals';
import { notifications } from '@mantine/notifications';
import { IconCheck, IconEdit, IconTrash, IconX } from '@tabler/icons-react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useState } from 'react';

import { api } from '../../App';

const UNITS_URL = '/plugin/stationerysales/sale-units/';
const SALE_PRICE_URL = '/api/part/sale-price/';

type Unit = {
  id: number;
  name: string;
  conversion_factor: string;
  price: string | null;
};

type Draft = {
  id: number | null;
  name: string;
  pieces: number | '';
  price: number | '';
  // true once the user typed a price themselves; stops auto-prefill
  priceTouched: boolean;
};

const emptyDraft: Draft = {
  id: null,
  name: '',
  pieces: '',
  price: '',
  priceTouched: false
};

/**
 * Alternate selling units for a product (pack, box, ...), each defined as
 * "N base units" with its own selling price. The base unit is the smallest
 * unit the product is sold in; stock is counted in it.
 */
export function ProductUnitsTable({ part }: Readonly<{ part: any }>) {
  const queryClient = useQueryClient();
  const queryKey = ['stationery-product-units', part?.pk];

  const query = useQuery({
    queryKey,
    queryFn: async () =>
      (
        await api.get(UNITS_URL, { params: { part_id: part.pk } })
      ).data as Unit[],
    enabled: !!part?.pk
  });

  // The selling price of one base unit is InvenTree's quantity-1 sale price
  // break for the product (shown in Product Pricing). Pack prices are suggested
  // as pieces x this price.
  const baseQuery = useQuery({
    queryKey: ['stationery-base-price', part?.pk],
    queryFn: async () => {
      const rows = (
        await api.get(SALE_PRICE_URL, {
          params: { part: part.pk, quantity: 1 }
        })
      ).data;
      const list = Array.isArray(rows) ? rows : (rows?.results ?? []);
      return (list.find((r: any) => Number(r.quantity) === 1) ?? null) as {
        pk: number;
        price: string;
        price_currency: string;
      } | null;
    },
    enabled: !!part?.pk
  });

  const [draft, setDraft] = useState<Draft | null>(null);
  const [basePrice, setBasePrice] = useState<number | ''>('');
  const [savingBase, setSavingBase] = useState(false);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (baseQuery.data) setBasePrice(Number(baseQuery.data.price));
  }, [baseQuery.data]);

  const saveBasePrice = async () => {
    if (basePrice === '') return;
    setSavingBase(true);
    try {
      if (baseQuery.data) {
        await api.patch(`${SALE_PRICE_URL}${baseQuery.data.pk}/`, {
          price: basePrice
        });
      } else {
        await api.post(SALE_PRICE_URL, {
          part: part.pk,
          quantity: 1,
          price: basePrice
        });
      }
      await baseQuery.refetch();
      queryClient.invalidateQueries({ queryKey: ['stationery-sale-unit-picker'] });
      notifications.show({ color: 'green', message: t`Selling price saved` });
    } catch (err: any) {
      notifications.show({
        color: 'red',
        message: t`Could not save the selling price`
      });
    } finally {
      setSavingBase(false);
    }
  };

  if (!part?.pk) return null;

  const baseUnit = part.units || t`piece`;

  const updateDraft = (changes: Partial<Draft>) =>
    setDraft((d) => {
      if (!d) return d;
      const next = { ...d, ...changes };
      if (
        !next.priceTouched &&
        !('price' in changes) &&
        typeof next.pieces === 'number' &&
        typeof basePrice === 'number'
      ) {
        next.price = Math.round(next.pieces * basePrice * 100) / 100;
      }
      return next;
    });

  const save = async () => {
    if (!draft) return;
    const pieces = typeof draft.pieces === 'number' ? draft.pieces : 0;
    if (!draft.name.trim() || pieces <= 0) {
      notifications.show({
        color: 'red',
        message: t`Enter a unit name and how many base units it contains.`
      });
      return;
    }
    const body = {
      name: draft.name.trim(),
      conversion_factor: pieces,
      price: draft.price === '' ? null : draft.price
    };
    setSaving(true);
    try {
      if (draft.id === null) {
        await api.post(UNITS_URL, { ...body, part_id: part.pk });
      } else {
        await api.patch(`${UNITS_URL}${draft.id}/`, body);
      }
      setDraft(null);
      queryClient.invalidateQueries({ queryKey });
      queryClient.invalidateQueries({
        queryKey: ['stationery-sale-unit-picker', part.pk]
      });
    } catch (err: any) {
      const detail = err?.response?.data?.detail;
      notifications.show({
        color: 'red',
        message:
          typeof detail === 'string'
            ? detail
            : detail
              ? JSON.stringify(detail)
              : t`Could not save unit`
      });
    } finally {
      setSaving(false);
    }
  };

  const doRemove = async (unit: Unit) => {
    try {
      await api.delete(`${UNITS_URL}${unit.id}/`);
      queryClient.invalidateQueries({ queryKey });
      queryClient.invalidateQueries({
        queryKey: ['stationery-sale-unit-picker', part.pk]
      });
    } catch {
      notifications.show({ color: 'red', message: t`Could not delete unit` });
    }
  };

  const remove = (unit: Unit) =>
    modals.openConfirmModal({
      title: t`Delete unit`,
      children: (
        <Text size='sm'>
          {t`Delete the unit "${unit.name}"? Past sales are not changed.`}
        </Text>
      ),
      labels: { confirm: t`Delete`, cancel: t`Cancel` },
      confirmProps: { color: 'red' },
      onConfirm: () => doRemove(unit)
    });

  const renderEditor = (key: string | number) => (
    <Table.Tr key={key}>
      <Table.Td>
        <TextInput
          aria-label={t`Unit name`}
          placeholder={t`e.g. pack`}
          value={draft?.name ?? ''}
          onChange={(e) => updateDraft({ name: e.currentTarget.value })}
        />
      </Table.Td>
      <Table.Td>
        <NumberInput
          aria-label={t`Pieces in one`}
          min={0}
          decimalScale={5}
          value={draft?.pieces ?? ''}
          onChange={(v) =>
            updateDraft({ pieces: v === '' ? '' : Number(v) })
          }
        />
      </Table.Td>
      <Table.Td>
        <NumberInput
          aria-label={t`Selling price`}
          min={0}
          decimalScale={2}
          value={draft?.price ?? ''}
          onChange={(v) =>
            updateDraft({
              price: v === '' ? '' : Number(v),
              priceTouched: true
            })
          }
        />
      </Table.Td>
      <Table.Td>
        <Stack gap={2} align='center'>
          <ActionIcon
            aria-label={t`Save unit`}
            color='green'
            loading={saving}
            onClick={save}
          >
            <IconCheck size={16} />
          </ActionIcon>
          <ActionIcon
            aria-label={t`Cancel`}
            variant='subtle'
            color='gray'
            onClick={() => setDraft(null)}
          >
            <IconX size={16} />
          </ActionIcon>
        </Stack>
      </Table.Td>
    </Table.Tr>
  );

  return (
    <Paper withBorder p='md' mb='md'>
      <Stack gap='xs'>
        <Title order={5}>{t`Selling units`}</Title>
        <Alert variant='light' p='xs'>
          <Text size='sm'>
            <b>{t`Base unit (smallest you sell)`}:</b> {baseUnit}.{' '}
            {t`Stock is counted in the base unit. Add packs or boxes below as "N base units" with their own price; the price you type at the till can still be changed.`}
          </Text>
        </Alert>
        <Group align='flex-end' gap='xs'>
          <NumberInput
            label={t`Selling price of one ${baseUnit}`}
            description={t`Packs are priced as pieces x this price (you can edit each pack price).`}
            min={0}
            decimalScale={2}
            w='100%'
            maw={300}
            value={basePrice}
            onChange={(v) => setBasePrice(v === '' ? '' : Number(v))}
          />
          <Button
            size='xs'
            variant='light'
            loading={savingBase}
            disabled={
              basePrice === '' ||
              (!!baseQuery.data && Number(baseQuery.data.price) === basePrice)
            }
            onClick={saveBasePrice}
          >
            {t`Save price`}
          </Button>
        </Group>
        <Table.ScrollContainer minWidth={230}>
        <Table withTableBorder verticalSpacing='xs' horizontalSpacing='xs'>
          <Table.Thead>
            <Table.Tr>
              <Table.Th>{t`Unit`}</Table.Th>
              <Table.Th>{t`Pieces in one`}</Table.Th>
              <Table.Th>{t`Price`}</Table.Th>
              <Table.Th />
            </Table.Tr>
          </Table.Thead>
          <Table.Tbody>
            <Table.Tr>
              <Table.Td>{baseUnit}</Table.Td>
              <Table.Td>1</Table.Td>
              <Table.Td>
                {baseQuery.data ? (
                  Number(baseQuery.data.price)
                ) : (
                  <Text size='sm' c='dimmed'>
                    {t`not set`}
                  </Text>
                )}
              </Table.Td>
              <Table.Td />
            </Table.Tr>
            {(query.data ?? []).map((u) =>
              draft?.id === u.id ? (
                renderEditor(u.id)
              ) : (
                <Table.Tr key={u.id}>
                  <Table.Td>{u.name}</Table.Td>
                  <Table.Td>{Number(u.conversion_factor)}</Table.Td>
                  <Table.Td>{u.price === null ? '—' : Number(u.price)}</Table.Td>
                  <Table.Td>
                    <Stack gap={2} align='center'>
                      <ActionIcon
                        aria-label={t`Edit unit`}
                        variant='subtle'
                        onClick={() =>
                          setDraft({
                            id: u.id,
                            name: u.name,
                            pieces: Number(u.conversion_factor),
                            price: u.price === null ? '' : Number(u.price),
                            priceTouched: true
                          })
                        }
                      >
                        <IconEdit size={16} />
                      </ActionIcon>
                      <ActionIcon
                        aria-label={t`Delete unit`}
                        variant='subtle'
                        color='red'
                        onClick={() => remove(u)}
                      >
                        <IconTrash size={16} />
                      </ActionIcon>
                    </Stack>
                  </Table.Td>
                </Table.Tr>
              )
            )}
            {draft && draft.id === null && renderEditor('new')}
          </Table.Tbody>
        </Table>
        </Table.ScrollContainer>
        {!draft && (
          <Group>
            <Button size='xs' variant='light' onClick={() => setDraft(emptyDraft)}>
              {t`Add unit`}
            </Button>
          </Group>
        )}
      </Stack>
    </Paper>
  );
}
