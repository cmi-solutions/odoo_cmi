# Upgrade test, step 1 (version 1.x installed): a configured provider and a payment sent by 1.x.
provider = env.ref('payment_cmi.payment_provider_cmi')
provider.write({'state': 'test', 'cmi_merchant_id': '600000001', 'cmi_merchant_key': 'TEST_store_key_2026',
                'cmi_url_gateway': 'http://localhost:8133/fim/est3Dgate', 'cmi_tx_confirmation': False})
partner = env['res.partner'].create({'name': 'Client V1', 'email': 'v1@bench.test'})
tx = env['payment.transaction'].create({
    'provider_id': provider.id, 'payment_method_id': env.ref('payment.payment_method_card').id,
    'reference': 'V1-ORDER-1', 'amount': 120.0, 'currency_id': env.ref('base.MAD').id, 'partner_id': partner.id,
    'state': 'done', 'provider_reference': 'T1V1'})
print('v1 methods', provider.payment_method_ids.mapped('code'), 'confirmation', provider.cmi_tx_confirmation, 'tx', tx.id)
env.cr.commit()
