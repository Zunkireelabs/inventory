#!/bin/bash
# Run the stationery_sales plugin tests on a THROWAWAY SQLite database.
#
#   inventree-src/stationery_sales_plugin/test_support/run_tests.sh [test label ...]
#   e.g. run_tests.sh                                  (whole suite)
#        run_tests.sh stationery_sales.test_sale_pick  (one module)
#
# Nothing here reads inventree-src/.env, so the Supabase/production database is
# never used. First run takes a few minutes (it builds the test database);
# later runs reuse it (--keepdb) and take about a minute.
# Needs the project venv (inventree-src/.venv) with `requests-mock` installed
# (pip install requests-mock).
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
SRC="$(cd "$HERE/../.." && pwd)"                       # .../inventree-src
WORK="${STATIONERY_TEST_DIR:-${TMPDIR:-/tmp}/stationery-tests}"
mkdir -p "$WORK"

export INVENTREE_DB_ENGINE=sqlite3
export INVENTREE_DB_NAME="$WORK/dev.sqlite3"
unset INVENTREE_DB_HOST INVENTREE_DB_PORT INVENTREE_DB_USER INVENTREE_DB_PASSWORD INVENTREE_DB_OPTIONS
export INVENTREE_DEBUG=True INVENTREE_PLUGINS_ENABLED=True INVENTREE_PLUGIN_TESTING=True
export INVENTREE_PLUGIN_TESTING_SETUP=True INVENTREE_SITE_URL=http://localhost
export INVENTREE_CONFIG_FILE="$WORK/config.yaml" INVENTREE_SECRET_KEY_FILE="$WORK/secret.txt"
export INVENTREE_MEDIA_ROOT="$WORK/media" INVENTREE_STATIC_ROOT="$WORK/static" INVENTREE_BACKUP_DIR="$WORK/backup"
export STATIONERY_TEST_DB_FILE="$WORK/test.sqlite3"
export PYTHONPATH="$HERE"

# shellcheck disable=SC1091
source "$SRC/.venv/bin/activate"
cd "$SRC/src/backend/InvenTree"

# Plugins only load if the (throwaway) dev database is migrated.
python manage.py migrate --settings=test_settings --noinput > "$WORK/migrate.log" 2>&1
python manage.py test "${@:-stationery_sales}" --settings=test_settings --noinput --keepdb
