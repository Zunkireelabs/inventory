"""Throwaway-database test settings for the stationery_sales plugin.

Why this exists: under plain `manage.py test` the plugin app is not registered,
its URLs are not mounted, and USE_TZ is off (InvenTree turns it off while
testing, production has it on). This module fixes those three things, and
REFUSES to run against anything except a SQLite file or a Postgres on
127.0.0.1, so it can never touch the real database.

Use it through run_tests.sh (same folder), not directly.
"""

import os

from InvenTree.settings import *  # noqa: F401,F403

if 'stationery_sales' not in INSTALLED_APPS:
    INSTALLED_APPS = list(INSTALLED_APPS) + ['stationery_sales']

_db = DATABASES['default']
_is_sqlite = _db['ENGINE'].endswith('sqlite3')
_is_local_pg = _db['ENGINE'].endswith('postgresql') and _db.get('HOST') in ('127.0.0.1', 'localhost')
assert _is_sqlite or _is_local_pg, 'refusing to run: the test database must be SQLite or a local Postgres'

ROOT_URLCONF = 'test_urls'  # mounts the plugin URLs under /api/plugin/
USE_TZ = True

if os.environ.get('STATIONERY_TEST_DB_FILE') and _is_sqlite:
    # A file (not in-memory) test DB, so --keepdb makes later runs fast.
    DATABASES['default']['TEST'] = {'NAME': os.environ['STATIONERY_TEST_DB_FILE']}
