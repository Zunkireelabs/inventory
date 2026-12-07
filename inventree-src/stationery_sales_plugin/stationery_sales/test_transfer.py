from decimal import Decimal
from django.contrib.auth.models import User
from django.urls import reverse
from rest_framework.test import APITestCase

from part.models import Part
from stock.models import StockItem, StockLocation

from .models import PartSaleUnit


class TransferStockTest(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user('xfer', password='pw', is_staff=True)
        self.client.force_authenticate(self.user)
        self.src = StockLocation.objects.create(name='Warehouse')
        self.dst = StockLocation.objects.create(name='Shop')
        self.part = Part.objects.create(name='Note Book', description='t', active=True, units='pcs')
        self.box = PartSaleUnit.objects.create(
            part=self.part, name='box', conversion_factor=Decimal('12'), created_by=self.user)
        self.item = StockItem.objects.create(part=self.part, location=self.src, quantity=100)
        self.url = reverse('plugin:stationerysales:transfer-stock')

    def post(self, lines, **kw):
        body = {'from_location_id': self.src.pk, 'to_location_id': self.dst.pk, 'lines': lines, **kw}
        return self.client.post(self.url, body, format='json')

    def line(self, **kw):
        base = {'part_id': self.part.pk, 'quantity': '5'}
        base.update(kw)
        return base

    def qty(self, loc):
        return sum(i.quantity for i in StockItem.objects.filter(part=self.part, location=loc))

    def test_boxes_convert_to_pieces(self):
        r = self.post([self.line(sale_unit_id=self.box.pk)], note='refill')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(self.qty(self.dst), 60)
        self.assertEqual(self.qty(self.src), 40)
        self.assertEqual(r.data['moved'][0]['pieces'], '60')

    def test_base_unit_default_and_partial_split_keeps_total(self):
        r = self.post([self.line(quantity='7')])
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual((self.qty(self.src), self.qty(self.dst)), (93, 7))

    def test_history_recorded_with_note(self):
        self.post([self.line(quantity='7')], note='refill')
        moved = StockItem.objects.get(part=self.part, location=self.dst)
        self.assertTrue(any('Transfer to Shop: refill' in (t.notes or '') for t in moved.tracking_info.all()))

    def test_oldest_item_drawn_first_and_spans_items(self):
        second = StockItem.objects.create(part=self.part, location=self.src, quantity=50)
        r = self.post([self.line(quantity='120')])
        self.assertEqual(r.status_code, 201, r.content)
        self.item.refresh_from_db(); second.refresh_from_db()
        self.assertEqual(self.qty(self.dst), 120)
        self.assertEqual(self.qty(self.src), 30)
        self.assertEqual(StockItem.objects.filter(pk=self.item.pk, location=self.src).count(), 0)  # first fully moved
        self.assertEqual(second.quantity, 30)

    def test_over_available_rejected_nothing_moved(self):
        r = self.post([self.line(quantity='101')])
        self.assertEqual(r.status_code, 400)
        self.assertIn('only 100', r.data['detail'])
        self.assertEqual((self.qty(self.src), self.qty(self.dst)), (100, 0))

    def test_same_part_in_two_lines_checked_together(self):
        r = self.post([self.line(quantity='60'), self.line(quantity='60')])
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.qty(self.dst), 0)

    def test_bad_second_line_moves_nothing(self):
        r = self.post([self.line(quantity='5'), self.line(quantity='0')])
        self.assertEqual(r.status_code, 400)
        self.assertIn('Line 2', r.data['detail'])
        self.assertEqual(self.qty(self.dst), 0)

    def test_fractional_pieces_rejected(self):
        self.assertEqual(self.post([self.line(quantity='2.5')]).status_code, 400)
        r = self.post([self.line(quantity='0.5', sale_unit_id=self.box.pk)])  # 6 pieces: fine
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(self.qty(self.dst), 6)

    def test_locations_must_differ_and_exist(self):
        r = self.client.post(self.url, {'from_location_id': self.src.pk, 'to_location_id': self.src.pk,
                                        'lines': [self.line()]}, format='json')
        self.assertEqual(r.status_code, 400)
        for body in ({'lines': [self.line()]}, {'from_location_id': self.src.pk, 'to_location_id': 99999, 'lines': [self.line()]}):
            self.assertEqual(self.client.post(self.url, body, format='json').status_code, 400)
        self.assertEqual(self.qty(self.dst), 0)

    def test_unit_of_another_product_and_empty_lines_rejected(self):
        other = Part.objects.create(name='Pen', description='t', active=True, units='pcs')
        foreign = PartSaleUnit.objects.create(part=other, name='pack', conversion_factor=Decimal('6'), created_by=self.user)
        self.assertEqual(self.post([self.line(sale_unit_id=foreign.pk)]).status_code, 400)
        self.assertEqual(self.post([]).status_code, 400)
        self.assertEqual(self.post([self.line(part_id=999999)]).status_code, 400)

    def test_stock_elsewhere_not_counted(self):
        StockItem.objects.create(part=self.part, location=self.dst, quantity=500)
        self.assertEqual(self.post([self.line(quantity='101')]).status_code, 400)

    def test_list_stock_at_location(self):
        r = self.client.get(self.url, {'location_id': self.src.pk})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data[0]['available'], '100')
        self.assertEqual(r.data[0]['sale_units'][0]['name'], 'box')
        self.assertEqual(self.client.get(self.url, {'location_id': self.dst.pk}).data, [])
        self.assertEqual(self.client.get(self.url).status_code, 400)

    def test_requires_authentication(self):
        self.client.force_authenticate(None)
        self.assertIn(self.client.get(self.url, {'location_id': 1}).status_code, (401, 403))
