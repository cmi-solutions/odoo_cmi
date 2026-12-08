# Upgrade test, step 2 (after -u payment_cmi): settings and payments of 1.x carried over.
provider = env.ref('payment_cmi.payment_provider_cmi')
env.cr.execute("SELECT 1 FROM information_schema.columns WHERE table_name='payment_provider' AND column_name='cmi_tx_confirmation'")
tx = env['payment.transaction'].search([('reference', '=', 'V1-ORDER-1')])
checks = {
    'manual capture kept (1.x automatic confirmation off)': provider.capture_manually is True,
    'old column removed': env.cr.fetchone() is None,
    'credentials kept': provider.cmi_merchant_id == '600000001' and provider.sudo().cmi_merchant_key == 'TEST_store_key_2026',
    'prefix generated': bool(provider.cmi_oid_prefix) and provider.cmi_oid_prefix.startswith('OD'),
    'Standard Kit by default': provider.cmi_kit_type == 'standard',
    'card methods only': sorted(provider.with_context(active_test=False).payment_method_ids.mapped('code')) == ['card', 'maestro', 'mastercard', 'visa'],
    'redirect form updated': provider.redirect_form_view_id == env.ref('payment_cmi.redirect_form')
        and 'cmi_fields' in provider.redirect_form_view_id.arch and 'v1_field' not in provider.redirect_form_view_id.arch,
    '1.x payment keeps its OrderId (reference)': tx._cmi_get_oid() == 'V1-ORDER-1' and tx._cmi_find_by_oid('V1-ORDER-1') == tx,
    'sale installed': env['ir.module.module'].search([('name', '=', 'sale')]).state == 'installed',
    'cron installed': bool(env.ref('payment_cmi.cron_check_pending_payments', raise_if_not_found=False)),
}
for label, ok in checks.items():
    print(('  ok   ' if ok else '  FAIL ') + label)
print('%d checks, %d failed' % (len(checks), list(checks.values()).count(False)))
