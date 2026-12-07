"""Shared stock-mutation + SaleTypeMovement creation logic, used by every
endpoint that records a sale-type-tagged stock movement (plain record-sale
and the B2B-credit-with-invoice flow). Must be called from inside a caller-
owned transaction.atomic() block — this function does not open its own, so
that callers can extend the same transaction to cover invoice creation.
"""

from stock.status_codes import StockHistoryCode

from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.utils import timezone

from .models import PartSaleUnit, Purchase, PurchaseLine, SaleTypeMovement

# Sale types that decrease stock (StockItem.take_stock)
OUTBOUND_TYPES = {
    SaleTypeMovement.SaleType.B2B_CREDIT,
    SaleTypeMovement.SaleType.B2C_CASH,
    SaleTypeMovement.SaleType.B2C_ONLINE,
    SaleTypeMovement.SaleType.GIFT,
}

TRACKING_CODE_BY_SALE_TYPE = {
    SaleTypeMovement.SaleType.B2B_CREDIT: StockHistoryCode.SENT_TO_CUSTOMER,
    SaleTypeMovement.SaleType.B2C_CASH: StockHistoryCode.STOCK_REMOVE,
    SaleTypeMovement.SaleType.B2C_ONLINE: StockHistoryCode.STOCK_REMOVE,
    SaleTypeMovement.SaleType.GIFT: StockHistoryCode.STOCK_REMOVE,
    SaleTypeMovement.SaleType.RESTOCK: StockHistoryCode.STOCK_ADD,
    SaleTypeMovement.SaleType.CORRECTION: StockHistoryCode.STOCK_COUNT,
}


class InvalidSaleUnitError(Exception):
    """Raised when a sale_unit_id doesn't resolve to a PartSaleUnit for the
    stock item's part.
    """


def resolve_sale_quantity(*, stock_item, quantity, unit_value, sale_unit_id):
    """Convert a cashier-entered (quantity, unit_value) pair into base units
    (Part.units), using the PartSaleUnit the cashier picked.

    quantity is in the chosen sale unit (e.g. "2 packets"); unit_value is
    the price per that sale unit (e.g. price per packet). Returns
    (quantity, unit_value) already in base units when sale_unit_id is set,
    so the stock-sufficiency check and record_sale_movement() downstream
    never need to know a sale unit was involved. Omitting sale_unit_id is a
    no-op — quantity/unit_value are returned unchanged, exactly today's
    base-unit-only behaviour.
    """
    if not sale_unit_id:
        return quantity, unit_value

    try:
        sale_unit = PartSaleUnit.objects.get(pk=sale_unit_id, part=stock_item.part)
    except (PartSaleUnit.DoesNotExist, ValueError, TypeError):
        raise InvalidSaleUnitError('Invalid sale_unit_id for this part')

    return quantity * sale_unit.conversion_factor, unit_value / sale_unit.conversion_factor


class SaleRecordingError(Exception):
    """Raised when the underlying stock mutation fails. Callers should catch
    this from inside their transaction.atomic() block so the whole
    transaction (stock + movement + anything built on top, e.g. an invoice)
    rolls back together.
    """


