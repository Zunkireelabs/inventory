"""Django admin registration. v1 management surface for PartSaleUnit — no
dedicated frontend screen yet, admins manage sale units here directly.
"""

from django.contrib import admin

from .models import PartSaleUnit, Purchase, PurchaseLine


class PartSaleUnitAdmin(admin.ModelAdmin):
    list_display = ('part', 'name', 'conversion_factor', 'price', 'is_default')
    list_filter = ('is_default',)
    search_fields = ('part__name', 'name')
    raw_id_fields = ('part',)


# AppMixin plugins can have their app registry reloaded more than once in
# the same process (e.g. under PLUGIN_TESTING_SETUP), which re-runs
# admin.autodiscover() — guard against Django's AlreadyRegistered on the
# second pass instead of crashing.
if not admin.site.is_registered(PartSaleUnit):
    admin.site.register(PartSaleUnit, PartSaleUnitAdmin)


class PurchaseLineInline(admin.TabularInline):
    model = PurchaseLine
    extra = 0
    raw_id_fields = ('part', 'sale_unit', 'stock_item')


class PurchaseAdmin(admin.ModelAdmin):
    list_display = ('id', 'date', 'supplier', 'bill_number', 'location')
    inlines = [PurchaseLineInline]
    raw_id_fields = ('supplier', 'location')


if not admin.site.is_registered(Purchase):
    admin.site.register(Purchase, PurchaseAdmin)
