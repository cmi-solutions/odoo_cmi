# Part of the CMI payment provider for Odoo. See LICENSE file for full copyright and licensing details.

from odoo import Command
from odoo.tests import tagged

from odoo.addons.payment_cmi.tests.common import CmiCommon


@tagged('post_install', '-at_install')
class TestCmiCaptureCheck(CmiCommon):
    """ Automatic capture: CMI only captures when CMI itself receives the answer ACTION=POSTAUTH,
    so a payment recorded as captured is verified with CMI (read only: the module never captures
    by itself). And a payment approved after the customer cancelled is never captured. """

    def setUp(self):
        super().setUp()
        self.cmi.capture_manually = False
        self.order = self.env['sale.order'].create({'partner_id': self.partner.id})

    def _sent(self):
        return self._create_sent_transaction(sale_order_ids=[Command.set(self.order.ids)])

    def _paid_on_cmi(self, tx):
        """ The customer paid: CMI holds a pre-authorization until it receives ACTION=POSTAUTH. """
        return self.fake.add(tx.cmi_oid, 'S', 'A', round(tx.cmi_amount_mad * 100), transid='T%s' % tx.id)

    def _requests(self):
        return [request for request, _oid, _total in self.fake.log]

    def _order_notes(self):
        return ' '.join(str(body) for body in self.order.message_ids.mapped('body'))

    def test_replayed_result_keeps_asking_cmi_to_capture(self):
        tx = self._sent()
        payment = self._paid_on_cmi(tx)
        data = self._callback_data(tx)
        # The customer posts their copy of the signed result to the callback first.
        self.assertEqual(tx._cmi_process_message(data, is_server_callback=True), 'ACTION=POSTAUTH')
        self.assertEqual((tx.state, tx.cmi_payment_state), ('done', 'confirmed'))
        self.assertTrue(tx.cmi_next_check, "The capture is checked with CMI in a few minutes.")
        # CMI's own callback still gets the answer that makes CMI capture.
        self.assertEqual(tx._cmi_process_message(data, is_server_callback=True), 'ACTION=POSTAUTH')
        payment.update(stat='C', capture=payment['amount'])  # CMI captured on that answer
        tx._cmi_check_pending()
        self.assertEqual(tx.cmi_trans_stat, 'C')
        self.assertFalse(tx.cmi_next_check)
        self.assertNotIn('PostAuth', self._requests(), "Already captured by CMI: nothing to capture.")
        self.assertEqual(tx._cmi_process_message(data, is_server_callback=True), 'APPROVED',
                         "Once CMI shows it captured, a repeated message is only acknowledged.")

    def test_capture_check_reports_what_cmi_only_preauthorized(self):
        tx = self._sent()
        self._paid_on_cmi(tx)
        # Answered ACTION=POSTAUTH, but the answer never reached CMI (timeout, or a replayed copy).
        self.assertEqual(tx._cmi_process_message(self._callback_data(tx), is_server_callback=True), 'ACTION=POSTAUTH')
        tx._cmi_check_pending()
        self.assertNotIn('PostAuth', self._requests(), "The check never captures by itself.")
        self.assertEqual(self.fake.payment(tx.cmi_oid)['stat'], 'A')
        self.assertEqual((tx.state, tx.cmi_payment_state, tx.cmi_trans_stat), ('done', 'capture_failed', 'A'))
        self.assertFalse(tx.cmi_next_check)
        self.assertIn('did not capture', self._order_notes())
        self.assertEqual(len(self.order.activity_ids), 1)
        # The merchant decides: Confirm captures it.
        self.assertIn('confirm', tx._cmi_panel_values()['actions'])
        self.assertTrue(tx.cmi_action('confirm')['ok'])
        self.assertEqual((tx.cmi_payment_state, tx.cmi_trans_stat), ('confirmed', 'C'))
        self.assertEqual(self.fake.payment(tx.cmi_oid)['stat'], 'C')

    def test_lost_callback_left_to_the_merchant(self):
        tx = self._sent()
        self._paid_on_cmi(tx)
        # Only the customer's return arrives: CMI only pre-authorized the payment, Odoo shows the same.
        tx._handle_notification_data('cmi', self._callback_data(tx))
        self.assertEqual((tx.state, tx.cmi_payment_state), ('authorized', 'pre_confirmation_required'))
        self.assertFalse(tx._cmi_capture_check_applies())
        tx._cmi_check_pending()
        self.assertNotIn('PostAuth', self._requests())
        self.assertEqual(self.fake.payment(tx.cmi_oid)['stat'], 'A')
        self.assertEqual((tx.state, tx.cmi_payment_state), ('authorized', 'pre_confirmation_required'))
        self.assertEqual(tx._cmi_panel_values()['actions'], ['confirm', 'void', 'check'])

    def test_not_captured_alerts_the_merchant(self):
        tx = self._sent()
        payment = self._paid_on_cmi(tx)
        tx._cmi_process_message(self._callback_data(tx), is_server_callback=True)
        payment['stat'] = 'V'  # voided at CMI: it can't be captured any more
        tx._cmi_check_pending()
        self.assertEqual(tx.cmi_payment_state, 'capture_failed')
        self.assertFalse(tx.cmi_next_check)
        self.assertIn('did not capture', self._order_notes())
        self.assertTrue(self.order.activity_ids, "A to-do for the merchant.")
        self.assertIn('confirm', tx._cmi_panel_values()['actions'])

    def test_capture_check_retries_while_cmi_is_unreachable(self):
        tx = self._sent()
        self._paid_on_cmi(tx)
        tx._cmi_process_message(self._callback_data(tx), is_server_callback=True)
        self.fake.answer = lambda *args, **kwargs: ''  # empty answers: the API is unreachable
        tx._cmi_check_pending()
        self.assertEqual((tx.cmi_payment_state, tx.cmi_pending_checks), ('confirmed', 1))
        self.assertTrue(tx.cmi_next_check, "Checked again later.")

    def test_standard_kit_keeps_answering_postauth(self):
        self.cmi.cmi_kit_type = 'standard'
        tx = self._sent()
        data = self._callback_data(tx)
        with self._no_api_call():
            self.assertEqual(tx._cmi_process_message(data, is_server_callback=True), 'ACTION=POSTAUTH')
            self.assertEqual(tx._cmi_process_message(data, is_server_callback=True), 'ACTION=POSTAUTH')
        self.assertFalse(tx.cmi_next_check, "No API: no capture check.")

    def test_manual_capture_verified_by_confirm(self):
        self.cmi.capture_manually = True
        tx = self._sent()
        self._preauthorize(tx)
        self.assertTrue(tx.cmi_action('confirm')['ok'])
        self.assertEqual(tx.cmi_trans_stat, 'C')
        self.assertEqual(tx._cmi_process_message(self._callback_data(tx), is_server_callback=True), 'APPROVED')

    def test_customer_cancel_traced_on_the_order(self):
        tx = self._sent()
        tx._cmi_customer_cancel()
        self.assertEqual((tx.state, tx.cmi_payment_state), ('cancel', 'client_cancelled'))
        self.assertIn('clicked Cancel', self._order_notes())
        self.assertEqual(self.order.cmi_payment_state, 'client_cancelled')
        self.assertIn(self.order, self.env['sale.order'].search([('cmi_payment_state', '=', 'client_cancelled')]))

    def test_payment_after_customer_cancel_is_never_captured(self):
        tx = self._sent()
        tx._cmi_customer_cancel()
        self._paid_on_cmi(tx)  # the customer went back to CMI's page and paid
        data = self._callback_data(tx)
        self.assertEqual(tx._cmi_process_message(data, is_server_callback=True), 'APPROVED',
                         "Never ACTION=POSTAUTH for a cancelled transaction.")
        self.assertEqual((tx.state, tx.cmi_payment_state), ('cancel', 'pre_confirmation_required'))
        self.assertIn('after the customer cancelled', self._order_notes())
        self.assertEqual(len(self.order.activity_ids), 1)
        self.assertEqual(tx._cmi_panel_values()['actions'], ['void', 'check'])
        self.assertEqual(tx._cmi_process_message(data, is_server_callback=True), 'APPROVED')
        self.assertEqual(len(self.order.activity_ids), 1, "A repeated message adds no second to-do.")
        result = tx.cmi_action('void')
        self.assertTrue(result['ok'], result)
        self.assertEqual(self.fake.payment(tx.cmi_oid)['stat'], 'V')
        self.assertEqual((tx.state, tx.cmi_payment_state), ('cancel', 'voided'))
        self.assertEqual(self.order.state, 'draft', "The quotation is left as it is.")