def record_sale_movement(
    *,
    stock_item,
    sale_type,
    quantity,
    unit_value,
    customer,
    user,
    notes='',
    sale_date=None,
    reduce_stock=True,
):
    """Mutate stock and create the corresponding SaleTypeMovement row.

    Caller is responsible for: validating sale_type is a known value,
    validating quantity > 0, validating customer for b2b_credit, checking
    stock sufficiency for outbound types, and wrapping this call in
    transaction.atomic().
    """
    tracking_code = TRACKING_CODE_BY_SALE_TYPE[sale_type]

    if sale_date is not None:
        tag = f'Backdated sale ({sale_date.isoformat()})'
        if not reduce_stock:
            tag += ', stock not reduced'
        notes = f'{notes} {tag}'.strip()

    if not reduce_stock:
        # Backdated sale already reflected in the stock count: record it
        # without moving stock, with a tracking entry that changes nothing.
        ok = True
    elif sale_type in OUTBOUND_TYPES:
        ok = stock_item.take_stock(
            quantity,
            user,
            code=tracking_code,
            notes=notes,
            record_tracking=False,
        )
    else:
        ok = stock_item.add_stock(quantity, user, notes=notes)

    if not ok:
        raise SaleRecordingError('Stock update failed')

    if not reduce_stock:
        tracking_entry = stock_item.add_tracking_entry(
            tracking_code,
            user,
            notes=notes,
            deltas={'quantity': float(stock_item.quantity)},
        )
    elif sale_type in OUTBOUND_TYPES:
        tracking_entry = stock_item.add_tracking_entry(
            tracking_code,
            user,
            notes=notes,
            deltas={'removed': float(quantity), 'quantity': float(stock_item.quantity)},
        )
    else:
        # add_stock() already created its own tracking entry via
        # add_tracking_entry() internally — fetch that same entry
        # rather than creating a second one.
        tracking_entry = stock_item.tracking_info.order_by('-date').first()

    return SaleTypeMovement.objects.create(
        tracking_entry=tracking_entry,
        part=stock_item.part,
        sale_type=sale_type,
        quantity=quantity,
        unit_value=unit_value,
        total_value=unit_value * quantity,
        customer=customer,
        notes=notes,
        created_by=user,
        sale_date=sale_date,
    )


class PurchaseValidationError(Exception):
    """A purchase request is invalid. Nothing has been saved."""


def _dec(value, label, *, minimum_exclusive=None, minimum=None):
    try:
        number = Decimal(str(value))
        if not number.is_finite():
            raise InvalidOperation
    except (InvalidOperation, TypeError, ValueError):
        raise PurchaseValidationError(f'{label} must be a number')
    if abs(number) >= Decimal('1e10'):
        raise PurchaseValidationError(f'{label} is too large')
    if minimum_exclusive is not None and number <= minimum_exclusive:
        raise PurchaseValidationError(f'{label} must be greater than {minimum_exclusive}')
    if minimum is not None and number < minimum:
        raise PurchaseValidationError(f'{label} must not be negative')
    return number


def _current_base_price(part):
    from part.models import PartSellPriceBreak

    row = PartSellPriceBreak.objects.filter(part=part, quantity=1).first()
    return row.price.amount if row is not None and row.price is not None else None


