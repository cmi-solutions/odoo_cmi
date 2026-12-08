# Part of the CMI payment provider for Odoo. See LICENSE file for full copyright and licensing details.

from odoo import Command
from odoo.tests import tagged

from odoo.addons.payment_cmi.tests.common import CmiCommon


@tagged('post_install', '-at_install')
class TestCmiOrderNumber(CmiCommon):
    """ Like the WooCommerce module, an order paid with CMI is known by its CMI OrderId. """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.product = cls.env['product.product'].create({
            'name': 'Caftan', 'type': 'consu', 'list_price': 150.0, 'taxes_id': [Command.clear()]})
        cls.pricelist_mad = cls.env['product.pricelist'].create({'name': 'MAD', 'currency_id': cls.currency_mad.id})

    def _order(self):
        return self.env['sale.order'].create({
            'partner_id': self.partner.id, 'pricelist_id': self.pricelist_mad.id,
            'order_line': [Command.create({'product_id': self.product.id, 'product_uom_qty': 1})],
        })

    def _send(self, order, provider=None):
        """ The customer pays the order: Odoo computes the payment's reference from its number. """
        values = {'reference': False, 'sale_order_ids': [Command.set(order.ids)]}
        if provider:
            return self._create_transaction('redirect', provider_id=provider.id, **values)
        return self._create_sent_transaction(**values)

    def test_order_number_is_the_oid(self):
        order = self._order()
        number = order.name
        tx = self._send(order)
        self.assertEqual(order.name, 'TST-' + number)
        self.assertEqual(tx.reference, order.name)
        self.assertEqual((self.fields['oid'], tx.cmi_oid, order.cmi_oid), (order.name,) * 3)
        self.assertIn('TST-' + number, order.message_ids[0].body, "The new number is noted on the order.")
        self.assertEqual(self.env['sale.order'].search([('name', 'ilike', number)]), order,
                         "The order is still found by its former number.")

    def test_portal_routes(self):
        """ Odoo's payment routes compute the reference before creating the payment. """
        order = self._order()
        number = order.name
        for attempt in ('', '-1'):
            values = {'sale_order_ids': [Command.set(order.ids)]}  # without the provider, as Odoo's routes
            reference = self.env['payment.transaction']._compute_reference('cmi', **values)
            tx = self._create_sent_transaction(reference=reference, sale_order_ids=values['sale_order_ids'])
            self.assertEqual((order.name, tx.reference, tx.cmi_oid),
                             ('TST-' + number, 'TST-' + number + attempt, 'TST-' + number + attempt))

    def test_new_attempt_keeps_the_number(self):
        order = self._order()
        self._send(order)
        name = order.name
        tx2 = self._send(order)
        self.assertEqual(order.name, name, "Never prefixed twice.")
        self.assertEqual(tx2.cmi_oid, name + '-1')

    def test_order_sent_by_1x_keeps_its_number(self):
        """ An order sent to CMI by version 1.x (OrderId = reference, no prefix) keeps its number;
        its new payments get the prefix. """
        self.cmi.cmi_oid_prefix = ''
        order = self._order()
        number = order.name
        tx = self._send(order)
        tx.cmi_oid = False  # 1.x sent the reference
        self.cmi.cmi_oid_prefix = 'TST-'
        tx2 = self._send(order)
        self.assertEqual(order.name, number)
        self.assertEqual(tx2.cmi_oid, 'TST-%s-1' % number)

    def test_empty_prefix(self):
        self.cmi.cmi_oid_prefix = ''
        order = self._order()
        number = order.name
        tx = self._send(order)
        self.assertEqual((order.name, tx.cmi_oid), (number, number))

    def test_changed_prefix(self):
        order = self._order()
        self._send(order)
        name = order.name
        self.cmi.cmi_oid_prefix = 'NEW-'
        tx2 = self._send(order)
        self.assertEqual(order.name, name, "The order keeps the number CMI knows.")
        self.assertEqual(tx2.cmi_oid, name + '-1', "Its OrderIds are not prefixed twice.")

    def test_other_providers_unchanged(self):
        order = self._order()
        number = order.name
        self._send(order, provider=self.dummy_provider)
        self.assertEqual(order.name, number)

    def test_refused_payment_rolls_the_number_back(self):
        """ A payment refused before reaching CMI (here, a name without Latin letters) is undone
        with the request, number included: as Odoo's payment routes do. """
        order = self._order()
        number = order.name
        self.partner.name = 'محمد'
        with self.assertRaises(Exception), self.env.cr.savepoint():
            self._send(order)
        order.invalidate_recordset(['name'])
        self.assertEqual(order.name, number)
