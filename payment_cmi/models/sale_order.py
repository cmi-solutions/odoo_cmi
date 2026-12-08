# Part of the CMI payment provider for Odoo. See LICENSE file for full copyright and licensing details.

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.tools import float_compare

from odoo.addons.payment_cmi.lib import state as cmi_state


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    cmi_transaction_id = fields.Many2one(
        'payment.transaction', string="CMI Payment", compute='_compute_cmi_transaction_id')
    cmi_panel = fields.Json(string="CMI Actions", compute='_compute_cmi_transaction_id')
    cmi_payment_state = fields.Selection(
        selection=cmi_state.SELECTION,
        string="CMI Status", compute='_compute_cmi_transaction_id', search='_search_cmi_payment_state')
    cmi_oid = fields.Char(string="CMI Order ID", compute='_compute_cmi_transaction_id', search='_search_cmi_oid')
    cmi_api_enabled = fields.Boolean(string="CMI API actions available", compute='_compute_cmi_transaction_id')

    @api.depends('transaction_ids', 'transaction_ids.state', 'transaction_ids.cmi_payment_state')
    def _compute_cmi_transaction_id(self):
        for order in self:
            tx = order.sudo().transaction_ids._cmi_main_transaction()
            order.cmi_transaction_id = tx
            order.cmi_panel = tx._cmi_panel_values() if tx else False
            order.cmi_oid = tx._cmi_get_oid() if tx and (tx.cmi_oid or tx.cmi_sent_at) else False
            order.cmi_payment_state = tx.cmi_payment_state if tx else False
            order.cmi_api_enabled = bool(tx) and tx.provider_id._cmi_has_api_configuration()

    @api.depends('transaction_ids.state', 'transaction_ids.cmi_payment_state')
    def _compute_invoice_status(self):
        """ Override of `sale`: Odoo confirms the order as soon as the card is pre-authorized; with
        the provider's "Invoice Captured Payments Only", the order is "To Invoice" only once CMI
        has captured the payment (Confirm). """
        super()._compute_invoice_status()
        for order in self.filtered(lambda o: o.invoice_status == 'to invoice' and o._cmi_awaiting_capture()):
            order.invoice_status = 'no'

    def _cmi_awaiting_capture(self):
        """ Whether the order's CMI payment is only pre-authorized, and its provider waits for the
        capture to invoice. """
        self.ensure_one()
        txs = self.sudo().transaction_ids.filtered(lambda tx: tx.provider_code == 'cmi' and tx.operation != 'refund')
        if not txs or txs.filtered(lambda tx: tx.state == 'done'):
            return False
        authorized = txs.filtered(lambda tx: tx.state == 'authorized')
        return bool(authorized) and all(tx.provider_id.cmi_invoice_after_capture for tx in authorized)

    def _search_cmi_oid(self, operator, value):
        return ['|', ('transaction_ids.cmi_oid', operator, value), ('transaction_ids.reference', operator, value)]

    def _search_cmi_payment_state(self, operator, value):
        return [('transaction_ids', 'any', [
            ('provider_code', '=', 'cmi'), ('operation', '!=', 'refund'), ('cmi_payment_state', operator, value)])]

    def cmi_action(self, action, amount=None, reason=None):
        """ CMI actions panel of the sales orders (RPC): runs on the order's CMI payment. """
        self.ensure_one()
        # The user must be able to read the order (record rules: e.g. "own documents only").
        self.check_access_rights('read')
        self.check_access_rule('read')
        tx = self.sudo().transaction_ids._cmi_main_transaction()
        if not tx:
            raise UserError(_("This order has no CMI payment."))
        # As the user: the action checks their rights on the payment.
        return self.env['payment.transaction'].browse(tx.id).cmi_action(action, amount=amount, reason=reason)

    def _cmi_validate_pickings(self):
        """ Validate this order's open deliveries, in the order of its steps (pick, pack, ship).

        :return: the validated pickings.
        :raise UserError: a delivery needs a manual step, or a stocked product is not available
            (never validated into negative stock).
        """
        self.ensure_one()
        validated = self.env['stock.picking']
        for _step in range(5):
            pickings = self.picking_ids.filtered(lambda p: p.state not in ('done', 'cancel'))
            if not pickings:
                break
            # A step waiting for another one goes after it.
            ready = pickings.filtered(lambda p: p.state != 'waiting') or pickings
            for picking in ready:
                if picking.state == 'draft':
                    picking.action_confirm()
                picking.action_assign()
                for move in picking.move_ids.filtered(lambda m: m.state not in ('done', 'cancel')):
                    if move.product_id.type == 'product':
                        # Stocked product: only what is reserved, never negative stock.
                        if float_compare(move.quantity, move.product_uom_qty,
                                         precision_rounding=move.product_uom.rounding) < 0:
                            raise UserError(_("%(picking)s: not enough stock of %(product)s.",
                                              picking=picking.name, product=move.product_id.display_name))
                    else:
                        move.quantity = move.product_uom_qty
                    move.picked = True
                result = picking.with_context(
                    skip_backorder=True, picking_ids_not_to_backorder=picking.ids, skip_sms=True,
                    skip_immediate=True, skip_expired=True,
                ).button_validate()
                if result is not True or picking.state != 'done':
                    raise UserError(_("%s needs to be validated by hand.", picking.name))
                validated |= picking
        return validated

    #=== VIEWS ===#

    @api.model
    def _get_view_cache_key(self, view_id=None, view_type='form', **options):
        """ Override of `base`: the CMI Actions column depends on the CMI settings. """
        key = super()._get_view_cache_key(view_id, view_type, **options)
        if view_type == 'tree':
            key += (self.env['payment.provider']._cmi_any_api_enabled(),)
        return key

    @api.model
    def _get_view(self, view_id=None, view_type='form', **options):
        """ Override of `base`: like the WooCommerce module, the CMI Actions column is only shown
        with the Complete Kit and its API credentials (otherwise the actions would fail). """
        arch, view = super()._get_view(view_id, view_type, **options)
        if view_type == 'tree' and not self.env['payment.provider']._cmi_any_api_enabled():
            for node in arch.xpath("//field[@name='cmi_panel']"):
                node.getparent().remove(node)
        return arch, view