def create_purchase(*, user, data):
    """Create a Purchase with its lines and stock, all or nothing.

    data: date (ISO, optional), location_id, supplier_id (optional),
    bill_number, note, lines: [{part_id, quantity, sale_unit_id (null = the
    product's base unit), cost_per_unit, selling_price (optional)}].

    Per line: a new StockItem at the location holding the quantity in BASE
    units with purchase_price = cost per piece, and a PurchaseLine cost-history
    row. selling_price is written back to the product only when given AND
    different from the current price (base unit: the quantity-1 sale price
    break; other units: PartSaleUnit.price). Raises PurchaseValidationError
    before anything is written when any line is invalid.
    """
    from company.models import Company
    from part.models import Part, PartSellPriceBreak
    from stock.models import StockItem, StockLocation

    # ---- validate everything first (no writes) ----
    try:
        location = StockLocation.objects.get(pk=data.get('location_id'))
    except (StockLocation.DoesNotExist, ValueError, TypeError):
        raise PurchaseValidationError('location_id is required and must be an existing location')

    supplier = None
    if data.get('supplier_id') not in (None, ''):
        try:
            supplier = Company.objects.get(pk=data.get('supplier_id'), is_supplier=True)
        except (Company.DoesNotExist, ValueError, TypeError):
            raise PurchaseValidationError('supplier_id must be an existing supplier')

    raw_date = data.get('date')
    if raw_date:
        try:
            purchase_date = date.fromisoformat(str(raw_date)[:10])
        except ValueError:
            raise PurchaseValidationError('date must be YYYY-MM-DD')
        # The server runs on UTC (no INVENTREE_TIMEZONE) while the shop is ahead of
        # it (Nepal is UTC+5:45), so the shop's "today" can be one day past the
        # server's date in the early morning. Allow one day of slack.
        if purchase_date > timezone.localdate() + timedelta(days=1):
            raise PurchaseValidationError('date cannot be in the future')
    else:
        purchase_date = timezone.localdate()

    raw_lines = data.get('lines')
    if not isinstance(raw_lines, list) or not raw_lines:
        raise PurchaseValidationError('Add at least one line')

    parsed = []
    for index, raw in enumerate(raw_lines, start=1):
        label = f'Line {index}'
        if not isinstance(raw, dict):
            raise PurchaseValidationError(f'{label}: invalid line')
        try:
            part = Part.objects.get(pk=raw.get('part_id'))
        except (Part.DoesNotExist, ValueError, TypeError):
            raise PurchaseValidationError(f'{label}: product is required')

        quantity = _dec(raw.get('quantity'), f'{label}: quantity', minimum_exclusive=Decimal('0'))
        cost_per_unit = _dec(raw.get('cost_per_unit'), f'{label}: cost price', minimum=Decimal('0'))

        sale_unit = None
        if raw.get('sale_unit_id') not in (None, ''):
            try:
                sale_unit = PartSaleUnit.objects.get(pk=raw.get('sale_unit_id'), part=part)
            except (PartSaleUnit.DoesNotExist, ValueError, TypeError):
                raise PurchaseValidationError(f'{label}: unit does not belong to this product')
        pieces_per_unit = sale_unit.conversion_factor if sale_unit else Decimal('1')
        unit_name = sale_unit.name if sale_unit else (part.units or 'pcs')

        selling_price = None
        if raw.get('selling_price') not in (None, ''):
            selling_price = _dec(raw.get('selling_price'), f'{label}: selling price', minimum=Decimal('0'))

        pieces = quantity * pieces_per_unit
        parsed.append({
            'part': part,
            'sale_unit': sale_unit,
            'unit_name': unit_name,
            'pieces_per_unit': pieces_per_unit,
            'quantity': quantity,
            'pieces': pieces,
            'cost_per_unit': cost_per_unit,
            'cost_per_piece': cost_per_unit / pieces_per_unit,
            'selling_price': selling_price,
        })

    # ---- write everything in one transaction ----
    with transaction.atomic():
        purchase = Purchase.objects.create(
            date=purchase_date,
            location=location,
            supplier=supplier,
            bill_number=(data.get('bill_number') or '').strip()[:100],
            note=(data.get('note') or '').strip()[:500],
            created_by=user,
        )

        for line in parsed:
            part = line['part']
            item = StockItem(
                part=part,
                location=location,
                quantity=line['pieces'],
                purchase_price=line['cost_per_piece'],
            )
            item.save(user=user, notes=f'Purchase #{purchase.pk}')

            written_price = None
            new_price = line['selling_price']
            if new_price is not None:
                sale_unit = line['sale_unit']
                current = sale_unit.price if sale_unit else _current_base_price(part)
                if current is None or current != new_price:
                    if sale_unit:
                        sale_unit.price = new_price
                        try:
                            sale_unit.full_clean()
                        except DjangoValidationError as exc:
                            # raised inside atomic(): everything above rolls back
                            raise PurchaseValidationError(
                                f'{line["part"].name}: selling price is not valid ({exc.messages[0]})'
                            )
                        sale_unit.save(update_fields=['price'])
                    else:
                        PartSellPriceBreak.objects.update_or_create(
                            part=part, quantity=1, defaults={'price': new_price}
                        )
                    written_price = new_price

            PurchaseLine.objects.create(
                purchase=purchase,
                part=part,
                sale_unit=line['sale_unit'],
                unit_name=line['unit_name'],
                pieces_per_unit=line['pieces_per_unit'],
                quantity=line['quantity'],
                pieces=line['pieces'],
                cost_per_unit=line['cost_per_unit'],
                cost_per_piece=line['cost_per_piece'],
                selling_price=written_price,
                stock_item=item,
            )

    return purchase


def _fmt(number):
    """100.00000 -> '100', 2.50 -> '2.5'"""
    text = f'{Decimal(number):f}'
    return text.rstrip('0').rstrip('.') if '.' in text else text


class TransferError(Exception):
    """A transfer request is invalid or cannot be served. Nothing has been moved."""


