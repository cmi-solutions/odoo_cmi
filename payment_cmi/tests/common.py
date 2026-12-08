# Part of the CMI payment provider for Odoo. See LICENSE file for full copyright and licensing details.

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from zoneinfo import ZoneInfo

from odoo.addons.payment.tests.common import PaymentCommon
from odoo.addons.payment_cmi.lib import api as cmi_api
from odoo.addons.payment_cmi.lib import protocol

STORE_KEY = 'TEST_store_key_2026'


class FakeCmi:
    """ CMI's XML API in memory: the operations of each OrderId, answered in CMI's XML format
    and read back with the module's own parser. """

    def __init__(self):
        self.orders = {}
        self.log = []
        self.counter = 0

    def new_id(self, prefix):
        self.counter += 1
        return '%s%06d' % (prefix, self.counter)

    @staticmethod
    def now(days_ago=0):
        moment = datetime.now(timezone.utc) - timedelta(days=days_ago)
        return moment.astimezone(ZoneInfo('Africa/Casablanca')).strftime('%Y-%m-%d %H:%M:%S') + '.000'

    def add(self, oid, kind='S', stat='A', amount=0, capture=0, transid=None, days_ago=0):
        op = {'type': kind, 'stat': stat, 'amount': amount, 'capture': capture, 'date': self.now(days_ago),
              'transid': transid or self.new_id('T'), 'hostref': '123456789012', 'auth': '123456'}
        self.orders.setdefault(oid, []).append(op)
        return op

    def payment(self, oid):
        return next((op for op in reversed(self.orders.get(oid, [])) if op['type'] == 'S'), None)

    @staticmethod
    def xml(fields, extra=None, history=()):
        body = ''.join('<%s>%s</%s>' % (k, protocol.escape_xml(str(v)), k) for k, v in fields.items())
        if extra or history:
            body += '<Extra>' + ''.join('<%s>%s</%s>' % (k, protocol.escape_xml(str(v)), k) for k, v in (extra or {}).items())
            body += ''.join('<TRX%d>%s</TRX%d>' % (i + 1, line, i + 1) for i, line in enumerate(history)) + '</Extra>'
        return '<?xml version="1.0" encoding="ISO-8859-9"?><CC5Response>%s</CC5Response>' % body

    def answer(self, request_type, oid, total=None):
        self.log.append((request_type, oid, total))
        ops = self.orders.get(oid, [])
        if request_type == 'ORDERSTATUS':
            last = None
            for op in ops:
                if op['stat'] != 'D' or last is None or last['stat'] == 'D':
                    last = op
            if last is None:
                return self.xml({'ErrMsg': 'No record found for ' + oid, 'ProcReturnCode': '99', 'Response': 'Declined'})
            return self.xml(
                {'ErrMsg': 'Record(s) found', 'ProcReturnCode': '05' if last['stat'] == 'D' else '00', 'Response': 'Approved',
                 'OrderId': oid, 'TransId': last['transid']},
                {'AUTH_CODE': last['auth'], 'HOST_REF_NUM': last['hostref'], 'AUTH_DTTM': last['date'], 'TRANS_ID': last['transid'],
                 'CHARGE_TYPE_CD': last['type'], 'TRANS_STAT': last['stat'], 'ORIG_TRANS_AMT': last['amount'], 'CAPTURE_AMT': last['capture']})
        if request_type == 'ORDERHISTORY':
            lines = ['%s %s %s %s %s %s %s %s 00 %s' % (op['type'], op['stat'], op['amount'], op['capture'], op['date'], op['date'],
                                                        op['hostref'], op['auth'] or '1', op['transid']) for op in ops]
            return self.xml({'ErrMsg': '', 'ProcReturnCode': '00', 'Response': 'Approved', 'OrderId': oid}, {'TRXCOUNT': len(lines)}, lines)
        payment = self.payment(oid)
        declined = self.xml({'Response': 'Declined', 'ProcReturnCode': '99', 'ErrMsg': 'Refused'})
        trans_id = self.new_id('X')
        if payment is None:
            return declined
        if request_type == 'PostAuth':
            if payment['stat'] != 'A':
                return declined
            payment.update(stat='C', capture=payment['amount'], transid=trans_id)
        elif request_type == 'Void':
            if payment['stat'] != 'A':
                return declined
            payment.update(stat='V', transid=trans_id)
        elif request_type == 'Credit':
            amount = round(float(total) * 100)
            refunded = sum(op['capture'] for op in ops if op['type'] == 'C')
            if payment['stat'] not in ('C', 'S') or refunded + amount > payment['capture']:
                return declined
            self.add(oid, 'C', 'C', amount, amount, transid=trans_id)
        return self.xml({'Response': 'Approved', 'ProcReturnCode': '00', 'ErrMsg': '', 'OrderId': oid, 'TransId': trans_id})


