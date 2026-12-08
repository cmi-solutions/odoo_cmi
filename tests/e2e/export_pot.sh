#!/bin/sh
# Regenerate payment_cmi/i18n/payment_cmi.pot from the bench database (module updated first).
# The provider record's own messages (Odoo's defaults) are left out: they belong to `payment`.
set -e
cd "$(dirname "$0")"
export MSYS_NO_PATHCONV=1
DB="--db_host db --db_user odoo --db_password odoo -d odoo18"
docker compose run --rm -T --entrypoint sh odoo -c "odoo $DB -u payment_cmi --stop-after-init >/dev/null 2>&1; \
  odoo $DB --i18n-export=/tmp/payment_cmi.pot --modules=payment_cmi --stop-after-init >/dev/null 2>&1; \
  python3 /e2e/filter_pot.py /tmp/payment_cmi.pot" > ../../payment_cmi/i18n/payment_cmi.pot
grep -c '^msgid "' ../../payment_cmi/i18n/payment_cmi.pot
