# Upgrade test, step 1: version 1.x does not exist for this Odoo version. A shop gets here by
# upgrading its Odoo 18 database (with module 1.x) through Odoo's upgrade service, which keeps the
# module's data as 1.x left it. This puts a fresh 2.0 database in that state, in SQL: the 1.x
# "Automatic confirmation mode" column (unchecked), no prefix, no kit, unrelated payment methods,
# 1.x's content in the redirect form (same view, same id), and a payment sent by 1.x (OrderId =
# reference, no CMI details).
provider = env.ref('payment_cmi.payment_provider_cmi')
cr = env.cr
cr.execute("ALTER TABLE payment_provider ADD COLUMN cmi_tx_confirmation boolean")
cr.execute("""UPDATE payment_provider SET cmi_tx_confirmation = FALSE, capture_manually = FALSE,
              cmi_oid_prefix = NULL, cmi_kit_type = 'standard', state = 'test',
              cmi_merchant_id = '600000001', cmi_merchant_key = 'TEST_store_key_2026',
              cmi_url_gateway = 'http://localhost:8135/fim/est3Dgate'
              WHERE id = %s""", [provider.id])
other = env['payment.method'].with_context(active_test=False).search([('code', 'in', ('pix', 'pse', 'bank_transfer'))])
cr.execute("DELETE FROM payment_method_payment_provider_rel WHERE payment_provider_id = %s", [provider.id])
for method in other:
    cr.execute("INSERT INTO payment_method_payment_provider_rel (payment_method_id, payment_provider_id) VALUES (%s, %s)",
               [method.id, provider.id])
view = env.ref('payment_cmi.redirect_form')
cr.execute("""UPDATE ir_ui_view SET arch_db = jsonb_build_object('en_US', %s) WHERE id = %s""",
           ['<form t-att-action="api_url" method="post"><input type="hidden" name="v1_field" t-att-value="clientid"/></form>', view.id])
partner = env['res.partner'].create({'name': 'Client V1', 'email': 'v1@bench.test'})
cr.execute("""INSERT INTO payment_transaction (provider_id, payment_method_id, reference, amount, currency_id,
              partner_id, state, provider_reference, operation, company_id, create_date, write_date)
              VALUES (%s, %s, 'V1-ORDER-1', 120.0, %s, %s, 'done', 'T1V1', 'online_redirect', %s, now(), now())""",
           [provider.id, env.ref('payment.payment_method_card').id, env.ref('base.MAD').id, partner.id, env.company.id])
cr.execute("SELECT count(*) FROM payment_method_payment_provider_rel WHERE payment_provider_id = %s", [provider.id])
print('v1 methods', len(other), 'linked', cr.fetchone()[0])
env.cr.commit()
