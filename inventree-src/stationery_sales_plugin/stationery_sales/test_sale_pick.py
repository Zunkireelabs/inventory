"""Sales that take stock automatically: default location first, then the rest.

Covers: one location, default-first order, split across stock items, short
stock refused, blank / deleted setting, shelves under the default location,
counts (a split sale counts once), invoices (one display line per product),
the movement list, backdated sales, restock/correction rules, old
stock_item_id clients, the cost rule and the setting definition.
"""

import threading
from decimal import Decimal
from unittest import skipUnless

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TransactionTestCase
from django.urls import reverse
from rest_framework.test import APIClient, APITestCase

from company.models import Company
from part.models import Part
from stock.models import StockItem, StockLocation

from .models import Invoice, InvoiceLineItem, SaleTypeMovement
from .plugin import StationerySalesPlugin
from .services import pick_stock_for_sale, sale_cost_per_piece, InsufficientStockError

User = get_user_model()


def set_default_location(location):
    """Set (or blank) the plugin setting the way an admin would."""
    from plugin.models import PluginConfig, PluginSetting

    config, _ = PluginConfig.objects.get_or_create(
        key='stationerysales', defaults={'name': 'StationerySales', 'active': True}
    )
    PluginSetting.objects.update_or_create(
        key='DEFAULT_SALE_LOCATION',
        plugin=config,
        defaults={'value': '' if location is None else str(location if isinstance(location, int) else location.pk)},
    )


