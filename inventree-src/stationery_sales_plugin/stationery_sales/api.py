"""API endpoints for recording sale-type-tagged stock movements and
managing B2B receivables (invoices/payments).
"""

from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import CharField, Count, Sum
from django.db.models.functions import Cast, Coalesce
from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from company.models import Company
from stock.models import StockItem

from .models import (
    Invoice,
    InvoiceLineItem,
    Payment,
    PartSaleUnit,
    Purchase,
    SaleTypeMovement,
)
from .services import (
    OUTBOUND_TYPES,
    InsufficientStockError,
    InvalidSaleUnitError,
    PurchaseValidationError,
    SaleRecordingError,
    create_purchase,
    record_part_sale,
    record_sale_movement,
    resolve_sale_quantity,
    total_available,
)

# A sale that took stock from several stock items has one movement row per
# item, all sharing a sale_group. Count each sale once: group when there is
# one, otherwise the row is its own sale. Both sides cast to text because a
# UUID and an integer cannot be mixed in Coalesce.
DISTINCT_SALES = Count(
    Coalesce(Cast('sale_group', CharField()), Cast('id', CharField())), distinct=True
)


def _find_part(raw_id):
    from part.models import Part

    try:
        return Part.objects.get(pk=raw_id)
    except (Part.DoesNotExist, ValueError, TypeError):
        return None


class SaleProductListView(APIView):
    """GET: products that can be sold now, one row per product (not per stock
    item), for the New Sale picker.

    Query params: search (name contains), limit (default 20, max 100).
    Each row: part_id, name, units, total_quantity (all in-stock items added
    up), breakdown [{location, quantity}] in the order a sale takes the stock
    (default location first), cost_per_piece (the "below cost" rule: first item
    the sale takes from, else the highest cost, else null).
    """

    permission_classes = [IsAuthenticated]

    def get(self, request):
        from part.models import Part

        from .services import sale_candidates, sale_cost_per_piece

        search = (request.query_params.get('search') or '').strip()
        try:
            limit = int(request.query_params.get('limit', 20))
        except ValueError:
            return Response({'detail': 'Invalid limit'}, status=status.HTTP_400_BAD_REQUEST)
        if limit <= 0 or limit > 100:
            return Response({'detail': 'limit must be between 1 and 100'}, status=status.HTTP_400_BAD_REQUEST)

        in_stock_parts = StockItem.objects.filter(StockItem.IN_STOCK_FILTER, quantity__gt=0).values('part')
        parts = Part.objects.filter(pk__in=in_stock_parts, active=True)
        if search:
            parts = parts.filter(name__icontains=search)

        rows = []
        for part in parts.order_by('name')[:limit]:
            items = sale_candidates(part)
            breakdown = {}
            for item in items:
                name = item.location.name if item.location else ''
                breakdown[name] = breakdown.get(name, Decimal('0')) + item.quantity
            cost = sale_cost_per_piece(part)
            rows.append({
                'part_id': part.pk,
                'name': part.name,
                'units': part.units or '',
                'total_quantity': str(sum((i.quantity for i in items), Decimal('0'))),
                'breakdown': [{'location': k, 'quantity': str(v)} for k, v in breakdown.items()],
                'cost_per_piece': str(cost) if cost is not None else None,
            })
        return Response(rows)


def _describe_movements(pairs):
    """[(movement, stock_item)] -> the list the API returns, so the screen can
    say where the stock came from."""
    return [
        {
            'id': movement.id,
            'stock_item_id': item.pk,
            'location_id': item.location_id,
            'location': item.location.name if item.location else '',
            'quantity': str(movement.quantity),
        }
        for movement, item in pairs
    ]


def _parse_date_range(params):
    """Parse optional date_from/date_to query params (ISO YYYY-MM-DD).

    Returns (date_from, date_to, error_response). error_response is None on
    success; if set, the caller should return it immediately.
    """
    date_from = date_to = None

    raw_from = params.get('date_from')
    if raw_from:
        try:
            date_from = date.fromisoformat(raw_from)
        except ValueError:
            return None, None, Response(
                {'detail': 'Invalid date_from'}, status=status.HTTP_400_BAD_REQUEST
            )

    raw_to = params.get('date_to')
    if raw_to:
        try:
            date_to = date.fromisoformat(raw_to)
        except ValueError:
            return None, None, Response(
                {'detail': 'Invalid date_to'}, status=status.HTTP_400_BAD_REQUEST
            )

    if date_from and date_to and date_from > date_to:
        return None, None, Response(
            {'detail': 'date_from must not be after date_to'}, status=status.HTTP_400_BAD_REQUEST
        )

    return date_from, date_to, None


def _parse_backdate(request):
    """Read the superuser-only `sale_date` / `reduce_stock` options.

    Returns (sale_date, reduce_stock, error_response). Anyone but a superuser
    who sends a sale_date, or reduce_stock=false, gets 403 and nothing is
    saved. sale_date may be at most one day after the server's date (the
    server runs on UTC while the shop is ahead of it); there is no lower
    limit.
    """
    data = request.data
    raw_date = data.get('sale_date')
    raw_reduce = data.get('reduce_stock', True)
    reduce_stock = not (
        raw_reduce is False or str(raw_reduce).strip().lower() in ('false', '0', 'no')
    )

    if (raw_date or not reduce_stock) and not request.user.is_superuser:
        return None, True, Response(
            {'detail': 'Only a superuser can backdate a sale or skip the stock change'},
            status=status.HTTP_403_FORBIDDEN,
        )

    sale_date = None
    if raw_date:
        try:
            sale_date = date.fromisoformat(str(raw_date)[:10])
        except ValueError:
            return None, True, Response(
                {'detail': 'sale_date must be YYYY-MM-DD'}, status=status.HTTP_400_BAD_REQUEST
            )
        if sale_date > timezone.localdate() + timedelta(days=1):
            return None, True, Response(
                {'detail': 'sale_date cannot be in the future'}, status=status.HTTP_400_BAD_REQUEST
            )
    return sale_date, reduce_stock, None


