# Part of the CMI payment provider for Odoo. See LICENSE file for full copyright and licensing details.

import json
import logging
import secrets
import time
from datetime import timedelta, timezone

import psycopg2
from werkzeug import urls

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.tools import hmac as hmac_tool, str2bool

from odoo.addons.payment import utils as payment_utils
from odoo.addons.payment_cmi import const
from odoo.addons.payment_cmi.lib import api as cmi_api
from odoo.addons.payment_cmi.lib import currency as cmi_currency
from odoo.addons.payment_cmi.lib import guard, protocol
from odoo.addons.payment_cmi.lib import state as cmi_state

_logger = logging.getLogger(__name__)


class CmiFormFields(list):
    """ The (name, value) fields posted to CMI's page. Odoo logs every provider's rendering values
    at INFO without filtering them: these hold the customer's e-mail, name, address and phone and
    the token of the cancel link, so only the field names are written to the log. """

    def __repr__(self):
        return '<CMI form fields: %s>' % ', '.join(str(name) for name, _value in self)


class CmiActionError(Exception):
    """ A CMI action was refused before or by CMI. Its message is meant for the merchant. """

    def __init__(self, message, code=''):
        super().__init__(message)
        self.code = code


class PaymentTransaction(models.Model):
    _inherit = 'payment.transaction'

    cmi_oid = fields.Char(
        string="CMI Order ID", readonly=True, copy=False, index='btree_not_null',
        help="The identifier of this payment in the CMI back office.")
    cmi_payment_state = fields.Selection(
        string="CMI Status", selection=cmi_state.SELECTION, readonly=True, copy=False)
    cmi_amount_mad = fields.Float(
        string="Amount charged by CMI (MAD)", digits=(16, 2), readonly=True, copy=False,
        help="The MAD amount sent to CMI. Refunds are calculated from it.")
    cmi_mad_rate = fields.Float(
        string="MAD rate", digits=(16, 8), readonly=True, copy=False,
        help="MAD per 1 unit of the transaction currency, frozen when the payment was sent to CMI.")
    cmi_refunded_mad = fields.Float(string="Refunded through CMI (MAD)", digits=(16, 2), readonly=True, copy=False)
    cmi_sent_at = fields.Datetime(string="First sent to CMI", readonly=True, copy=False)
    cmi_own_ids = fields.Char(
        string="CMI identifiers", readonly=True, copy=False,
        help="TransId / HostRefNum values received from CMI for this payment: they prove which CMI "
             "transactions belong to it.")
    cmi_trans_stat = fields.Char(string="CMI transaction status", readonly=True, copy=False)
    cmi_auth_code = fields.Char(string="CMI authorization code", readonly=True, copy=False)
    cmi_masked_pan = fields.Char(string="Card", readonly=True, copy=False)
    cmi_last_sync = fields.Datetime(string="Last CMI check", readonly=True, copy=False)
    cmi_last_response = fields.Text(string="Last CMI message", readonly=True, copy=False, groups='base.group_system')
    cmi_pending_checks = fields.Integer(string="Automatic CMI checks done", readonly=True, copy=False)
    cmi_next_check = fields.Datetime(string="Next automatic CMI check", readonly=True, copy=False, index='btree_not_null')
    cmi_panel = fields.Json(string="CMI Actions", compute='_compute_cmi_panel')
    cmi_api_enabled = fields.Boolean(related='provider_id.cmi_api_enabled')

    #=== COMPUTE METHODS ===#

    def _compute_cmi_panel(self):
        for tx in self:
            tx.cmi_panel = tx._cmi_panel_values() if tx.provider_code == 'cmi' else False

    #=== REFERENCE ===#

    @api.model
    def _compute_reference(self, provider_code, prefix=None, separator='-', **kwargs):
        """ Override of `payment`: like the WooCommerce module, an order paid with CMI is known by
        its CMI OrderId everywhere (orders list, order, e-mails, customer portal). Its number gets
        the provider's prefix before the reference of its first CMI payment is computed from it
        (Odoo's payment routes compute it before creating the payment), so that the reference is
        the OrderId. """
        if provider_code == 'cmi':
            self._cmi_prefix_order_numbers(kwargs)
        return super()._compute_reference(provider_code, prefix=prefix, separator=separator, **kwargs)

    @api.model
    def _cmi_prefix_order_numbers(self, values):
        """ Add the CMI prefix to the number of the orders of a new CMI payment. An order already
        sent to CMI (by this version or 1.x) keeps its number, as CMI knows it. """
        if values.get('operation') == 'refund' or not values.get('sale_order_ids'):
            return
        Provider = self.env['payment.provider'].sudo()
        provider = Provider.browse(values.get('provider_id')).exists()
        order_ids = self._fields['sale_order_ids'].convert_to_cache(values['sale_order_ids'], self)
        for order in self.env['sale.order'].sudo().browse(order_ids).exists():
            # Odoo's payment routes don't pass the provider here: the order's company has one CMI provider.
            cmi = provider or Provider.search([
                ('code', '=', 'cmi'), ('company_id', '=', order.company_id.id), ('state', '!=', 'disabled')],
                order='state', limit=1)
            prefix = guard.sanitize_oid_prefix(cmi.cmi_oid_prefix) if cmi.code == 'cmi' else ''
            sent = order.transaction_ids.filtered(lambda tx: tx.provider_code == 'cmi' and tx.operation != 'refund')
            if not prefix or sent or order.name.startswith(prefix):
                continue
            old_name = order.name
            order.name = guard.apply_oid_prefix(prefix, old_name)
            order.message_post(body=_(
                "Number changed from %(old)s to %(new)s: the order is known by its CMI OrderId.",
                old=old_name, new=order.name))

    #=== BUSINESS METHODS - PAYMENT FLOW ===#

    def _get_specific_secret_keys(self):
        """ Override of `payment`: never log the signature. """
        keys = super()._get_specific_secret_keys()
        if self.provider_code != 'cmi':
            return keys
        return {*keys, 'hash'}

    def _get_specific_rendering_values(self, processing_values):
        """ Override of `payment` to return the signed form posted to CMI's payment page.

        Note: self.ensure_one() from `_get_processing_values`.
        """
        res = super()._get_specific_rendering_values(processing_values)
        if self.provider_code != 'cmi':
            return res

        provider = self.provider_id
        provider_sudo = provider.sudo()
        # CMI receives names in Latin letters only (accents removed, like CMI's own scripts): a
        # name with no Latin letter, such as one typed in Arabic, would reach CMI empty.
        if not protocol.has_latin_name(self.partner_name):
            raise ValidationError(_(
                "To pay by card with CMI, please enter your first and last name in Latin letters "
                "(for example: Mohamed Alami)."))
        # Never send an unconverted amount: CMI would charge it as MAD.
        rate = provider._cmi_mad_rate(self.currency_id, self.company_id)
        if not rate:
            _logger.warning("CMI: no valid exchange rate from %s to MAD; payment %s refused.",
                            self.currency_id.name, self.reference)
            raise ValidationError(_(
                "Card payment in %s is temporarily unavailable. Please contact the store.", self.currency_id.name))
        amount_mad = cmi_currency.to_mad(self.amount, rate)

        values = {
            'cmi_amount_mad': amount_mad,
            'cmi_mad_rate': rate,
            'cmi_pending_checks': 0,
            # The payment may stay pending (callback lost, customer declined and left): the
            # Complete Kit checks CMI automatically. Each new sending restarts the checks.
            'cmi_next_check': (fields.Datetime.now() + timedelta(seconds=cmi_state.pending_check_delay(0))
                               if provider._cmi_has_api_configuration() else False),
        }
        if not self.cmi_oid:
            values['cmi_oid'] = self._cmi_new_oid()
        if not self.cmi_sent_at:  # CMI transactions older than this are not this payment's.
            values['cmi_sent_at'] = fields.Datetime.now()
        if self.cmi_payment_state not in (cmi_state.PRE_CONFIRMATION_REQUIRED, cmi_state.CONFIRMED):
            values['cmi_payment_state'] = cmi_state.INITIATED
        self.write(values)

        base_url = provider.get_base_url().rstrip('/')
        return_url = urls.url_join(base_url, const.RETURN_ROUTE)
        cancel_url = '%s?%s' % (urls.url_join(base_url, const.CANCEL_ROUTE), urls.url_encode({
            'reference': self.reference,
            'access_token': self._cmi_cancel_token(),
        }))
        partner = self.partner_id
        company_name = partner.commercial_company_name if partner.commercial_company_name != self.partner_name else ''
        fields_ = {
            'clientid': provider.cmi_merchant_id,
            # Always 3-D Secure, as CMI requires.
            'storetype': '3d_pay_hosting',
            'hashAlgorithm': 'ver3',
            'TranType': 'PreAuth',
            'rnd': secrets.token_hex(10),
            'lang': provider._cmi_lang(self.partner_lang),
            'currency': protocol.MAD_ISO_NUMBER,
            'amount': protocol.format_amount(amount_mad),
            'oid': self.cmi_oid,
            'okUrl': return_url,
            'failUrl': return_url,
            'shopurl': cancel_url,
            # CMI calls the shop after each payment: the answer decides the capture.
            'CallbackResponse': 'true',
            'callbackUrl': urls.url_join(base_url, const.CALLBACK_ROUTE),
            'AutoRedirect': 'true' if provider.cmi_auto_redirect else 'false',
            'refreshtime': '5',
            'email': protocol.clean_text(self.partner_email, 64),
            'BillToName': protocol.without_accents(self.partner_name)[:255],
            'BillToCompany': protocol.without_accents(company_name or '')[:255],
            'BillToStreet1': protocol.without_accents(self.partner_address)[:255],
            'BillToCity': protocol.without_accents(self.partner_city)[:64],
            'BillToStateProv': protocol.without_accents(self.partner_state_id.name or '')[:64],
            'BillToCountry': self.partner_country_id.code or '',
            'BillToPostalCode': protocol.without_accents(self.partner_zip)[:32],
            'tel': protocol.clean_phone(self.partner_phone)[:32],
            'encoding': 'UTF-8',
        }
        if not fields_['BillToCompany']:
            del fields_['BillToCompany']
        if self.currency_id.name != cmi_currency.MAD:
            # Shown on CMI's page next to the MAD amount.
            fields_['amountCur'] = protocol.format_amount(self.amount)
            fields_['symbolCur'] = self.currency_id.name
        fields_ = {name: protocol.php_trim(str(value)) for name, value in fields_.items()}
        fields_['hash'] = protocol.request_hash(fields_, provider_sudo.cmi_merchant_key)
        _logger.info("CMI: payment %s sent to CMI as OrderId %s (%s MAD).", self.reference, self.cmi_oid, fields_['amount'])
        return {'api_url': provider_sudo.cmi_url_gateway, 'cmi_fields': CmiFormFields(fields_.items())}

    def _cmi_cancel_token(self):
        """ Signature of the customer's cancel link (shopurl) of this payment. """
        self.ensure_one()
        return hmac_tool(self.env(su=True), 'payment_cmi.cancel', self.reference)

    def _cmi_new_oid(self):
        """ The CMI OrderId of a new payment: the provider's prefix + the Odoo reference, in the
        characters CMI accepts (64 at most). The reference of an order's payment already starts
        with the prefix (see _cmi_prefix_order_numbers): it is the OrderId as it is. """
        self.ensure_one()
        base = protocol.sanitize_oid(self.reference) or str(self.id)
        prefix = '' if self._cmi_reference_has_prefix(base) else (self.provider_id.cmi_oid_prefix or '')
        oid = guard.apply_oid_prefix(prefix, base)
        if self.sudo().search_count([('cmi_oid', '=', oid), ('id', '!=', self.id)], limit=1):
            oid = guard.apply_oid_prefix(prefix, '%s-%s' % (base[:50], self.id))
        return oid

    def _cmi_reference_has_prefix(self, base):
        """ Whether the (cleaned) reference starts with the number of one of the payment's orders
        that already is a CMI OrderId: prefixed with the provider's prefix, or the OrderId of an
        earlier payment (when the prefix was changed since). """
        orders = self.sudo().sale_order_ids
        if not orders:
            return False
        prefix = guard.sanitize_oid_prefix(self.provider_id.cmi_oid_prefix)
        earlier = set((orders.transaction_ids - self).mapped('cmi_oid'))
        names = [protocol.sanitize_oid(name) for name in orders.mapped('name')
                 if (prefix and name.startswith(prefix)) or name in earlier]
        return any(name and base.startswith(name) for name in names)

    def _cmi_get_oid(self):
        """ The OrderId this payment was sent to CMI with (1.x sent the Odoo reference). """
        self.ensure_one()
        return self.cmi_oid or self.reference

    @api.model
    def _cmi_find_by_oid(self, oid):
        oid = (oid or '').strip()
        if not oid:
            return self.browse()
        domain = [('provider_code', '=', 'cmi'), ('operation', '!=', 'refund')]
        tx = self.search(domain + [('cmi_oid', '=', oid)], limit=1)
        if not tx:  # sent by version 1.x, which used the reference
            tx = self.search(domain + [('reference', '=', oid), ('cmi_oid', '=', False)], limit=1)
        return tx

    def _get_tx_from_notification_data(self, provider_code, notification_data):
        """ Override of `payment` to find the transaction of a signed CMI message.

        :raise ValidationError: unknown OrderId or invalid signature.
        """
        tx = super()._get_tx_from_notification_data(provider_code, notification_data)
        if provider_code != 'cmi' or len(tx) == 1:
            return tx
        oid = notification_data.get('oid') or notification_data.get('ReturnOid')
        tx = self._cmi_find_by_oid(oid)
        if not tx:
            raise ValidationError("CMI: " + _("No transaction found matching OrderId %s.", protocol.log_safe(oid)))
        if not protocol.is_valid_callback(notification_data, tx.provider_id.sudo().cmi_merchant_key):
            _logger.warning("CMI message for OrderId %s refused: invalid signature.", oid)
            raise ValidationError("CMI: " + _("Invalid signature."))
        return tx

    def _process_notification_data(self, notification_data):
        """ Override of `payment` to process a CMI customer return (see `_cmi_process_message`
        for the server callback). """
        super()._process_notification_data(notification_data)
        if self.provider_code != 'cmi':
            return
        self._cmi_process_message(notification_data, is_server_callback=False)

    def _cmi_process_message(self, data, is_server_callback):
        """ Apply a signed CMI callback (server) or customer return (browser) to the payment.

        :return: the answer for CMI's callback: "ACTION=POSTAUTH" makes CMI capture the payment
                 (automatic confirmation), "APPROVED" acknowledges and leaves it as it is.
        """
        self.ensure_one()
        kept = {key: str(data[key])[:255] for key in const.KEPT_CALLBACK_FIELDS if key in data}
        approved = protocol.is_approved(data)
        current = self.cmi_payment_state or ''
        if self.state == 'done' or cmi_state.is_captured_state(current):
            # Already recorded as captured, possibly from another copy of CMI's result: the
            # customer's browser receives the same signed fields as the server callback. CMI
            # only captures when CMI itself receives ACTION=POSTAUTH, so it is repeated until
            # CMI's own records show the payment captured.
            if (approved and is_server_callback and current in (cmi_state.CONFIRMED, cmi_state.CAPTURE_FAILED)
                    and not self._cmi_capture_verified() and not self._cmi_amount_refusal(data)):
                _logger.info("CMI: callback for %s, recorded as captured but not yet verified on CMI: "
                             "answered ACTION=POSTAUTH again.", self.reference)
                return 'ACTION=POSTAUTH'
            return 'APPROVED'
        if not cmi_state.accepts_callback(current, approved):
            # Late or replayed message (e.g. an earlier declined attempt): never downgrade.
            self._cmi_log(_(
                "CMI message ignored: it reports %(result)s (ProcReturnCode %(code)s) but the CMI "
                "payment is already %(state)s.",
                result=_("an approval") if approved else _("a failure"),
                code=kept.get('ProcReturnCode') or _("N/A"),
                state=self._cmi_state_label(current)))
            return 'APPROVED'

        if not approved:
            self._cmi_set_state(cmi_state.FAILED, kept)
            self._set_error(_(
                "CMI payment refused: %(message)s (ProcReturnCode %(code)s).",
                message=kept.get('ErrMsg') or _("transaction declined"), code=kept.get('ProcReturnCode') or _("N/A")))
            return 'APPROVED'

        refusal = self._cmi_amount_refusal(data)
        if refusal:
            self._cmi_log(refusal)
            return 'APPROVED'

        self._cmi_remember_ids(kept)
        self.provider_reference = kept.get('TransId') or self.provider_reference
        if kept.get('MaskedPan'):
            self.cmi_masked_pan = kept['MaskedPan']
        if kept.get('AuthCode'):
            self.cmi_auth_code = kept['AuthCode']

        if self.state == 'cancel':
            # The customer clicked Cancel on CMI's page, then went back and paid. The payment is
            # never captured for a cancelled transaction: it stays pre-authorized for the
            # merchant to void (or to accept, by capturing it in the CMI back office).
            if current != cmi_state.PRE_CONFIRMATION_REQUIRED:
                self._cmi_set_state(cmi_state.PRE_CONFIRMATION_REQUIRED, kept)
                self.cmi_next_check = False
                self._cmi_alert(_(
                    "CMI approved a payment for this order after the customer cancelled it on CMI's page "
                    "(OrderId %(oid)s, TransId %(transid)s). It was not captured: void it with Void in the CMI "
                    "actions of the payment, or capture it in the CMI back office if you accept the order.",
                    oid=self._cmi_get_oid(), transid=kept.get('TransId') or _("N/A")))
            return 'APPROVED'

        automatic = not self.provider_id.capture_manually
        if not (is_server_callback and automatic):
            # Manual confirmation, or a customer return: CMI only captures when its server
            # callback is answered ACTION=POSTAUTH, so the payment is pre-authorized for now.
            self._cmi_set_state(cmi_state.PRE_CONFIRMATION_REQUIRED, kept)
            if automatic and self.provider_id._cmi_has_api_configuration():
                message = _("CMI approved the payment, but its server callback did not reach the shop, so CMI "
                            "has only pre-authorized it: confirm it to capture the payment, or void it.")
            elif automatic:
                message = _("CMI approved the payment, but its server callback did not reach the shop, so CMI "
                            "has only pre-authorized it: capture it in the CMI back office.")
            else:
                message = _("CMI pre-authorization received: confirm it to capture the payment.")
            self._set_authorized(message, extra_allowed_states=('error',))
            return 'APPROVED'
        self._cmi_set_state(cmi_state.CONFIRMED, kept)
        # Recorded as captured when answering ACTION=POSTAUTH, but CMI only captures if that
        # answer reaches it: verified a few minutes later (Complete Kit).
        self.cmi_trans_stat = False
        self._set_done(_("CMI payment confirmed and captured."))
        self._cmi_schedule_capture_check()
        return 'ACTION=POSTAUTH'

    def _cmi_amount_refusal(self, data):
        """ Why an approval does not match the payment sent ('' when it does): amount missing,
        unreadable or different, or a currency other than MAD. Signed by CMI, so it should never
        happen. """
        currency = str(data.get('currency') or '').strip()
        if currency and currency != protocol.MAD_ISO_NUMBER:
            return _("CMI approved this payment in currency %s instead of MAD (504). The payment was left as "
                     "it is: check it in the CMI back office.", currency)
        sent = self.cmi_amount_mad or (self.amount if self.currency_id.name == cmi_currency.MAD else 0)
        try:
            charged = float(str(data.get('amount', '')).replace(',', '.'))
        except ValueError:
            charged = None
        if sent and charged is None:
            return _("CMI's approval has no readable amount (%s). The payment was left as it is: check it in "
                     "the CMI back office.", str(data.get('amount', ''))[:20] or _("none"))
        if sent and not protocol.amount_matches(charged, sent):
            return _(
                "CMI approved %(charged)s MAD, but this payment sent %(sent)s MAD. The payment was "
                "left as it is: check it in the CMI back office.",
                charged=protocol.format_amount(charged), sent=protocol.format_amount(sent))
        return ''

    def _cmi_capture_verified(self):
        """ Whether CMI's own records show the payment captured (API answer, Check CMI or the
        capture check), as opposed to Odoo's answer ACTION=POSTAUTH only. """
        return (cmi_state.is_captured_trans_stat(self.cmi_trans_stat)
                or self.cmi_payment_state in (cmi_state.PARTIALLY_REFUNDED, cmi_state.REFUNDED))

    def _cmi_schedule_capture_check(self, delay=cmi_state.CAPTURE_CHECK_DELAY):
        """ Check with CMI, in `delay` seconds, that the payment was captured (Complete Kit). """
        if self.provider_id._cmi_has_api_configuration():
            self.write({'cmi_pending_checks': 0,
                        'cmi_next_check': fields.Datetime.now() + timedelta(seconds=delay)})
        else:
            self.cmi_next_check = False

    def _cmi_needs_capture(self):
        """ Whether CMI holds a pre-authorization of this payment that Confirm should capture:
        authorized, or recorded as captured while CMI did not capture it. Never for a cancelled
        transaction (void it instead). """
        if self.state == 'cancel':
            return False
        return self.state == 'authorized' or self.cmi_payment_state in (
            cmi_state.PRE_CONFIRMATION_REQUIRED, cmi_state.CAPTURE_FAILED)

    def _cmi_alert(self, message):
        """ A note on the payment's sales orders, with a to-do for their salesperson: the merchant
        has to act. """
        self.ensure_one()
        self._cmi_log(message)
        self.state_message = message
        admin = self.env.ref('base.user_admin', raise_if_not_found=False)
        for order in self.sale_order_ids:
            user = order.user_id or admin
            order.activity_schedule(
                'mail.mail_activity_data_todo', summary=_("CMI payment to check"), note=message,
                user_id=user.id if user else self.env.uid)

    def _cmi_set_state(self, cmi_payment_state, data=None):
        self.write({'cmi_payment_state': cmi_payment_state})
        if data:
            # Readable by administrators only (raw CMI data), written whoever runs the action.
            self.sudo().cmi_last_response = json.dumps(data, ensure_ascii=False, sort_keys=True)

    def _cmi_remember_ids(self, data):
        """ Record the identifiers of this payment's own CMI transactions: from a signed approved
        message, or from an answer to an operation already verified as ours. Each CMI operation
        gets a new TransId, so all of them are kept. """
        self.ensure_one()
        known = self._cmi_own_ids()
        new = [str(data.get(key) or '').strip() for key in ('TransId', 'HostRefNum')]
        ids = known + [i for i in new if i and ' ' not in i and i not in known]
        if ids != known:
            self.cmi_own_ids = ' '.join(ids)[-1000:]

    def _cmi_own_ids(self):
        ids = (self.cmi_own_ids or '').split()
        if self.provider_reference and self.provider_reference not in ids:
            ids.append(self.provider_reference)
        return ids

    def _cmi_state_label(self, value):
        return dict(self._fields['cmi_payment_state']._description_selection(self.env)).get(value) or _("Not sent")

    def _cmi_log(self, message):
        """ Note on the documents of the payment (sales orders, invoices). """
        self.ensure_one()
        _logger.info("CMI %s: %s", self.reference, message)
        self._log_message_on_linked_documents(message)

    #=== BUSINESS METHODS - AMOUNTS ===#

    def _cmi_mad_details(self):
        """ MAD amount and rate of the payment, or None for a payment in another currency sent by
        version 1.x (its exact MAD amount is unknown). """
        self.ensure_one()
        if self.cmi_amount_mad > 0 and self.cmi_mad_rate > 0:
            return {'amount': self.cmi_amount_mad, 'rate': self.cmi_mad_rate}
        if self.currency_id.name == cmi_currency.MAD:
            return {'amount': protocol.round2(self.amount), 'rate': 1.0}
        return None

    def _cmi_refunded_order_amount(self):
        refunds = self.child_transaction_ids.filtered(lambda t: t.operation == 'refund' and t.state == 'done')
        return protocol.round2(sum(-t.amount for t in refunds))

    def _cmi_refund_balance(self):
        """ MAD refund balance: dict(total, refunded, remaining, rate), or None. """
        self.ensure_one()
        details = self._cmi_mad_details()
        if details is None:
            return None
        refunded = min(details['amount'], self.cmi_refunded_mad or 0.0)
        return {
            'total': details['amount'],
            'refunded': protocol.round2(refunded),
            'remaining': protocol.round2(max(0.0, details['amount'] - refunded)),
            'rate': details['rate'],
        }

    #=== BUSINESS METHODS - CMI API ACTIONS ===#

    def _cmi_check_api(self):
        if self.provider_code != 'cmi' or self.operation == 'refund':
            raise CmiActionError(_("This transaction was not paid with CMI."), 'wrong_provider')
        if not self.provider_id._cmi_has_api_configuration():
            raise CmiActionError(_(
                "The CMI API is not configured: choose the Complete Kit and enter the API URL, "
                "username and password in the CMI settings."), 'api_not_configured')

    def _cmi_lock(self):
        """ Only one CMI action at a time per payment. The row lock lasts until the end of the
        database transaction. """
        try:
            with self.env.cr.savepoint(flush=False):
                self.env.cr.execute('SELECT id FROM payment_transaction WHERE id = %s FOR UPDATE NOWAIT', [self.id])
        except psycopg2.errors.LockNotAvailable:
            raise CmiActionError(_("An operation is already in progress for this payment."), 'locked') from None

    def _cmi_request(self, request_type, total=None):
        try:
            return self.provider_id._cmi_api_request(request_type, self._cmi_get_oid(), total)
        except cmi_api.CmiApiError as error:
            raise CmiActionError(str(error), 'api_error') from None

    def _cmi_query_status(self):
        return self._cmi_request('ORDERSTATUS')

    def _cmi_verify(self, status=None):
        """ Read-only check that the CMI transaction behind this payment's OrderId exists and is
        this payment's own, run before any PostAuth / Void / Credit and status sync.

        Those requests identify a transaction by OrderId only: if another system using the same
        CMI account already used this OrderId, acting on it would confirm, void or refund that
        system's transaction.

        :return: (status, history)
        :raise CmiActionError: code not_found, verification_failed, foreign or unverified.
        """
        self.ensure_one()
        oid = self._cmi_get_oid()
        if status is None:
            try:
                status = self._cmi_query_status()
            except CmiActionError as error:
                raise CmiActionError(_(
                    "Could not verify the transaction with CMI, so no request was sent: %s", error), 'verification_failed') from None
        if guard.is_not_found(status):
            raise CmiActionError(_(
                "Order ID %s was not found in the CMI back office. No request was sent to CMI.", oid), 'not_found')

        details = self._cmi_mad_details()
        ours = {
            'ids': self._cmi_own_ids(),
            'amount_minor': guard.to_minor_units(details['amount']) if details else None,
            # Odoo datetimes are naive UTC.
            'sent_at': self.cmi_sent_at.replace(tzinfo=timezone.utc).timestamp() if self.cmi_sent_at else None,
        }
        # ORDERSTATUS only shows the last successful transaction (e.g. the PostAuth or a refund),
        # so our identifiers may only appear in the full history.
        history = []
        verdict = guard.ownership(status, history, ours)
        if verdict == guard.FOREIGN:
            try:
                history = self._cmi_request('ORDERHISTORY').get('HISTORY') or []
            except CmiActionError as error:
                raise CmiActionError(_(
                    "Could not verify the transaction with CMI, so no request was sent: %s", error), 'verification_failed') from None
            verdict = guard.ownership(status, history, ours)
        if verdict != guard.OWNED:
            if verdict == guard.UNVERIFIED:
                message = _(
                    "The CMI transaction for order ID %s cannot be matched to this payment (no payment "
                    "confirmation or amount was recorded). No request was sent to CMI; please manage it "
                    "from the CMI back office.", oid)
            else:
                message = _(
                    "Order ID %s exists in the CMI back office but belongs to another transaction, not "
                    "to this payment. No request was sent to CMI.", oid)
            _logger.warning("CMI ownership check failed for %s (OrderId %s, CMI TransId %s).",
                            self.reference, oid, status.get('TransId', ''))
            self._cmi_log(message)
            raise CmiActionError(message, verdict)
        self._cmi_remember_ids(status)
        return status, history

    def _cmi_guard(self, action):
        """ Verify ownership and CMI's state before an action. When CMI's state differs from what
        Odoo expected (e.g. the merchant confirmed or voided in the CMI back office), the payment
        is brought in line before the refusal is explained.

        :return: (status, history)
        """
        status, history = self._cmi_verify()
        reason = guard.action_block_reason(action, status.get('TRANS_STAT', ''), status.get('CHARGE_TYPE_CD', ''))
        if not reason:
            return status, history
        messages = {
            'not_preauthorized': _("CMI does not show an active pre-authorization for this payment, so it cannot be confirmed or voided."),
            'already_captured': _("This payment is already captured on CMI. Use Refund instead."),
            'not_captured': _("This payment is not captured on CMI, so it cannot be refunded. Void the pre-authorization instead."),
            'voided': _("This transaction is already voided on CMI."),
            'unknown_state': _("CMI did not report the transaction state, so no request was sent. Please check the payment in the CMI back office."),
        }
        message = messages.get(reason, reason)
        if reason != 'unknown_state':
            before = (self.state, self.cmi_payment_state)
            self._cmi_sync(status, history)
            if (self.state, self.cmi_payment_state) != before:
                message += ' ' + _("The payment was updated to match CMI.")
        raise CmiActionError(message, reason)

    def _cmi_confirm(self):
        """ Capture a pre-authorized payment (PostAuth). """
        self.ensure_one()
        self._cmi_check_api()
        if not self._cmi_needs_capture():
            if self.state == 'done' or cmi_state.is_captured_state(self.cmi_payment_state):
                return _("This payment is already captured.")
            raise CmiActionError(_("Only a CMI pre-authorized payment can be confirmed."), 'not_preauthorized')
        self._cmi_lock()
        self._cmi_guard('confirm')
        response = self._cmi_request('PostAuth')
        if response.get('Response') != 'Approved':
            raise CmiActionError(response.get('ErrMsg') or _("CMI rejected the confirmation request."), 'rejected')
        self._cmi_record_capture(_("CMI payment confirmed and captured through the CMI API (TransId %s).",
                                   response.get('TransId') or _("N/A")), response)
        return _("Payment confirmed and captured on CMI.")

    def _cmi_record_capture(self, message, response=None):
        """ CMI has captured the payment (its API answered, or its status shows it): record it,
        and run what follows a capture. """
        if response:
            self._cmi_remember_ids(response)
        self._cmi_set_state(cmi_state.CONFIRMED)
        self.write({'cmi_trans_stat': 'C', 'cmi_next_check': False})
        self._cmi_log(message)
        if self.state != 'done':
            self._set_done(message)
            self._cmi_finalize_now()
        else:
            self._cmi_on_capture_verified()

    def _cmi_on_capture_verified(self):
        """ The capture of a payment already post-processed was just verified: the delivery
        ("Confirm, invoice and deliver") waited for it. """
        if self.is_post_processed and self.provider_id.cmi_after_capture == 'deliver':
            self._cmi_deliver_orders()

    def _cmi_void(self):
        """ Cancel a pre-authorization (Void). """
        self.ensure_one()
        self._cmi_check_api()
        # A payment approved after the customer cancelled stays pre-authorized on a cancelled
        # transaction: it can be voided, without touching the order (it may have been paid since).
        paid_after_cancel = self.state == 'cancel' and self.cmi_payment_state == cmi_state.PRE_CONFIRMATION_REQUIRED
        if not paid_after_cancel and (
                self.cmi_payment_state in (cmi_state.VOIDED, cmi_state.CLIENT_CANCELLED) or self.state == 'cancel'):
            return _("This payment is already cancelled.")
        if not paid_after_cancel and (self.state == 'done' or (
                self.state != 'authorized' and self.cmi_payment_state != cmi_state.PRE_CONFIRMATION_REQUIRED)):
            raise CmiActionError(_(
                "Only a CMI pre-authorized payment can be voided. A captured payment must be refunded."), 'not_preauthorized')
        self._cmi_lock()
        self._cmi_guard('void')
        response = self._cmi_request('Void')
        if response.get('Response') != 'Approved':
            raise CmiActionError(response.get('ErrMsg') or _("CMI rejected the void request."), 'rejected')
        self._cmi_remember_ids(response)
        self._cmi_set_state(cmi_state.VOIDED)
        self.write({'cmi_trans_stat': 'V', 'cmi_next_check': False})
        message = _("CMI pre-authorization voided through the CMI API (TransId %s).", response.get('TransId') or _("N/A"))
        if paid_after_cancel:
            self.state_message = message
            self._cmi_log(message)
        else:
            self._set_canceled(message)
            self._cmi_cancel_orders()
        return _("Pre-authorization voided on CMI.")

    def _cmi_refund(self, amount_mad=None, amount_order=None, reason=None):
        """ Refund a captured payment (Credit), fully or partly.

        :param float amount_mad: amount in MAD (CMI actions panel); None = the remaining balance.
        :param float amount_order: amount in the transaction currency (Odoo's own Refund button).
        :return: (message, refund transaction)
        """
        self.ensure_one()
        self._cmi_check_api()
        if self.state != 'done' and not cmi_state.is_captured_state(self.cmi_payment_state):
            raise CmiActionError(_(
                "This payment is not captured, so it cannot be refunded. Void the pre-authorization instead."), 'not_captured')
        balance = self._cmi_refund_balance()
        if balance is None:
            raise CmiActionError(_(
                "This payment was made in another currency before the module recorded the MAD amount "
                "charged by CMI, so the exact refund amount cannot be calculated. Please refund it from "
                "the CMI back office."), 'rate_unknown')
        remaining_order = max(0.0, protocol.round2(self.amount - self._cmi_refunded_order_amount()))
        if amount_order is not None:
            if amount_order <= 0:
                raise CmiActionError(_("Invalid refund amount."), 'invalid_amount')
            split = cmi_currency.refund_from_order_currency(amount_order, remaining_order, balance['remaining'], balance['rate'])
        else:
            refund_mad = balance['remaining'] if amount_mad is None else float(amount_mad)
            if refund_mad <= 0:
                raise CmiActionError(_("Invalid refund amount."), 'invalid_amount')
            if refund_mad > balance['remaining'] + 0.001:
                raise CmiActionError(_(
                    "The refund amount (%(amount)s MAD) exceeds the remaining balance (%(remaining)s MAD).",
                    amount=protocol.format_amount(refund_mad), remaining=protocol.format_amount(balance['remaining'])),
                    'amount_exceeded')
            split = cmi_currency.refund_from_mad(refund_mad, balance['remaining'], remaining_order, balance['rate'])
        if split['mad'] <= 0:
            raise CmiActionError(_("Nothing is left to refund on this payment."), 'nothing_to_refund')

        self._cmi_lock()
        self._cmi_guard('refund')
        # A refund made in the CMI back office isn't in Odoo yet: the balance would be wrong.
        cmi_refunded = self._cmi_history_refunded_mad()
        if cmi_refunded is not None and cmi_refunded > balance['refunded'] + 0.009:
            raise CmiActionError(_(
                "CMI shows %(cmi)s MAD already refunded on this payment, but Odoo has recorded only "
                "%(odoo)s MAD: a refund was probably made in the CMI back office. Click Check CMI to "
                "update the payment, then refund the remaining balance.",
                cmi=protocol.format_amount(cmi_refunded), odoo=protocol.format_amount(balance['refunded'])),
                'out_of_sync')
        response = self._cmi_request('Credit', protocol.format_amount(split['mad']))
        if response.get('Response') != 'Approved':
            raise CmiActionError(response.get('ErrMsg') or _("CMI rejected the refund request."), 'rejected')

        self._cmi_remember_ids(response)
        refunded_now = protocol.round2(balance['refunded'] + split['mad'])
        full = split['full'] or refunded_now >= balance['total'] - 0.001
        refund_tx = self._cmi_record_refund(split, response.get('TransId') or '', reason)
        self.write({
            'cmi_refunded_mad': refunded_now,
            'cmi_payment_state': cmi_state.REFUNDED if full else cmi_state.PARTIALLY_REFUNDED,
        })
        order_label = '' if self.currency_id.name == cmi_currency.MAD else ' (%s %s)' % (
            protocol.format_amount(split['order']), self.currency_id.name)
        self._cmi_log(_(
            "Refund through the CMI API: %(amount)s MAD%(order)s (TransId %(transid)s). Total refunded: "
            "%(refunded)s / %(total)s MAD. Reason: %(reason)s",
            amount=protocol.format_amount(split['mad']), order=order_label, transid=response.get('TransId') or _("N/A"),
            refunded=protocol.format_amount(refunded_now), total=protocol.format_amount(balance['total']),
            reason=reason or _("N/A")))
        message = _("%s MAD refunded on CMI.", protocol.format_amount(split['mad']))
        return message, refund_tx

    def _cmi_record_refund(self, split, trans_id, reason=None, from_back_office=False):
        """ The refund as an Odoo refund transaction, in the payment's currency (its accounting
        entry follows Odoo's usual post-processing). """
        refund_tx = self._create_child_transaction(split['order'], is_refund=True)
        refund_tx.write({
            'cmi_amount_mad': split['mad'],
            'cmi_mad_rate': self.cmi_mad_rate,
            'cmi_payment_state': cmi_state.REFUNDED,
            'provider_reference': trans_id or False,
        })
        refund_tx._set_done(
            _("Refund made in the CMI back office (%s MAD).", protocol.format_amount(split['mad']))
            if from_back_office else
            _("Refund through the CMI API (%(amount)s MAD). %(reason)s",
              amount=protocol.format_amount(split['mad']), reason=reason or ''))
        try:
            with self.env.cr.savepoint():
                refund_tx._finalize_post_processing()
        except Exception:  # noqa: BLE001 - the cron retries; the refund itself is done
            _logger.exception("CMI: post-processing of refund %s failed; Odoo's cron will retry it.", refund_tx.reference)
        return refund_tx

    def _cmi_history_refunded_mad(self):
        """ Total refunded on CMI for this payment, in MAD, from ORDERHISTORY (None when CMI shows
        no captured amount). A history that can't be read stops the refund: a refund CMI made but
        Odoo did not record would otherwise be sent twice. """
        try:
            history = self._cmi_request('ORDERHISTORY').get('HISTORY') or []
        except CmiActionError as error:
            _logger.warning("CMI: refund of %s stopped, the refund history could not be read: %s", self.reference, error)
            raise CmiActionError(_(
                "The refund history of this payment could not be read from CMI, so the refund was not "
                "sent (to avoid refunding twice). Try again in a moment, or check the payment in the CMI "
                "back office."), 'verification_failed') from error
        totals = guard.history_totals(history)
        return protocol.round2(totals['refunded'] / 100) if totals['captured'] > 0 else None

    def _cmi_record_back_office_refunds(self, history):
        """ Record in Odoo the refunds made directly in the CMI back office, so the refundable
        balance matches CMI. Nothing is sent to CMI.

        :return: the MAD amount newly recorded.
        """
        totals = guard.history_totals(history)
        balance = self._cmi_refund_balance()
        if totals['captured'] <= 0 or balance is None:
            return 0.0
        missing = protocol.round2(min(totals['refunded'] / 100, balance['total']) - balance['refunded'])
        if missing <= 0.009:
            return 0.0
        remaining_order = max(0.0, protocol.round2(self.amount - self._cmi_refunded_order_amount()))
        split = cmi_currency.refund_from_mad(missing, balance['remaining'], remaining_order, balance['rate'])
        try:
            with self.env.cr.savepoint():
                self._cmi_record_refund(split, '', from_back_office=True)
        except Exception as error:  # noqa: BLE001 - reported to the merchant
            _logger.exception("CMI: could not record the back-office refund of %s.", self.reference)
            self._cmi_log(_(
                "CMI shows %(amount)s MAD refunded in the CMI back office, but Odoo could not record it: %(error)s",
                amount=protocol.format_amount(missing), error=error))
            return 0.0
        self.cmi_refunded_mad = protocol.round2(balance['refunded'] + missing)
        self._cmi_log(_(
            "Check CMI: a refund of %s MAD made in the CMI back office was recorded in Odoo.",
            protocol.format_amount(missing)))
        return missing

    def _cmi_cancel_orders(self):
        """ Cancel the sales orders of a voided payment when nothing was delivered or invoiced
        yet; otherwise leave them to the merchant, with a note. """
        for order in self.sale_order_ids.filtered(lambda o: o.state in ('draft', 'sent', 'sale')):
            delivered = 'picking_ids' in order._fields and any(p.state == 'done' for p in order.picking_ids)
            invoiced = any(m.state == 'posted' for m in order.invoice_ids)
            if delivered or invoiced:
                order.message_post(body=_(
                    "The CMI payment of this order was voided. The order was not cancelled because it is "
                    "already delivered or invoiced: cancel it yourself if needed."))
                continue
            try:
                with self.env.cr.savepoint():
                    order.with_context(disable_cancel_warning=True)._action_cancel()
            except Exception as error:  # noqa: BLE001 - reported on the order
                order.message_post(body=_(
                    "The CMI payment of this order was voided, but the order could not be cancelled: %s", error))

    def _cmi_sync(self, known_status=None, known_history=None):
        """ Bring the payment in line with CMI (ORDERSTATUS). Read-only towards CMI.

        :return: dict(status, label, message); status is one of APPROVED, PRE_AUTHORIZED, VOIDED,
                 REFUNDED, PARTIALLY_REFUNDED, DECLINED, NOT_FOUND, FOREIGN, PENDING_BANK,
                 FIRST_COMMIT, REVERSAL, UNKNOWN, ERROR.
        """
        self.ensure_one()
        try:
            self._cmi_check_api()
            status = known_status if known_status is not None else self._cmi_query_status()
        except CmiActionError as error:
            return {'status': 'ERROR', 'label': _("Error"), 'message': str(error)}
        try:
            status, history = (status, known_history or []) if known_history is not None else self._cmi_verify(status)
        except CmiActionError as error:
            if error.code == 'not_found':
                self._cmi_log(_("Check CMI: no transaction found on CMI (%s).", status.get('ErrMsg') or _("not found")))
                return {'status': 'NOT_FOUND', 'label': _("Not found"),
                        'message': _("No transaction found on CMI: the customer probably left before paying.")}
            return {'status': 'ERROR' if error.code == 'verification_failed' else 'FOREIGN',
                    'label': _("Not this payment"), 'message': str(error)}

        trans_stat = (status.get('TRANS_STAT') or '').strip().upper()
        charge = (status.get('CHARGE_TYPE_CD') or '').strip().upper()
        proc_code = (status.get('ProcReturnCode') or '').strip()
        trans_id = (status.get('TransId') or '').strip() or _("N/A")
        auth_code = (status.get('AuthCode') or '').strip()
        was_verified = self._cmi_capture_verified()
        values = {'cmi_last_sync': fields.Datetime.now()}
        if trans_stat:
            values['cmi_trans_stat'] = trans_stat
        if auth_code:
            values['cmi_auth_code'] = auth_code
        if status.get('PAN'):
            values['cmi_masked_pan'] = status['PAN']
        self.write(values)
        kept = {k: status.get(k) for k in ('Response', 'ProcReturnCode', 'ErrMsg', 'TransId', 'TRANS_STAT', 'CHARGE_TYPE_CD',
                                            'CAPTURE_AMT', 'ORIG_TRANS_AMT', 'AUTH_DTTM') if status.get(k)}

        # Voided (TRANS_STAT V): shipment not possible.
        if trans_stat == 'V':
            was_authorized = self.state in ('draft', 'pending', 'authorized')
            self._cmi_set_state(cmi_state.VOIDED, kept)
            self.cmi_next_check = False
            if self.state != 'cancel':
                self._set_canceled(_("Check CMI: the transaction is voided on CMI (TransId %s).", trans_id))
                if was_authorized:
                    self._cmi_cancel_orders()
            return {'status': 'VOIDED', 'label': _("Voided"), 'message': _("Transaction voided on CMI (TransId %s).", trans_id)}

        # Refunded (CHARGE_TYPE_CD C with TRANS_STAT C or S): ORDERSTATUS shows the last
        # successful transaction, so after a partial refund it reports the Credit.
        if charge == 'C' and trans_stat in ('C', 'S'):
            if not history:
                try:
                    history = self._cmi_request('ORDERHISTORY').get('HISTORY') or []
                except CmiActionError:
                    history = []
            if self.state != 'done':
                self._set_done(_("Check CMI: the payment was captured on CMI."))
            self._cmi_record_back_office_refunds(history)
            totals = guard.history_totals(history)
            balance = self._cmi_refund_balance()
            if totals['captured'] > 0:
                partial = totals['refunded'] < totals['captured']
            else:
                partial = balance is not None and balance['remaining'] > 0.001
                if balance is not None:
                    totals = {'captured': guard.to_minor_units(balance['total']), 'refunded': guard.to_minor_units(balance['refunded'])}
            refunded, captured = protocol.format_amount(totals['refunded'] / 100), protocol.format_amount(totals['captured'] / 100)
            self._cmi_set_state(cmi_state.PARTIALLY_REFUNDED if partial else cmi_state.REFUNDED, kept)
            self.cmi_next_check = False
            if partial:
                self._cmi_log(_("Check CMI: payment partially refunded on CMI (%(refunded)s of %(captured)s MAD).",
                                refunded=refunded, captured=captured))
                return {'status': 'PARTIALLY_REFUNDED', 'label': _("Partially refunded"),
                        'message': _("Payment partially refunded on CMI (%(refunded)s of %(captured)s MAD).",
                                     refunded=refunded, captured=captured)}
            self._cmi_log(_("Check CMI: payment refunded on CMI (TransId %s).", trans_id))
            return {'status': 'REFUNDED', 'label': _("Refunded"), 'message': _("Payment refunded on CMI (TransId %s).", trans_id)}

        # Pre-authorized (TRANS_STAT A): waiting for confirmation, shipment not possible yet.
        if trans_stat == 'A':
            self._cmi_set_state(cmi_state.PRE_CONFIRMATION_REQUIRED, kept)
            self.cmi_next_check = False
            if self.state in ('draft', 'pending', 'error'):
                self._set_authorized(_(
                    "Check CMI: pre-authorization verified on CMI (AuthCode %(auth)s, TransId %(transid)s). "
                    "Confirm it to capture the payment.", auth=auth_code or _("N/A"), transid=trans_id),
                    extra_allowed_states=('error',))
            else:
                self._cmi_log(_("Check CMI: pre-authorization confirmed on CMI (TransId %s), awaiting capture.", trans_id))
            return {'status': 'PRE_AUTHORIZED', 'label': _("Pre-authorized"),
                    'message': _("Pre-authorized on CMI (AuthCode %(auth)s, TransId %(transid)s). Awaiting capture; "
                                 "shipment not possible yet.", auth=auth_code or _("N/A"), transid=trans_id)}

        # Captured or settled (TRANS_STAT C or S): shipment possible.
        if cmi_state.is_captured_trans_stat(trans_stat):
            label = _("Settled") if trans_stat == 'S' else _("Captured")
            if not cmi_state.is_captured_state(self.cmi_payment_state):
                self._cmi_set_state(cmi_state.CONFIRMED, kept)
            self.cmi_next_check = False
            if self.state != 'done':
                self._set_done(_("Check CMI: payment captured on CMI (%(label)s, TransId %(transid)s).", label=label, transid=trans_id))
                self._cmi_finalize_now()
            else:
                self._cmi_log(_("Check CMI: payment confirmed as captured on CMI (%(label)s, TransId %(transid)s).", label=label, transid=trans_id))
                if not was_verified:
                    self._cmi_on_capture_verified()
            return {'status': 'APPROVED', 'label': label,
                    'message': _("Captured on CMI (%(label)s, TransId %(transid)s). Shipment possible.", label=label, transid=trans_id)}

        # The query worked ("Approved / 00") but CMI didn't report the state: change nothing.
        if not trans_stat and (proc_code == '00' or (status.get('Response') or '').lower() == 'approved'):
            self._cmi_log(_("Check CMI: CMI answered but did not report the transaction state. Nothing was changed; "
                            "please check it in the CMI back office."))
            return {'status': 'UNKNOWN', 'label': _("Unknown"),
                    'message': _("CMI did not report the transaction state. Nothing was changed; check the CMI back office.")}

        # Declined (TRANS_STAT D or ProcReturnCode other than 00).
        if trans_stat == 'D' or (proc_code and proc_code != '00'):
            err = status.get('ErrMsg') or _("Transaction declined.")
            if self.state in ('draft', 'pending'):
                self._cmi_set_state(cmi_state.FAILED, kept)
                self._set_error(_("Check CMI: declined by the bank (ProcReturnCode %(code)s, %(error)s).", code=proc_code, error=err))
            else:
                self._cmi_log(_("Check CMI: transaction declined on CMI (ProcReturnCode %(code)s, %(error)s).", code=proc_code, error=err))
            return {'status': 'DECLINED', 'label': _("Declined"), 'message': _("Declined on CMI: %(error)s (code %(code)s).", error=err, code=proc_code)}

        transient = {
            'PN': ('PENDING_BANK', _("Pending bank confirmation"), _("Pending bank confirmation on CMI (PN).")),
            'NW': ('FIRST_COMMIT', _("In progress"), _("Transaction in progress on CMI, not finalized (NW).")),
            'R': ('REVERSAL', _("Reversal required"), _("Reversal required on CMI (R).")),
        }
        if trans_stat in transient:
            code, label, message = transient[trans_stat]
            self._cmi_log(_("Check CMI: %s", message))
            return {'status': code, 'label': label, 'message': message}
        return {'status': 'UNKNOWN', 'label': _("Unknown"),
                'message': status.get('ErrMsg') or _("Unexpected CMI answer: %s", status.get('Response') or '')}

    def _cmi_preauth_warning_days(self):
        """ Days since the pre-authorization (CMI's AUTH_DTTM) when the merchant should inform the
        customer before confirming, else 0. Advisory only. """
        self.ensure_one()
        if not self.provider_id._cmi_has_api_configuration():
            return 0
        try:
            status = self._cmi_query_status()
        except CmiActionError:
            return 0
        if (status.get('TRANS_STAT') or '').strip().upper() != 'A':
            return 0
        preauth_at = guard.parse_cmi_datetime(status.get('AUTH_DTTM') or '')
        return cmi_state.preauth_warning_days(preauth_at, time.time()) if preauth_at else 0

    def _cmi_customer_cancel(self):
        """ The customer clicked Cancel on CMI's page. It must never undo a payment: only the
        merchant can void or refund. """
        self.ensure_one()
        if self.state in ('done', 'authorized', 'cancel'):
            return
        check_status = ''
        can_cancel = True
        if self.provider_id._cmi_has_api_configuration() and self.cmi_sent_at:
            check_status = self._cmi_sync()['status']
            can_cancel = cmi_state.customer_cancel_allowed(check_status)
        if can_cancel and self.cmi_payment_state == cmi_state.PRE_CONFIRMATION_REQUIRED:
            can_cancel = False
        if not can_cancel:
            self._cmi_log(_(
                "The customer clicked Cancel on CMI's page, but this payment has a payment on CMI or its "
                "status could not be checked (%s). Nothing was cancelled: if the customer wants to cancel, "
                "void or refund the payment yourself.", check_status or self._cmi_state_label(self.cmi_payment_state)))
        elif self.state in ('draft', 'pending'):
            self._cmi_set_state(cmi_state.CLIENT_CANCELLED)
            self.cmi_next_check = False
            self._set_canceled(_("Payment cancelled by the customer on CMI's page."))
            # CMI keeps no trace of a payment cancelled on its page: Odoo shows it.
            self._cmi_log(_(
                "The customer clicked Cancel on CMI's payment page without paying (OrderId %s). Nothing "
                "was charged. The quotation stays open: the customer can still pay it.", self._cmi_get_oid()))

    #=== AUTOMATIC CHECKS ===#

    @api.model
    def _cron_cmi_check_pending(self, limit=50):
        """ Automatic checks (Complete Kit), which read CMI's status of a payment:

        - a payment left pending: the CMI callback failed or never came, or the customer was
          declined and left (CMI then sends nothing). Checked a few times; never confirmed,
          voided or refunded from here.
        - a capture to verify (automatic capture): CMI only captures when it receives the
          answer ACTION=POSTAUTH. A payment CMI only pre-authorized is captured through the API.
        """
        txs = self.search([
            ('provider_code', '=', 'cmi'), ('operation', '!=', 'refund'),
            ('state', 'in', ('draft', 'pending', 'authorized', 'done')),
            ('cmi_next_check', '!=', False), ('cmi_next_check', '<=', fields.Datetime.now()),
        ], limit=limit, order='cmi_next_check')
        for tx in txs:
            try:
                tx._cmi_check_pending()
                self.env.cr.commit()
            except Exception:  # noqa: BLE001 - one payment must not block the others
                self.env.cr.rollback()
                _logger.exception("CMI: automatic check of %s failed.", tx.reference)
                # Try again later (an unexpected error may be temporary), within the usual attempts.
                checks_done = tx.cmi_pending_checks + 1
                delay = cmi_state.pending_check_delay(checks_done)
                tx.write({'cmi_pending_checks': checks_done,
                          'cmi_next_check': fields.Datetime.now() + timedelta(seconds=delay) if delay else False})
                self.env.cr.commit()
        if len(txs) == limit:
            self.env.ref('payment_cmi.cron_check_pending_payments')._trigger()

    def _cmi_check_pending(self):
        self.ensure_one()
        if not self.provider_id._cmi_has_api_configuration():
            self.cmi_next_check = False
            return
        if self._cmi_capture_check_applies():
            self._cmi_check_capture()
            return
        if self.state not in ('draft', 'pending'):
            self.cmi_next_check = False
            return
        checks_done = self.cmi_pending_checks + 1
        last_check = cmi_state.pending_check_delay(checks_done) is None
        try:
            status = self._cmi_query_status()
        except CmiActionError as error:
            _logger.info("CMI: automatic check of %s could not reach CMI: %s", self.reference, error)
            status = None
        if status is not None and cmi_state.pending_check_applies(
                status.get('TRANS_STAT', ''), last_check, status.get('ProcReturnCode', '')):
            result = self._cmi_sync(status)
            # Another site's transaction won't become ours: don't check it again.
            if result['status'] == 'FOREIGN':
                self.cmi_next_check = False
                return
            if self.state not in ('draft', 'pending'):
                return  # recorded: the sync decided what follows (e.g. a capture check)
        delay = cmi_state.pending_check_delay(checks_done)
        self.write({
            'cmi_pending_checks': checks_done,
            'cmi_next_check': fields.Datetime.now() + timedelta(seconds=delay) if delay else False,
        })

    def _cmi_capture_check_applies(self):
        """ Whether the payment waits for its capture to be verified: recorded as captured from the
        answer ACTION=POSTAUTH (automatic capture), which CMI may not have received. """
        return (self.state == 'done'
                and self.cmi_payment_state in (cmi_state.CONFIRMED, cmi_state.PRE_CONFIRMATION_REQUIRED)
                and not self._cmi_capture_verified())

    def _cmi_check_capture(self):
        """ Capture check: read CMI's status, never capture. When CMI did not capture a payment
        Odoo recorded as captured, the merchant is alerted and decides (Confirm, or Void in the
        CMI back office). """
        self.ensure_one()
        try:
            self._cmi_lock()
        except CmiActionError:
            return  # another operation runs on this payment: next run
        checks_done = self.cmi_pending_checks + 1
        delay = cmi_state.pending_check_delay(checks_done)
        result = self._cmi_verify_capture(last_check=delay is None)
        self.write({
            'cmi_pending_checks': checks_done,
            'cmi_next_check': fields.Datetime.now() + timedelta(seconds=delay) if result == 'retry' and delay else False,
        })
        if result == 'not_captured':
            if self.state == 'done':
                self._cmi_set_state(cmi_state.CAPTURE_FAILED)
            label = const.TRANS_STAT_LABELS.get(self.cmi_trans_stat or '') or self.cmi_trans_stat or _("unknown")
            self._cmi_alert(_(
                "CMI did not capture the payment of this order (state at CMI: %s). Do not deliver it before "
                "checking the payment in the CMI back office. If CMI still holds the pre-authorization, "
                "Confirm in the CMI actions captures it.", label))

    def _cmi_verify_capture(self, last_check):
        """ :return: captured | retry | not_captured """
        try:
            status, _history = self._cmi_verify()
        except CmiActionError as error:
            _logger.info("CMI: capture check of %s: %s", self.reference, error)
            return 'retry' if error.code == 'verification_failed' and not last_check else 'not_captured'
        trans_stat = (status.get('TRANS_STAT') or '').strip().upper()
        self.cmi_trans_stat = trans_stat[:8] or False
        if cmi_state.is_captured_trans_stat(trans_stat):
            _logger.info("CMI: capture check of %s: CMI confirms the payment is captured.", self.reference)
            if self.state != 'done' or self.cmi_payment_state != cmi_state.CONFIRMED:
                self._cmi_record_capture(_("Capture check: CMI shows the payment captured (TransId %s).",
                                           status.get('TransId') or _("N/A")))
            else:
                self._cmi_on_capture_verified()
            return 'captured'
        if trans_stat in ('', 'PN', 'NW'):
            return 'not_captured' if last_check else 'retry'
        return 'not_captured'

    #=== AFTER A CAPTURED PAYMENT ===#

    def _cmi_finalize_now(self):
        """ A payment captured from the back office (Confirm, Check CMI, automatic checks): run
        Odoo's post-processing now (order confirmation, accounting payment, the provider's "After a
        Captured Payment" choice) rather than at the next run of Odoo's scheduled action. """
        self.ensure_one()
        if self.is_post_processed:
            return
        try:
            with self.env.cr.savepoint():
                self._finalize_post_processing()
        except Exception:  # noqa: BLE001 - Odoo's scheduled action retries it; the capture is done
            _logger.exception("CMI: post-processing of %s failed; Odoo's scheduled action will retry it.", self.reference)

    def _reconcile_after_done(self):
        """ Override of `payment`: apply the provider's "After a Captured Payment" choice. Sales
        confirms the orders first (see _check_amount_and_confirm_order, where they are invoiced),
        then the accounting payment is created and pays the invoice. """
        after_capture = self.filtered(
            lambda tx: tx.provider_code == 'cmi' and tx.operation != 'refund' and tx.state == 'done'
            and tx.cmi_payment_state == cmi_state.CONFIRMED
            and tx.provider_id.cmi_after_capture in ('invoice', 'deliver'))
        # With Sales' "Automatic Invoice", Odoo invoices (and e-mails) every paid order itself.
        odoo_invoices = str2bool(self.env['ir.config_parameter'].sudo().get_param('sale.automatic_invoice'))
        to_invoice = self.browse() if odoo_invoices else after_capture
        super(PaymentTransaction, self.with_context(cmi_invoice_tx_ids=to_invoice.ids))._reconcile_after_done()
        if to_invoice and not self.env.context.get('skip_sale_auto_invoice_send'):
            to_invoice._send_invoice()
        # The delivery waits until CMI's capture is verified (Complete Kit): see _cmi_on_capture_verified.
        after_capture.filtered(
            lambda tx: tx.provider_id.cmi_after_capture == 'deliver'
            and (tx._cmi_capture_verified() or not tx.provider_id._cmi_has_api_configuration())
        )._cmi_deliver_orders()

    def _check_amount_and_confirm_order(self):
        """ Override of `sale`: invoice the orders of the CMI payments being post-processed, once
        confirmed ("Confirm and invoice"). """
        confirmed_orders = super()._check_amount_and_confirm_order()
        to_invoice = self.filtered(lambda tx: tx.id in (self.env.context.get('cmi_invoice_tx_ids') or ()))
        if to_invoice:
            to_invoice._invoice_sale_orders()
            for order in to_invoice.sale_order_ids.filtered(lambda o: o.state == 'sale' and o.invoice_status == 'to invoice'):
                order.message_post(body=_(
                    "The CMI payment was captured, but this order could not be fully invoiced: create the "
                    "invoice yourself."))
        return confirmed_orders

    def _cmi_deliver_orders(self):
        """ Validate the deliveries of the paid sales orders ("Confirm, invoice and deliver"). A
        delivery that needs a manual step (lot or serial numbers...) is left to the merchant. """
        if not self.env['payment.provider']._cmi_can_deliver():
            return
        for order in self.sale_order_ids.filtered(lambda o: o.state == 'sale'):
            pickings = order.picking_ids.filtered(lambda p: p.state not in ('done', 'cancel'))
            if not pickings:
                continue
            try:
                with self.env.cr.savepoint():
                    validated = order._cmi_validate_pickings()
                order.message_post(body=_(
                    "Delivery %s validated after the CMI payment.", ', '.join(validated.mapped('name'))))
            except Exception as error:  # noqa: BLE001 - reported on the order
                _logger.info("CMI: delivery of %s not validated automatically: %s", order.name, error)
                order.message_post(body=_(
                    "The CMI payment was captured, but the delivery could not be validated automatically (%s). "
                    "Validate it yourself.", error))

    #=== ODOO'S OWN BUTTONS ===#

    def _send_capture_request(self, amount_to_capture=None):
        """ Override of `payment`: Odoo's Capture button confirms the pre-authorization on CMI,
        with the same checks as the CMI actions. """
        if self.provider_code != 'cmi':
            return super()._send_capture_request(amount_to_capture=amount_to_capture)
        self.ensure_one()
        self._ensure_provider_is_not_disabled()
        try:
            self._cmi_confirm()
        except CmiActionError as error:
            raise UserError(str(error)) from None
        return self.env['payment.transaction']

    def _send_void_request(self, amount_to_void=None):
        """ Override of `payment`: Odoo's Void button voids the pre-authorization on CMI. """
        if self.provider_code != 'cmi':
            return super()._send_void_request(amount_to_void=amount_to_void)
        self.ensure_one()
        self._ensure_provider_is_not_disabled()
        try:
            self._cmi_void()
        except CmiActionError as error:
            raise UserError(str(error)) from None
        return self.env['payment.transaction']

    def _send_refund_request(self, amount_to_refund=None):
        """ Override of `payment`: Odoo's Refund button refunds on CMI. The amount is in the
        payment's currency; CMI is sent the matching MAD amount at the rate of the payment. """
        if self.provider_code != 'cmi':
            return super()._send_refund_request(amount_to_refund=amount_to_refund)
        self.ensure_one()
        self._ensure_provider_is_not_disabled()
        try:
            _message, refund_tx = self._cmi_refund(amount_order=amount_to_refund or None)
        except CmiActionError as error:
            raise UserError(str(error)) from None
        return refund_tx

    #=== CMI ACTIONS PANEL ===#

    def _cmi_main_transaction(self):
        """ Of several payment attempts, the one the CMI actions apply to. """
        txs = self.filtered(lambda t: t.provider_code == 'cmi' and t.operation != 'refund')
        for states in (('done',), ('authorized',), ('pending', 'draft'), ('error', 'cancel')):
            found = txs.filtered(lambda t: t.state in states).sorted('id', reverse=True)
            if found:
                return found[0]
        return self.browse()

    def _cmi_panel_values(self):
        """ What the CMI actions column shows for this payment. """
        self.ensure_one()
        provider = self.provider_id
        api_enabled = provider._cmi_has_api_configuration()
        # The user's own rights, also when the panel is computed in sudo mode.
        can_act = api_enabled and self.env['payment.transaction'].with_user(self.env.uid).check_access_rights(
            'write', raise_exception=False)
        cmi_payment_state = self.cmi_payment_state or ''
        balance = self._cmi_refund_balance()
        values = {
            'tx_id': self.id,
            'reference': self.reference,
            'oid': self._cmi_get_oid() if (self.cmi_sent_at or self.cmi_oid or cmi_payment_state) else '',
            'state': self.state,
            'cmi_state': cmi_payment_state,
            'cmi_state_label': self._cmi_state_label(cmi_payment_state) if cmi_payment_state else '',
            'trans_stat_label': const.TRANS_STAT_LABELS.get(self.cmi_trans_stat or '', ''),
            'currency': self.currency_id.name,
            'amount': self.amount,
            'converted': self.currency_id.name != cmi_currency.MAD,
            'balance': balance,
            'can_act': can_act,
            'actions': [],
        }
        if not can_act:
            return values
        actions = values['actions']
        sent = bool(values['oid'])
        if self.state == 'cancel':
            if cmi_payment_state == cmi_state.PRE_CONFIRMATION_REQUIRED:
                actions.append('void')  # approved after the customer cancelled: never captured
        elif self._cmi_needs_capture():
            actions.append('confirm')
            if self.state != 'done':
                actions.append('void')
        elif self.state == 'done' or cmi_state.is_captured_state(cmi_payment_state):
            if balance is None:
                values['refund_unavailable'] = True
            elif balance['remaining'] > 0.001:
                actions.append('refund')
        if sent:
            actions.append('check')
        return values

    def cmi_action(self, action, amount=None, reason=None):
        """ Run a CMI action from the CMI actions panel (RPC).

        :param str action: confirm, void, refund, check or preauth_age.
        :return: dict(ok, message, type) — never raises for a refusal, so the notes it wrote stay.
        """
        self.ensure_one()
        payment_utils.check_rights_on_recordset(self)
        tx = self.sudo()
        try:
            if action == 'confirm':
                message = tx.with_context(payment_backend_action=True)._cmi_confirm()
            elif action == 'void':
                message = tx.with_context(payment_backend_action=True)._cmi_void()
            elif action == 'refund':
                amount = None if amount in (None, False, '') else float(amount)
                message, _refund_tx = tx.with_context(payment_backend_action=True)._cmi_refund(amount_mad=amount, reason=reason)
            elif action == 'check':
                tx._cmi_check_api()
                if not (tx.cmi_sent_at or tx.cmi_oid or tx.cmi_payment_state):
                    raise CmiActionError(_("This payment was never sent to CMI."), 'not_sent')
                result = tx._cmi_sync()
                kind = {'ERROR': 'danger', 'FOREIGN': 'danger', 'DECLINED': 'warning', 'NOT_FOUND': 'warning',
                        'UNKNOWN': 'warning'}.get(result['status'], 'success')
                return {'ok': kind != 'danger', 'type': kind, 'message': result['message'], 'status': result['status']}
            elif action == 'preauth_age':
                return {'ok': True, 'days': tx._cmi_preauth_warning_days(), 'oid': tx._cmi_get_oid()}
            else:
                raise CmiActionError(_("Unknown CMI action."), 'unknown_action')
        except CmiActionError as error:
            return {'ok': False, 'type': 'danger', 'message': str(error), 'code': error.code}
        return {'ok': True, 'type': 'success', 'message': message}

    def action_cmi_check(self):
        """ Check CMI button of the transaction form. """
        self.ensure_one()
        result = self.cmi_action('check')
        return {
            'type': 'ir.actions.client', 'tag': 'display_notification',
            'params': {'title': _("Check CMI"), 'message': result['message'], 'type': result['type'],
                       'sticky': False, 'next': {'type': 'ir.actions.client', 'tag': 'soft_reload'}},
        }