class PickTestBase(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user('cashier', password='pw', is_staff=True)
        self.superuser = User.objects.create_superuser('boss', password='pw')
        self.client.force_authenticate(self.user)
        self.shop = StockLocation.objects.create(name='Shop')
        self.shelf = StockLocation.objects.create(name='Rack A', parent=self.shop)
        self.warehouse = StockLocation.objects.create(name='Warehouse')
        self.part = Part.objects.create(name='Pen', description='t', active=True, salable=True)
        set_default_location(self.shop)
        self.sale_url = reverse('plugin:stationerysales:record-sale')
        self.b2b_url = reverse('plugin:stationerysales:record-b2b-sale')

    def stock(self, location, qty, part=None, price=None):
        item = StockItem.objects.create(part=part or self.part, location=location, quantity=qty)
        if price is not None:
            item.purchase_price = price
            item.save()
        return item

    def qty(self, item):
        """Quantity left; an emptied item is deleted by InvenTree (delete on deplete)."""
        try:
            item.refresh_from_db()
        except StockItem.DoesNotExist:
            return Decimal('0')
        return item.quantity

    def sell(self, qty, sale_type='b2c_cash', client=None, **extra):
        body = {'part_id': self.part.pk, 'sale_type': sale_type, 'quantity': str(qty), 'unit_value': '10', **extra}
        return (client or self.client).post(self.sale_url, body, format='json')

    def customer(self):
        return Company.objects.create(name='Acme', is_customer=True)


class OneLocationTest(PickTestBase):
    def test_sale_by_part_takes_from_the_only_item(self):
        only = self.stock(self.warehouse, 30)
        r = self.sell(5)
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(self.qty(only), 25)
        self.assertEqual(len(r.data['movements']), 1)
        self.assertEqual(SaleTypeMovement.objects.count(), 1)

    def test_old_stock_item_id_client_still_works(self):
        item = self.stock(self.warehouse, 30)
        r = self.client.post(
            self.sale_url,
            {'stock_item_id': item.pk, 'sale_type': 'gift', 'quantity': '2', 'unit_value': '5'},
            format='json',
        )
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(self.qty(item), 28)
        self.assertIsNone(SaleTypeMovement.objects.get(pk=r.data['id']).sale_group)

    def test_stock_item_id_is_still_limited_to_that_item(self):
        small = self.stock(self.shop, 5)
        self.stock(self.warehouse, 50)
        r = self.client.post(
            self.sale_url,
            {'stock_item_id': small.pk, 'sale_type': 'b2c_cash', 'quantity': '8', 'unit_value': '1'},
            format='json',
        )
        self.assertEqual(r.status_code, 400)

    def test_gift_by_part(self):
        item = self.stock(self.shop, 10)
        r = self.sell(3, sale_type='gift')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(self.qty(item), 7)


class DefaultFirstTest(PickTestBase):
    def setUp(self):
        super().setUp()
        self.in_shop = self.stock(self.shop, 20)
        self.in_wh = self.stock(self.warehouse, 50)

    def test_default_location_is_used_first_even_when_smaller(self):
        r = self.sell(15)
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(self.qty(self.in_shop), 5)
        self.assertEqual(self.qty(self.in_wh), 50)

    def test_split_across_shop_and_warehouse(self):
        r = self.sell(25)
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(self.qty(self.in_shop), 0)
        self.assertEqual(self.qty(self.in_wh), 45)
        moves = SaleTypeMovement.objects.order_by('id')
        self.assertEqual(moves.count(), 2)
        self.assertEqual(len({m.sale_group for m in moves}), 1)
        self.assertIsNotNone(moves[0].sale_group)
        self.assertEqual([m.quantity for m in moves], [Decimal('20'), Decimal('5')])
        self.assertEqual(
            [(m['location'], Decimal(m['quantity'])) for m in r.data['movements']],
            [('Shop', Decimal('20')), ('Warehouse', Decimal('5'))],
        )
        self.assertEqual(sum(m.total_value for m in moves), Decimal('250'))

    def test_sale_bigger_than_shop_and_warehouse_stock_each_but_not_total(self):
        self.sell(25)
        r = self.sell(60)  # only 45 left in total
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.qty(self.in_wh), 45)

    def test_sell_25_then_45_empties_everything(self):
        self.assertEqual(self.sell(25).status_code, 201)
        self.assertEqual(self.sell(45).status_code, 201)
        self.assertEqual(self.qty(self.in_shop), 0)
        self.assertEqual(self.qty(self.in_wh), 0)
        # Emptied items are deleted by InvenTree; the sale records must survive.
        self.assertEqual(SaleTypeMovement.objects.count(), 3)

    def test_short_stock_refused_and_nothing_saved(self):
        r = self.sell(71)
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.qty(self.in_shop), 20)
        self.assertEqual(self.qty(self.in_wh), 50)
        self.assertEqual(SaleTypeMovement.objects.count(), 0)

    def test_exact_total_is_allowed(self):
        self.assertEqual(self.sell(70).status_code, 201)
        self.assertEqual(self.qty(self.in_shop), 0)
        self.assertEqual(self.qty(self.in_wh), 0)

    def test_shelf_under_default_location_counts_as_default(self):
        shelf_item = self.stock(self.shelf, 8)
        r = self.sell(3)
        self.assertEqual(r.status_code, 201, r.content)
        # Shop (20) and the shelf (8) are both "Shop" stock; biggest first.
        self.assertEqual(self.qty(self.in_shop), 17)
        self.assertEqual(self.qty(shelf_item), 8)
        self.assertEqual(self.qty(self.in_wh), 50)
        self.sell(17 + 8)
        self.assertEqual(self.qty(self.in_wh), 50)

    def test_within_a_group_biggest_stock_first_then_id(self):
        small = self.stock(self.shelf, 4)
        picks = pick_stock_for_sale(self.part, Decimal('21'))
        self.assertEqual([(i.pk, q) for i, q in picks], [(self.in_shop.pk, Decimal('20')), (small.pk, Decimal('1'))])

    def test_items_not_in_stock_are_ignored(self):
        self.in_shop.quantity = 0
        self.in_shop.save()
        r = self.sell(10)
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(self.qty(self.in_wh), 40)


