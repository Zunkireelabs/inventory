# Running the stationery_sales tests

    inventree-src/stationery_sales_plugin/test_support/run_tests.sh

Uses a throwaway SQLite database under `$TMPDIR/stationery-tests` (override with
`STATIONERY_TEST_DIR`). It never reads `inventree-src/.env`, and `test_settings.py`
refuses to run on anything but SQLite or a Postgres on 127.0.0.1.

Why a custom settings file: under plain `manage.py test` the plugin app and its
URLs are not registered and `USE_TZ` is off (production has it on).

The two-sales-racing test needs real row locks, so it is skipped on SQLite. To run
it, start a local Postgres on 127.0.0.1, point `INVENTREE_DB_ENGINE=postgresql`,
`INVENTREE_DB_HOST=127.0.0.1` (+ name/user/port) at it and run
`python manage.py test stationery_sales --settings=test_settings` yourself.
