# Part of the CMI payment provider for Odoo. See LICENSE file for full copyright and licensing details.

# Payment methods activated with the provider. CMI's page accepts the cards of the Moroccan
# banks (CMI network), Visa, Mastercard and Maestro.
DEFAULT_PAYMENT_METHOD_CODES = ['card', 'visa', 'mastercard', 'maestro']

PAYMENT_PAGE_URL_TEST = 'https://testpayment.cmi.co.ma/fim/est3Dgate'
PAYMENT_PAGE_URL_PROD = 'https://payment.cmi.co.ma/fim/est3Dgate'
API_URL_TEST = 'https://testpayment.cmi.co.ma/fim/api'
API_URL_PROD = 'https://payment.cmi.co.ma/fim/api'

# Seconds allowed for a CMI API answer.
API_TIMEOUT = 45

# Route names, kept from the previous versions so payments started before an update still
# come back to the shop.
CALLBACK_ROUTE = '/payment/cmi/callback'
CALLBACK_ROUTE_LEGACY = '/payment/cmi/webhook'
RETURN_ROUTE = '/payment/cmi/return'
RETURN_ROUTE_LEGACY = '/payment/cmi/error'
CANCEL_ROUTE = '/payment/cmi/cancel'

# Values of a CMI callback kept on the transaction (no card data).
KEPT_CALLBACK_FIELDS = ('Response', 'ProcReturnCode', 'ErrMsg', 'ReturnOid', 'TransId', 'HostRefNum',
                        'AuthCode', 'acqStan', 'mdStatus', 'txstatus', 'paymentType', 'MaskedPan',
                        'EXTRA.CARDBRAND', 'EXTRA.TRXDATE')

# CMI's transaction statuses, as the merchant sees them.
TRANS_STAT_LABELS = {
    'A': "Pre-authorized",
    'C': "Captured",
    'S': "Settled",
    'V': "Voided",
    'D': "Declined",
    'PN': "Pending bank confirmation",
    'NW': "In progress",
    'R': "Reversal required",
}
