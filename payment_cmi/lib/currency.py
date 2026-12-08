# Part of the CMI payment provider for Odoo. See LICENSE file for full copyright and licensing details.
"""MAD conversion rules for CMI payments.

CMI always charges in MAD. When a transaction is in another currency, the MAD amount and the
rate used are recorded on the transaction when it is sent to CMI, and refunds are calculated
from those recorded values so they always match what CMI charged.

Rates are "MAD per 1 unit of the order currency" (e.g. 10.8 for EUR), except in the manual
rates table, which holds "units of the currency per 1 MAD" (e.g. 0.0926 EUR), like Odoo's own
currency rates and the WooCommerce module.
"""

import math

from .protocol import round2

MAD = 'MAD'
EPSILON = 0.005  # amounts below this are treated as zero (rounding tolerance)


def parse_rate(raw):
    """A rate typed by the merchant ("0,0926", " 0.0926 "), or 0.0 when not a positive number."""
    text = str(raw if raw is not None else '').strip().replace(',', '.').replace(' ', '')
    try:
        rate = float(text)
    except ValueError:
        return 0.0
    return rate if rate > 0 and math.isfinite(rate) else 0.0


def mad_per_unit_from_manual(units_per_mad):
    """MAD per 1 unit, from a manual rate entered as units of the currency per 1 MAD."""
    entered = parse_rate(units_per_mad)
    return 1.0 / entered if entered > 0 else 0.0


def to_mad(amount, mad_per_unit):
    return round2(amount * mad_per_unit)


def from_mad(amount_mad, mad_per_unit):
    return round2(amount_mad / mad_per_unit) if mad_per_unit > 0 else 0.0


def refund_from_mad(refund_mad, remaining_mad, remaining_order, mad_per_unit):
    """Split a refund entered in MAD into the MAD amount sent to CMI and the order-currency
    amount recorded in Odoo. A refund reaching the remaining MAD balance uses the exact
    remaining amounts on both sides, so no rounding leftover (e.g. 0.01) remains.

    :return: dict(mad, order, full)
    """
    if refund_mad >= remaining_mad - EPSILON:
        return {'mad': round2(remaining_mad), 'order': round2(remaining_order), 'full': True}
    return {
        'mad': round2(refund_mad),
        'order': min(round2(remaining_order), from_mad(refund_mad, mad_per_unit)),
        'full': False,
    }


def refund_from_order_currency(refund_order, remaining_order, remaining_mad, mad_per_unit):
    """Same split for a refund entered in the order currency (Odoo's own Refund button)."""
    if refund_order >= remaining_order - EPSILON:
        return {'mad': round2(remaining_mad), 'order': round2(remaining_order), 'full': True}
    return {
        'mad': min(round2(remaining_mad), to_mad(refund_order, mad_per_unit)),
        'order': round2(refund_order),
        'full': False,
    }
