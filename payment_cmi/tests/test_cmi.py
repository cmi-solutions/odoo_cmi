# Part of the CMI payment provider for Odoo. See LICENSE file for full copyright and licensing details.

from odoo.exceptions import ValidationError
from odoo.fields import Command
from odoo.tests import tagged

from odoo.addons.payment_cmi.lib import protocol
from odoo.addons.payment_cmi.tests.common import STORE_KEY, CmiCommon


@tagged('post_install', '-at_install')
class TestCmi(CmiCommon):

    #=== Configuration ===#

    def test_store_key_with_sks_refused(self):
        with self.assertRaises(ValidationError):
            self.cmi.cmi_merchant_key = 'abcSKS123'

    def test_complete_kit_requires_api_credentials(self):
        with self.assertRaises(ValidationError):
            self.cmi.cmi_api_password = False
        self.cmi.write({'cmi_kit_type': 'standard', 'cmi_api_password': False})
        self.assertFalse(self.cmi.cmi_api_enabled)

    def test_oid_prefix_is_sanitized(self):
        self.cmi.cmi_oid_prefix = ' shop 1/é-'
        self.assertEqual(self.cmi.cmi_oid_prefix, 'shop1-')

    #=== Payment form ===#

    def test_rendering_values(self):
        tx = self._create_sent_transaction()
        self.assertEqual(self.rendering['api_url'], self.cmi.cmi_url_gateway)
        self.assertEqual(self.fields['amount'], '150.00')
        self.assertEqual(self.fields['currency'], '504')
        self.assertEqual(self.fields['TranType'], 'PreAuth')
        self.assertEqual(self.fields['storetype'], '3d_pay_hosting')
        self.assertEqual(self.fields['oid'], 'TST-' + protocol.sanitize_oid(tx.reference))
        self.assertEqual(self.fields['BillToName'], 'Mohamed Alami')
        self.assertNotIn('amountCur', self.fields)
        self.assertEqual(self.fields['hash'], protocol.request_hash(self.fields, STORE_KEY))
        self.assertEqual((tx.cmi_oid, tx.cmi_amount_mad, tx.cmi_payment_state), (self.fields['oid'], 150.0, 'initiated'))
        self.assertTrue(tx.cmi_next_check, "The Complete Kit checks pending payments.")

    def test_rendering_values_converted_with_manual_rate(self):
        self.cmi.cmi_rate_ids = [Command.create({'currency_id': self.currency_euro.id, 'rate': 0.1})]
        tx = self._create_sent_transaction(currency_id=self.currency_euro.id, amount=100.0)
        self.assertEqual(self.fields['amount'], '1000.00')
        self.assertEqual((self.fields['amountCur'], self.fields['symbolCur']), ('100.00', 'EUR'))
        self.assertEqual((tx.cmi_amount_mad, tx.cmi_mad_rate), (1000.0, 10.0))

    def test_no_exchange_rate_refuses_the_payment(self):
        currency = self._enable_currency('JPY')
        self.env['res.currency.rate'].search([('currency_id', '=', currency.id)]).unlink()
        tx = self._create_transaction('redirect', currency_id=currency.id)
        with self.assertRaises(ValidationError):
            tx._get_specific_rendering_values(None)
        report = {}
        providers = self.env['payment.provider'].sudo()._find_available_providers(
            self.company.id, self.partner.id, 100.0, currency_id=currency.id, report=report)
        self.assertNotIn(self.cmi, providers)
        self.assertFalse(report['providers'][self.cmi]['available'], "The checkout report says why.")

    def test_name_without_latin_letters_refused(self):
        self.partner.name = 'محمد العلمي'
        tx = self._create_transaction('redirect')
        with self.assertRaises(ValidationError):
            tx._get_specific_rendering_values(None)

    #=== CMI's messages ===#

    def test_manual_mode_preauthorizes(self):
        tx = self._create_sent_transaction()
        answer = tx._cmi_process_message(self._callback_data(tx), is_server_callback=True)
        self.assertEqual(answer, 'APPROVED')
        self.assertEqual((tx.state, tx.cmi_payment_state), ('authorized', 'pre_confirmation_required'))
        self.assertEqual(tx.provider_reference, 'T%s' % tx.id)

    def test_automatic_mode_captures(self):
        self.cmi.capture_manually = False
        tx = self._create_sent_transaction()
        answer = tx._cmi_process_message(self._callback_data(tx), is_server_callback=True)
        self.assertEqual(answer, 'ACTION=POSTAUTH')
        self.assertEqual((tx.state, tx.cmi_payment_state), ('done', 'confirmed'))

    def test_browser_return_never_captures(self):
        self.cmi.capture_manually = False
        tx = self._create_sent_transaction()
        self._browser_return(self._callback_data(tx))
        self.assertEqual(tx.state, 'authorized', "Only CMI's server callback answer makes CMI capture.")

    def test_decline_then_late_messages(self):
        tx = self._create_sent_transaction()
        tx._cmi_process_message(self._callback_data(tx, approved=False), is_server_callback=True)
        self.assertEqual((tx.state, tx.cmi_payment_state), ('error', 'failed'))
        tx._cmi_process_message(self._callback_data(tx), is_server_callback=True)
        self.assertEqual(tx.state, 'authorized', "An approval after a decline (new attempt) is applied.")
        tx._cmi_process_message(self._callback_data(tx, approved=False), is_server_callback=True)
        self.assertEqual(tx.state, 'authorized', "A late decline never downgrades a payment.")

    def test_amount_mismatch_ignored(self):
        tx = self._create_sent_transaction()
        answer = tx._cmi_process_message(self._callback_data(tx, amount='1.00'), is_server_callback=True)
        self.assertEqual(answer, 'APPROVED')
        self.assertEqual(tx.state, 'draft')

    def test_invalid_signature_refused(self):
        tx = self._create_sent_transaction()
        data = dict(self._callback_data(tx), HASH='forged')
        with self.assertRaises(ValidationError):
            self.env['payment.transaction']._cmi_tx_from_message(data)

    #=== Merchant actions ===#

    def test_confirm(self):
        tx = self._create_sent_transaction()
        self._preauthorize(tx)
        result = tx.cmi_action('confirm')
        self.assertTrue(result['ok'], result)
        self.assertEqual((tx.state, tx.cmi_payment_state), ('done', 'confirmed'))
        self.assertEqual(self.fake.payment(tx.cmi_oid)['stat'], 'C')

    def test_void(self):
        tx = self._create_sent_transaction()
        self._preauthorize(tx)
        result = tx.cmi_action('void')
        self.assertTrue(result['ok'], result)
        self.assertEqual((tx.state, tx.cmi_payment_state), ('cancel', 'voided'))

    def test_partial_then_full_refund(self):
        tx = self._create_sent_transaction()
        self._preauthorize(tx)
        tx.cmi_action('confirm')
        result = tx.cmi_action('refund', amount=50.0, reason='Damaged')
        self.assertTrue(result['ok'], result)
        self.assertEqual((tx.cmi_payment_state, tx.cmi_refunded_mad), ('partially_refunded', 50.0))
        refund = tx.child_transaction_ids.filtered(lambda t: t.operation == 'refund')
        self.assertEqual((refund.state, refund.amount), ('done', -50.0))
        self.assertFalse(tx.cmi_action('refund', amount=500.0)['ok'], "More than the balance is refused.")
        self.assertTrue(tx.cmi_action('refund')['ok'])
        self.assertEqual((tx.cmi_payment_state, tx.cmi_refunded_mad), ('refunded', 150.0))
        self.assertEqual(tx._cmi_panel_values()['actions'], ['check'])

    def test_back_office_refund_blocks_then_is_imported(self):
        tx = self._create_sent_transaction()
        self._preauthorize(tx)
        tx.cmi_action('confirm')
        self.fake.add(tx.cmi_oid, 'C', 'C', 4000, 4000)
        result = tx.cmi_action('refund', amount=10.0)
        self.assertEqual(result.get('code'), 'out_of_sync')
        result = tx.cmi_action('check')
        self.assertEqual(result['status'], 'PARTIALLY_REFUNDED')
        self.assertEqual(tx.cmi_refunded_mad, 40.0)

    def test_back_office_capture_blocks_void_and_syncs(self):
        tx = self._create_sent_transaction()
        self._preauthorize(tx)
        self.fake.payment(tx.cmi_oid).update(stat='C', capture=15000)
        result = tx.cmi_action('void')
        self.assertEqual(result.get('code'), 'already_captured')
        self.assertEqual(tx.state, 'done')

    def test_foreign_transaction_never_touched(self):
        tx = self._create_sent_transaction()
        self.fake.add(tx.cmi_oid, 'S', 'A', 99900, transid='OTHER', days_ago=30)
        result = tx.cmi_action('void')
        self.assertFalse(result['ok'])
        self.assertNotIn('Void', [entry[0] for entry in self.fake.log])
        self.assertEqual(tx.cmi_action('check')['status'], 'FOREIGN')
        self.assertEqual(tx.state, 'draft')

    def test_odoo_buttons_go_through_cmi(self):
        tx = self._create_sent_transaction()
        self._preauthorize(tx)
        tx.action_capture()
        self.assertEqual(tx.state, 'done')
        tx.action_refund(amount_to_refund=20.0)
        self.assertEqual(tx.cmi_refunded_mad, 20.0)

    def test_preauthorization_age(self):
        tx = self._create_sent_transaction()
        self._preauthorize(tx)
        self.assertEqual(tx.cmi_action('preauth_age')['days'], 0)
        self.fake.payment(tx.cmi_oid)['date'] = self.fake.now(days_ago=8)
        self.assertEqual(tx.cmi_action('preauth_age')['days'], 8)

    def test_standard_kit_never_calls_the_api(self):
        self.cmi.cmi_kit_type = 'standard'
        tx = self._create_sent_transaction()
        self._preauthorize(tx)
        with self._no_api_call():
            result = tx.cmi_action('confirm')
            tx._cmi_customer_cancel()
        self.assertEqual(result.get('code'), 'api_not_configured')
        self.assertFalse(tx.cmi_next_check)

    #=== Customer cancellation and automatic checks ===#

    def test_customer_cancel(self):
        tx = self._create_sent_transaction()
        tx._cmi_customer_cancel()
        self.assertEqual((tx.state, tx.cmi_payment_state), ('cancel', 'client_cancelled'))

    def test_customer_cancel_after_paying_finds_the_payment(self):
        tx = self._create_sent_transaction()
        self.fake.add(tx.cmi_oid, 'S', 'A', 15000, transid='T%s' % tx.id)
        tx.cmi_own_ids = 'T%s' % tx.id
        tx._cmi_customer_cancel()
        self.assertEqual(tx.state, 'authorized')

    def test_pending_checks(self):
        tx = self._create_sent_transaction()
        self.fake.add(tx.cmi_oid, 'S', 'A', 15000, transid='T%s' % tx.id)
        tx.cmi_next_check = '2020-01-01 00:00:00'
        tx._cmi_check_pending()
        self.assertEqual(tx.state, 'authorized')
        self.assertFalse(tx.cmi_next_check)

    def test_pending_checks_stop(self):
        tx = self._create_sent_transaction()
        for _i in range(3):
            tx._cmi_check_pending()
        self.assertEqual((tx.state, tx.cmi_pending_checks, tx.cmi_next_check), ('draft', 3, False))
