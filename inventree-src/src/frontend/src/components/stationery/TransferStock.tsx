import { t } from '@lingui/core/macro';
import {
  ActionIcon,
  Alert,
  Button,
  Flex,
  Group,
  NumberInput,
  Paper,
  Select,
  SimpleGrid,
  Stack,
  Text,
  TextInput,
  Title
} from '@mantine/core';
import { IconPlus, IconX } from '@tabler/icons-react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useMemo, useState } from 'react';

import { api } from '../../App';
import { formatQty } from './format';

const TRANSFERS_URL = '/plugin/stationerysales/transfers/';

type StockRow = {
  part_id: number;
  name: string;
  base_unit: string;
  available: string;
  sale_units: { id: number; name: string; conversion_factor: string }[];
};

type Line = {
  key: string;
  partId: string | null;
  unit: string; // 'base' or a sale unit id
  quantity: number | '';
};

const newLine = (): Line => ({
  key: Math.random().toString(36).slice(2),
  partId: null,
  unit: 'base',
  quantity: ''
});

function asList(data: any): any[] {
  if (Array.isArray(data)) return data;
  if (Array.isArray(data?.results)) return data.results;
  return [];
}

/** "= 11 box + 8 pcs": stock in the largest unit that fits, plus the rest. */
function breakdown(row: StockRow): string | null {
  const available = Number(row.available);
  const units = row.sale_units
    .map((u) => ({ name: u.name, factor: Number(u.conversion_factor) }))
    .filter((u) => u.factor > 1 && available >= u.factor)
    .sort((a, b) => b.factor - a.factor);
  if (units.length === 0) return null;
  const big = units[0];
  const whole = Math.floor(available / big.factor);
  const rest = available - whole * big.factor;
  return rest > 0
    ? `${formatQty(whole)} ${big.name} + ${formatQty(rest)} ${row.base_unit}`
    : `${formatQty(whole)} ${big.name}`;
}

/**
 * Transfer Stock: move stock between two locations. Each line is entered in
 * a unit (piece, pack, box...); the server converts it to pieces, checks the
 * stock and moves everything or nothing.
 */
