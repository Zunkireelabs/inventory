import { t } from '@lingui/core/macro';
import {
  ActionIcon,
  Alert,
  Anchor,
  Button,
  Flex,
  Group,
  Modal,
  NumberInput,
  Paper,
  Select,
  SimpleGrid,
  Stack,
  Text,
  TextInput,
  Title
} from '@mantine/core';
import { DateInput } from '@mantine/dates';
import { notifications } from '@mantine/notifications';
import { IconPlus, IconX } from '@tabler/icons-react';
import {
  keepPreviousData,
  useQueries,
  useQuery,
  useQueryClient
} from '@tanstack/react-query';
import { useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';

import { api } from '../../App';
import { formatMoney, formatQty } from './format';

const PURCHASES_URL = '/plugin/stationerysales/purchases/';
const UNITS_URL = '/plugin/stationerysales/sale-units/';

type PartInfo = {
  baseUnit: string;
  basePrice: number | null;
  units: { id: number; name: string; factor: number; price: number | null }[];
};

type UnitOption = {
  value: string; // 'base' or the sale unit id
  label: string;
  factor: number;
  price: number | null; // the unit's current selling price
};

type Line = {
  key: string;
  partId: number | null;
  partName: string;
  partUnits: string;
  unit: string; // 'base' or sale unit id
  quantity: number | '';
  cost: number | '';
  // null = the user has not touched it: show the unit's current price
  price: number | '' | null;
};

function newLine(): Line {
  return {
    key: Math.random().toString(36).slice(2),
    partId: null,
    partName: '',
    partUnits: '',
    unit: 'base',
    quantity: '',
    cost: '',
    price: null
  };
}

// local calendar date as YYYY-MM-DD (toISOString would shift it by the UTC offset)
const localIso = (d: Date) =>
  `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;

function asList(data: any): any[] {
  if (Array.isArray(data)) return data;
  if (Array.isArray(data?.results)) return data.results;
  return [];
}

/** Units and current prices for each product used on the form. */
function usePartInfos(partIds: number[]) {
  const results = useQueries({
    queries: partIds.map((id) => ({
      queryKey: ['stationery-purchase-part-info', id],
      queryFn: async (): Promise<PartInfo> => {
        const [units, price, part] = await Promise.all([
          api.get(UNITS_URL, { params: { part_id: id } }),
          api.get('/api/part/sale-price/', {
            params: { part: id, quantity: 1 }
          }),
          api.get(`/api/part/${id}/`)
        ]);
        const base = asList(price.data).find(
          (r: any) => Number(r.quantity) === 1
        );
        return {
          baseUnit: part.data?.units || t`pcs`,
          basePrice: base ? Number(base.price) : null,
          units: asList(units.data).map((u: any) => ({
            id: u.id,
            name: u.name,
            factor: Number(u.conversion_factor),
            price: u.price === null ? null : Number(u.price)
          }))
        };
      }
    }))
  });
  const map: Record<number, PartInfo | undefined> = {};
  partIds.forEach((id, i) => {
    map[id] = results[i]?.data;
  });
  return map;
}

function unitOptions(info: PartInfo | undefined): UnitOption[] {
  if (!info) return [];
  return [
    {
      value: 'base',
      label: info.baseUnit,
      factor: 1,
      price: info.basePrice
    },
    ...info.units.map((u) => ({
      value: String(u.id),
      label: u.name,
      factor: u.factor,
      price: u.price
    }))
  ];
}

function useDebounced(value: string, ms = 300) {
  const [v, setV] = useState(value);
  useEffect(() => {
    const h = setTimeout(() => setV(value), ms);
    return () => clearTimeout(h);
  }, [value, ms]);
  return v;
}

function PartSelect({
  line,
  onPick,
  error
}: Readonly<{
  line: Line;
  onPick: (id: number | null, name: string, units: string) => void;
  error?: string;
}>) {
  const [search, setSearch] = useState('');
  const debounced = useDebounced(search);
  const query = useQuery({
    queryKey: ['stationery-purchase-part-picker', debounced],
    queryFn: async () =>
      asList(
        (
          await api.get('/api/part/', {
            params: { search: debounced || undefined, active: true, limit: 20 }
          })
        ).data
      ),
    placeholderData: keepPreviousData
  });
  const options = (query.data ?? []).map((p: any) => ({
    value: String(p.pk),
    label: p.name
  }));
  // keep the chosen product selectable even when a later search hides it
  if (line.partId && !options.some((o) => o.value === String(line.partId))) {
    options.unshift({ value: String(line.partId), label: line.partName });
  }
  return (
    <Select
      label={t`Product`}
      placeholder={t`Search product`}
      searchable
      autoComplete='off'
      searchValue={search}
      onSearchChange={setSearch}
      data={options}
      value={line.partId ? String(line.partId) : null}
      onChange={(val) => {
        const p = (query.data ?? []).find((x: any) => String(x.pk) === val);
        onPick(val ? Number(val) : null, p?.name ?? '', p?.units ?? '');
      }}
      filter={({ options }) => options}
      nothingFoundMessage={
        query.isFetching ? t`Searching...` : t`No products found`
      }
      error={error}
    />
  );
}

function AddUnitModal({
  partId,
  partName,
  opened,
  onClose,
  onAdded
}: Readonly<{
  partId: number | null;
  partName: string;
  opened: boolean;
  onClose: () => void;
  onAdded: () => void;
}>) {
  const [name, setName] = useState('');
  const [pieces, setPieces] = useState<number | ''>('');
  const [price, setPrice] = useState<number | ''>('');
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (opened) {
      setName('');
      setPieces('');
      setPrice('');
    }
  }, [opened]);

  const submit = async () => {
    if (!partId || !name.trim() || typeof pieces !== 'number' || pieces <= 0) {
      notifications.show({
        color: 'red',
        message: t`Enter a unit name and how many pieces it contains.`
      });
      return;
    }
    setSaving(true);
    try {
      await api.post(UNITS_URL, {
        part_id: partId,
        name: name.trim(),
        conversion_factor: pieces,
        price: price === '' ? null : price
      });
      onAdded();
      onClose();
    } catch (err: any) {
      const d = err?.response?.data?.detail;
      notifications.show({
        color: 'red',
        message:
          typeof d === 'string'
            ? d
            : d
              ? JSON.stringify(d)
              : t`Could not add the unit`
      });
    } finally {
      setSaving(false);
    }
  };

  return (
    <Modal
      opened={opened}
      onClose={onClose}
      title={t`Add unit: ${partName}`}
      centered
    >
      <Stack>
        <SimpleGrid cols={2}>
          <TextInput
            label={t`Unit name`}
            placeholder={t`e.g. dozen`}
            value={name}
            onChange={(e) => setName(e.currentTarget.value)}
            data-autofocus
          />
          <NumberInput
            label={t`Pieces in one`}
            min={0}
            decimalScale={5}
            value={pieces}
            onChange={(v) => setPieces(v === '' ? '' : Number(v))}
          />
        </SimpleGrid>
        <NumberInput
          label={t`Selling price`}
          description={t`Optional. You can also set it on the purchase line.`}
          min={0}
          decimalScale={2}
          value={price}
          onChange={(v) => setPrice(v === '' ? '' : Number(v))}
        />
        <Group justify='flex-end'>
          <Button variant='default' onClick={onClose}>
            {t`Cancel`}
          </Button>
          <Button onClick={submit} loading={saving}>
            {t`Submit`}
          </Button>
        </Group>
      </Stack>
    </Modal>
  );
}

function AddSupplierModal({
  opened,
  onClose,
  onAdded
}: Readonly<{
  opened: boolean;
  onClose: () => void;
  onAdded: (id: number) => void;
}>) {
  const [name, setName] = useState('');
  const [phone, setPhone] = useState('');
  const [address, setAddress] = useState('');
  const [taxId, setTaxId] = useState('');
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (opened) {
      setName('');
      setPhone('');
      setAddress('');
      setTaxId('');
    }
  }, [opened]);

  const submit = async () => {
    if (!name.trim()) {
      notifications.show({
        color: 'red',
        message: t`Enter the supplier name.`
      });
      return;
    }
    setSaving(true);
    try {
      const created = await api.post('/api/company/', {
        name: name.trim(),
        phone: phone.trim(),
        is_supplier: true,
        is_customer: false,
        active: true,
        // optional: nothing is sent when blank
        ...(taxId.trim() ? { tax_id: taxId.trim() } : {})
      });
      if (address.trim()) {
        await api.post('/api/company/address/', {
          company: created.data.pk,
          title: t`Main`,
          line1: address.trim(),
          primary: true
        });
      }
      onAdded(created.data.pk);
      onClose();
    } catch (err: any) {
      const d = err?.response?.data;
      notifications.show({
        color: 'red',
        message: d ? JSON.stringify(d).slice(0, 200) : t`Could not add supplier`
      });
    } finally {
      setSaving(false);
    }
  };

  return (
    <Modal opened={opened} onClose={onClose} title={t`Add supplier`} centered>
      <Stack>
        <TextInput
          label={t`Supplier name`}
          value={name}
          onChange={(e) => setName(e.currentTarget.value)}
          data-autofocus
          required
        />
        <SimpleGrid cols={2}>
          <TextInput
            label={t`Phone`}
            description={t`optional`}
            value={phone}
            onChange={(e) => setPhone(e.currentTarget.value)}
          />
          <TextInput
            label={t`Address`}
            description={t`optional`}
            value={address}
            onChange={(e) => setAddress(e.currentTarget.value)}
          />
        </SimpleGrid>
        <TextInput
          label={t`VAT / PAN no.`}
          description={t`optional`}
          maxLength={50}
          value={taxId}
          onChange={(e) => setTaxId(e.currentTarget.value)}
        />
        <Group justify='flex-end'>
          <Button variant='default' onClick={onClose}>
            {t`Cancel`}
          </Button>
          <Button onClick={submit} loading={saving}>
            {t`Submit`}
          </Button>
        </Group>
      </Stack>
    </Modal>
  );
}

/**
 * New Purchase: record stock you bought. Each line becomes a stock item in
 * BASE units (pieces) at the chosen location; the selling price of a product
 * is changed only if you edit it here. Saved by one request that is all or
 * nothing (see services.create_purchase).
 */
export default function PurchaseEntry() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();

  const [date, setDate] = useState<Date | null>(new Date());
  const [locationId, setLocationId] = useState<string | null>(null);
  const [supplierId, setSupplierId] = useState<string | null>(null);
  const [billNumber, setBillNumber] = useState('');
  const [note, setNote] = useState('');
  const [lines, setLines] = useState<Line[]>([newLine()]);
  const [showErrors, setShowErrors] = useState(false);
  const [saving, setSaving] = useState(false);
  const [serverError, setServerError] = useState<string | null>(null);
  const [saved, setSaved] = useState<string | null>(null);
  const [supplierModal, setSupplierModal] = useState(false);
  const [unitModalLine, setUnitModalLine] = useState<string | null>(null);

  const locations = useQuery({
    queryKey: ['stationery-purchase-locations'],
    queryFn: async () =>
      asList((await api.get('/api/stock/location/', { params: { limit: 200 } })).data)
  });
  const suppliers = useQuery({
    queryKey: ['stationery-purchase-suppliers'],
    queryFn: async () =>
      asList(
        (
          await api.get('/api/company/', {
            params: { is_supplier: true, limit: 200 }
          })
        ).data
      )
  });

  const partIds = useMemo(
    () =>
      Array.from(
        new Set(lines.map((l) => l.partId).filter((x): x is number => !!x))
      ),
    [lines]
  );
  const infos = usePartInfos(partIds);

  const updateLine = (key: string, patch: Partial<Line>) =>
    setLines((ls) => ls.map((l) => (l.key === key ? { ...l, ...patch } : l)));

  // Derived numbers for one line (everything the screen shows under it).
  const derive = (l: Line) => {
    const info = l.partId ? infos[l.partId] : undefined;
    const options = unitOptions(info);
    const opt = options.find((o) => o.value === l.unit) ?? options[0];
    const factor = opt?.factor ?? 1;
    const current = opt?.price ?? null;
    const qty = typeof l.quantity === 'number' ? l.quantity : 0;
    const cost = typeof l.cost === 'number' ? l.cost : null;
    const price =
      l.price === null ? current : l.price === '' ? null : l.price;
    const edited =
      l.price !== null && l.price !== '' && l.price !== current;
    return {
      info,
      options,
      opt,
      factor,
      current,
      qty,
      cost,
      price,
      edited,
      pieces: qty * factor,
      costPiece: cost === null ? null : cost / factor,
      lineTotal: cost === null ? 0 : qty * cost,
      // profit on cost, the way the owner's price sheet works
      margin:
        price !== null && cost !== null && cost > 0
          ? ((price - cost) / cost) * 100
          : null,
      below: price !== null && price > 0 && cost !== null && price < cost
    };
  };

  const derived = lines.map(derive);

  // index of an earlier line with the same product and unit (soft warning)
  const dupOf = (i: number): number | null => {
    const l = lines[i];
    if (!l.partId) return null;
    const j = lines.findIndex(
      (o, idx) => idx < i && o.partId === l.partId && o.unit === l.unit
    );
    return j === -1 ? null : j;
  };
  const totalPieces = derived.reduce((s, d) => s + d.pieces, 0);
  const totalCost = derived.reduce((s, d) => s + d.lineTotal, 0);

  const lineError = (l: Line, d: ReturnType<typeof derive>) => ({
    product: !l.partId ? t`Choose a product` : undefined,
    quantity: !(d.qty > 0) ? t`Enter a quantity above 0` : undefined,
    cost: d.cost === null || d.cost < 0 ? t`Enter the cost price` : undefined
  });

  const hasErrors =
    !locationId ||
    lines.some((l, i) => Object.values(lineError(l, derived[i])).some(Boolean));

  const reset = () => {
    setLines([newLine()]);
    setSupplierId(null);
    setBillNumber('');
    setNote('');
    setShowErrors(false);
    setServerError(null);
  };

  const save = async () => {
    setSaved(null);
    setServerError(null);
    if (hasErrors) {
      setShowErrors(true);
      return;
    }
    setSaving(true);
    try {
      await api.post(PURCHASES_URL, {
        date: localIso(date ?? new Date()),
        location_id: Number(locationId),
        supplier_id: supplierId ? Number(supplierId) : null,
        bill_number: billNumber,
        note,
        lines: lines.map((l, i) => {
          const d = derived[i];
          return {
            part_id: l.partId,
            quantity: l.quantity,
            sale_unit_id: l.unit === 'base' ? null : Number(l.unit),
            cost_per_unit: l.cost,
            // sent only when the user changed it: the server never rewrites a
            // product price otherwise
            selling_price: d.edited ? d.price : null
          };
        })
      });
      setSaved(
        t`Purchase saved: ${lines.length} line(s), ${String(formatQty(totalPieces))} pieces added to stock.`
      );
      queryClient.invalidateQueries({ queryKey: ['stationery-purchase-history'] });
      queryClient.invalidateQueries({
        queryKey: ['stationery-purchase-part-info']
      });
      reset();
    } catch (err: any) {
      const detail = err?.response?.data?.detail;
      setServerError(
        typeof detail === 'string'
          ? detail
          : t`Could not save the purchase. Nothing was saved.`
      );
    } finally {
      setSaving(false);
    }
  };

  const unitLine = lines.find((l) => l.key === unitModalLine) ?? null;

  return (
    <Paper p='md' withBorder>
      <Stack gap='md'>
        <div>
          <Title order={4}>{t`New Purchase`}</Title>
          <Text size='sm' c='dimmed'>
            {t`Add stock you bought. Stock is saved in pieces.`}
          </Text>
        </div>

        {saved && (
          <Alert color='green' withCloseButton onClose={() => setSaved(null)}>
            <Group gap='xs'>
              <Text size='sm'>{saved}</Text>
              <Anchor
                component='button'
                size='sm'
                onClick={() => navigate('/purchasing/index/purchase-history')}
              >
                {t`View purchase history`}
              </Anchor>
            </Group>
          </Alert>
        )}
        {serverError && (
          <Alert color='red' title={t`Not saved`}>
            {serverError}
          </Alert>
        )}

        <SimpleGrid cols={{ base: 1, sm: 2, lg: 4 }}>
          <DateInput
            label={t`Date`}
            valueFormat='YYYY-MM-DD'
            value={date}
            maxDate={new Date()}
            onChange={(v) => setDate(v ? new Date(v) : null)}
          />
          <Select
            label={t`Location`}
            placeholder={t`Select location`}
            searchable
            required
            data={(locations.data ?? []).map((l: any) => ({
              value: String(l.pk),
              label: l.pathstring || l.name
            }))}
            value={locationId}
            onChange={setLocationId}
            error={showErrors && !locationId ? t`Choose a location` : undefined}
          />
          <div>
            <Select
              label={t`Supplier (optional)`}
              placeholder={t`Select supplier`}
              searchable
              clearable
              data={(suppliers.data ?? []).map((s: any) => ({
                value: String(s.pk),
                label: s.name
              }))}
              value={supplierId}
              onChange={setSupplierId}
            />
            <Anchor
              component='button'
              size='xs'
              onClick={() => setSupplierModal(true)}
            >
              {t`+ Add supplier`}
            </Anchor>
          </div>
          <TextInput
            label={t`Bill number (optional)`}
            placeholder={t`e.g. INV-2041`}
            value={billNumber}
            onChange={(e) => setBillNumber(e.currentTarget.value)}
          />
        </SimpleGrid>
        <TextInput
          label={t`Note (optional)`}
          placeholder={t`e.g. Opening stock, Dec delivery`}
          value={note}
          onChange={(e) => setNote(e.currentTarget.value)}
        />

        <Stack gap='sm'>
          {lines.map((l, i) => {
            const d = derived[i];
            const errs: Partial<ReturnType<typeof lineError>> = showErrors
              ? lineError(l, d)
              : {};
            const unitName = d.opt?.label ?? l.partUnits ?? '';
            return (
              <Paper key={l.key} withBorder p='sm'>
                <Stack gap='xs'>
                  <Flex
                    direction={{ base: 'column-reverse', sm: 'row' }}
                    align={{ base: 'flex-end', sm: 'flex-start' }}
                    gap='xs'
                    w='100%'
                  >
                    <SimpleGrid
                      cols={{ base: 1, sm: 2, lg: 5 }}
                      style={{ flex: 1, minWidth: 0 }}
                      w='100%'
                    >
                      <PartSelect
                        line={l}
                        error={errs.product}
                        onPick={(id, name, units) =>
                          updateLine(l.key, {
                            partId: id,
                            partName: name,
                            partUnits: units,
                            unit: 'base',
                            price: null
                          })
                        }
                      />
                      <NumberInput
                        label={t`Quantity`}
                        min={0}
                        decimalScale={3}
                        value={l.quantity}
                        onChange={(v) =>
                          updateLine(l.key, {
                            quantity: v === '' ? '' : Number(v)
                          })
                        }
                        error={errs.quantity}
                      />
                      <div>
                        <Select
                          label={t`Unit`}
                          placeholder={t`Unit`}
                          data={d.options.map((o) => ({
                            value: o.value,
                            label: o.label
                          }))}
                          value={l.unit}
                          allowDeselect={false}
                          disabled={!l.partId}
                          onChange={(val) =>
                            updateLine(l.key, {
                              unit: val ?? 'base',
                              price: null
                            })
                          }
                        />
                        {l.partId && (
                          <Anchor
                            component='button'
                            size='xs'
                            onClick={() => setUnitModalLine(l.key)}
                          >
                            {t`+ Add unit`}
                          </Anchor>
                        )}
                      </div>
                      <NumberInput
                        label={t`Cost price (per unit)`}
                        min={0}
                        decimalScale={2}
                        value={l.cost}
                        onChange={(v) =>
                          updateLine(l.key, { cost: v === '' ? '' : Number(v) })
                        }
                        error={errs.cost}
                      />
                      <NumberInput
                        label={t`Selling price (per unit)`}
                        min={0}
                        decimalScale={2}
                        value={d.price ?? ''}
                        onChange={(v) =>
                          updateLine(l.key, { price: v === '' ? '' : Number(v) })
                        }
                        description={
                          d.current !== null
                            ? t`current: ${formatMoney(d.current)}`
                            : l.partId
                              ? t`no price set yet`
                              : undefined
                        }
                        styles={
                          d.edited
                            ? { input: { borderColor: 'var(--mantine-color-orange-6)' } }
                            : undefined
                        }
                      />
                    </SimpleGrid>
                    <ActionIcon
                      variant='subtle'
                      color='gray'
                      aria-label={t`Remove line`}
                      mt={{ base: 0, sm: 26 }}
                      disabled={lines.length === 1}
                      onClick={() =>
                        setLines((ls) =>
                          ls.length > 1 ? ls.filter((x) => x.key !== l.key) : ls
                        )
                      }
                    >
                      <IconX size={18} />
                    </ActionIcon>
                  </Flex>

                  {l.partId && d.info && (
                    <Paper
                      p='xs'
                      bg='var(--mantine-color-default-hover)'
                      withBorder
                    >
                      <Group gap='md' wrap='wrap'>
                        <Text size='xs'>
                          {t`Adds`}{' '}
                          <b>
                            {formatQty(d.pieces)} {d.info.baseUnit}
                          </b>
                          {d.factor !== 1 &&
                            ` (${formatQty(d.qty)} × ${formatQty(d.factor)})`}
                        </Text>
                        <Text size='xs'>
                          {t`Cost per`} {d.info.baseUnit}{' '}
                          <b>
                            {d.costPiece === null ? '-' : formatMoney(d.costPiece)}
                          </b>
                        </Text>
                        <Text size='xs'>
                          {t`Selling`}:{' '}
                          {d.options.map((o, idx) => {
                            const shown =
                              o.value === l.unit && d.price !== null
                                ? d.price
                                : o.price;
                            return (
                              <span key={o.value}>
                                {idx > 0 && ' · '}
                                <b>
                                  {o.label}{' '}
                                  {shown === null ? '-' : formatMoney(shown)}
                                </b>
                              </span>
                            );
                          })}
                        </Text>
                        {d.margin !== null && (
                          <Text
                            size='xs'
                            fw={600}
                            c={d.below ? 'red' : 'green'}
                          >
                            {t`Profit on cost`} {d.margin.toFixed(1)}%
                            {d.below && ` (${t`selling below cost`})`}
                          </Text>
                        )}
                        {d.edited && d.price !== null && (
                          <Text size='xs' fw={600} c='orange'>
                            {d.current === null
                              ? t`Price will be set: ${String(formatMoney(d.price))} (${unitName})`
                              : t`Product price will be updated: ${String(formatMoney(d.current))} → ${String(formatMoney(d.price))} (${unitName})`}
                          </Text>
                        )}
                        {dupOf(i) !== null && (
                          <Text size='xs' fw={600} c='yellow.8'>
                            {t`Already on line ${String((dupOf(i) ?? 0) + 1)}`}
                          </Text>
                        )}
                      </Group>
                    </Paper>
                  )}
                </Stack>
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

        <Group justify='space-between' align='center'>
          <Text size='sm' c='dimmed'>
            {lines.length} {lines.length === 1 ? t`line` : t`lines`} ·{' '}
            {formatQty(totalPieces)} {t`pieces`}
            <Text span fw={700} fz='xl' c='var(--mantine-color-text)' ml='md'>
              {formatMoney(totalCost)}
            </Text>
          </Text>
          <Group>
            <Button variant='default' onClick={reset}>
              {t`Cancel`}
            </Button>
            <Button onClick={save} loading={saving}>
              {t`Save purchase`}
            </Button>
          </Group>
        </Group>
      </Stack>

      <AddSupplierModal
        opened={supplierModal}
        onClose={() => setSupplierModal(false)}
        onAdded={async (id) => {
          await queryClient.invalidateQueries({
            queryKey: ['stationery-purchase-suppliers']
          });
          setSupplierId(String(id));
        }}
      />
      <AddUnitModal
        opened={!!unitLine}
        partId={unitLine?.partId ?? null}
        partName={unitLine?.partName ?? ''}
        onClose={() => setUnitModalLine(null)}
        onAdded={() =>
          queryClient.invalidateQueries({
            queryKey: ['stationery-purchase-part-info', unitLine?.partId]
          })
        }
      />
    </Paper>
  );
}
