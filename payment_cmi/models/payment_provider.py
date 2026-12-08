# Part of the CMI payment provider for Odoo. See LICENSE file for full copyright and licensing details.

import logging

import requests

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

from odoo.addons.payment_cmi import const
from odoo.addons.payment_cmi.lib import api as cmi_api
from odoo.addons.payment_cmi.lib import currency as cmi_currency
from odoo.addons.payment_cmi.lib import guard, protocol

_logger = logging.getLogger(__name__)

# (database, provider, currency) already reported as unconvertible: warned once per process.
_UNCONVERTIBLE_WARNED = set()


class PaymentProvider(models.Model):
    _inherit = 'payment.provider'

    code = fields.Selection(selection_add=[('cmi', "CMI")], ondelete={'cmi': 'set default'})

    # ── Gateway connection ────────────────────────────────────────────────
    cmi_merchant_id = fields.Char(
        string="Client ID", required_if_provider='cmi',
        help="Your merchant Client ID provided by CMI (e.g. 600XXXXXX).")
    cmi_merchant_key = fields.Char(
        string="Store Key", required_if_provider='cmi', groups='base.group_system',
        help="The secret hash key set in your CMI Merchant Center. It secures the messages between "
             "your shop and CMI, and must not contain the word \"SKS\".")
    cmi_url_gateway = fields.Char(
        string="Payment Page URL", required_if_provider='cmi', groups='base.group_system',
        help="CMI's hosted payment page, e.g. %s (test) or %s (production)."
             % (const.PAYMENT_PAGE_URL_TEST, const.PAYMENT_PAGE_URL_PROD))

    # ── Payment setup ─────────────────────────────────────────────────────
    cmi_kit_type = fields.Selection(
        string="CMI Kit", default='standard', required=True,
        selection=[('standard', "Standard Kit: hosted payment page only"),
                   ('complete', "Complete Kit: with API management (Confirm, Void, Refund, Check CMI)")],
        help="Standard Kit: customers pay on CMI's page; you confirm, void and refund payments in the "
             "CMI back office.\nComplete Kit: adds a CMI Actions column to the sales orders, to "
             "confirm, void, refund and check payments from Odoo. It requires the API credentials "
             "provided by CMI.")
    cmi_lang = fields.Selection(
        string="Payment Page Language", default='auto', required=True,
        selection=[('auto', "Auto (customer's language)"), ('fr', "French"), ('en', "English"), ('ar', "Arabic")])
    cmi_auto_redirect = fields.Boolean(
        string="Automatic Redirect", default=True,
        help="Enabled: CMI sends the customer back to your shop as soon as the payment is finished.\n"
             "Disabled: the customer stays on CMI's result page and returns to the shop themselves.")
    cmi_oid_prefix = fields.Char(
        string="Order Identifier Prefix", size=20, copy=False,
        default=lambda self: guard.generate_oid_prefix(),
        help="An order paid with CMI gets this prefix in its number, which is its OrderId in the CMI "
             "back office, for example OD7F3A-S00042. The prefix keeps this shop's payments apart from "
             "any other website using the same CMI account: give each website a different prefix. "
             "Letters, digits, \"-\" and \"_\", 20 characters at most. Orders already sent to CMI "
             "keep their number.")
    cmi_oid_example = fields.Char(string="Example", compute='_compute_cmi_oid_example')
    cmi_after_capture = fields.Selection(
        string="After a Captured Payment", selection='_get_cmi_after_capture_selection',
        default='confirm', required=True,
        help="What Odoo does with the sales order once CMI has captured its payment (at once, or "
             "when you confirm a pre-authorization):\n"
             "- Confirm the order: Odoo's usual behaviour.\n"
             "- Confirm and invoice: the invoice is created, posted and marked as paid by the CMI "
             "payment, and sent to the customer if an invoice e-mail template is set in the Sales "
             "settings.\n"
             "- Confirm, invoice and deliver: the delivery is validated too (Inventory app).\n"
             "With the Sales setting \"Automatic Invoice\", Odoo invoices every paid order itself.")

    # ── API management credentials (Complete Kit) ─────────────────────────
    cmi_api_url = fields.Char(
        string="CMI API URL", groups='base.group_system',
        help="The XML API address, e.g. %s (test) or %s (production). It is not the payment page URL."
             % (const.API_URL_TEST, const.API_URL_PROD))
    cmi_api_username = fields.Char(string="API Username", groups='base.group_system')
    cmi_api_password = fields.Char(string="API Password", groups='base.group_system')
    cmi_api_enabled = fields.Boolean(
        string="CMI API actions available", compute='_compute_cmi_api_enabled',
        help="Complete Kit with its API credentials.")

    # ── Currencies ────────────────────────────────────────────────────────
    cmi_rate_ids = fields.One2many(
        string="Manual Exchange Rates", comodel_name='payment.cmi.rate', inverse_name='provider_id',
        help="Optional. CMI always charges in MAD: other currencies are converted with Odoo's own "
             "currency rates, unless you enter a rate here for a currency, which then takes "
             "precedence.")

    cmi_invoice_after_capture = fields.Boolean(
        string="Invoice Captured Payments Only", default=True,
        help="Checked: while a payment is only pre-authorized, its sales order shows \"Nothing to "
             "Invoice\"; it becomes \"To Invoice\" once CMI has captured the payment (Confirm). "
             "Unchecked: Odoo's default, \"To Invoice\" as soon as the order is confirmed, which Odoo does "
             "when the card is pre-authorized.")

    @api.model
    def _get_cmi_after_capture_selection(self):
        selection = [('confirm', _("Confirm the order")), ('invoice', _("Confirm and invoice"))]
        if self._cmi_can_deliver():
            selection.append(('deliver', _("Confirm, invoice and deliver")))
        return selection

    @api.model
    def _cmi_can_deliver(self):
        """ Whether sales orders have deliveries (Inventory installed with Sales). """
        return 'picking_ids' in self.env['sale.order']._fields

    #=== COMPUTE METHODS ===#

    def _compute_feature_support_fields(self):
        """ Override of `payment` to enable manual capture and partial refunds. """
        super()._compute_feature_support_fields()
        self.filtered(lambda p: p.code == 'cmi').update({
            'support_manual_capture': 'full_only',
            'support_refund': 'partial',
        })

    @api.depends('cmi_oid_prefix')
    def _compute_cmi_oid_example(self):
        for provider in self:
            provider.cmi_oid_example = guard.apply_oid_prefix(provider.cmi_oid_prefix, 'S00042')

    @api.depends('code', 'cmi_kit_type')
    def _compute_cmi_api_enabled(self):
        for provider in self:
            provider.cmi_api_enabled = provider._cmi_has_api_configuration()

    #=== CONSTRAINT METHODS ===#

    @api.constrains('capture_manually')
    def _check_manual_capture_supported_by_payment_methods(self):
        """ Override of `payment`: Odoo 19 refuses manual capture while card brands (Visa,
        Mastercard, Maestro) are enabled, although a brand follows its Card method, which supports
        it. Odoo 20 leaves brands out of this check: so does CMI here. """
        for provider in self:
            if provider.code != 'cmi':
                super(PaymentProvider, provider)._check_manual_capture_supported_by_payment_methods()
                continue
            incompatible = provider.capture_manually and provider.payment_method_ids.filtered(
                lambda method: method.active and not method.primary_payment_method_id
                and method.support_manual_capture == 'none')
            if incompatible:
                raise ValidationError(_(
                    "The following payment methods must be disabled in order to enable manual"
                    " capture: %s", ", ".join(incompatible.mapped('name'))))

    @api.constrains('cmi_merchant_key')
    def _check_cmi_store_key(self):
        for provider in self.sudo().filtered(lambda p: p.code == 'cmi'):
            if not protocol.is_valid_store_key(provider.cmi_merchant_key):
                raise ValidationError(_(
                    "CMI: the Store Key must not contain the word \"SKS\". Ask CMI for a new Store Key."))

    @api.constrains('cmi_kit_type', 'cmi_api_url', 'cmi_api_username', 'cmi_api_password', 'state')
    def _check_cmi_kit_credentials(self):
        for provider in self.sudo().filtered(lambda p: p.code == 'cmi' and p.state != 'disabled'):
            if provider.cmi_kit_type == 'complete' and not provider._cmi_has_api_credentials():
                raise ValidationError(_(
                    "CMI: the Complete Kit requires the API credentials provided by CMI (API URL, "
                    "username and password). Enter them, or choose the Standard Kit."))

    @api.constrains('cmi_url_gateway', 'cmi_api_url', 'state')
    def _check_cmi_https(self):
        """ In production the payment page and the API carry the signed payment form and the API
        credentials: HTTPS only. Test Mode also accepts http (local test benches). """
        for provider in self.sudo().filtered(lambda p: p.code == 'cmi' and p.state == 'enabled'):
            for url, label in ((provider.cmi_url_gateway, _("Payment Page URL")), (provider.cmi_api_url, _("CMI API URL"))):
                if url and not url.strip().lower().startswith('https://'):
                    raise ValidationError(_(
                        "CMI: the %(field)s must start with https:// when the provider is enabled (%(url)s).",
                        field=label, url=url))

    #=== CRUD METHODS ===#

    @api.model_create_multi
    def create(self, values_list):
        for values in values_list:
            self._cmi_clean_values(values)
        return super().create(values_list)

    def write(self, values):
        self._cmi_clean_values(values)
        result = super().write(values)
        if 'cmi_invoice_after_capture' in values:
            self._cmi_recompute_awaiting_orders()
        return result

    def _cmi_recompute_awaiting_orders(self):
        """ "Invoice Captured Payments Only" changed: only the orders of pre-authorized payments
        of these providers can change their invoice status (not every order ever paid). """
        orders = self.env['payment.transaction'].sudo().search([
            ('provider_id', 'in', self.ids), ('state', '=', 'authorized'), ('operation', '!=', 'refund'),
        ]).sale_order_ids
        if orders:
            self.env.add_to_compute(self.env['sale.order']._fields['invoice_status'], orders)

    @api.model
    def _cmi_clean_values(self, values):
        if 'cmi_oid_prefix' in values:
            values['cmi_oid_prefix'] = guard.sanitize_oid_prefix(values['cmi_oid_prefix'] or '')
        for name in ('cmi_merchant_id', 'cmi_merchant_key', 'cmi_url_gateway', 'cmi_api_url', 'cmi_api_username'):
            if isinstance(values.get(name), str):
                values[name] = values[name].strip()

    #=== ONCHANGE METHODS ===#

    @api.onchange('cmi_oid_prefix')
    def _onchange_cmi_oid_prefix(self):
        clean = guard.sanitize_oid_prefix(self.cmi_oid_prefix or '')
        if clean != (self.cmi_oid_prefix or ''):
            self.cmi_oid_prefix = clean

    @api.onchange('state')
    def _onchange_cmi_state_urls(self):
        """ Suggest CMI's URLs for the chosen environment when they are still empty. """
        if self.code != 'cmi':
            return
        test = self.state == 'test'
        if not self.cmi_url_gateway:
            self.cmi_url_gateway = const.PAYMENT_PAGE_URL_TEST if test else const.PAYMENT_PAGE_URL_PROD
        if not self.cmi_api_url and self.cmi_kit_type == 'complete':
            self.cmi_api_url = const.API_URL_TEST if test else const.API_URL_PROD

    #=== BUSINESS METHODS ===#

    def _get_default_payment_method_codes(self):
        """ Override of `payment` to return the default payment method codes. """
        default_codes = super()._get_default_payment_method_codes()
        if self.code != 'cmi':
            return default_codes
        return const.DEFAULT_PAYMENT_METHOD_CODES

    @api.model
    def _get_compatible_providers(self, *args, currency_id=None, **kwargs):
        """ Override of `payment` to hide CMI for a currency that can't be converted to MAD,
        rather than offering a payment that would be refused. """
        providers = super()._get_compatible_providers(*args, currency_id=currency_id, **kwargs)
        currency = self.env['res.currency'].browse(currency_id).exists()
        if not currency or currency.name == cmi_currency.MAD:
            return providers
        unconvertible = providers.filtered(
            lambda p: p.code == 'cmi' and not p._cmi_mad_rate(currency, p.company_id or self.env.company)
        )
        for provider in unconvertible:
            key = (self.env.cr.dbname, provider.id, currency.id)
            log = _logger.debug if key in _UNCONVERTIBLE_WARNED else _logger.warning
            _UNCONVERTIBLE_WARNED.add(key)
            log("CMI provider %s hidden: no exchange rate from %s to MAD (add MAD and its rate in "
                "Accounting > Currencies, or a manual rate in the CMI settings).", provider.id, currency.name)
        return providers - unconvertible

    def _cmi_has_api_credentials(self):
        self.ensure_one()
        provider = self.sudo()
        return bool(provider.cmi_api_url and provider.cmi_api_username and provider.cmi_api_password)

    def _cmi_has_api_configuration(self):
        """ Whether the CMI API can be used: Complete Kit with its credentials. Everything that
        calls the API (actions, Check CMI, automatic checks) follows this, so a Standard Kit shop
        never calls it. """
        self.ensure_one()
        return self.code == 'cmi' and self.cmi_kit_type == 'complete' and self._cmi_has_api_credentials()

    @api.model
    def _cmi_any_api_enabled(self):
        """ Whether one CMI provider of the user's companies offers the API actions. """
        providers = self.sudo().search([('code', '=', 'cmi'), ('state', '!=', 'disabled'), ('cmi_kit_type', '=', 'complete')])
        return any(p._cmi_has_api_configuration() for p in providers)

    def _cmi_lang(self, partner_lang):
        self.ensure_one()
        if self.cmi_lang in ('fr', 'en', 'ar'):
            return self.cmi_lang
        lang = (partner_lang or self.env.lang or 'en').lower()
        return 'ar' if lang.startswith('ar') else 'fr' if lang.startswith('fr') else 'en'

    def _cmi_mad_rate(self, currency, company, date=None):
        """ MAD per 1 unit of `currency`, or 0.0 when no valid rate is known.

        A manual rate of the provider takes precedence; otherwise Odoo's own rates are used, and
        both MAD and the currency must have a rate (Odoo counts a currency without any rate as
        worth 1, which would charge a wrong amount).
        """
        self.ensure_one()
        if currency.name == cmi_currency.MAD:
            return 1.0
        manual = self.cmi_rate_ids.filtered(lambda r: r.currency_id == currency)[:1]
        if manual:
            return cmi_currency.mad_per_unit_from_manual(manual.rate)
        mad = self.env.ref('base.MAD', raise_if_not_found=False)
        if not mad:
            return 0.0
        company = company or self.env.company
        date = date or fields.Date.context_today(self)
        Rate = self.env['res.currency.rate'].sudo()
        for cur in (currency, mad):
            if cur == company.currency_id:
                continue
            if not Rate.search_count([
                ('currency_id', '=', cur.id), ('name', '<=', date),
                ('company_id', 'in', [company.root_id.id, company.id, False]),
            ], limit=1):
                return 0.0
        rate = currency._get_conversion_rate(currency, mad, company, date)
        return rate if rate and rate > 0 else 0.0

    def _cmi_api_request(self, request_type, oid, total=None):
        """ Send a request to CMI's XML API and return the parsed answer.

        :param str request_type: PostAuth, Void, Credit, ORDERSTATUS or ORDERHISTORY.
        :param str oid: the CMI OrderId.
        :param str total: the MAD amount ("150.00"), for a partial PostAuth or a Credit.
        :return: the answer, as a flat dict (see lib.api.parse_response).
        :raise CmiApiError: the API is not configured, can't be reached or answered unreadably.
        """
        self.ensure_one()
        if not self._cmi_has_api_configuration():
            raise cmi_api.CmiApiError(_(
                "The CMI API is not configured: choose the Complete Kit and enter the API URL, username "
                "and password in the CMI settings."))
        provider = self.sudo()
        xml = protocol.xml_request(
            request_type, provider.cmi_api_username, provider.cmi_api_password, provider.cmi_merchant_id,
            oid, total, protocol.MAD_ISO_NUMBER)
        if xml is None:
            raise cmi_api.CmiApiError(_("Unknown CMI API request type."))
        url = provider.cmi_api_url.strip()
        _logger.info("CMI API request %s for OrderId %s -> %s", request_type, oid, url)
        try:
            # No redirects: one could send the request, with the API credentials, to another address.
            response = requests.post(url, data=xml.encode('utf-8'), timeout=const.API_TIMEOUT, allow_redirects=False, headers={
                'Content-Type': 'text/xml; charset=UTF-8',
                'Accept': 'text/xml, application/xml, */*',
            })
        except requests.exceptions.RequestException as error:
            _logger.warning("CMI API request %s for OrderId %s failed: %s", request_type, oid, error)
            raise cmi_api.CmiApiError(_("CMI's API could not be reached: %s", error)) from None
        body = cmi_api.decode_body(response.content, response.headers.get('Content-Type', ''))
        # The raw answer can hold the masked card number: DEBUG only.
        _logger.debug("CMI API answer HTTP %s for OrderId %s: %s", response.status_code, oid, body[:500])
        if not 200 <= response.status_code < 300:
            _logger.warning("CMI API answer HTTP %s for OrderId %s", response.status_code, oid)
            raise cmi_api.CmiApiError(_("CMI's API returned HTTP error %s.", response.status_code))
        parsed = cmi_api.parse_response(body)
        _logger.info("CMI API answer for %s %s: Response=%s ProcReturnCode=%s TRANS_STAT=%s ErrMsg=%s",
                     request_type, oid, parsed.get('Response', ''), parsed.get('ProcReturnCode', ''),
                     parsed.get('TRANS_STAT', ''), parsed.get('ErrMsg', ''))
        return parsed

    #=== MIGRATION ===#

    @api.model
    def _cmi_migrate_settings(self):
        """ Bring CMI providers created by earlier versions of the module up to date. Run on every
        install and update (data file), and only changes what still needs it. """
        cr = self.env.cr
        cr.execute("""SELECT 1 FROM information_schema.columns
                      WHERE table_name = 'payment_provider' AND column_name = 'cmi_tx_confirmation'""")
        if cr.fetchone():
            # 1.x had "Automatic confirmation mode" (checked = capture at once).
            cr.execute("""UPDATE payment_provider SET capture_manually = NOT COALESCE(cmi_tx_confirmation, TRUE)
                          WHERE code = 'cmi'""")
            cr.execute("ALTER TABLE payment_provider DROP COLUMN cmi_tx_confirmation")
            self.invalidate_model(['capture_manually'])
        card_methods = self.env['payment.method'].with_context(active_test=False).search(
            [('code', 'in', const.DEFAULT_PAYMENT_METHOD_CODES)])
        for provider in self.with_context(active_test=False).search([('code', '=', 'cmi')]):
            values = {}
            if not provider.cmi_oid_prefix:
                values['cmi_oid_prefix'] = guard.generate_oid_prefix()
            # 1.x listed unrelated methods (PIX, PSE, bank transfer...): CMI takes cards only.
            if provider.payment_method_ids - card_methods or not provider.payment_method_ids:
                values['payment_method_ids'] = [fields.Command.set(card_methods.ids)]
            if values:
                provider.write(values)
        # Orders of payments pre-authorized before this version were "To Invoice": wait for the capture.
        if 'cmi_payment_state' in self.env['payment.transaction']._fields:
            orders = self.env['sale.order'].sudo().search([('transaction_ids', 'any', [
                ('provider_code', '=', 'cmi'), ('state', '=', 'authorized')])])
            if orders:
                self.env.add_to_compute(self.env['sale.order']._fields['invoice_status'], orders)
                orders.flush_recordset(['invoice_status'])
