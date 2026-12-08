#!/bin/sh
# Regenerate payment_cmi/i18n/payment_cmi.pot from the bench database (module updated first).
# The provider record's own messages (Odoo's defaults) are left out: they belong to `payment`.
# Since Odoo 20 the export is the `odoo i18n export` command, which reads the connection from a
# configuration file.
set -e
cd "$(dirname "$0")"
export MSYS_NO_PATHCONV=1
DB=odoo20
POT=../../payment_cmi/i18n/payment_cmi.pot
docker compose run --rm -T --entrypoint sh odoo -c "\
  printf '[options]\ndb_host = db\ndb_user = odoo\ndb_password = odoo\naddons_path = /mnt/extra-addons,/usr/lib/python3/dist-packages/odoo/addons\n' > /tmp/odoo.conf; \
  odoo -c /tmp/odoo.conf -d $DB -u payment_cmi --stop-after-init >/dev/null 2>&1; \
  odoo i18n export -c /tmp/odoo.conf -d $DB -o /tmp/payment_cmi.pot payment_cmi >/dev/null 2>&1; \
  python3 /e2e/filter_pot.py /tmp/payment_cmi.pot" > "$POT.new"
if [ "$(grep -c '^msgid "' "$POT.new")" -lt 10 ]; then
  echo "Export failed: $POT left unchanged." >&2
  rm -f "$POT.new"
  exit 1
fi
mv "$POT.new" "$POT"
grep -c '^msgid "' "$POT"