class SettingTest(PickTestBase):
    def setUp(self):
        super().setUp()
        self.in_shop = self.stock(self.shop, 20)
        self.in_wh = self.stock(self.warehouse, 50)

    def test_blank_setting_takes_the_biggest_stock_first(self):
        set_default_location(None)
        self.assertEqual(self.sell(10).status_code, 201)
        self.assertEqual(self.qty(self.in_wh), 40)
        self.assertEqual(self.qty(self.in_shop), 20)

    def test_deleted_location_still_sells(self):
        set_default_location(99999)
        r = self.sell(10)
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(self.qty(self.in_wh), 40)

    def test_garbage_setting_still_sells(self):
        from plugin.models import PluginConfig, PluginSetting

        config = PluginConfig.objects.get(key='stationerysales')
        PluginSetting.objects.filter(plugin=config, key='DEFAULT_SALE_LOCATION').update(value='not a number')
        self.assertEqual(self.sell(10).status_code, 201)

    def test_setting_is_a_stock_location_picker(self):
        definition = StationerySalesPlugin.SETTINGS['DEFAULT_SALE_LOCATION']
        self.assertEqual(definition['model'], 'stock.stocklocation')
        self.assertTrue(StockLocation.get_api_url())


class CountingTest(PickTestBase):
    def test_split_sale_counts_once_in_the_sales_report(self):
        self.stock(self.shop, 20)
        self.stock(self.warehouse, 50)
        self.sell(25)  # two movement rows, one sale
        self.sell(1)  # one row, one sale
        r = self.client.get(reverse('plugin:stationerysales:reports-sales'))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data['by_sale_type']['b2c_cash']['transaction_count'], 2)
        self.assertEqual(r.data['totals']['transaction_count'], 2)
        self.assertEqual(Decimal(r.data['totals']['total_quantity']), Decimal('26'))
        self.assertEqual(Decimal(r.data['totals']['transaction_value']), Decimal('260'))

    def test_old_rows_without_group_each_count_as_one_sale(self):
        item = self.stock(self.shop, 20)
        for _ in range(2):
            self.client.post(
                self.sale_url,
                {'stock_item_id': item.pk, 'sale_type': 'b2c_cash', 'quantity': '1', 'unit_value': '1'},
                format='json',
            )
        r = self.client.get(reverse('plugin:stationerysales:reports-sales'))
        self.assertEqual(r.data['totals']['transaction_count'], 2)

    def test_split_gift_counts_once(self):
        self.stock(self.shop, 5)
        self.stock(self.warehouse, 50)
        self.sell(8, sale_type='gift')
        r = self.client.get(reverse('plugin:stationerysales:reports-gifts'))
        self.assertEqual(r.data['totals']['gift_count'], 1)
        self.assertEqual(Decimal(r.data['totals']['total_quantity']), Decimal('8'))
        self.assertEqual(Decimal(r.data['totals']['total_value']), Decimal('80'))

    def test_movement_list_is_one_row_per_stock_item_with_sale_group(self):
        self.stock(self.shop, 5)
        self.stock(self.warehouse, 50)
        self.sell(8)
        r = self.client.get(reverse('plugin:stationerysales:movement-list'), {'limit': 1})
        self.assertEqual(r.data['count'], 2)
        self.assertEqual(len(r.data['results']), 1)
        page2 = self.client.get(reverse('plugin:stationerysales:movement-list'), {'limit': 1, 'offset': 1})
        self.assertEqual(len(page2.data['results']), 1)
        groups = {r.data['results'][0]['sale_group'], page2.data['results'][0]['sale_group']}
        self.assertEqual(len(groups), 1)
        self.assertNotIn(None, groups)