export default function TransferStock({
  defaultFrom
}: Readonly<{ defaultFrom?: string | null }>) {
  const queryClient = useQueryClient();
  const [fromId, setFromId] = useState<string | null>(defaultFrom ?? null);
  const [toId, setToId] = useState<string | null>(null);
  const [note, setNote] = useState('');
  const [lines, setLines] = useState<Line[]>([newLine()]);
  const [showErrors, setShowErrors] = useState(false);
  const [saving, setSaving] = useState(false);
  const [serverError, setServerError] = useState<string | null>(null);
  const [saved, setSaved] = useState<string | null>(null);

  const locations = useQuery({
    queryKey: ['stationery-transfer-locations'],
    queryFn: async () =>
      asList(
        (await api.get('/api/stock/location/', { params: { limit: 200 } })).data
      )
  });
  const stock = useQuery({
    queryKey: ['stationery-transfer-stock', fromId],
    enabled: !!fromId,
    queryFn: async (): Promise<StockRow[]> =>
      (await api.get(TRANSFERS_URL, { params: { location_id: fromId } })).data
  });

  // a different From location means a different stock list: start the lines over
  useEffect(() => {
    setLines([newLine()]);
    setServerError(null);
  }, [fromId]);

  const rows = stock.data ?? [];
  const rowOf = (partId: string | null) =>
    rows.find((r) => String(r.part_id) === partId) ?? null;

  const locationData = (locations.data ?? []).map((l: any) => ({
    value: String(l.pk),
    label: l.pathstring || l.name
  }));

  const derived = useMemo(() => {
    const perPart: Record<string, number> = {};
    const out = lines.map((l) => {
      const row = rowOf(l.partId);
      const factor =
        l.unit === 'base'
          ? 1
          : Number(
              row?.sale_units.find((u) => String(u.id) === l.unit)
                ?.conversion_factor ?? 1
            );
      const qty = Number(l.quantity) || 0;
      const pieces = qty * factor;
      if (l.partId) perPart[l.partId] = (perPart[l.partId] ?? 0) + pieces;
      return { row, factor, qty, pieces };
    });
    return out.map((d, i) => {
      const available = d.row ? Number(d.row.available) : 0;
      const demand = lines[i].partId ? perPart[lines[i].partId!] : 0;
      return {
        ...d,
        available,
        demand,
        whole: Number.isInteger(Math.round(d.pieces * 1e6) / 1e6),
        over: !!d.row && demand > available
      };
    });
  }, [lines, rows]);

  const lineError = (l: Line, d: (typeof derived)[number]) => {
    if (!l.partId) return { product: t`Choose a product` };
    if (!(d.qty > 0)) return { quantity: t`Enter a quantity above 0` };
    if (!d.whole) return { quantity: t`Must be a whole number of pieces` };
    if (d.over) return { quantity: t`More than available` };
    return {};
  };

  const totalPieces = derived.reduce((s, d) => s + d.pieces, 0);
  const hasErrors =
    !fromId ||
    !toId ||
    fromId === toId ||
    lines.some((l, i) => Object.keys(lineError(l, derived[i])).length > 0);

  const setLine = (key: string, patch: Partial<Line>) =>
    setLines((ls) => ls.map((l) => (l.key === key ? { ...l, ...patch } : l)));

  const save = async () => {
    setSaved(null);
    setServerError(null);
    if (hasErrors) {
      setShowErrors(true);
      return;
    }
    setSaving(true);
    try {
      await api.post(TRANSFERS_URL, {
        from_location_id: Number(fromId),
        to_location_id: Number(toId),
        note,
        lines: lines.map((l) => ({
          part_id: Number(l.partId),
          quantity: l.quantity,
          sale_unit_id: l.unit === 'base' ? null : Number(l.unit)
        }))
      });
      setSaved(
        t`Transferred ${lines.length} line(s), ${String(formatQty(totalPieces))} pieces moved.`
      );
      setLines([newLine()]);
      setNote('');
      setShowErrors(false);
      queryClient.invalidateQueries({ queryKey: ['stationery-transfer-stock'] });
      queryClient.invalidateQueries({ queryKey: ['stock'] });
    } catch (err: any) {
      const detail = err?.response?.data?.detail;
      setServerError(
        typeof detail === 'string'
          ? detail
          : t`Could not transfer the stock. Nothing was moved.`
      );
    } finally {
      setSaving(false);
    }
  };

  const sameLocation = !!fromId && fromId === toId;

  return (
    <Paper p='md' withBorder>
      <Stack gap='md'>
        <div>
          <Title order={4}>{t`Transfer Stock`}</Title>
          <Text size='sm' c='dimmed'>
            {t`Move stock between locations. You pick the unit; stock moves in pieces.`}
          </Text>
        </div>

        {saved && (
          <Alert color='green' withCloseButton onClose={() => setSaved(null)}>
            <Text size='sm'>{saved}</Text>
          </Alert>
        )}
        {serverError && (
          <Alert color='red' title={t`Not transferred`}>
            {serverError}
          </Alert>
        )}

        <SimpleGrid cols={{ base: 1, sm: 3 }}>
          <Select
            label={t`From location`}
            placeholder={t`Select location`}
            searchable
            required
            data={locationData}
            value={fromId}
            onChange={setFromId}
            error={showErrors && !fromId ? t`Choose a location` : undefined}
          />
          <Select
            label={t`To location`}
            placeholder={t`Select location`}
            searchable
            required
            data={locationData.filter((l) => l.value !== fromId)}
            value={toId}
            onChange={setToId}
            error={
              sameLocation
                ? t`From and To must be different`
                : showErrors && !toId
                  ? t`Choose a location`
                  : undefined
            }
          />
          <TextInput
            label={t`Note (optional)`}
            placeholder={t`e.g. Weekly refill`}
            value={note}
            maxLength={200}
            onChange={(e) => setNote(e.currentTarget.value)}
          />
        </SimpleGrid>

        {fromId && !stock.isLoading && rows.length === 0 && (
          <Alert color='yellow'>{t`There is no stock in this location.`}</Alert>
        )}

        <Stack gap='sm'>
          {lines.map((l, i) => {
            const d = derived[i];
            const err = showErrors ? lineError(l, d) : {};
            const liveErr = d.row && (d.over || !d.whole) && d.qty > 0;
            const unitData = d.row
              ? [
                  { value: 'base', label: d.row.base_unit },
                  ...d.row.sale_units.map((u) => ({
                    value: String(u.id),
                    label: u.name
                  }))
                ]
              : [{ value: 'base', label: 'pcs' }];
            const hint = d.row ? breakdown(d.row) : null;
            return (
              <Paper key={l.key} p='sm' withBorder>
                <Flex gap='sm' wrap='wrap' align='flex-start'>
                  <Select
                    style={{ flex: '1 1 240px' }}
                    label={t`Product`}
                    placeholder={fromId ? t`Search product` : t`Choose From first`}
                    searchable
                    disabled={!fromId}
                    data={rows.map((r) => ({
                      value: String(r.part_id),
                      label: r.name
                    }))}
                    value={l.partId}
                    onChange={(v) =>
                      setLine(l.key, { partId: v, unit: 'base' })
                    }
                    error={err.product}
                  />
                  <NumberInput
                    style={{ flex: '0 1 120px' }}
                    label={t`Quantity`}
                    min={0}
                    hideControls
                    value={l.quantity}
                    onChange={(v) =>
                      setLine(l.key, {
                        quantity: v === '' ? '' : Number(v)
                      })
                    }
                    error={err.quantity ?? (liveErr ? ' ' : undefined)}
                  />
                  <Select
                    style={{ flex: '0 1 140px' }}
                    label={t`Unit`}
                    data={unitData}
                    allowDeselect={false}
                    value={l.unit}
                    onChange={(v) => setLine(l.key, { unit: v ?? 'base' })}
                  />
                  <ActionIcon
                    mt={28}
                    variant='subtle'
                    color='gray'
                    aria-label={t`Remove line`}
                    disabled={lines.length === 1}
                    onClick={() =>
                      setLines((ls) => ls.filter((x) => x.key !== l.key))
                    }
                  >
                    <IconX size={18} />
                  </ActionIcon>
                </Flex>
                {d.row && (
                  <Group gap='lg' mt='xs'>
                    <Text size='xs' c='dimmed'>
                      {t`Available`}:{' '}
                      <b>{`${formatQty(d.available)} ${d.row.base_unit}`}</b>
                      {hint ? ` (= ${hint})` : ''}
                    </Text>
                    {d.qty > 0 && (
                      <Text size='xs' c={d.over || !d.whole ? 'red' : 'dimmed'}>
                        {!d.whole
                          ? t`Not a whole number of pieces`
                          : d.over
                            ? t`Only ${String(formatQty(d.available))} pcs available${
                                d.demand > d.pieces ? ' (shared with other lines)' : ''
                              }`
                            : t`Moves ${String(formatQty(d.pieces))} pcs, leaves ${String(formatQty(d.available - d.demand))} pcs`}
                      </Text>
                    )}
                  </Group>
                )}
              </Paper>
            );
          })}
        </Stack>

        <Group>
          <Button
            variant='light'
            leftSection={<IconPlus size={16} />}
            onClick={() => setLines((ls) => [...ls, newLine()])}
          >
            {t`Add line`}
          </Button>
        </Group>

        <Group justify='space-between'>
          <Text size='sm' c='dimmed'>
            {t`${lines.length} line(s) · ${String(formatQty(totalPieces))} pcs`}
          </Text>
          <Button
            loading={saving}
            disabled={hasErrors && showErrors}
            onClick={save}
          >
            {t`Transfer stock`}
          </Button>
        </Group>
      </Stack>
    </Paper>
  );
}