class CmiCommon(PaymentCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.currency_mad = cls._enable_currency('MAD')
        cls.cmi = cls._prepare_provider('cmi', update_values={
            'cmi_merchant_id': '600000001',
            'cmi_merchant_key': STORE_KEY,
            'cmi_url_gateway': 'https://testpayment.cmi.co.ma/fim/est3Dgate',
            'cmi_kit_type': 'complete',
            'cmi_api_url': 'https://testpayment.cmi.co.ma/fim/api',
            'cmi_api_username': 'apiuser',
            'cmi_api_password': 'apipass',
            'cmi_oid_prefix': 'TST-',
            'capture_manually': True,
        })
        cls.provider = cls.cmi
        cls.currency = cls.currency_mad
        cls.amount = 150.0
        cls.payment_method_id = cls.env.ref('payment_cmi.payment_method_card').id
        cls.partner.write({'name': 'Mohamed Alami', 'email': 'client@example.com', 'phone': '+212 6 12 34 56 78'})

    def setUp(self):
        super().setUp()
        # Odoo 20 refuses writes on payment transactions unless they can be rolled back: the
        # module's entry points (CMI's routes, the actions, the scheduled checks) state it, and
        # these tests call the module's methods directly, as those entry points do.
        self.env = self.env(context=dict(self.env.context, payment_safe_write=True))
        self.fake = FakeCmi()
        self.startPatcher(patch(
            'odoo.addons.payment_cmi.models.payment_provider.PaymentProvider._cmi_api_request',
            lambda provider, request_type, oid, total=None: cmi_api.parse_response(self.fake.answer(request_type, oid, total)),
        ))

    def _create_sent_transaction(self, **values):
        """ A transaction whose payment form was sent to CMI. """
        tx = self._create_transaction('redirect', **values)
        self.rendering = tx._get_specific_rendering_values(None)
        self.fields = dict(self.rendering['cmi_fields'])
        return tx

    def _callback_data(self, tx, approved=True, **overrides):
        """ CMI's signed answer for the payment form of `tx`. """
        data = {k: v for k, v in self.fields.items() if k != 'hash'}
        data.update({
            'Response': 'Approved' if approved else 'Declined',
            'ProcReturnCode': '00' if approved else '05',
            'ErrMsg': '' if approved else 'Not sufficient funds',
            'TransId': 'T%s' % tx.id, 'AuthCode': '123456' if approved else '', 'HostRefNum': '123456789012',
            'ReturnOid': self.fields['oid'], 'MaskedPan': '411111***1111',
        })
        data.update(overrides)
        data['HASH'] = protocol.callback_hash(data, STORE_KEY)
        return data

    def _browser_return(self, data):
        """ The customer's browser brings CMI's signed result back to the shop. """
        tx = self.env['payment.transaction']._cmi_tx_from_message(data)
        tx._cmi_process_message(data, is_server_callback=False)
        return tx

    def _preauthorize(self, tx):
        """ The customer paid: CMI holds a pre-authorization and Odoo received the callback. """
        self.fake.add(tx.cmi_oid, 'S', 'A', round(tx.cmi_amount_mad * 100), transid='T%s' % tx.id)
        tx._cmi_process_message(self._callback_data(tx), is_server_callback=True)

    @contextmanager
    def _no_api_call(self):
        before = len(self.fake.log)
        yield
        self.assertEqual(self.fake.log[before:], [], "No request should reach CMI.")