class InvoiceTest(PickTestBase):
    def b2b(self, items):
        return self.client.post(
            self.b2b_url, {'customer_id': self.customer().pk, 'items': items}, format='json'
        )

    def test_split_b2b_line_shows_one_row_per_product_and_totals_stay_right(self):
        self.stock(self.shop, 20)
        self.stock(self.warehouse, 50)
        r = self.b2b([{'part_id': self.part.pk, 'quantity': '25', 'unit_value': '10'}])
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.data['line_count'], 1)
        self.assertEqual(Decimal(r.data['total']), Decimal('250'))
        invoice = Invoice.objects.get(pk=r.data['invoice_id'])
        self.assertEqual(InvoiceLineItem.objects.filter(invoice=invoice).count(), 2)  # one per movement
        detail = self.client.get(reverse('plugin:stationerysales:invoice-detail', args=[invoice.pk]))
        self.assertEqual(len(detail.data['lines']), 1)
        line = detail.data['lines'][0]
        self.assertEqual(Decimal(line['quantity']), Decimal('25'))
        self.assertEqual(Decimal(line['line_total']), Decimal('250'))
        self.assertEqual(len(line['sale_type_movement_ids']), 2)
        self.assertEqual(Decimal(detail.data['total']), Decimal('250'))

    def test_b2b_collected_and_count_are_right_after_a_payment(self):
        self.stock(self.shop, 20)
        self.stock(self.warehouse, 50)
        r = self.b2b([{'part_id': self.part.pk, 'quantity': '25', 'unit_value': '10'}])
        pay = self.client.post(
            reverse('plugin:stationerysales:invoice-payments', args=[r.data['invoice_id']]),
            {'amount': '100', 'method': 'cash'},
            format='json',
        )
        self.assertEqual(pay.status_code, 201, pay.content)
        report = self.client.get(reverse('plugin:stationerysales:reports-sales'))
        b2b = report.data['by_sale_type']['b2b_credit']
        self.assertEqual(b2b['transaction_count'], 1)
        self.assertEqual(Decimal(b2b['transaction_value']), Decimal('250'))
        self.assertEqual(Decimal(b2b['collected_value']), Decimal('100'))

    def test_same_product_on_two_lines_is_checked_together(self):
        self.stock(self.shop, 20)
        self.stock(self.warehouse, 10)
        too_much = self.b2b([
            {'part_id': self.part.pk, 'quantity': '20', 'unit_value': '1'},
            {'part_id': self.part.pk, 'quantity': '20', 'unit_value': '1'},
        ])
        self.assertEqual(too_much.status_code, 400)
        self.assertEqual(Invoice.objects.count(), 0)
        ok = self.b2b([
            {'part_id': self.part.pk, 'quantity': '15', 'unit_value': '1'},
            {'part_id': self.part.pk, 'quantity': '15', 'unit_value': '1'},
        ])
        self.assertEqual(ok.status_code, 201, ok.content)
        self.assertEqual(sum(i.quantity for i in StockItem.objects.filter(part=self.part)), 0)

    def test_b2b_with_stock_item_id_still_works(self):
        item = self.stock(self.warehouse, 10)
        r = self.b2b([{'stock_item_id': item.pk, 'quantity': '4', 'unit_value': '3'}])
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(self.qty(item), 6)

    def test_short_b2b_part_line_saves_nothing(self):
        self.stock(self.shop, 3)
        r = self.b2b([{'part_id': self.part.pk, 'quantity': '4', 'unit_value': '3'}])
        self.assertEqual(r.status_code, 400)
        self.assertEqual(Invoice.objects.count(), 0)
        self.assertEqual(SaleTypeMovement.objects.count(), 0)


