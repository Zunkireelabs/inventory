"""URL conf for the plugin tests: InvenTree's URLs plus the plugin's URLs under
/api/plugin/stationerysales/ (the /api/ prefix skips InvenTree's session-login
redirect, so force_authenticate works in tests)."""

from django.urls import include, re_path

from InvenTree.urls import urlpatterns as base
from stationery_sales.plugin import StationerySalesPlugin

_plugin_urls = StationerySalesPlugin().setup_urls()

urlpatterns = [
    re_path(
        r'^api/plugin/',
        include(([re_path(r'^stationerysales/', include((_plugin_urls, 'stationerysales')))], 'plugin')),
    )
] + list(base)
