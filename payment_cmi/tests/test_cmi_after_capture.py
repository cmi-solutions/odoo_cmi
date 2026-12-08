# Part of the CMI payment provider for Odoo. See LICENSE file for full copyright and licensing details.

from odoo import Command
from odoo.tests import tagged
from odoo.tools import mute_logger

from odoo.addons.account_payment.tests.common import AccountPaymentCommon
from odoo.addons.payment_cmi.tests.common import CmiCommon


@tagged('post_install', '-at_install')
class TestCmiAfterCapture(CmiCommon, AccountPaymentCommon):
    """ The provider's "After a Captured Payment" choice, with real accounting. """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.product = cls.env['product.product'].create({
            'name': 'Caftan', 'type': 'consu', 'list_price': 150.0, 'taxes_id': [Command.clear()],
            'invoice_policy': 'order',
        })
        cls.pricelist_mad = cls.env['product.pricelist'].create({'name': 'MAD', 'currency_id': cls.currency_mad.id})

    def setUp(self):
        self.enable_reconcile_after_done_patcher = False  # the accounting is what these tests check
        super().setUp()

    def _paid_order(self, after_capture, manual=False):
        """ An order of 150 MAD paid with CMI (captured, or pre-authorized if `manual`). """
        self.cmi.write({'cmi_after_capture': after_capture, 'capture_manually': manual})
        order = self.env['sale.order'].create({
            'partner_id': self.partner.id, 'pricelist_id': self.pricelist_mad.id,
            'order_line': [Command.create({'product_id': self.product.id, 'product_uom_qty': 1})],
        })
        self.assertEqual(order.amount_total, 150.0)
        tx = self._create_sent_transaction(sale_order_ids=[Command.set(order.ids)])
        if manual:
            self._preauthorize(tx)
        else:
            tx._cmi_process_message(self._callback_data(tx), is_server_callback=True)
            with mute_logger('odoo.addons.sale.models.payment_transaction'):
                tx._finalize_post_processing()  # what the payment status page or Odoo's cron does
        return order, tx

    def assertPaidInvoice(self, order, tx):
        invoices = order.invoice_ids
        self.assertEqual(len(invoices), 1, "One invoice for the order.")
        self.assertEqual(invoices.state, 'posted')
        self.assertEqual(invoices.amount_total, 150.0)
        self.assertIn(invoices.payment_state, ('paid', 'in_payment'), "The CMI payment pays the invoice.")
        self.assertEqual(tx.invoice_ids, invoices)
        self.assertTrue(tx.payment_id, "The accounting payment of the capture is created.")

    def test_confirm_only_by_default(self):
        self.assertEqual(self.cmi.cmi_after_capture, 'confirm')
        order, tx = self._paid_order('confirm')
        self.assertEqual(order.state, 'sale')
        self.assertFalse(order.invoice_ids, "Odoo's usual behaviour: no invoice.")
        self.assertTrue(tx.payment_id)

    def test_invoice_after_automatic_capture(self):
        order, tx = self._paid_order('invoice')
        self.assertEqual(order.state, 'sale')
        self.assertPaidInvoice(order, tx)

    def test_invoice_only_once_captured(self):
        order, tx = self._paid_order('invoice', manual=True)
        self.assertEqual(tx.state, 'authorized')
        self.assertEqual(order.state, 'sale', "Odoo confirms the order on the pre-authorization.")
        self.assertFalse(order.invoice_ids, "Not invoiced before the capture.")
        result = tx.cmi_action('confirm')
        self.assertTrue(result['ok'], result)
        self.assertTrue(tx.is_post_processed, "Confirm finishes the payment's processing at once.")
        self.assertPaidInvoice(order, tx)

    def test_sales_automatic_invoice_left_to_odoo(self):
        """ With Sales' own "Automatic Invoice", Odoo invoices: one invoice, not two. """
        self.env['ir.config_parameter'].sudo().set_param('sale.automatic_invoice', 'True')
        order, tx = self._paid_order('invoice')
        self.assertPaidInvoice(order, tx)

    def test_invoice_status_waits_for_the_capture(self):
        order, tx = self._paid_order('confirm', manual=True)
        self.assertEqual(order.state, 'sale')
        self.assertEqual(order.invoice_status, 'no', "Pre-authorized only: nothing to invoice yet.")
        self.assertTrue(tx.cmi_action('confirm')['ok'])
        self.assertEqual(order.invoice_status, 'to invoice', "Captured: the merchant can invoice.")
        self.assertFalse(order.invoice_ids, "\"Confirm the order\" leaves the invoicing to the merchant.")

    def test_invoice_status_odoo_default_when_unchecked(self):
        self.cmi.cmi_invoice_after_capture = False
        order, _tx = self._paid_order('confirm', manual=True)
        self.assertEqual(order.invoice_status, 'to invoice', "Odoo's default: to invoice once confirmed.")

    def test_invoice_status_follows_the_setting(self):
        order, _tx = self._paid_order('confirm', manual=True)
        self.assertEqual(order.invoice_status, 'no')
        self.cmi.cmi_invoice_after_capture = False
        self.assertEqual(order.invoice_status, 'to invoice', "Unchecked: the pre-authorized order is To Invoice.")
        self.cmi.cmi_invoice_after_capture = True
        self.assertEqual(order.invoice_status, 'no')

    def test_invoice_status_after_void(self):
        order, tx = self._paid_order('confirm', manual=True)
        self.assertTrue(tx.cmi_action('void')['ok'])
        self.assertEqual(order.state, 'cancel')
        self.assertEqual(order.invoice_status, 'no')

    def test_deliver_offered_with_inventory_only(self):
        values = [value for value, _label in self.cmi._get_cmi_after_capture_selection()]
        self.assertEqual('deliver' in values, self.cmi._cmi_can_deliver())
        self.assertIn('invoice', values)
