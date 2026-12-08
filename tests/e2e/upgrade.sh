#!/bin/sh
# Upgrade test: install version 1.x in a fresh database, add 1.x data, upgrade to this version
# and check what was carried over. Needs the 1.x module in tests/e2e/v1/payment_cmi (or
# CMI_V1_ADDONS pointing at its parent folder).
set -e
cd "$(dirname "$0")"
export MSYS_NO_PATHCONV=1
V1="--addons-path=/mnt/v1-addons,/usr/lib/python3/dist-packages/odoo/addons"
docker compose exec -T db dropdb -U odoo --if-exists odoo17v1
docker compose run --rm -T odoo odoo -d odoo17v1 -i payment_cmi $V1 --stop-after-init --without-demo=all > upgrade-install.log 2>&1
docker compose run --rm -T odoo odoo $V1 shell -d odoo17v1 --no-http < upgrade_prepare.py 2>&1 | grep -E "v1 methods|Error"
docker compose run --rm -T odoo odoo -d odoo17v1 -u payment_cmi --stop-after-init > upgrade-update.log 2>&1
grep -E "ERROR|Traceback" upgrade-update.log && exit 1
docker compose run --rm -T odoo odoo shell -d odoo17v1 --no-http < upgrade_check.py 2>&1 | grep -E "ok |FAIL|checks|Error"
