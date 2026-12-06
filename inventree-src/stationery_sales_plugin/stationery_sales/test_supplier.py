from django.contrib.auth.models import User
from django.urls import reverse
from rest_framework.test import APITestCase

from company.models import Company


class SupplierTaxIdTest(APITestCase):
    """The Add supplier form on New Purchase uses InvenTree's company API and
    its native, OPTIONAL tax_id (VAT / PAN no.) field.
    """

    def setUp(self):
        self.user = User.objects.create_user(
            'supplier-tester', password='pw', is_staff=True, is_superuser=True
        )
        self.client.force_authenticate(self.user)
        self.url = reverse('api-company-list')

    def body(self, **extra):
        return {'name': 'Kathmandu Stationers', 'is_supplier': True, 'is_customer': False, **extra}

    def test_supplier_without_tax_id_is_created(self):
        response = self.client.post(self.url, self.body(), format='json')
        self.assertEqual(response.status_code, 201, response.content)
        company = Company.objects.get(pk=response.data['pk'])
        self.assertTrue(company.is_supplier)
        self.assertEqual(company.tax_id, '')

    def test_supplier_with_blank_tax_id_is_created(self):
        response = self.client.post(self.url, self.body(tax_id=''), format='json')
        self.assertEqual(response.status_code, 201, response.content)

    def test_tax_id_is_saved_and_returned(self):
        response = self.client.post(self.url, self.body(tax_id='601234567'), format='json')
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(Company.objects.get(pk=response.data['pk']).tax_id, '601234567')

        listing = self.client.get(self.url, {'is_supplier': True})
        self.assertEqual(listing.status_code, 200)
        rows = listing.data['results'] if isinstance(listing.data, dict) else listing.data
        self.assertEqual(rows[0]['tax_id'], '601234567')

    def test_tax_id_has_a_sane_max_length_only(self):
        response = self.client.post(self.url, self.body(tax_id='9' * 51), format='json')
        self.assertEqual(response.status_code, 400)
        response = self.client.post(self.url, self.body(tax_id='AB-12 / 345'), format='json')
        self.assertEqual(response.status_code, 201, response.content)  # no format check
