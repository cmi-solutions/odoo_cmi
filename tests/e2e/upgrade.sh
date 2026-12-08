#!/bin/sh
# Upgrade test. There is no version 1.x for this Odoo version: a shop arrives with an Odoo 18
# database upgraded by Odoo's upgrade service, holding 1.x's settings and payments. The test
# installs this version in a separate database, puts it in that state (upgrade_prepare.py),
# updates the module and checks what was carried over (upgrade_check.py).
set -e
cd "$(dirname "$0")"
export MSYS_NO_PATHCONV=1
DB=odoo19v1
docker compose exec -T db dropdb -U odoo --if-exists --force $DB
docker compose run --rm -T odoo odoo -d $DB -i payment_cmi --stop-after-init --without-demo > upgrade-install.log 2>&1
docker compose run --rm -T odoo odoo shell -d $DB --no-http < upgrade_prepare.py 2>&1 | grep -E "v1 methods|Error"
docker compose run --rm -T odoo odoo -d $DB -u payment_cmi --stop-after-init > upgrade-update.log 2>&1
grep -E "ERROR|Traceback" upgrade-update.log && exit 1
docker compose run --rm -T odoo odoo shell -d $DB --no-http < upgrade_check.py 2>&1 | grep -E "ok |FAIL|checks|Error"