class RecordSaleView(APIView):
    """POST body: stock_item_id OR part_id, sale_type, quantity, unit_value
    (optional, default 0), customer_id (required for b2b_credit), notes
    (optional).

    part_id (outbound types only) lets the server pick the stock: the default
    sale location first, then the rest, splitting across stock items when one
    item is not enough. stock_item_id keeps working exactly as before (one
    item). The reply has `id` (first movement), `sale_group` and `movements`
    (which stock item and location each piece came from).
    """

    permission_classes = [IsAuthenticated]

    def post(self, request):
        data = request.data

        sale_date, reduce_stock, error = _parse_backdate(request)
        if error:
            return error

        stock_item = None
        part = None
        if data.get('stock_item_id') not in (None, ''):
            try:
                stock_item = StockItem.objects.get(pk=data.get('stock_item_id'))
            except (StockItem.DoesNotExist, ValueError, TypeError):
                return Response(
                    {'detail': 'stock_item_id is required and must reference an existing stock item'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
        elif data.get('part_id') not in (None, ''):
            part = _find_part(data.get('part_id'))
            if part is None:
                return Response(
                    {'detail': 'part_id must reference an existing part'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
        else:
            return Response(
                {'detail': 'stock_item_id is required and must reference an existing stock item'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        sale_type = data.get('sale_type')
        if sale_type not in SaleTypeMovement.SaleType.values:
            return Response({'detail': 'Invalid sale_type'}, status=status.HTTP_400_BAD_REQUEST)

        if part is not None and sale_type not in OUTBOUND_TYPES:
            return Response(
                {'detail': 'part_id can only be used for sales and gifts; restock and correction need a stock_item_id'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            quantity = Decimal(str(data.get('quantity')))
            if quantity <= 0:
                raise InvalidOperation
        except (InvalidOperation, TypeError):
            return Response(
                {'detail': 'quantity must be a positive number'}, status=status.HTTP_400_BAD_REQUEST
            )

        try:
            unit_value = Decimal(str(data.get('unit_value', 0)))
        except InvalidOperation:
            return Response({'detail': 'Invalid unit_value'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            quantity, unit_value = resolve_sale_quantity(
                stock_item=stock_item,
                part=part,
                quantity=quantity,
                unit_value=unit_value,
                sale_unit_id=data.get('sale_unit_id'),
            )
        except InvalidSaleUnitError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        if sale_type == SaleTypeMovement.SaleType.GIFT and unit_value <= 0:
            return Response(
                {'detail': 'unit_value is required and must be greater than zero for gift movements'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        customer = None
        if sale_type == SaleTypeMovement.SaleType.B2B_CREDIT:
            customer_id = data.get('customer_id')
            if not customer_id:
                return Response(
                    {'detail': 'customer_id is required for b2b_credit'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            try:
                customer = Company.objects.get(pk=customer_id, is_customer=True)
            except (Company.DoesNotExist, ValueError, TypeError):
                return Response({'detail': 'Invalid customer_id'}, status=status.HTTP_400_BAD_REQUEST)

        if part is not None:
            # Fast early answer; the locked check inside the transaction is the real one.
            if reduce_stock and total_available(part) < quantity:
                return Response(
                    {'detail': 'Insufficient stock for this movement'}, status=status.HTTP_400_BAD_REQUEST
                )
            try:
                with transaction.atomic():
                    pairs = record_part_sale(
                        part=part,
                        sale_type=sale_type,
                        quantity=quantity,
                        unit_value=unit_value,
                        customer=customer,
                        user=request.user,
                        notes=data.get('notes', ''),
                        sale_date=sale_date,
                        reduce_stock=reduce_stock,
                    )
            except InsufficientStockError:
                return Response(
                    {'detail': 'Insufficient stock for this movement'}, status=status.HTTP_400_BAD_REQUEST
                )
            except SaleRecordingError:
                return Response({'detail': 'Stock update failed'}, status=status.HTTP_400_BAD_REQUEST)

            return Response(
                {
                    'id': pairs[0][0].id,
                    'sale_group': str(pairs[0][0].sale_group),
                    'movements': _describe_movements(pairs),
                },
                status=status.HTTP_201_CREATED,
            )

        if reduce_stock and sale_type in OUTBOUND_TYPES and stock_item.quantity < quantity:
            return Response(
                {'detail': 'Insufficient stock for this movement'}, status=status.HTTP_400_BAD_REQUEST
            )

        try:
            with transaction.atomic():
                movement = record_sale_movement(
                    stock_item=stock_item,
                    sale_type=sale_type,
                    quantity=quantity,
                    unit_value=unit_value,
                    customer=customer,
                    user=request.user,
                    notes=data.get('notes', ''),
                    sale_date=sale_date,
                    reduce_stock=reduce_stock,
                )
        except SaleRecordingError:
            return Response({'detail': 'Stock update failed'}, status=status.HTTP_400_BAD_REQUEST)

        return Response(
            {
                'id': movement.id,
                'sale_group': None,
                'movements': _describe_movements([(movement, stock_item)]),
            },
            status=status.HTTP_201_CREATED,
        )


DEFAULT_DUE_DAYS = 30


def _parse_line_items(raw_items, check_stock=True):
    """Validate and parse the `items` array shared by RecordB2BSaleView.

    Each item names either a stock_item_id (that one stock item is used, as
    before) or a part_id (the server picks the stock, default location first).
    Returns (parsed_items, error_response). parsed_items is a list of dicts
    with keys stock_item (StockItem or None), part (Part), quantity (Decimal),
    unit_value (Decimal). error_response is None on success.
    """
    if not isinstance(raw_items, list) or not raw_items:
        return None, Response(
            {'detail': 'items must be a non-empty array'}, status=status.HTTP_400_BAD_REQUEST
        )

    parsed = []
    demand = {}
    for raw in raw_items:
        stock_item = None
        part = None
        try:
            if raw.get('stock_item_id') not in (None, ''):
                stock_item = StockItem.objects.get(pk=raw.get('stock_item_id'))
                part = stock_item.part
            else:
                part = _find_part(raw.get('part_id'))
                if part is None:
                    raise ValueError
        except (StockItem.DoesNotExist, ValueError, TypeError, AttributeError):
            return None, Response(
                {'detail': 'Each item requires a valid stock_item_id'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            quantity = Decimal(str(raw.get('quantity')))
            if quantity <= 0:
                raise InvalidOperation
        except (InvalidOperation, TypeError):
            return None, Response(
                {'detail': 'Each item requires a positive quantity'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            unit_value = Decimal(str(raw.get('unit_value', 0)))
        except InvalidOperation:
            return None, Response(
                {'detail': 'Invalid unit_value'}, status=status.HTTP_400_BAD_REQUEST
            )

        try:
            quantity, unit_value = resolve_sale_quantity(
                stock_item=stock_item,
                part=part,
                quantity=quantity,
                unit_value=unit_value,
                sale_unit_id=raw.get('sale_unit_id'),
            )
        except InvalidSaleUnitError as exc:
            return None, Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        if check_stock and stock_item is not None and stock_item.quantity < quantity:
            return None, Response(
                {'detail': f'Insufficient stock for {stock_item.part.name}'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if stock_item is None:
            demand[part.pk] = demand.get(part.pk, Decimal('0')) + quantity

        parsed.append({
            'stock_item': stock_item,
            'part': part,
            'quantity': quantity,
            'unit_value': unit_value,
        })

    if check_stock:
        # Same product on two lines: check the lines together (fast early answer;
        # the locked pick inside the transaction is the real one).
        for item in parsed:
            if item['stock_item'] is None and total_available(item['part']) < demand[item['part'].pk]:
                return None, Response(
                    {'detail': f"Insufficient stock for {item['part'].name}"},
                    status=status.HTTP_400_BAD_REQUEST,
                )

    return parsed, None


class RecordB2BSaleView(APIView):
    """POST body: items (required, non-empty array of {stock_item_id,
    quantity, unit_value}), customer_id (required, must be an
    is_customer=True Company), due_date (optional, ISO date string;
    defaults to today + 30 days), notes (optional, applied to every line's
    underlying stock movement).

    Atomically: reduces stock and creates a b2b_credit SaleTypeMovement for
    every item, creates one Invoice, creates one InvoiceLineItem per
    movement. All-or-nothing across every line.
    """

    permission_classes = [IsAuthenticated]

    def post(self, request):
        data = request.data

        sale_date, reduce_stock, error = _parse_backdate(request)
        if error:
            return error

        items, error = _parse_line_items(data.get('items'), check_stock=reduce_stock)
        if error:
            return error

        customer_id = data.get('customer_id')
        if not customer_id:
            return Response({'detail': 'customer_id is required'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            customer = Company.objects.get(pk=customer_id, is_customer=True)
        except (Company.DoesNotExist, ValueError, TypeError):
            return Response({'detail': 'Invalid customer_id'}, status=status.HTTP_400_BAD_REQUEST)

        due_date_raw = data.get('due_date')
        if due_date_raw:
            try:
                due_date = date.fromisoformat(due_date_raw)
            except ValueError:
                return Response({'detail': 'Invalid due_date'}, status=status.HTTP_400_BAD_REQUEST)
        else:
            due_date = (sale_date or timezone.localdate()) + timedelta(days=DEFAULT_DUE_DAYS)

        notes = data.get('notes', '')

        try:
            with transaction.atomic():
                movements = []
                for item in items:
                    if item['stock_item'] is not None:
                        movements.append(
                            record_sale_movement(
                                stock_item=item['stock_item'],
                                sale_type=SaleTypeMovement.SaleType.B2B_CREDIT,
                                quantity=item['quantity'],
                                unit_value=item['unit_value'],
                                customer=customer,
                                user=request.user,
                                notes=notes,
                                sale_date=sale_date,
                                reduce_stock=reduce_stock,
                            )
                        )
                    else:
                        movements.extend(
                            movement
                            for movement, _stock in record_part_sale(
                                part=item['part'],
                                sale_type=SaleTypeMovement.SaleType.B2B_CREDIT,
                                quantity=item['quantity'],
                                unit_value=item['unit_value'],
                                customer=customer,
                                user=request.user,
                                notes=notes,
                                sale_date=sale_date,
                                reduce_stock=reduce_stock,
                            )
                        )
                invoice = Invoice.objects.create(
                    customer=customer,
                    **({'invoice_date': sale_date} if sale_date else {}),
                    due_date=due_date,
                    total=sum((m.total_value for m in movements), Decimal('0')),
                    created_by=request.user,
                )
                InvoiceLineItem.objects.bulk_create([
                    InvoiceLineItem(invoice=invoice, sale_type_movement=m) for m in movements
                ])
        except InsufficientStockError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        except SaleRecordingError:
            return Response({'detail': 'Stock update failed'}, status=status.HTTP_400_BAD_REQUEST)

        return Response(
            {
                'invoice_id': invoice.id,
                'reference': invoice.reference,
                'total': str(invoice.total),
                'outstanding': str(invoice.outstanding),
                'status': invoice.status,
                'line_count': len(items),
            },
            status=status.HTTP_201_CREATED,
        )


def _serialize_sale_unit(u):
    return {
        'id': u.id,
        'part_id': u.part_id,
        'name': u.name,
        'conversion_factor': str(u.conversion_factor),
        'is_default': u.is_default,
        'price': str(u.price) if u.price is not None else None,
    }


def _parse_unit_price(raw):
    """Return (price, error). Blank/None means 'no price set'."""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None, None
    try:
        price = Decimal(str(raw))
        if not price.is_finite() or price < 0:
            raise InvalidOperation
    except (InvalidOperation, TypeError):
        return None, 'price must be a non-negative number'
    return price, None


class PartSaleUnitListView(APIView):
    """GET: list sale units, optionally filtered by part_id (used to
    populate the New Sale form's unit dropdown for a chosen product).
    POST body: part_id, name, conversion_factor, price (optional, selling
    price of one unit), is_default (optional, default False).
    """

    permission_classes = [IsAuthenticated]

    def get(self, request):
        units = PartSaleUnit.objects.select_related('part').all()

        part_id = request.query_params.get('part_id')
        if part_id:
            try:
                units = units.filter(part_id=int(part_id))
            except ValueError:
                return Response({'detail': 'Invalid part_id'}, status=status.HTTP_400_BAD_REQUEST)

        return Response([_serialize_sale_unit(u) for u in units])

    def post(self, request):
        data = request.data

        try:
            from part.models import Part

            part = Part.objects.get(pk=data.get('part_id'))
        except (Part.DoesNotExist, ValueError, TypeError):
            return Response(
                {'detail': 'part_id is required and must reference an existing part'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        name = (data.get('name') or '').strip()
        if not name:
            return Response({'detail': 'name is required'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            conversion_factor = Decimal(str(data.get('conversion_factor')))
            if conversion_factor <= 0:
                raise InvalidOperation
        except (InvalidOperation, TypeError):
            return Response(
                {'detail': 'conversion_factor must be a positive number'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        price, price_error = _parse_unit_price(data.get('price'))
        if price_error:
            return Response({'detail': price_error}, status=status.HTTP_400_BAD_REQUEST)

        unit = PartSaleUnit(
            part=part,
            name=name,
            conversion_factor=conversion_factor,
            price=price,
            is_default=bool(data.get('is_default', False)),
            created_by=request.user,
        )
        try:
            unit.full_clean()
        except ValidationError as exc:
            return Response({'detail': exc.message_dict}, status=status.HTTP_400_BAD_REQUEST)
        unit.save()

        return Response({'id': unit.id}, status=status.HTTP_201_CREATED)


class PartSaleUnitDetailView(APIView):
    """PATCH body: any of name, conversion_factor, price (null clears), is_default.
    DELETE: remove the sale unit.
    """

    permission_classes = [IsAuthenticated]

    def patch(self, request, pk):
        try:
            unit = PartSaleUnit.objects.get(pk=pk)
        except PartSaleUnit.DoesNotExist:
            return Response({'detail': 'Sale unit not found'}, status=status.HTTP_404_NOT_FOUND)

        data = request.data

        if 'name' in data:
            name = (data.get('name') or '').strip()
            if not name:
                return Response({'detail': 'name must not be blank'}, status=status.HTTP_400_BAD_REQUEST)
            unit.name = name

        if 'conversion_factor' in data:
            try:
                conversion_factor = Decimal(str(data.get('conversion_factor')))
                if conversion_factor <= 0:
                    raise InvalidOperation
            except (InvalidOperation, TypeError):
                return Response(
                    {'detail': 'conversion_factor must be a positive number'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            unit.conversion_factor = conversion_factor

        if 'price' in data:
            price, price_error = _parse_unit_price(data.get('price'))
            if price_error:
                return Response({'detail': price_error}, status=status.HTTP_400_BAD_REQUEST)
            unit.price = price

        if 'is_default' in data:
            unit.is_default = bool(data.get('is_default'))

        try:
            unit.full_clean()
        except ValidationError as exc:
            return Response({'detail': exc.message_dict}, status=status.HTTP_400_BAD_REQUEST)
        unit.save()

        return Response(_serialize_sale_unit(unit))

    def delete(self, request, pk):
        try:
            unit = PartSaleUnit.objects.get(pk=pk)
        except PartSaleUnit.DoesNotExist:
            return Response({'detail': 'Sale unit not found'}, status=status.HTTP_404_NOT_FOUND)

        unit.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class InvoicePaymentsView(APIView):
    """GET: chronological payment history for one invoice.
    POST body: amount, method (cash/online/cheque), payment_date (optional,
    ISO date, defaults to today), reference (optional).
    """

    permission_classes = [IsAuthenticated]

    def get(self, request, pk):
        try:
            invoice = Invoice.objects.get(pk=pk)
        except Invoice.DoesNotExist:
            return Response({'detail': 'Invoice not found'}, status=status.HTTP_404_NOT_FOUND)

        payments = invoice.payments.order_by('payment_date', 'created_at')
        return Response([
            {
                'id': p.id,
                'amount': str(p.amount),
                'payment_date': p.payment_date.isoformat(),
                'method': p.method,
                'reference': p.reference,
                'recorded_by': p.recorded_by_id,
                'created_at': p.created_at.isoformat(),
            }
            for p in payments
        ])

    def post(self, request, pk):
        data = request.data

        with transaction.atomic():
            try:
                invoice = Invoice.objects.select_for_update().get(pk=pk)
            except Invoice.DoesNotExist:
                return Response({'detail': 'Invoice not found'}, status=status.HTTP_404_NOT_FOUND)

            if invoice.status == Invoice.Status.CANCELLED:
                return Response(
                    {'detail': 'Cannot record a payment against a cancelled invoice'},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            try:
                amount = Decimal(str(data.get('amount')))
            except (InvalidOperation, TypeError):
                return Response({'detail': 'Invalid amount'}, status=status.HTTP_400_BAD_REQUEST)

            if amount <= 0:
                return Response(
                    {'detail': 'amount must be greater than zero'}, status=status.HTTP_400_BAD_REQUEST
                )

            method = data.get('method')
            if method not in Payment.Method.values:
                return Response({'detail': 'Invalid method'}, status=status.HTTP_400_BAD_REQUEST)

            if amount > invoice.outstanding:
                return Response(
                    {'detail': 'Payment exceeds outstanding balance'}, status=status.HTTP_400_BAD_REQUEST
                )

            payment_date_raw = data.get('payment_date')
            if payment_date_raw:
                try:
                    payment_date = date.fromisoformat(payment_date_raw)
                except ValueError:
                    return Response({'detail': 'Invalid payment_date'}, status=status.HTTP_400_BAD_REQUEST)
            else:
                payment_date = timezone.localdate()

            payment = Payment.objects.create(
                invoice=invoice,
                amount=amount,
                payment_date=payment_date,
                method=method,
                reference=data.get('reference', ''),
                recorded_by=request.user,
            )
            invoice.refresh_status()

        return Response(
            {
                'payment_id': payment.id,
                'invoice_status': invoice.status,
                'outstanding': str(invoice.outstanding),
            },
            status=status.HTTP_201_CREATED,
        )


class InvoiceListView(APIView):
    """GET: minimal read-only list of all invoices, for a global
    invoice/receivables list screen. No filtering yet (per scope) — the
    Receivables report endpoint already covers portfolio-wide aggregation;
    this just lists individual invoices.
    """

    permission_classes = [IsAuthenticated]

    def get(self, request):
        invoices = Invoice.objects.select_related('customer').all()

        return Response([
            {
                'id': inv.id,
                'reference': inv.reference,
                'customer_id': inv.customer_id,
                'customer_name': inv.customer.name,
                'invoice_date': inv.invoice_date.isoformat(),
                'due_date': inv.due_date.isoformat(),
                'total': str(inv.total),
                'amount_paid': str(inv.amount_paid),
                'outstanding': str(inv.outstanding),
                'status': inv.status,
                'is_overdue': inv.is_overdue,
                'aging_bucket': inv.aging_bucket,
            }
            for inv in invoices
        ])


class InvoiceDetailView(APIView):
    """GET: full detail for one invoice, including lines and computed
    outstanding/aging.
    """

    permission_classes = [IsAuthenticated]

    def get(self, request, pk):
        try:
            invoice = Invoice.objects.get(pk=pk)
        except Invoice.DoesNotExist:
            return Response({'detail': 'Invoice not found'}, status=status.HTTP_404_NOT_FOUND)

        return Response({
            'id': invoice.id,
            'reference': invoice.reference,
            'customer_id': invoice.customer_id,
            'invoice_date': invoice.invoice_date.isoformat(),
            'due_date': invoice.due_date.isoformat(),
            'total': str(invoice.total),
            'amount_paid': str(invoice.amount_paid),
            'outstanding': str(invoice.outstanding),
            'status': invoice.status,
            'is_overdue': invoice.is_overdue,
            'aging_bucket': invoice.aging_bucket,
            'lines': _group_invoice_lines(invoice.lines.select_related('sale_type_movement__part')),
        })


def _group_invoice_lines(lines):
    """One row per product for display. A split sale has one invoice line per
    stock item it took from (each keeps its own figures); here they are shown
    as one row with the quantity and total added up. Older lines, and lines
    of different sales, stay separate rows.
    """
    rows = []
    by_key = {}
    for line in lines:
        movement = line.sale_type_movement
        key = (movement.sale_group, movement.part_id) if movement.sale_group else None
        row = by_key.get(key) if key else None
        if row is None:
            row = {
                'id': line.id,
                'sale_type_movement_id': line.sale_type_movement_id,
                'sale_type_movement_ids': [],
                'part_id': movement.part_id,
                'part_name': movement.part.name,
                'quantity': Decimal('0'),
                'unit_price': line.unit_price,
                'line_total': Decimal('0'),
            }
            rows.append(row)
            if key:
                by_key[key] = row
        row['sale_type_movement_ids'].append(line.sale_type_movement_id)
        row['quantity'] += line.quantity
        row['line_total'] += line.line_total
    for row in rows:
        row['quantity'] = str(row['quantity'])
        row['unit_price'] = str(row['unit_price'])
        row['line_total'] = str(row['line_total'])
    return rows


class CustomerReceivablesView(APIView):
    """GET: outstanding receivables summary for one customer. Only
    non-cancelled invoices with outstanding > 0 contribute to the total.
    """

    permission_classes = [IsAuthenticated]

    def get(self, request, pk):
        try:
            customer = Company.objects.get(pk=pk, is_customer=True)
        except Company.DoesNotExist:
            return Response({'detail': 'Customer not found'}, status=status.HTTP_404_NOT_FOUND)

        invoices = Invoice.objects.filter(customer=customer).exclude(status=Invoice.Status.CANCELLED)

        outstanding_invoices = [inv for inv in invoices if inv.outstanding > 0]
        total_outstanding = sum((inv.outstanding for inv in outstanding_invoices), Decimal('0'))

        return Response({
            'customer_id': customer.id,
            'total_outstanding': str(total_outstanding),
            'invoices': [
                {
                    'id': inv.id,
                    'reference': inv.reference,
                    'total': str(inv.total),
                    'outstanding': str(inv.outstanding),
                    'status': inv.status,
                    'due_date': inv.due_date.isoformat(),
                    'aging_bucket': inv.aging_bucket,
                }
                for inv in outstanding_invoices
            ],
        })


SALES_REPORT_TYPES = [
    SaleTypeMovement.SaleType.B2B_CREDIT,
    SaleTypeMovement.SaleType.B2C_CASH,
    SaleTypeMovement.SaleType.B2C_ONLINE,
]


class SalesSummaryReportView(APIView):
    """GET: aggregate sales totals (b2b_credit/b2c_cash/b2c_online only —
    gift/restock/correction are never sales) over an optional date range.

    Date filtering is on the sale's effective date: sale_date for a backdated
    sale, otherwise the day it was recorded (created_at).
    'transaction_value' is the booked value at time of sale for all three
    types. 'collected_value' is how much has actually been paid, as of now:
    equal to transaction_value for b2c_cash/b2c_online (no Invoice/Payment
    machinery exists for those types — paid at point of sale by
    construction), and the sum of real Payment rows against the linked
    invoices for b2b_credit.
    """

    permission_classes = [IsAuthenticated]

    def get(self, request):
        date_from, date_to, error = _parse_date_range(request.query_params)
        if error:
            return error

        movements = SaleTypeMovement.objects.with_effective_date().filter(
            sale_type__in=SALES_REPORT_TYPES
        )
        if date_from:
            movements = movements.filter(effective_date__gte=date_from)
        if date_to:
            movements = movements.filter(effective_date__lte=date_to)

        by_type = {
            row['sale_type']: row
            for row in movements.values('sale_type').annotate(
                count=DISTINCT_SALES, qty=Sum('quantity'), value=Sum('total_value')
            )
        }

        b2b_movement_ids = movements.filter(
            sale_type=SaleTypeMovement.SaleType.B2B_CREDIT
        ).values_list('id', flat=True)
        b2b_invoice_ids = InvoiceLineItem.objects.filter(
            sale_type_movement_id__in=b2b_movement_ids
        ).values_list('invoice_id', flat=True)
        b2b_collected = Payment.objects.filter(invoice_id__in=b2b_invoice_ids).aggregate(
            paid=Sum('amount')
        )['paid'] or Decimal('0')

        def type_summary(sale_type):
            row = by_type.get(sale_type)
            count = row['count'] if row else 0
            qty = row['qty'] if row else Decimal('0')
            value = row['value'] if row else Decimal('0')
            collected = b2b_collected if sale_type == SaleTypeMovement.SaleType.B2B_CREDIT else value
            return {
                'transaction_count': count,
                'total_quantity': str(qty),
                'transaction_value': str(value),
                'collected_value': str(collected),
            }

        by_sale_type = {sale_type: type_summary(sale_type) for sale_type in SALES_REPORT_TYPES}

        totals = {
            'transaction_count': sum(v['transaction_count'] for v in by_sale_type.values()),
            'total_quantity': str(
                sum((Decimal(v['total_quantity']) for v in by_sale_type.values()), Decimal('0'))
            ),
            'transaction_value': str(
                sum((Decimal(v['transaction_value']) for v in by_sale_type.values()), Decimal('0'))
            ),
            'collected_value': str(
                sum((Decimal(v['collected_value']) for v in by_sale_type.values()), Decimal('0'))
            ),
        }

        return Response({
            'date_from': date_from.isoformat() if date_from else None,
            'date_to': date_to.isoformat() if date_to else None,
            'totals': totals,
            'by_sale_type': by_sale_type,
        })


AGING_BUCKETS = ['current', '1-30', '31-60', '61-90', '90+']


class ReceivablesSummaryReportView(APIView):
    """GET: portfolio-wide receivables + aging, across all customers.

    date_from/date_to filter which invoices are included, by invoice_date.
    Aging buckets are always computed as of today (via Invoice.aging_bucket,
    which is due_date-based), regardless of the date filter — the filter
    narrows which invoices count, it does not change what "now" means for
    aging. Cancelled invoices are always excluded.
    """

    permission_classes = [IsAuthenticated]

    def get(self, request):
        date_from, date_to, error = _parse_date_range(request.query_params)
        if error:
            return error

        invoices = Invoice.objects.exclude(status=Invoice.Status.CANCELLED)
        if date_from:
            invoices = invoices.filter(invoice_date__gte=date_from)
        if date_to:
            invoices = invoices.filter(invoice_date__lte=date_to)

        invoice_list = list(invoices.select_related('customer'))

        total_invoiced = sum((inv.total for inv in invoice_list), Decimal('0'))
        total_collected = sum((inv.amount_paid for inv in invoice_list), Decimal('0'))
        total_outstanding = sum((inv.outstanding for inv in invoice_list), Decimal('0'))

        invoice_count = {'unpaid': 0, 'partially_paid': 0, 'paid': 0}
        aging = {bucket: {'invoice_count': 0, 'outstanding': Decimal('0')} for bucket in AGING_BUCKETS}
        customer_outstanding = {}

        for inv in invoice_list:
            if inv.status in invoice_count:
                invoice_count[inv.status] += 1

            bucket = inv.aging_bucket
            if bucket:
                aging[bucket]['invoice_count'] += 1
                aging[bucket]['outstanding'] += inv.outstanding

            if inv.outstanding > 0 and inv.customer_id:
                entry = customer_outstanding.setdefault(
                    inv.customer_id,
                    {
                        'customer_id': inv.customer_id,
                        'customer_name': inv.customer.name,
                        'outstanding': Decimal('0'),
                    },
                )
                entry['outstanding'] += inv.outstanding

        by_customer = sorted(
            customer_outstanding.values(), key=lambda e: e['outstanding'], reverse=True
        )

        return Response({
            'date_from': date_from.isoformat() if date_from else None,
            'date_to': date_to.isoformat() if date_to else None,
            'totals': {
                'total_invoiced': str(total_invoiced),
                'total_collected': str(total_collected),
                'total_outstanding': str(total_outstanding),
                'invoice_count': invoice_count,
            },
            'aging': {
                bucket: {'invoice_count': v['invoice_count'], 'outstanding': str(v['outstanding'])}
                for bucket, v in aging.items()
            },
            'by_customer': [
                {
                    'customer_id': e['customer_id'],
                    'customer_name': e['customer_name'],
                    'outstanding': str(e['outstanding']),
                }
                for e in by_customer
            ],
        })


class GiftSummaryReportView(APIView):
    """GET: gift movement totals + per-part breakdown over an optional date
    range, filtered on the sale's effective date (sale_date, else created_at). Valuation always comes
    from the immutable unit_value/total_value snapshot on each movement —
    never from current Part/StockItem pricing.
    """

    permission_classes = [IsAuthenticated]

    def get(self, request):
        date_from, date_to, error = _parse_date_range(request.query_params)
        if error:
            return error

        movements = SaleTypeMovement.objects.with_effective_date().filter(
            sale_type=SaleTypeMovement.SaleType.GIFT
        )
        if date_from:
            movements = movements.filter(effective_date__gte=date_from)
        if date_to:
            movements = movements.filter(effective_date__lte=date_to)

        totals = movements.aggregate(count=DISTINCT_SALES, qty=Sum('quantity'), value=Sum('total_value'))

        by_part_rows = movements.values('part_id', 'part__name').annotate(
            qty=Sum('quantity'), value=Sum('total_value')
        ).order_by('-value')

        return Response({
            'date_from': date_from.isoformat() if date_from else None,
            'date_to': date_to.isoformat() if date_to else None,
            'totals': {
                'gift_count': totals['count'] or 0,
                'total_quantity': str(totals['qty'] or Decimal('0')),
                'total_value': str(totals['value'] or Decimal('0')),
            },
            'by_part': [
                {
                    'part_id': row['part_id'],
                    'part_name': row['part__name'],
                    'quantity': str(row['qty']),
                    'value': str(row['value']),
                }
                for row in by_part_rows
            ],
        })


DEFAULT_MOVEMENT_LIST_LIMIT = 50
MAX_MOVEMENT_LIST_LIMIT = 200


class MovementListView(APIView):
    """GET: unified, filterable history of every SaleTypeMovement — the
    backend feed for the future Sales History screen. Covers all 6 sale
    types (unlike the Invoice list, which only ever exists for b2b_credit).

    Query params: date_from, date_to (ISO date, filtered on the effective
    sale date: sale_date for a backdated sale, else created_at — same
    semantics as the reporting endpoints),
    sale_type (comma-separated, e.g. 'gift,restock'), customer (customer_id
    exact match), limit/offset (pagination — see plan doc for why this
    endpoint paginates when the other plugin list endpoints don't).
    """

    permission_classes = [IsAuthenticated]

    def get(self, request):
        params = request.query_params

        movements = SaleTypeMovement.objects.with_effective_date().select_related(
            'part', 'customer', 'created_by', 'invoice_line__invoice'
        )

        date_from_raw = params.get('date_from')
        if date_from_raw:
            try:
                date_from = date.fromisoformat(date_from_raw)
            except ValueError:
                return Response({'detail': 'Invalid date_from'}, status=status.HTTP_400_BAD_REQUEST)
            movements = movements.filter(effective_date__gte=date_from)

        date_to_raw = params.get('date_to')
        if date_to_raw:
            try:
                date_to = date.fromisoformat(date_to_raw)
            except ValueError:
                return Response({'detail': 'Invalid date_to'}, status=status.HTTP_400_BAD_REQUEST)
            movements = movements.filter(effective_date__lte=date_to)

        sale_type_raw = params.get('sale_type')
        if sale_type_raw:
            requested_types = [v.strip() for v in sale_type_raw.split(',') if v.strip()]
            invalid_types = [v for v in requested_types if v not in SaleTypeMovement.SaleType.values]
            if invalid_types:
                return Response(
                    {'detail': f'Invalid sale_type: {", ".join(invalid_types)}'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            movements = movements.filter(sale_type__in=requested_types)

        customer_raw = params.get('customer')
        if customer_raw:
            try:
                customer_id = int(customer_raw)
            except ValueError:
                return Response({'detail': 'Invalid customer'}, status=status.HTTP_400_BAD_REQUEST)
            movements = movements.filter(customer_id=customer_id)

        try:
            limit = int(params.get('limit', DEFAULT_MOVEMENT_LIST_LIMIT))
        except ValueError:
            return Response({'detail': 'Invalid limit'}, status=status.HTTP_400_BAD_REQUEST)
        if limit <= 0 or limit > MAX_MOVEMENT_LIST_LIMIT:
            return Response(
                {'detail': f'limit must be between 1 and {MAX_MOVEMENT_LIST_LIMIT}'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            offset = int(params.get('offset', 0))
        except ValueError:
            return Response({'detail': 'Invalid offset'}, status=status.HTTP_400_BAD_REQUEST)
        if offset < 0:
            return Response({'detail': 'offset must not be negative'}, status=status.HTTP_400_BAD_REQUEST)

        count = movements.count()
        page = movements[offset:offset + limit]

        def invoice_fields(movement):
            line = getattr(movement, 'invoice_line', None)
            if not line:
                return None, None
            return line.invoice_id, line.invoice.reference

        results = []
        for movement in page:
            invoice_id, invoice_reference = invoice_fields(movement)
            results.append({
                'id': movement.id,
                'created_at': movement.created_at.isoformat(),
                'sale_date': movement.effective_date.isoformat(),
                'backdated': movement.is_backdated,
                'sale_type': movement.sale_type,
                'part_id': movement.part_id,
                'part_name': movement.part.name,
                'quantity': str(movement.quantity),
                'unit_value': str(movement.unit_value),
                'total_value': str(movement.total_value),
                'customer_id': movement.customer_id,
                'customer_name': movement.customer.name if movement.customer else None,
                'created_by_id': movement.created_by_id,
                'created_by_username': movement.created_by.username,
                'notes': movement.notes,
                'invoice_id': invoice_id,
                'invoice_reference': invoice_reference,
                'sale_group': str(movement.sale_group) if movement.sale_group else None,
            })

        return Response({'count': count, 'results': results})


def _serialize_purchase(purchase, *, with_lines=False):
    lines = list(purchase.lines.select_related('part'))
    result = {
        'id': purchase.id,
        'date': purchase.date.isoformat(),
        'location_id': purchase.location_id,
        'location_name': purchase.location.name,
        'supplier_id': purchase.supplier_id,
        'supplier_name': purchase.supplier.name if purchase.supplier else '',
        'bill_number': purchase.bill_number,
        'note': purchase.note,
        'line_count': len(lines),
        'total_pieces': str(sum((ln.pieces for ln in lines), Decimal('0'))),
        'total_cost': str(sum((ln.total_cost for ln in lines), Decimal('0'))),
        'created_at': purchase.created_at.isoformat(),
    }
    if with_lines:
        result['lines'] = [
            {
                'id': ln.id,
                'part_id': ln.part_id,
                'part_name': ln.part.name,
                'unit_name': ln.unit_name,
                'pieces_per_unit': str(ln.pieces_per_unit),
                'quantity': str(ln.quantity),
                'pieces': str(ln.pieces),
                'cost_per_unit': str(ln.cost_per_unit),
                'cost_per_piece': str(ln.cost_per_piece),
                'total_cost': str(ln.total_cost),
                'selling_price': str(ln.selling_price) if ln.selling_price is not None else None,
                'stock_item_id': ln.stock_item_id,
            }
            for ln in lines
        ]
    return result


class PurchaseListView(APIView):
    """GET: purchase history, newest first.
    POST: record a purchase (see services.create_purchase). Atomic: any
    invalid line saves nothing.
    """

    permission_classes = [IsAuthenticated]

    def get(self, request):
        purchases = Purchase.objects.select_related('location', 'supplier').prefetch_related('lines')
        return Response([_serialize_purchase(p) for p in purchases])

    def post(self, request):
        try:
            purchase = create_purchase(user=request.user, data=request.data)
        except PurchaseValidationError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(_serialize_purchase(purchase, with_lines=True), status=status.HTTP_201_CREATED)


def _fmt_qty(number):
    text = f'{Decimal(number):f}'
    return text.rstrip('0').rstrip('.') if '.' in text else text


class TransferStockView(APIView):
    """GET ?location_id=N: products held at that location with the pieces
    available and their units (for the Transfer Stock screen).
    POST: move stock between two locations (see services.transfer_stock).
    """

    permission_classes = [IsAuthenticated]

    def get(self, request):
        from django.db.models import Sum
        from stock.models import StockItem, StockLocation

        try:
            location = StockLocation.objects.get(pk=request.query_params.get('location_id'))
        except (StockLocation.DoesNotExist, ValueError, TypeError):
            return Response({'detail': 'location_id is required'}, status=status.HTTP_400_BAD_REQUEST)
        rows = (
            StockItem.objects.filter(StockItem.IN_STOCK_FILTER, location=location, quantity__gt=0)
            .values('part', 'part__name', 'part__units')
            .annotate(available=Sum('quantity'))
            .order_by('part__name')
        )
        part_ids = [r['part'] for r in rows]
        units = {}
        for u in PartSaleUnit.objects.filter(part_id__in=part_ids).order_by('conversion_factor'):
            units.setdefault(u.part_id, []).append(
                {'id': u.pk, 'name': u.name, 'conversion_factor': _fmt_qty(u.conversion_factor)}
            )
        return Response([
            {'part_id': r['part'], 'name': r['part__name'], 'base_unit': r['part__units'] or 'pcs',
             'available': _fmt_qty(r['available']), 'sale_units': units.get(r['part'], [])}
            for r in rows
        ])

    def post(self, request):
        from .services import TransferError, transfer_stock

        try:
            moved = transfer_stock(user=request.user, data=request.data)
        except TransferError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response({'moved': moved, 'line_count': len(moved)}, status=status.HTTP_201_CREATED)


class PurchaseDetailView(APIView):
    """GET: one purchase with its lines (view only)."""

    permission_classes = [IsAuthenticated]

    def get(self, request, pk):
        try:
            purchase = Purchase.objects.select_related('location', 'supplier').get(pk=pk)
        except Purchase.DoesNotExist:
            return Response({'detail': 'Purchase not found'}, status=status.HTTP_404_NOT_FOUND)
        return Response(_serialize_purchase(purchase, with_lines=True))
