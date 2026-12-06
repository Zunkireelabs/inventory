from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.contrib.auth.models import User
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from company.models import Company
from part.models import Part
from stock.models import StockItem

from .models import Invoice, SaleTypeMovement


class BackdatedSaleTest(APITestCase):
    """Superuser-only backdated sales: sale_date and reduce_stock."""

    def setUp(self):
        self.owner = User.objects.create_user(
            'owner', password='pw', is_staff=True, is_superuser=True
        )
        self.staff = User.objects.create_user('staff', password='pw', is_staff=True)
        self.part = Part.objects.create(
            name='Test Pen', description='Test', active=True, purchaseable=True, salable=True
        )
        self.stock_item = StockItem.objects.create(part=self.part, quantity=10)
        self.customer = Company.objects.create(name='Acme Stationers', is_customer=True)
        self.sale_url = reverse('plugin:stationerysales:record-sale')
        self.b2b_url = reverse('plugin:stationerysales:record-b2b-sale')
        self.report_url = reverse('plugin:stationerysales:reports-sales')
        self.list_url = reverse('plugin:stationerysales:movement-list')
        self.today = timezone.localdate()
        self.past = self.today - timedelta(days=20)
        self.client.force_authenticate(self.owner)

    def sale(self, **extra):
        body = {
            'stock_item_id': self.stock_item.pk,
            'sale_type': 'b2c_cash',
            'quantity': '2',
            'unit_value': '30.00',
            **extra,
        }
        return self.client.post(self.sale_url, body, format='json')

    def stock(self):
        self.stock_item.refresh_from_db()
        return self.stock_item.quantity

    def report(self, day):
        response = self.client.get(self.report_url, {'date_from': day, 'date_to': day})
        self.assertEqual(response.status_code, 200)
        return Decimal(response.data['totals']['transaction_value'])

    # ---- permission ----
    def test_staff_cannot_send_sale_date(self):
        self.client.force_authenticate(self.staff)
        response = self.sale(sale_date=self.past.isoformat())
        self.assertEqual(response.status_code, 403)
        self.assertEqual(SaleTypeMovement.objects.count(), 0)
        self.assertEqual(self.stock(), 10)

    def test_staff_cannot_skip_the_stock_change(self):
        self.client.force_authenticate(self.staff)
        response = self.sale(reduce_stock=False)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(SaleTypeMovement.objects.count(), 0)
        self.assertEqual(self.stock(), 10)

    def test_staff_b2b_with_sale_date_forbidden(self):
        self.client.force_authenticate(self.staff)
        response = self.client.post(
            self.b2b_url,
            {
                'items': [{'stock_item_id': self.stock_item.pk, 'quantity': '1', 'unit_value': '10'}],
                'customer_id': self.customer.pk,
                'sale_date': self.past.isoformat(),
            },
            format='json',
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(Invoice.objects.count(), 0)
        self.assertEqual(self.stock(), 10)

    def test_staff_normal_sale_still_works_and_is_not_backdated(self):
        self.client.force_authenticate(self.staff)
        response = self.sale()
        self.assertEqual(response.status_code, 201, response.content)
        movement = SaleTypeMovement.objects.get()
        self.assertIsNone(movement.sale_date)
        self.assertFalse(movement.is_backdated)
        self.assertEqual(self.stock(), 8)

    # ---- date handling ----
    def test_backdated_sale_counts_on_its_day_not_today(self):
        response = self.sale(sale_date=self.past.isoformat())
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(self.report(self.past.isoformat()), Decimal('60'))
        self.assertEqual(self.report(self.today.isoformat()), Decimal('0'))
        movement = SaleTypeMovement.objects.get()
        self.assertEqual(movement.sale_date, self.past)
        self.assertTrue(movement.is_backdated)
        # the real record time is kept
        self.assertEqual(timezone.localtime(movement.created_at).date(), self.today)

    def test_normal_sale_counts_today(self):
        self.sale()
        self.assertEqual(self.report(self.today.isoformat()), Decimal('60'))

    def test_movement_list_uses_effective_date_and_flags_backdated(self):
        self.sale(sale_date=self.past.isoformat())
        self.sale()
        past_rows = self.client.get(
            self.list_url, {'date_from': self.past.isoformat(), 'date_to': self.past.isoformat()}
        ).data['results']
        self.assertEqual(len(past_rows), 1)
        self.assertTrue(past_rows[0]['backdated'])
        self.assertEqual(past_rows[0]['sale_date'], self.past.isoformat())
        today_rows = self.client.get(
            self.list_url, {'date_from': self.today.isoformat(), 'date_to': self.today.isoformat()}
        ).data['results']
        self.assertEqual(len(today_rows), 1)
        self.assertFalse(today_rows[0]['backdated'])

    def test_future_beyond_one_day_rejected_tomorrow_allowed(self):
        too_far = (self.today + timedelta(days=2)).isoformat()
        response = self.sale(sale_date=too_far)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(SaleTypeMovement.objects.count(), 0)
        self.assertEqual(self.stock(), 10)

        tomorrow = (self.today + timedelta(days=1)).isoformat()
        self.assertEqual(self.sale(sale_date=tomorrow).status_code, 201)

    def test_invalid_date_rejected(self):
        self.assertEqual(self.sale(sale_date='not-a-date').status_code, 400)
        self.assertEqual(SaleTypeMovement.objects.count(), 0)

    def test_very_old_date_has_no_lower_limit(self):
        self.assertEqual(self.sale(sale_date='2020-01-01').status_code, 201)

    # ---- stock ----
    def test_reduce_stock_true_deducts(self):
        response = self.sale(sale_date=self.past.isoformat(), reduce_stock=True)
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(self.stock(), 8)

    def test_reduce_stock_default_deducts(self):
        self.sale(sale_date=self.past.isoformat())
        self.assertEqual(self.stock(), 8)

    def test_reduce_stock_false_leaves_stock_untouched(self):
        response = self.sale(sale_date=self.past.isoformat(), reduce_stock=False)
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(self.stock(), 10)
        self.assertEqual(self.report(self.past.isoformat()), Decimal('60'))

    def test_insufficient_stock_refused_when_reducing(self):
        response = self.sale(sale_date=self.past.isoformat(), quantity='11')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(SaleTypeMovement.objects.count(), 0)
        self.assertEqual(self.stock(), 10)

    def test_more_than_stock_allowed_when_not_reducing(self):
        response = self.sale(sale_date=self.past.isoformat(), quantity='11', reduce_stock=False)
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(self.stock(), 10)

    def test_stock_history_note_mentions_backdated_sale(self):
        self.sale(sale_date=self.past.isoformat())
        notes = [e.notes for e in self.stock_item.tracking_info.all()]
        self.assertTrue(
            any(f'Backdated sale ({self.past.isoformat()})' in n for n in notes), notes
        )
        self.assertIn('Backdated sale', SaleTypeMovement.objects.get().notes)

    def test_gift_can_be_backdated(self):
        response = self.sale(sale_type='gift', sale_date=self.past.isoformat())
        self.assertEqual(response.status_code, 201, response.content)
        gifts = self.client.get(reverse('plugin:stationerysales:reports-gifts'), {
            'date_from': self.past.isoformat(), 'date_to': self.past.isoformat(),
        })
        self.assertEqual(Decimal(gifts.data['totals']['total_value']), Decimal('60'))

    # ---- credit sale ----
    def test_credit_sale_invoice_dates_follow_the_sale_date(self):
        response = self.client.post(
            self.b2b_url,
            {
                'items': [{'stock_item_id': self.stock_item.pk, 'quantity': '2', 'unit_value': '30'}],
                'customer_id': self.customer.pk,
                'sale_date': self.past.isoformat(),
            },
            format='json',
        )
        self.assertEqual(response.status_code, 201, response.content)
        invoice = Invoice.objects.get()
        self.assertEqual(invoice.invoice_date, self.past)
        self.assertEqual(invoice.due_date, self.past + timedelta(days=30))
        self.assertEqual(self.stock(), 8)
        self.assertEqual(self.report(self.past.isoformat()), Decimal('60'))
        self.assertEqual(self.report(self.today.isoformat()), Decimal('0'))

    def test_credit_sale_explicit_due_date_wins(self):
        due = (self.past + timedelta(days=5)).isoformat()
        response = self.client.post(
            self.b2b_url,
            {
                'items': [{'stock_item_id': self.stock_item.pk, 'quantity': '1', 'unit_value': '30'}],
                'customer_id': self.customer.pk,
                'sale_date': self.past.isoformat(),
                'due_date': due,
            },
            format='json',
        )
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(Invoice.objects.get().due_date.isoformat(), due)

    def test_credit_sale_without_reducing_stock(self):
        response = self.client.post(
            self.b2b_url,
            {
                'items': [{'stock_item_id': self.stock_item.pk, 'quantity': '3', 'unit_value': '30'}],
                'customer_id': self.customer.pk,
                'sale_date': self.past.isoformat(),
                'reduce_stock': False,
            },
            format='json',
        )
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(self.stock(), 10)
        self.assertEqual(Invoice.objects.count(), 1)

    def test_normal_credit_sale_dates_unchanged(self):
        response = self.client.post(
            self.b2b_url,
            {
                'items': [{'stock_item_id': self.stock_item.pk, 'quantity': '1', 'unit_value': '30'}],
                'customer_id': self.customer.pk,
            },
            format='json',
        )
        self.assertEqual(response.status_code, 201, response.content)
        invoice = Invoice.objects.get()
        self.assertEqual(invoice.invoice_date, self.today)
        self.assertEqual(invoice.due_date, self.today + timedelta(days=30))

    def test_credit_sale_atomic_rollback_when_second_line_fails(self):
        other = Part.objects.create(
            name='Other', description='t', active=True, purchaseable=True, salable=True
        )
        second = StockItem.objects.create(part=other, quantity=5)
        # line 2 is invalid (more than stock, stock is being reduced): nothing saved
        response = self.client.post(
            self.b2b_url,
            {
                'items': [
                    {'stock_item_id': self.stock_item.pk, 'quantity': '2', 'unit_value': '30'},
                    {'stock_item_id': second.pk, 'quantity': '99', 'unit_value': '30'},
                ],
                'customer_id': self.customer.pk,
                'sale_date': self.past.isoformat(),
            },
            format='json',
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(Invoice.objects.count(), 0)
        self.assertEqual(SaleTypeMovement.objects.count(), 0)
        self.assertEqual(self.stock(), 10)

    def test_failure_while_writing_rolls_everything_back(self):
        from stationery_sales import services

        real = services.record_sale_movement
        calls = {'n': 0}

        def flaky(**kwargs):
            calls['n'] += 1
            if calls['n'] == 2:
                raise RuntimeError('boom')
            return real(**kwargs)

        other = Part.objects.create(
            name='Other', description='t', active=True, purchaseable=True, salable=True
        )
        second = StockItem.objects.create(part=other, quantity=5)
        body = {
            'items': [
                {'stock_item_id': self.stock_item.pk, 'quantity': '2', 'unit_value': '30'},
                {'stock_item_id': second.pk, 'quantity': '1', 'unit_value': '30'},
            ],
            'customer_id': self.customer.pk,
            'sale_date': self.past.isoformat(),
        }
        with mock.patch('stationery_sales.api.record_sale_movement', side_effect=flaky):
            try:
                response = self.client.post(self.b2b_url, body, format='json')
                self.assertGreaterEqual(response.status_code, 500)
            except RuntimeError:
                pass
        self.assertEqual(calls['n'], 2)
        self.assertEqual(Invoice.objects.count(), 0)
        self.assertEqual(SaleTypeMovement.objects.count(), 0)
        self.assertEqual(self.stock(), 10)
