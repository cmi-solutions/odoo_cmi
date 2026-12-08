# Part of the CMI payment provider for Odoo. See LICENSE file for full copyright and licensing details.

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class PaymentCmiRate(models.Model):
    _name = 'payment.cmi.rate'
    _description = "CMI Manual Exchange Rate"
    _order = 'currency_id'

    provider_id = fields.Many2one('payment.provider', required=True, ondelete='cascade', index=True)
    currency_id = fields.Many2one(
        'res.currency', string="Currency", required=True,
        context={'active_test': False}, domain=[('name', '!=', 'MAD')])
    rate = fields.Float(
        string="Value of 1 MAD", digits=(12, 6), required=True,
        help="How much of the currency 1 MAD is worth. Example: if 1 MAD = 0.0926 EUR, enter 0.0926; "
             "a 100 EUR order is then charged 1,079.91 MAD. Entering the rate the wrong way round "
             "(e.g. 10.8) would charge far too little: check the amount on CMI's page during your test.")
    mad_per_unit = fields.Float(string="MAD per unit", digits=(12, 4), compute='_compute_mad_per_unit')

    _provider_currency_uniq = models.Constraint(
        'unique(provider_id, currency_id)',
        "Only one CMI rate per currency.",
    )

    @api.depends('rate')
    def _compute_mad_per_unit(self):
        for line in self:
            line.mad_per_unit = 1 / line.rate if line.rate > 0 else 0.0

    @api.constrains('rate')
    def _check_rate(self):
        for line in self:
            if line.rate <= 0:
                raise ValidationError(_("The CMI exchange rate for %s must be a positive number.", line.currency_id.name))
