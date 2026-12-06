from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from company.models import Company
from part.models import Part
from stock.models import StockItem

from .models import Invoice, PartSaleUnit, Payment, SaleTypeMovement

User = get_user_model()


class RecordSaleApiTest(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user('tester', password='pw', is_staff=True)
        self.client.force_authenticate(self.user)
        self.part = Part.objects.create(
            name='Test Pen', description='Test', active=True, purchaseable=True, salable=True
        )
        self.stock_item = StockItem.objects.create(part=self.part, quantity=10)
        self.url = reverse('plugin:stationerysales:record-sale')

    def test_record_gift_reduces_stock_and_creates_movement(self):
        response = self.client.post(
            self.url,
            {
                'stock_item_id': self.stock_item.pk,
                'sale_type': 'gift',
                'quantity': '2',
                'unit_value': '50.00',
                'notes': 'test gift',
            },
            format='json',
        )
        self.assertEqual(response.status_code, 201, response.content)
        self.stock_item.refresh_from_db()
        self.assertEqual(self.stock_item.quantity, 8)
        movement = SaleTypeMovement.objects.get(id=response.data['id'])
        self.assertEqual(movement.sale_type, 'gift')
        self.assertEqual(movement.total_value, Decimal('100.00'))

    def test_gift_with_zero_value_rejected(self):
        response = self.client.post(
            self.url,
            {
                'stock_item_id': self.stock_item.pk,
                'sale_type': 'gift',
                'quantity': '1',
                'unit_value': '0',
            },
            format='json',
        )
        self.assertEqual(response.status_code, 400)
        self.stock_item.refresh_from_db()
        self.assertEqual(self.stock_item.quantity, 10)
        self.assertEqual(SaleTypeMovement.objects.count(), 0)

    def test_gift_with_missing_value_rejected(self):
        response = self.client.post(
            self.url,
            {
                'stock_item_id': self.stock_item.pk,
                'sale_type': 'gift',
                'quantity': '1',
            },
            format='json',
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(SaleTypeMovement.objects.count(), 0)

    def test_b2c_cash_still_allows_zero_value(self):
        response = self.client.post(
            self.url,
            {
                'stock_item_id': self.stock_item.pk,
                'sale_type': 'b2c_cash',
                'quantity': '1',
            },
            format='json',
        )
        self.assertEqual(response.status_code, 201, response.content)

    def test_b2b_credit_requires_customer(self):
        response = self.client.post(
            self.url,
            {
                'stock_item_id': self.stock_item.pk,
                'sale_type': 'b2b_credit',
                'quantity': '1',
                'unit_value': '50.00',
            },
            format='json',
        )
        self.assertEqual(response.status_code, 400)
        self.stock_item.refresh_from_db()
        self.assertEqual(self.stock_item.quantity, 10)

    def test_restock_increases_stock(self):
        response = self.client.post(
            self.url,
            {
                'stock_item_id': self.stock_item.pk,
                'sale_type': 'restock',
                'quantity': '5',
                'unit_value': '30.00',
            },
            format='json',
        )
        self.assertEqual(response.status_code, 201, response.content)
        self.stock_item.refresh_from_db()
        self.assertEqual(self.stock_item.quantity, 15)

    def test_insufficient_stock_rejected(self):
        response = self.client.post(
            self.url,
            {
                'stock_item_id': self.stock_item.pk,
                'sale_type': 'b2c_cash',
                'quantity': '999',
                'unit_value': '50.00',
            },
            format='json',
        )
        self.assertEqual(response.status_code, 400)

    def test_sale_unit_converts_quantity_and_price_to_base_units(self):
        unit = PartSaleUnit.objects.create(
            part=self.part, name='packet', conversion_factor=Decimal('6'), created_by=self.user,
        )
        response = self.client.post(
            self.url,
            {
                'stock_item_id': self.stock_item.pk,
                'sale_type': 'b2c_cash',
                'quantity': '1',
                'unit_value': '30.00',
                'sale_unit_id': unit.pk,
            },
            format='json',
        )
        self.assertEqual(response.status_code, 201, response.content)
        self.stock_item.refresh_from_db()
        self.assertEqual(self.stock_item.quantity, 4)  # 10 - (1 * 6)
        movement = SaleTypeMovement.objects.get(id=response.data['id'])
        self.assertEqual(movement.quantity, Decimal('6'))
        self.assertEqual(movement.unit_value, Decimal('5.00'))  # 30.00 / 6
        self.assertEqual(movement.total_value, Decimal('30.00'))

    def test_unit_price_is_only_a_default_cashier_value_wins(self):
        unit = PartSaleUnit.objects.create(
            part=self.part, name='packet', conversion_factor=Decimal('6'),
            price=Decimal('99.00'), created_by=self.user,
        )
        response = self.client.post(
            self.url,
            {
                'stock_item_id': self.stock_item.pk,
                'sale_type': 'b2c_cash',
                'quantity': '1',
                'unit_value': '30.00',
                'sale_unit_id': unit.pk,
            },
            format='json',
        )
        self.assertEqual(response.status_code, 201, response.content)
        movement = SaleTypeMovement.objects.get(id=response.data['id'])
        self.assertEqual(movement.unit_value, Decimal('5.00'))  # 30.00 / 6, not 99 / 6

    def test_invalid_sale_unit_id_rejected(self):
        response = self.client.post(
            self.url,
            {
                'stock_item_id': self.stock_item.pk,
                'sale_type': 'b2c_cash',
                'quantity': '1',
                'sale_unit_id': 999999,
            },
            format='json',
        )
        self.assertEqual(response.status_code, 400)
        self.stock_item.refresh_from_db()
        self.assertEqual(self.stock_item.quantity, 10)


class RecordB2BSaleApiTest(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user('b2b-tester', password='pw', is_staff=True)
        self.client.force_authenticate(self.user)
        self.part = Part.objects.create(
            name='Test Notebook', description='Test', active=True, purchaseable=True, salable=True
        )
        self.stock_item = StockItem.objects.create(part=self.part, quantity=50)
        self.customer = Company.objects.create(name='Acme Stationers', is_customer=True)
        self.url = reverse('plugin:stationerysales:record-b2b-sale')

    def test_valid_b2b_sale_creates_invoice_and_reduces_stock(self):
        response = self.client.post(
            self.url,
            {
                'items': [
                    {'stock_item_id': self.stock_item.pk, 'quantity': '5', 'unit_value': '100.00'},
                ],
                'customer_id': self.customer.pk,
            },
            format='json',
        )
        self.assertEqual(response.status_code, 201, response.content)
        self.stock_item.refresh_from_db()
        self.assertEqual(self.stock_item.quantity, 45)

        invoice = Invoice.objects.get(id=response.data['invoice_id'])
        self.assertEqual(invoice.customer, self.customer)
        self.assertEqual(invoice.total, Decimal('500.00'))
        self.assertEqual(invoice.outstanding, Decimal('500.00'))
        self.assertEqual(invoice.status, Invoice.Status.UNPAID)
        self.assertEqual(invoice.lines.count(), 1)
        line = invoice.lines.first()
        self.assertEqual(line.sale_type_movement.sale_type, 'b2b_credit')
        self.assertEqual(line.quantity, Decimal('5'))

    def test_multi_line_b2b_sale_creates_one_invoice_with_multiple_lines(self):
        second_part = Part.objects.create(
            name='Test Pen', description='Test', active=True, purchaseable=True, salable=True
        )
        second_stock_item = StockItem.objects.create(part=second_part, quantity=20)

        response = self.client.post(
            self.url,
            {
                'items': [
                    {'stock_item_id': self.stock_item.pk, 'quantity': '5', 'unit_value': '100.00'},
                    {'stock_item_id': second_stock_item.pk, 'quantity': '2', 'unit_value': '50.00'},
                ],
                'customer_id': self.customer.pk,
            },
            format='json',
        )
        self.assertEqual(response.status_code, 201, response.content)

        self.stock_item.refresh_from_db()
        second_stock_item.refresh_from_db()
        self.assertEqual(self.stock_item.quantity, 45)
        self.assertEqual(second_stock_item.quantity, 18)

        invoice = Invoice.objects.get(id=response.data['invoice_id'])
        self.assertEqual(invoice.total, Decimal('600.00'))
        self.assertEqual(invoice.lines.count(), 2)

    def test_insufficient_stock_on_one_line_rolls_back_whole_sale(self):
        second_part = Part.objects.create(
            name='Test Pen', description='Test', active=True, purchaseable=True, salable=True
        )
        second_stock_item = StockItem.objects.create(part=second_part, quantity=20)

        response = self.client.post(
            self.url,
            {
                'items': [
                    {'stock_item_id': self.stock_item.pk, 'quantity': '5', 'unit_value': '100.00'},
                    {'stock_item_id': second_stock_item.pk, 'quantity': '999', 'unit_value': '50.00'},
                ],
                'customer_id': self.customer.pk,
            },
            format='json',
        )
        self.assertEqual(response.status_code, 400)
        self.stock_item.refresh_from_db()
        self.assertEqual(self.stock_item.quantity, 50)
        self.assertEqual(Invoice.objects.count(), 0)

    def test_empty_items_rejected(self):
        response = self.client.post(
            self.url,
            {'items': [], 'customer_id': self.customer.pk},
            format='json',
        )
        self.assertEqual(response.status_code, 400)

    def test_invalid_customer_rejected(self):
        response = self.client.post(
            self.url,
            {
                'items': [{'stock_item_id': self.stock_item.pk, 'quantity': '1', 'unit_value': '10'}],
                'customer_id': 999999,
            },
            format='json',
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(Invoice.objects.count(), 0)

    def test_non_customer_company_rejected(self):
        supplier = Company.objects.create(name='Not A Customer', is_customer=False, is_supplier=True)
        response = self.client.post(
            self.url,
            {
                'items': [{'stock_item_id': self.stock_item.pk, 'quantity': '1', 'unit_value': '10'}],
                'customer_id': supplier.pk,
            },
            format='json',
        )
        self.assertEqual(response.status_code, 400)

    def test_insufficient_stock_rejected_and_no_invoice_created(self):
        response = self.client.post(
            self.url,
            {
                'items': [{'stock_item_id': self.stock_item.pk, 'quantity': '999', 'unit_value': '10'}],
                'customer_id': self.customer.pk,
            },
            format='json',
        )
        self.assertEqual(response.status_code, 400)
        self.stock_item.refresh_from_db()
        self.assertEqual(self.stock_item.quantity, 50)
        self.assertEqual(Invoice.objects.count(), 0)

    def test_due_date_defaults_to_30_days(self):
        response = self.client.post(
            self.url,
            {
                'items': [{'stock_item_id': self.stock_item.pk, 'quantity': '1', 'unit_value': '10'}],
                'customer_id': self.customer.pk,
            },
            format='json',
        )
        invoice = Invoice.objects.get(id=response.data['invoice_id'])
        self.assertEqual(invoice.due_date, timezone.localdate() + timedelta(days=30))

    def test_sale_unit_converts_each_line_independently(self):
        unit = PartSaleUnit.objects.create(
            part=self.part, name='box', conversion_factor=Decimal('10'), created_by=self.user,
        )
        response = self.client.post(
            self.url,
            {
                'items': [
                    {
                        'stock_item_id': self.stock_item.pk,
                        'quantity': '2',
                        'unit_value': '1000.00',
                        'sale_unit_id': unit.pk,
                    },
                ],
                'customer_id': self.customer.pk,
            },
            format='json',
        )
        self.assertEqual(response.status_code, 201, response.content)
        self.stock_item.refresh_from_db()
        self.assertEqual(self.stock_item.quantity, 30)  # 50 - (2 * 10)

        invoice = Invoice.objects.get(id=response.data['invoice_id'])
        line = invoice.lines.first()
        self.assertEqual(line.quantity, Decimal('20'))
        self.assertEqual(line.unit_price, Decimal('100.00'))  # 1000.00 / 10
        self.assertEqual(line.line_total, Decimal('2000.00'))


class PartSaleUnitApiTest(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user('unit-api-tester', password='pw', is_staff=True)
        self.client.force_authenticate(self.user)
        self.part = Part.objects.create(name='Test Pen', description='Test', active=True, units='pcs')
        self.list_url = reverse('plugin:stationerysales:sale-unit-list')

    def test_create_and_list_filtered_by_part(self):
        other_part = Part.objects.create(name='Other Part', description='Test', active=True)

        response = self.client.post(
            self.list_url,
            {'part_id': self.part.pk, 'name': 'packet', 'conversion_factor': '6'},
            format='json',
        )
        self.assertEqual(response.status_code, 201, response.content)

        PartSaleUnit.objects.create(
            part=other_part, name='dozen', conversion_factor=Decimal('12'), created_by=self.user,
        )

        response = self.client.get(self.list_url, {'part_id': self.part.pk})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data), 1)
        self.assertEqual(response.data[0]['name'], 'packet')

    def test_non_positive_conversion_factor_rejected(self):
        response = self.client.post(
            self.list_url,
            {'part_id': self.part.pk, 'name': 'packet', 'conversion_factor': '0'},
            format='json',
        )
        self.assertEqual(response.status_code, 400)

    def test_patch_and_delete(self):
        unit = PartSaleUnit.objects.create(
            part=self.part, name='packet', conversion_factor=Decimal('6'), created_by=self.user,
        )
        detail_url = reverse('plugin:stationerysales:sale-unit-detail', args=[unit.pk])

        response = self.client.patch(detail_url, {'conversion_factor': '12'}, format='json')
        self.assertEqual(response.status_code, 200, response.content)
        unit.refresh_from_db()
        self.assertEqual(unit.conversion_factor, Decimal('12'))

        response = self.client.delete(detail_url)
        self.assertEqual(response.status_code, 204)
        self.assertFalse(PartSaleUnit.objects.filter(pk=unit.pk).exists())

    def test_price_roundtrip_and_clear(self):
        response = self.client.post(
            self.list_url,
            {'part_id': self.part.pk, 'name': 'box', 'conversion_factor': '12', 'price': '55.50'},
            format='json',
        )
        self.assertEqual(response.status_code, 201, response.content)

        listed = self.client.get(self.list_url, {'part_id': self.part.pk}).data
        self.assertEqual(Decimal(listed[0]['price']), Decimal('55.5'))

        detail_url = reverse('plugin:stationerysales:sale-unit-detail', args=[response.data['id']])
        response = self.client.patch(detail_url, {'price': '60'}, format='json')
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(Decimal(response.data['price']), Decimal('60'))

        response = self.client.patch(detail_url, {'price': None}, format='json')
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIsNone(response.data['price'])

    def test_price_optional_and_validated(self):
        response = self.client.post(
            self.list_url,
            {'part_id': self.part.pk, 'name': 'packet', 'conversion_factor': '6'},
            format='json',
        )
        self.assertEqual(response.status_code, 201, response.content)
        self.assertIsNone(self.client.get(self.list_url).data[0]['price'])

        for bad in ('-1', 'abc', 'NaN'):
            response = self.client.post(
                self.list_url,
                {'part_id': self.part.pk, 'name': 'bad', 'conversion_factor': '2', 'price': bad},
                format='json',
            )
            self.assertEqual(response.status_code, 400, bad)


class InvoicePaymentsApiTest(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user('pay-api-tester', password='pw', is_staff=True)
        self.client.force_authenticate(self.user)
        self.customer = Company.objects.create(name='Acme Stationers', is_customer=True)
        self.invoice = Invoice.objects.create(
            customer=self.customer,
            due_date=timezone.localdate(),
            total=Decimal('50000'),
            created_by=self.user,
        )
        self.url = reverse('plugin:stationerysales:invoice-payments', args=[self.invoice.pk])

    def test_partial_then_full_payment_flow(self):
        r1 = self.client.post(self.url, {'amount': '10000', 'method': 'cash'}, format='json')
        self.assertEqual(r1.status_code, 201, r1.content)
        self.assertEqual(r1.data['invoice_status'], 'partially_paid')
        self.assertEqual(Decimal(r1.data['outstanding']), Decimal('40000'))

        r2 = self.client.post(self.url, {'amount': '40000', 'method': 'online'}, format='json')
        self.assertEqual(r2.status_code, 201, r2.content)
        self.assertEqual(r2.data['invoice_status'], 'paid')
        self.assertEqual(Decimal(r2.data['outstanding']), Decimal('0'))

        history = self.client.get(self.url)
        self.assertEqual(len(history.data), 2)
        self.assertEqual(Decimal(history.data[0]['amount']), Decimal('10000'))

    def test_zero_payment_rejected(self):
        response = self.client.post(self.url, {'amount': '0', 'method': 'cash'}, format='json')
        self.assertEqual(response.status_code, 400)

    def test_negative_payment_rejected(self):
        response = self.client.post(self.url, {'amount': '-100', 'method': 'cash'}, format='json')
        self.assertEqual(response.status_code, 400)

    def test_overpayment_rejected(self):
        response = self.client.post(self.url, {'amount': '60000', 'method': 'cash'}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.invoice.payments.count(), 0)

    def test_payment_against_cancelled_invoice_rejected(self):
        self.invoice.status = Invoice.Status.CANCELLED
        self.invoice.save(update_fields=['status'])
        response = self.client.post(self.url, {'amount': '100', 'method': 'cash'}, format='json')
        self.assertEqual(response.status_code, 400)

    def test_invalid_method_rejected(self):
        response = self.client.post(self.url, {'amount': '100', 'method': 'bitcoin'}, format='json')
        self.assertEqual(response.status_code, 400)


class InvoiceListApiTest(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user('list-tester', password='pw', is_staff=True)
        self.client.force_authenticate(self.user)
        self.customer = Company.objects.create(name='Acme Stationers', is_customer=True)
        self.invoice1 = Invoice.objects.create(
            customer=self.customer,
            due_date=timezone.localdate(),
            total=Decimal('500'),
            created_by=self.user,
        )
        self.invoice2 = Invoice.objects.create(
            customer=self.customer,
            due_date=timezone.localdate() - timedelta(days=45),
            total=Decimal('1000'),
            created_by=self.user,
            status=Invoice.Status.CANCELLED,
        )

    def test_list_returns_all_invoices_with_expected_fields(self):
        url = reverse('plugin:stationerysales:invoice-list')
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data), 2)

        row = next(r for r in response.data if r['id'] == self.invoice1.id)
        self.assertEqual(row['reference'], self.invoice1.reference)
        self.assertEqual(row['customer_id'], self.customer.id)
        self.assertEqual(row['customer_name'], self.customer.name)
        self.assertEqual(Decimal(row['total']), Decimal('500'))
        self.assertEqual(Decimal(row['outstanding']), Decimal('500'))
        self.assertEqual(row['status'], 'unpaid')
        self.assertIn('aging_bucket', row)
        self.assertIn('is_overdue', row)
        self.assertIn('due_date', row)
        self.assertIn('invoice_date', row)

    def test_list_includes_cancelled_invoices(self):
        # This is a general listing endpoint, not the receivables report —
        # cancelled invoices should still be visible here.
        url = reverse('plugin:stationerysales:invoice-list')
        response = self.client.get(url)
        ids = [r['id'] for r in response.data]
        self.assertIn(self.invoice2.id, ids)

    def test_unauthenticated_rejected(self):
        self.client.force_authenticate(user=None)
        url = reverse('plugin:stationerysales:invoice-list')
        response = self.client.get(url)
        self.assertEqual(response.status_code, 401)


class InvoiceDetailApiTest(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user('detail-tester', password='pw', is_staff=True)
        self.client.force_authenticate(self.user)
        self.customer = Company.objects.create(name='Acme Stationers', is_customer=True)
        self.invoice = Invoice.objects.create(
            customer=self.customer,
            due_date=timezone.localdate() - timedelta(days=45),
            total=Decimal('1000'),
            created_by=self.user,
        )

    def test_retrieve_invoice(self):
        url = reverse('plugin:stationerysales:invoice-detail', args=[self.invoice.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['reference'], self.invoice.reference)
        self.assertEqual(Decimal(response.data['outstanding']), Decimal('1000'))
        self.assertEqual(response.data['aging_bucket'], '31-60')

    def test_retrieve_missing_invoice_404(self):
        url = reverse('plugin:stationerysales:invoice-detail', args=[999999])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 404)


class CustomerReceivablesApiTest(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user('receivables-tester', password='pw', is_staff=True)
        self.client.force_authenticate(self.user)
        self.customer = Company.objects.create(name='Acme Stationers', is_customer=True)
        self.paid = Invoice.objects.create(
            customer=self.customer, due_date=timezone.localdate(), total=Decimal('100'),
            created_by=self.user, status=Invoice.Status.PAID,
        )
        Payment.objects.create(
            invoice=self.paid, amount=Decimal('100'), method=Payment.Method.CASH,
            recorded_by=self.user,
        )
        self.unpaid = Invoice.objects.create(
            customer=self.customer, due_date=timezone.localdate(), total=Decimal('300'),
            created_by=self.user,
        )
        self.cancelled = Invoice.objects.create(
            customer=self.customer, due_date=timezone.localdate(), total=Decimal('500'),
            created_by=self.user, status=Invoice.Status.CANCELLED,
        )

    def test_receivables_excludes_paid_and_cancelled(self):
        url = reverse('plugin:stationerysales:customer-receivables', args=[self.customer.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Decimal(response.data['total_outstanding']), Decimal('300'))
        ids = [inv['id'] for inv in response.data['invoices']]
        self.assertEqual(ids, [self.unpaid.id])


class MovementListApiTest(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user('movement-tester', password='pw', is_staff=True)
        self.client.force_authenticate(self.user)
        self.url = reverse('plugin:stationerysales:movement-list')

    def test_unauthenticated_rejected(self):
        self.client.force_authenticate(user=None)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 401)

    def test_empty_result(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['count'], 0)
        self.assertEqual(response.data['results'], [])

    def test_invalid_sale_type_rejected(self):
        response = self.client.get(self.url, {'sale_type': 'not_a_type'})
        self.assertEqual(response.status_code, 400)
