# Bench setup, run with: docker compose run --rm -T odoo odoo shell -d odoo20 --no-http < configure.py
# Company in MAD, EUR active with a rate, the CMI provider in test mode on the mock (Complete
# Kit), a product and a customer. Idempotent.
from odoo import Command

env['ir.config_parameter'].set_str('web.base.url', 'http://localhost:8136')
env['ir.config_parameter'].set_bool('web.base.url.freeze', True)

# install.sh loads French (to check the translation): keep English the bench's language, which
# the harness's checks read. Switch a user to French in their preferences to see it.
env['res.lang']._activate_lang('en_US')
env['ir.default'].set('res.partner', 'lang', 'en_US')
env['res.partner'].with_context(active_test=False).search([('lang', '!=', 'en_US')]).write({'lang': 'en_US'})

mad = env.ref('base.MAD')
eur = env.ref('base.EUR')
(mad | eur).write({'active': True})
company = env.company
if company.currency_id != mad:
    env.cr.execute("UPDATE res_company SET currency_id = %s WHERE id = %s", [mad.id, company.id])
    company.invalidate_recordset(['currency_id'])
company.write({'country_id': env.ref('base.ma').id, 'name': 'CMI Bench Shop'})
env['res.currency.rate'].search([('currency_id', 'in', (mad | eur).ids)]).unlink()
env['res.currency.rate'].create({'currency_id': eur.id, 'rate': 0.0926, 'name': '2026-01-01', 'company_id': company.id})

provider = env.ref('payment_cmi.payment_provider_cmi')
provider.write({
    'is_live': False,
    'is_published': True,
    'cmi_merchant_id': '600000001',
    'cmi_merchant_key': 'TEST_store_key_2026',
    'cmi_url_gateway': 'http://localhost:8137/fim/est3Dgate',
    'cmi_kit_type': 'complete',
    'cmi_api_url': 'http://cmi-mock:8000/fim/api',
    'cmi_api_username': 'apiuser',
    'cmi_api_password': 'apipass',
    'capture_manually': True,
    'cmi_oid_prefix': 'OD20',
})
print('provider', provider.id, 'live' if provider.is_live else 'test', provider.cmi_api_enabled, provider.payment_method_ids.mapped('code'))

product = env['product.product'].search([('default_code', '=', 'CMI-BENCH')], limit=1) or env['product.product'].create({
    'name': 'Bench chair', 'default_code': 'CMI-BENCH', 'list_price': 150.0, 'type': 'consu',
    'is_published': True, 'taxes_id': [Command.clear()],
})
partner = env['res.partner'].search([('email', '=', 'client@bench.test')], limit=1) or env['res.partner'].create({
    'name': 'Mohamed Alami', 'email': 'client@bench.test', 'phone': '+212 6 12 34 56 78',
    'street': '12 Rue Tarik', 'city': 'Casablanca', 'zip': '20000', 'country_id': env.ref('base.ma').id,
})
# Pricelists created before the company moved to MAD are still in USD.
env['product.pricelist'].search([('currency_id', 'not in', (mad | eur).ids)]).write({'currency_id': mad.id})
eur_pricelist = env['product.pricelist'].search([('currency_id', '=', eur.id)], limit=1) or env['product.pricelist'].create({
    'name': 'EUR', 'currency_id': eur.id})
print('product', product.id, 'partner', partner.id, 'eur pricelist', eur_pricelist.id)
env.cr.commit()
