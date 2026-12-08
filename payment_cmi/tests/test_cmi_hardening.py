# Part of the CMI payment provider for Odoo. See LICENSE file for full copyright and licensing details.

from unittest.mock import patch

import requests

from odoo import Command
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import new_test_user, tagged
from odoo.tools import mute_logger

from odoo.addons.payment_cmi.lib import api as cmi_api
from odoo.addons.payment_cmi.models.payment_provider import PaymentProvider
from odoo.addons.payment_cmi.models.payment_transaction import PaymentTransaction
from odoo.addons.payment_cmi.tests.common import CmiCommon

# The real API call, before CmiCommon replaces it with the fake CMI.
REAL_API_REQUEST = PaymentProvider._cmi_api_request


@tagged('post_install', '-at_install')
class TestCmiHardening(CmiCommon):
    """ Fail-closed refunds, strict approvals, HTTPS in production, API timeouts, access rights. """

    def _captured(self):
        tx = self._create_sent_transaction()
        self._preauthorize(tx)
        self.assertTrue(tx.cmi_action('confirm')['ok'])
        return tx

    #=== Refunds ===#

    def test_refund_stopped_when_the_history_cannot_be_read(self):
        tx = self._captured()
        answer = self.fake.answer
        self.fake.answer = lambda request_type, oid, total=None: (
            '' if request_type == 'ORDERHISTORY' else answer(request_type, oid, total))
        # Ownership verified (the guard is tested elsewhere): only the history read fails.
        with patch.object(PaymentTransaction, '_cmi_guard', lambda self, action: ({}, [])), \
                mute_logger('odoo.addons.payment_cmi.models.payment_transaction'):
            result = tx.cmi_action('refund', amount=50.0)
        self.assertFalse(result['ok'])
        self.assertEqual(result.get('code'), 'verification_failed', result)
        self.assertNotIn('Credit', [request for request, _oid, _total in self.fake.log], "Nothing refunded.")
        self.assertEqual((tx.cmi_payment_state, tx.cmi_refunded_mad), ('confirmed', 0.0))

    #=== Approvals ===#

    def test_approval_without_amount_ignored(self):
        tx = self._create_sent_transaction()
        with mute_logger('odoo.addons.payment_cmi.models.payment_transaction'):
            answer = tx._cmi_process_message(self._callback_data(tx, amount=''), is_server_callback=True)
        self.assertEqual(answer, 'APPROVED')
        self.assertEqual(tx.state, 'draft')

    def test_approval_in_another_currency_ignored(self):
        self.cmi.capture_manually = False
        tx = self._create_sent_transaction()
        with mute_logger('odoo.addons.payment_cmi.models.payment_transaction'):
            answer = tx._cmi_process_message(self._callback_data(tx, currency='840'), is_server_callback=True)
        self.assertEqual(answer, 'APPROVED', "Never ACTION=POSTAUTH for a payment in another currency.")
        self.assertEqual(tx.state, 'draft')

    def test_declined_response_is_not_an_approval(self):
        self.cmi.capture_manually = False
        tx = self._create_sent_transaction()
        data = self._callback_data(tx, Response='Declined')  # ProcReturnCode 00, Response Declined
        self.assertEqual(tx._cmi_process_message(data, is_server_callback=True), 'APPROVED')
        self.assertEqual(tx.state, 'error')

    #=== Settings ===#

    def test_https_required_when_enabled(self):
        self.cmi.write({'is_live': False, 'cmi_url_gateway': 'http://localhost:8149/fim/est3Dgate'})
        with self.assertRaises(ValidationError):
            self.cmi.write({'is_live': True})
        self.cmi.write({'cmi_url_gateway': 'https://payment.cmi.co.ma/fim/est3Dgate',
                        'cmi_api_url': 'http://payment.cmi.co.ma/fim/api'})
        with self.assertRaises(ValidationError):
            self.cmi.write({'is_live': True})
        self.cmi.write({'cmi_api_url': 'https://payment.cmi.co.ma/fim/api', 'is_live': True})
        with self.assertRaises(ValidationError):
            self.cmi.cmi_url_gateway = 'http://payment.cmi.co.ma/fim/est3Dgate'

    #=== API ===#

    def test_customer_data_not_logged(self):
        """ Nothing logged while a payment is sent to CMI holds the customer's data or the cancel
        link's token (Odoo 18 logged the whole form). """
        self.partner.write({'email': 'secret.customer@example.com', 'street': '7 Rue Secrete'})
        tx = self._create_transaction('redirect')
        with self.assertLogs('odoo', 'DEBUG') as logs:
            processing_values = tx._get_processing_values()
        output = '\n'.join(logs.output)
        self.assertIn('sent to CMI as OrderId', output)
        for secret in ('secret.customer@example.com', 'Rue Secrete', '+212', 'access_token=', tx._cmi_cancel_token()):
            self.assertNotIn(secret, output)
        # The page itself still posts every field to CMI.
        self.assertIn('secret.customer@example.com', processing_values['redirect_form_html'])

    def test_api_redirect_not_followed(self):
        """ A redirect could send the request, with the API credentials, to another address. """
        tx = self._create_sent_transaction()
        answer = requests.Response()
        answer.status_code, answer._content = 307, b''
        answer.headers['Location'] = 'https://elsewhere.example/'
        with patch.object(PaymentProvider, '_cmi_api_request', REAL_API_REQUEST), \
                patch('odoo.addons.payment_cmi.models.payment_provider.requests.post', return_value=answer) as post, \
                mute_logger('odoo.addons.payment_cmi.models.payment_provider'):
            with self.assertRaises(cmi_api.CmiApiError):
                self.cmi._cmi_api_request('ORDERSTATUS', tx.cmi_oid)
        self.assertIs(post.call_args.kwargs['allow_redirects'], False)

    def test_api_timeout_fails_cleanly(self):
        tx = self._create_sent_transaction()
        self._preauthorize(tx)
        with patch.object(PaymentProvider, '_cmi_api_request', REAL_API_REQUEST), \
                patch('odoo.addons.payment_cmi.models.payment_provider.requests.post',
                      side_effect=requests.Timeout('read timed out')), \
                mute_logger('odoo.addons.payment_cmi.models.payment_provider'):
            with self.assertRaises(cmi_api.CmiApiError):
                self.cmi._cmi_api_request('ORDERSTATUS', tx.cmi_oid)
            result = tx.cmi_action('confirm')
        self.assertFalse(result['ok'], result)
        self.assertEqual((tx.state, tx.cmi_payment_state), ('authorized', 'pre_confirmation_required'))

    #=== Access ===#

    def test_order_action_respects_the_order_record_rules(self):
        # Since Odoo 20, Invoicing users read every order (Sales' own access rule): the
        # restriction is tested with a salesman limited to their own orders.
        salesman = new_test_user(self.env, 'cmi_salesman', groups='sales_team.group_sale_salesman')
        order = self.env['sale.order'].create({'partner_id': self.partner.id, 'user_id': self.env.ref('base.user_admin').id})
        tx = self._create_sent_transaction(sale_order_ids=[Command.set(order.ids)])
        self._preauthorize(tx)
        with self.assertRaises(AccessError), mute_logger('odoo.models'):
            order.with_user(salesman).cmi_action('check')
        cashier = new_test_user(self.env, 'cmi_cashier', groups='sales_team.group_sale_salesman,account.group_account_invoice')
        order.user_id = cashier
        self.assertTrue(order.with_user(cashier).cmi_action('check')['ok'])

    def test_raw_message_for_administrators_only(self):
        self.assertEqual(self.env['payment.transaction']._fields['cmi_last_response'].groups, 'base.group_system')
        accountant = new_test_user(self.env, 'cmi_accountant', groups='account.group_account_invoice')
        tx = self._create_sent_transaction()
        self._preauthorize(tx)
        self.assertTrue(tx.with_user(accountant).cmi_action('check')['ok'], "Check CMI still records CMI's answer.")
        self.assertTrue(tx.cmi_last_response)
        with self.assertRaises(AccessError):
            tx.with_user(accountant).read(['cmi_last_response'])