def _in_stock_items(part, location):
    """Items of this part held exactly at this location, oldest first."""
    from stock.models import StockItem

    return list(
        StockItem.objects.filter(StockItem.IN_STOCK_FILTER, part=part, location=location, quantity__gt=0)
        .order_by('pk')
    )


def available_pieces(part, location):
    return sum((item.quantity for item in _in_stock_items(part, location)), Decimal('0'))


def transfer_stock(*, user, data):
    """Move stock between two locations, all or nothing.

    data: from_location_id, to_location_id (must differ), note (optional),
    lines: [{part_id, quantity, sale_unit_id (null = base unit)}].

    Each line is converted to pieces (quantity x the unit's conversion
    factor); the result must be a whole number of pieces. Lines for the same
    product are checked together against what the From location holds. Stock
    is drawn oldest item first, splitting the last item if needed. Everything
    is validated before anything moves; the moves run in one transaction.
    Returns a list of {part_id, part_name, unit_name, quantity, pieces}.
    """
    from part.models import Part
    from stock.models import StockLocation

    def get_location(key, label):
        try:
            return StockLocation.objects.get(pk=data.get(key))
        except (StockLocation.DoesNotExist, ValueError, TypeError):
            raise TransferError(f'{label} location is required and must exist')

    source = get_location('from_location_id', 'From')
    target = get_location('to_location_id', 'To')
    if source.pk == target.pk:
        raise TransferError('From and To locations must be different')

    raw_lines = data.get('lines')
    if not isinstance(raw_lines, list) or not raw_lines:
        raise TransferError('Add at least one line')

    parsed = []
    demand = {}
    for index, raw in enumerate(raw_lines, start=1):
        label = f'Line {index}'
        if not isinstance(raw, dict):
            raise TransferError(f'{label}: invalid line')
        try:
            part = Part.objects.get(pk=raw.get('part_id'))
        except (Part.DoesNotExist, ValueError, TypeError):
            raise TransferError(f'{label}: product is required')
        try:
            quantity = _dec(raw.get('quantity'), f'{label}: quantity', minimum_exclusive=Decimal('0'))
        except PurchaseValidationError as exc:
            raise TransferError(str(exc))
        sale_unit = None
        if raw.get('sale_unit_id') not in (None, ''):
            try:
                sale_unit = PartSaleUnit.objects.get(pk=raw.get('sale_unit_id'), part=part)
            except (PartSaleUnit.DoesNotExist, ValueError, TypeError):
                raise TransferError(f'{label}: unit does not belong to this product')
        per = sale_unit.conversion_factor if sale_unit else Decimal('1')
        pieces = quantity * per
        if pieces != pieces.to_integral_value():
            raise TransferError(f'{label}: {_fmt(quantity)} {sale_unit.name if sale_unit else "pcs"} is not a whole number of pieces')
        demand[part.pk] = demand.get(part.pk, Decimal('0')) + pieces
        parsed.append({'part': part, 'unit_name': sale_unit.name if sale_unit else (part.units or 'pcs'),
                       'quantity': quantity, 'pieces': pieces, 'label': label})

    for line in parsed:
        have = available_pieces(line['part'], source)
        if demand[line['part'].pk] > have:
            raise TransferError(
                f"{line['label']}: only {_fmt(have)} pcs of {line['part'].name} in {source.name}, "
                f"{_fmt(demand[line['part'].pk])} requested"
            )

    note = str(data.get('note') or '').strip()[:250]
    notes = f'Transfer to {target.name}' + (f': {note}' if note else '')
    with transaction.atomic():
        for line in parsed:
            remaining = line['pieces']
            for item in _in_stock_items(line['part'], source):
                if remaining <= 0:
                    break
                take = min(item.quantity, remaining)
                if not item.move(target, notes, user, quantity=take):
                    raise TransferError(f"{line['label']}: could not move {line['part'].name}")
                remaining -= take
            if remaining > 0:
                raise TransferError(f"{line['label']}: stock changed while moving, nothing was moved")
    return [
        {'part_id': l['part'].pk, 'part_name': l['part'].name, 'unit_name': l['unit_name'],
         'quantity': _fmt(l['quantity']), 'pieces': _fmt(l['pieces'])}
        for l in parsed
    ]