class BackdatedTest(PickTestBase):
    def setUp(self):
        super().setUp()
        self.in_shop = self.stock(self.shop, 20)
        self.in_wh = self.stock(self.warehouse, 50)
        self.boss = APIClient()
        self.boss.force_authenticate(self.superuser)

    def test_backdated_without_stock_reduction_makes_one_movement_and_moves_nothing(self):
        r = self.sell(25, client=self.boss, sale_date='2026-12-01', reduce_stock=False)
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(SaleTypeMovement.objects.count(), 1)
        self.assertEqual(SaleTypeMovement.objects.get().quantity, Decimal('25'))
        self.assertEqual(self.qty(self.in_shop), 20)
        self.assertEqual(self.qty(self.in_wh), 50)

    def test_backdated_with_stock_reduction_splits_like_a_normal_sale(self):
        r = self.sell(25, client=self.boss, sale_date='2026-12-01')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(self.qty(self.in_shop), 0)
        self.assertEqual(self.qty(self.in_wh), 45)
        self.assertEqual(SaleTypeMovement.objects.count(), 2)
        self.assertEqual({str(m.sale_date) for m in SaleTypeMovement.objects.all()}, {'2026-12-01'})

    def test_cashier_cannot_backdate(self):
        self.assertEqual(self.sell(1, sale_date='2026-12-01').status_code, 403)


class SpecialTypesTest(PickTestBase):
    def test_restock_with_part_id_is_refused(self):
        self.stock(self.warehouse, 5)
        r = self.sell(5, sale_type='restock')
        self.assertEqual(r.status_code, 400)

    def test_restock_with_stock_item_id_unchanged(self):
        item = self.stock(self.warehouse, 5)
        r = self.client.post(
            self.sale_url,
            {'stock_item_id': item.pk, 'sale_type': 'restock', 'quantity': '5', 'unit_value': '1'},
            format='json',
        )
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(self.qty(item), 10)

    def test_correction_with_stock_item_id_unchanged(self):
        item = self.stock(self.warehouse, 5)
        r = self.client.post(
            self.sale_url,
            {'stock_item_id': item.pk, 'sale_type': 'correction', 'quantity': '2', 'unit_value': '0'},
            format='json',
        )
        self.assertEqual(r.status_code, 201, r.content)

    def test_neither_stock_item_nor_part_is_refused(self):
        r = self.client.post(self.sale_url, {'sale_type': 'b2c_cash', 'quantity': '1'}, format='json')
        self.assertEqual(r.status_code, 400)


class CostRuleTest(PickTestBase):
    def test_cost_of_the_first_item_the_sale_takes_from(self):
        self.stock(self.shop, 10, price=Decimal('4'))
        self.stock(self.warehouse, 50, price=Decimal('7'))
        self.assertEqual(sale_cost_per_piece(self.part), Decimal('4'))

    def test_falls_back_to_the_highest_cost_when_first_has_none(self):
        self.stock(self.shop, 10)
        self.stock(self.warehouse, 50, price=Decimal('7'))
        extra = self.stock(self.warehouse, 5, price=Decimal('9'))
        self.assertEqual(sale_cost_per_piece(self.part), Decimal('9'))
        self.assertIsNotNone(extra)

    def test_no_cost_anywhere_means_none(self):
        self.stock(self.shop, 10)
        self.assertIsNone(sale_cost_per_piece(self.part))


