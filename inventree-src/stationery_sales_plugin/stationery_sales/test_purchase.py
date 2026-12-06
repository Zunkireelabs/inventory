from decimal import Decimal
from unittest import mock
from django.contrib.auth.models import User
from django.urls import reverse
from rest_framework.test import APITestCase

from company.models import Company
from part.models import Part, PartSellPriceBreak
from stock.models import StockItem, StockLocation

from .models import PartSaleUnit, Purchase, PurchaseLine


class PurchaseApiTest(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user('purchase-tester', password='pw', is_staff=True)
        self.client.force_authenticate(self.user)
        self.location = StockLocation.objects.create(name='Main Shop')
        self.supplier = Company.objects.create(name='Acme Supplies', is_supplier=True)
        self.part = Part.objects.create(
            name='Note Book', description='t', active=True, units='pcs', salable=True
        )
        self.box = PartSaleUnit.objects.create(
            part=self.part, name='box', conversion_factor=Decimal('12'),
            price=Decimal('3000'), created_by=self.user,
        )
        self.url = reverse('plugin:stationerysales:purchase-list')

    def post(self, lines, **extra):
        body = {'location_id': self.location.pk, 'lines': lines, **extra}
        return self.client.post(self.url, body, format='json')

    def line(self, **kw):
        base = {'part_id': self.part.pk, 'quantity': '5', 'cost_per_unit': '2160'}
        base.update(kw)
        return base

    def nothing_saved(self):
        self.assertEqual(Purchase.objects.count(), 0)
        self.assertEqual(PurchaseLine.objects.count(), 0)
        self.assertEqual(StockItem.objects.count(), 0)

    # ---- happy path / unit conversion ----
    def test_boxes_convert_to_pieces_and_cost_per_piece(self):
        response = self.post(
            [self.line(sale_unit_id=self.box.pk)],
            supplier_id=self.supplier.pk, bill_number='INV-1', note='Dec delivery',
            date='2026-12-01',
        )
        self.assertEqual(response.status_code, 201, response.content)

        item = StockItem.objects.get()
        self.assertEqual(item.part, self.part)
        self.assertEqual(item.location, self.location)
        self.assertEqual(item.quantity, 60)  # 5 boxes x 12
        self.assertEqual(Decimal(str(item.purchase_price.amount)), Decimal('180'))  # 2160 / 12

        purchase = Purchase.objects.get()
        self.assertEqual(purchase.supplier, self.supplier)
        self.assertEqual(purchase.bill_number, 'INV-1')
        self.assertEqual(purchase.created_by, self.user)
        self.assertEqual(str(purchase.date), '2026-12-01')

        line = purchase.lines.get()
        self.assertEqual(line.unit_name, 'box')
        self.assertEqual(line.pieces, Decimal('60'))
        self.assertEqual(line.cost_per_piece, Decimal('180'))
        self.assertEqual(line.total_cost, Decimal('10800'))
        self.assertEqual(line.stock_item, item)

    def test_base_unit_line_and_supplier_optional(self):
        response = self.post([self.line(quantity='10', cost_per_unit='15')])
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(StockItem.objects.get().quantity, 10)
        self.assertIsNone(Purchase.objects.get().supplier)
        self.assertEqual(PurchaseLine.objects.get().unit_name, 'pcs')

    def test_each_line_creates_its_own_stock_item(self):
        other = Part.objects.create(name='Pen', description='t', active=True, units='pcs')
        response = self.post([
            self.line(),
            {'part_id': other.pk, 'quantity': '3', 'cost_per_unit': '10'},
        ])
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(StockItem.objects.count(), 2)
        self.assertEqual(response.data['line_count'], 2)
        self.assertEqual(Decimal(response.data['total_cost']), Decimal('10800') + Decimal('30'))

    # ---- price write-back only when edited ----
    def test_unit_price_untouched_when_not_sent(self):
        self.post([self.line(sale_unit_id=self.box.pk)])
        self.box.refresh_from_db()
        self.assertEqual(self.box.price, Decimal('3000'))
        self.assertIsNone(PurchaseLine.objects.get().selling_price)

    def test_unit_price_untouched_when_same_as_current(self):
        self.post([self.line(sale_unit_id=self.box.pk, selling_price='3000')])
        self.assertIsNone(PurchaseLine.objects.get().selling_price)

    def test_unit_price_written_when_edited(self):
        self.post([self.line(sale_unit_id=self.box.pk, selling_price='3200')])
        self.box.refresh_from_db()
        self.assertEqual(self.box.price, Decimal('3200'))
        self.assertEqual(PurchaseLine.objects.get().selling_price, Decimal('3200'))

    def test_base_price_written_only_when_edited(self):
        PartSellPriceBreak.objects.create(part=self.part, quantity=1, price=Decimal('250'))
        # same price: not written
        self.post([self.line(selling_price='250')])
        self.assertIsNone(PurchaseLine.objects.get().selling_price)
        # edited price: quantity-1 sale price break updated
        self.post([self.line(selling_price='260')])
        row = PartSellPriceBreak.objects.get(part=self.part, quantity=1)
        self.assertEqual(Decimal(str(row.price.amount)), Decimal('260'))
        self.assertEqual(PartSellPriceBreak.objects.filter(part=self.part).count(), 1)

    def test_base_price_created_when_none_exists(self):
        self.post([self.line(selling_price='99')])
        row = PartSellPriceBreak.objects.get(part=self.part, quantity=1)
        self.assertEqual(Decimal(str(row.price.amount)), Decimal('99'))

    # ---- validation: nothing saved ----
    def test_invalid_inputs_rejected_and_nothing_saved(self):
        other_part = Part.objects.create(name='Pen', description='t', active=True, units='pcs')
        foreign_unit = PartSaleUnit.objects.create(
            part=other_part, name='pack', conversion_factor=Decimal('6'), created_by=self.user,
        )
        cases = {
            'zero quantity': [self.line(quantity='0')],
            'negative quantity': [self.line(quantity='-1')],
            'text quantity': [self.line(quantity='abc')],
            'negative cost': [self.line(cost_per_unit='-1')],
            'missing cost': [{'part_id': self.part.pk, 'quantity': '1'}],
            'unit of another product': [self.line(sale_unit_id=foreign_unit.pk)],
            'unknown product': [self.line(part_id=999999)],
            'negative selling price': [self.line(selling_price='-5')],
            'no lines': [],
        }
        for name, lines in cases.items():
            response = self.post(lines)
            self.assertEqual(response.status_code, 400, name)
            self.assertIn('detail', response.data, name)
        self.nothing_saved()

    def test_location_required_and_must_exist(self):
        for body in ({'lines': [self.line()]}, {'location_id': 999999, 'lines': [self.line()]}):
            response = self.client.post(self.url, body, format='json')
            self.assertEqual(response.status_code, 400)
        self.nothing_saved()

    def test_non_supplier_company_rejected(self):
        customer = Company.objects.create(name='Just A Customer', is_customer=True, is_supplier=False)
        response = self.post([self.line()], supplier_id=customer.pk)
        self.assertEqual(response.status_code, 400)
        self.nothing_saved()

    def test_invalid_second_line_saves_nothing(self):
        response = self.post(
            [self.line(selling_price='3500', sale_unit_id=self.box.pk), self.line(quantity='0')]
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn('Line 2', response.data['detail'])
        self.nothing_saved()
        self.box.refresh_from_db()
        self.assertEqual(self.box.price, Decimal('3000'))

    # ---- atomic: a failure while WRITING line 2 rolls back line 1 too ----
    def test_failure_on_line_two_rolls_everything_back(self):
        # the service module may hold a different copy of the model class
        # than this test module does, so delegate to the service's own
        from stationery_sales import services

        real_create = services.PurchaseLine.objects.create
        calls = {'n': 0}

        def flaky(**kwargs):
            calls['n'] += 1
            if calls['n'] == 2:
                raise RuntimeError('boom')
            return real_create(**kwargs)

        other = Part.objects.create(name='Pen', description='t', active=True, units='pcs')
        lines = [
            self.line(sale_unit_id=self.box.pk, selling_price='3500'),
            {'part_id': other.pk, 'quantity': '3', 'cost_per_unit': '10', 'selling_price': '15'},
        ]
        body = {'location_id': self.location.pk, 'lines': lines}
        # Patch the name the service uses, so the failure happens during the
        # write phase, after line 1 already saved its stock item and price.
        with mock.patch('stationery_sales.services.PurchaseLine') as fake:
            fake.objects.create.side_effect = flaky
            try:
                response = self.client.post(self.url, body, format='json')
                self.assertGreaterEqual(response.status_code, 500)
            except RuntimeError:
                pass  # the test client may re-raise the crash instead
        self.assertEqual(calls['n'], 2)  # it really failed on line 2
        self.nothing_saved()
        self.box.refresh_from_db()
        self.assertEqual(self.box.price, Decimal('3000'))  # line 1 price write rolled back
        self.assertFalse(PartSellPriceBreak.objects.filter(part=other).exists())

    def test_future_date_rejected_past_date_accepted(self):
        from datetime import timedelta

        from django.utils import timezone

        # one day of slack: the shop (UTC+5:45) can be a day ahead of a UTC server
        tomorrow = (timezone.localdate() + timedelta(days=1)).isoformat()
        response = self.post([self.line()], date=tomorrow)
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(Purchase.objects.count(), 1)

        too_far = (timezone.localdate() + timedelta(days=2)).isoformat()
        response = self.post([self.line()], date=too_far)
        self.assertEqual(response.status_code, 400)
        self.assertIn('future', response.data['detail'])
        self.assertEqual(Purchase.objects.count(), 1)  # nothing new saved
        self.assertEqual(StockItem.objects.count(), 1)

        past = (timezone.localdate() - timedelta(days=10)).isoformat()
        response = self.post([self.line()], date=past)
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(Purchase.objects.filter(date=past).count(), 1)

    def test_too_large_numbers_rejected(self):
        response = self.post([self.line(cost_per_unit='1' + '0' * 20)])
        self.assertEqual(response.status_code, 400)
        self.nothing_saved()

    # ---- history ----
    def test_history_list_and_detail(self):
        self.post(
            [self.line(sale_unit_id=self.box.pk)], supplier_id=self.supplier.pk, bill_number='B-7'
        )
        listing = self.client.get(self.url)
        self.assertEqual(listing.status_code, 200)
        self.assertEqual(len(listing.data), 1)
        row = listing.data[0]
        self.assertEqual(row['supplier_name'], 'Acme Supplies')
        self.assertEqual(row['bill_number'], 'B-7')
        self.assertEqual(row['line_count'], 1)
        self.assertEqual(Decimal(row['total_cost']), Decimal('10800'))

        detail = self.client.get(
            reverse('plugin:stationerysales:purchase-detail', args=[row['id']])
        )
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.data['lines'][0]['part_name'], 'Note Book')
        self.assertEqual(Decimal(detail.data['lines'][0]['pieces']), Decimal('60'))

        missing = self.client.get(
            reverse('plugin:stationerysales:purchase-detail', args=[999999])
        )
        self.assertEqual(missing.status_code, 404)

    def test_history_is_read_only(self):
        self.post([self.line()])
        pk = Purchase.objects.get().pk
        url = reverse('plugin:stationerysales:purchase-detail', args=[pk])
        for method in (self.client.put, self.client.patch, self.client.delete):
            self.assertEqual(method(url, {}, format='json').status_code, 405)
        self.assertEqual(Purchase.objects.count(), 1)

    def test_requires_authentication(self):
        self.client.force_authenticate(None)
        self.assertIn(self.client.get(self.url).status_code, (401, 403))
