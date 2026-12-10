#!/bin/sh
# Fresh bench database: Odoo 19 + website_sale + sale_stock + payment_cmi, configured on the mock of CMI.
set -e
cd "$(dirname "$0")"
export MSYS_NO_PATHCONV=1
docker compose up -d --wait db cmi-mock  # the database must accept connections first
docker compose stop odoo
docker compose exec -T db dropdb -U odoo --if-exists --force odoo19
docker compose run --rm -T odoo odoo -d odoo19 -i payment_cmi,website_sale,sale_stock --stop-after-init --without-demo --load-language=fr_FR > install.log 2>&1
grep -E "ERROR|WARNING" install.log | grep -v "docutils\|<string>" || true
docker compose run --rm -T odoo odoo shell -d odoo19 --no-http < configure.py 2>&1 | grep -E "^(provider|product)|Error"
docker compose up -d odoo