@skipUnless(connection.vendor == 'postgresql', 'row locks need PostgreSQL; SQLite ignores select_for_update')
class RaceTest(TransactionTestCase):
    """Two cashiers selling the last stock at the same moment: only one wins."""

    def test_two_sales_racing_for_the_last_items(self):
        user = User.objects.create_user('racer', password='pw', is_staff=True)
        part = Part.objects.create(name='Race Pen', description='t', active=True, salable=True)
        item = StockItem.objects.create(part=part, quantity=10)
        url = reverse('plugin:stationerysales:record-sale')
        results = []

        def go():
            client = APIClient()
            client.force_authenticate(user)
            results.append(
                client.post(
                    url,
                    {'part_id': part.pk, 'sale_type': 'b2c_cash', 'quantity': '8', 'unit_value': '1'},
                    format='json',
                ).status_code
            )
            connection.close()

        threads = [threading.Thread(target=go) for _ in range(2)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(sorted(results), [201, 400])
        item.refresh_from_db()
        self.assertEqual(item.quantity, 2)


class SaleProductListTest(PickTestBase):
    def url(self):
        return reverse('plugin:stationerysales:sale-product-list')

    def test_one_row_per_product_with_total_and_default_first_breakdown(self):
        self.stock(self.warehouse, 50, price=Decimal('7'))
        self.stock(self.shop, 20, price=Decimal('4'))
        other = Part.objects.create(name='Ruler', description='t', active=True, salable=True)
        self.stock(self.warehouse, 3, part=other)
        r = self.client.get(self.url())
        self.assertEqual(r.status_code, 200)
        self.assertEqual([row['name'] for row in r.data], ['Pen', 'Ruler'])
        pen = r.data[0]
        self.assertEqual(Decimal(pen['total_quantity']), Decimal('70'))
        self.assertEqual([b['location'] for b in pen['breakdown']], ['Shop', 'Warehouse'])
        self.assertEqual(Decimal(pen['cost_per_piece']), Decimal('4'))
        self.assertIsNone(r.data[1]['cost_per_piece'])

    def test_search_and_products_without_stock_are_left_out(self):
        self.stock(self.shop, 5)
        Part.objects.create(name='Empty Thing', description='t', active=True, salable=True)
        self.assertEqual(len(self.client.get(self.url()).data), 1)
        self.assertEqual(len(self.client.get(self.url(), {'search': 'zzz'}).data), 0)
        self.assertEqual(len(self.client.get(self.url(), {'search': 'pe'}).data), 1)

    def test_requires_login(self):
        self.assertEqual(APIClient().get(self.url()).status_code in (401, 403), True)


class EmptiedItemTest(PickTestBase):
    """InvenTree deletes a stock item when a sale takes it to zero. The sale
    records must survive: StockItemTracking.item is SET_NULL (the tracking
    entry is kept, only its item link is cleared), and
    SaleTypeMovement.tracking_entry points at that kept entry. They would only
    go if the Part itself were deleted (movement.part is PROTECT anyway)."""

    def b2b_sell_everything(self):
        self.stock(self.shop, 20)
        self.stock(self.warehouse, 50)
        return self.client.post(
            self.b2b_url,
            {'customer_id': self.customer().pk, 'items': [{'part_id': self.part.pk, 'quantity': '70', 'unit_value': '10'}]},
            format='json',
        )

    def test_movements_counts_and_invoice_survive_items_being_deleted(self):
        from stock.models import StockItemTracking

        r = self.b2b_sell_everything()
        self.assertEqual(r.status_code, 201, r.content)

        # Both stock items were emptied and deleted by InvenTree...
        self.assertEqual(StockItem.objects.filter(part=self.part).count(), 0)
        # ...but the sale rows and their tracking entries are still there.
        movements = SaleTypeMovement.objects.all()
        self.assertEqual(movements.count(), 2)
        for movement in movements:
            self.assertIsNotNone(movement.tracking_entry_id)
            self.assertIsNone(movement.tracking_entry.item)  # SET_NULL, not CASCADE
        self.assertEqual(StockItemTracking.objects.filter(sale_type_movement__isnull=False).count(), 2)

        # Reports still count the sale once, with the right money.
        report = self.client.get(reverse('plugin:stationerysales:reports-sales')).data
        self.assertEqual(report['by_sale_type']['b2b_credit']['transaction_count'], 1)
        self.assertEqual(Decimal(report['by_sale_type']['b2b_credit']['transaction_value']), Decimal('700'))
        self.assertEqual(Decimal(report['totals']['total_quantity']), Decimal('70'))

        # Invoice detail still shows one row per product with the full figures.
        detail = self.client.get(reverse('plugin:stationerysales:invoice-detail', args=[r.data['invoice_id']])).data
        self.assertEqual(len(detail['lines']), 1)
        self.assertEqual(Decimal(detail['lines'][0]['quantity']), Decimal('70'))
        self.assertEqual(Decimal(detail['lines'][0]['line_total']), Decimal('700'))
        self.assertEqual(Decimal(detail['total']), Decimal('700'))

    def test_split_b2b_credit_sale_can_be_paid(self):
        r = self.b2b_sell_everything()
        invoice_id = r.data['invoice_id']
        pay_url = reverse('plugin:stationerysales:invoice-payments', args=[invoice_id])
        first = self.client.post(pay_url, {'amount': '300', 'method': 'cash'}, format='json')
        self.assertEqual(first.status_code, 201, first.content)
        detail = self.client.get(reverse('plugin:stationerysales:invoice-detail', args=[invoice_id])).data
        self.assertEqual(Decimal(detail['outstanding']), Decimal('400'))
        self.assertEqual(detail['status'], 'partially_paid')
        second = self.client.post(pay_url, {'amount': '400', 'method': 'cash'}, format='json')
        self.assertEqual(second.status_code, 201, second.content)
        detail = self.client.get(reverse('plugin:stationerysales:invoice-detail', args=[invoice_id])).data
        self.assertEqual(detail['status'], 'paid')
        self.assertEqual(Decimal(detail['outstanding']), Decimal('0'))
        self.assertEqual(len(detail['lines']), 1)
        # An overpayment is still refused.
        over = self.client.post(pay_url, {'amount': '1', 'method': 'cash'}, format='json')
        self.assertEqual(over.status_code, 400)

    def test_cash_sale_emptying_one_item_keeps_the_record_and_the_count(self):
        item = self.stock(self.shop, 5)
        r = self.sell(5)
        self.assertEqual(r.status_code, 201, r.content)
        self.assertFalse(StockItem.objects.filter(pk=item.pk).exists())
        self.assertEqual(SaleTypeMovement.objects.count(), 1)
        report = self.client.get(reverse('plugin:stationerysales:reports-sales')).data
        self.assertEqual(report['by_sale_type']['b2c_cash']['transaction_count'], 1)
        history = self.client.get(reverse('plugin:stationerysales:movement-list')).data
        self.assertEqual(history['count'], 1)


class OldClientResponseTest(PickTestBase):
    """Clients that send stock_item_id get the same fields as before; the new
    fields (sale_group, movements) are only added."""

    def test_single_sale_with_stock_item_id(self):
        item = self.stock(self.warehouse, 10)
        r = self.client.post(
            self.sale_url,
            {'stock_item_id': item.pk, 'sale_type': 'b2c_cash', 'quantity': '2', 'unit_value': '5'},
            format='json',
        )
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(set(r.data), {'id', 'sale_group', 'movements'})  # 'id' was the only field before
        self.assertIsInstance(r.data['id'], int)
        self.assertEqual(SaleTypeMovement.objects.get(pk=r.data['id']).sale_type, 'b2c_cash')
        self.assertIsNone(r.data['sale_group'])
        self.assertEqual(len(r.data['movements']), 1)
        self.assertEqual(r.data['movements'][0]['id'], r.data['id'])
        self.assertEqual(r.data['movements'][0]['stock_item_id'], item.pk)

    def test_b2b_sale_with_stock_item_id(self):
        item = self.stock(self.warehouse, 10)
        r = self.client.post(
            self.b2b_url,
            {'customer_id': self.customer().pk, 'items': [{'stock_item_id': item.pk, 'quantity': '4', 'unit_value': '3'}]},
            format='json',
        )
        self.assertEqual(r.status_code, 201, r.content)
        # Exactly the fields this endpoint returned before (nothing added, nothing removed).
        self.assertEqual(
            set(r.data), {'invoice_id', 'reference', 'total', 'outstanding', 'status', 'line_count'}
        )
        self.assertEqual(r.data['line_count'], 1)
        self.assertEqual(Decimal(r.data['total']), Decimal('12'))
        self.assertEqual(r.data['status'], 'unpaid')
        # Rows made through stock_item_id have no sale_group (counted one by one, as before).
        self.assertIsNone(SaleTypeMovement.objects.get().sale_group)
