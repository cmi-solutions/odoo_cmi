"""Unit tests of payment_cmi/lib, the module's CMI rules (no Odoo needed).

Run from the repository root:  python -I tests/unit/test_lib.py

Known answers come from CMI's reference PHP scripts (fixtures/php_parity.json, computed with
PHP 8.3 for the cmi-python SDK) and from the WooCommerce CMI module 2.0.0 test suite.
"""

import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, 'payment_cmi'))

from lib import api, currency, guard, protocol, state  # noqa: E402

with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'fixtures', 'php_parity.json'), encoding='utf-8') as f:
    PARITY = json.load(f)


class TestSignatures(unittest.TestCase):

    def test_request_hash_matches_php(self):
        # The fields CMI's PHP sample (2.SendData.php) posted with every request. The accents
        # case needs the cleaning done when building the form, tested in TestCleanedValues.
        added = {'clientId': '600200127', 'trantype': 'PreAuth', 'storetype': '3d_pay_hosting', 'hashAlgorithm': 'ver3',
                 'encoding': 'UTF-8', 'callbackUrl': 'https://shop.example.ma/callback', 'AutoRedirect': 'false'}
        for case in PARITY['request_cases']:
            if case['name'] == 'accents and symbols in billing fields':
                continue
            with self.subTest(case['name']):
                self.assertEqual(protocol.request_hash(dict(case['request'], **added), PARITY['store_key']), case['phpHash'])

    def test_callback_hash_matches_php(self):
        for case in PARITY['callback_cases']:
            with self.subTest(case['name']):
                self.assertTrue(protocol.is_valid_callback(case['fields'], PARITY['store_key']))

    def test_tampered_callback_is_refused(self):
        fields = dict(PARITY['callback_cases'][0]['fields'], amount='1.00')
        self.assertFalse(protocol.is_valid_callback(fields, PARITY['store_key']))
        self.assertFalse(protocol.is_valid_callback(PARITY['callback_cases'][0]['fields'], 'other-key'))
        self.assertFalse(protocol.is_valid_callback({'oid': 'x'}, PARITY['store_key']))
        self.assertFalse(protocol.is_valid_callback(PARITY['callback_cases'][0]['fields'], ''))

    def test_known_callback_answer_of_the_woocommerce_module(self):
        # (The WooCommerce module also HTML-decodes request values before signing them; CMI's
        # 2.SendData.php doesn't, and this module follows CMI: see the PHP vectors above.)
        key = 'Key|With\\Pipe'
        request = {
            'clientid': '600000000', 'amount': '1250.00', 'oid': 'WC69DF-31',
            'okUrl': 'https://shop.ma/?wc-api=WC_Gateway_cmi_return', 'BillToName': 'Said El Idrissi',
            'BillToStreet1': ' 15 rue | Ibn &amp;amp; Battouta ', 'currency': '504', 'rnd': 'abc123',
            'id10': 'x', 'id2': 'y', 'encoding': 'UTF-8', 'hash': 'old', 'description': 'C:\\path',
        }
        callback = dict(request, Response='Approved', ProcReturnCode='00', ErrMsg='Line\n', HASH='zzz',
                        **{'EXTRA.TRXDATE': '20261105 10:00:00', 'Note': 'l&#039;ordre &eacute;t&eacute;'})
        self.assertEqual(protocol.callback_hash(callback, key),
                         'M+xLM+4LHpELGHl7FMclfOibjhOf3vK4WRGa4VOkK1UqEhi/eqPlIVm9Nt2mQd65IGBsgAK4WP2mse2u44+iyA==')

    def test_store_key_rule(self):
        self.assertTrue(protocol.is_valid_store_key('Ab12!xyZ_key'))
        self.assertFalse(protocol.is_valid_store_key('MySKSkey123'))
        self.assertFalse(protocol.is_valid_store_key('abcsks9'))
        self.assertTrue(protocol.is_valid_store_key('S-K-S'))


class TestCleanedValues(unittest.TestCase):

    def test_without_accents(self):
        for raw, expected in PARITY['accent_cases'].items():
            with self.subTest(raw):
                self.assertEqual(protocol.without_accents(raw), ' '.join(expected.split()))
        self.assertEqual(protocol.without_accents('José Martín'), 'Jose Martin')
        self.assertEqual(protocol.without_accents('Æsir Ølaf'), 'AEsir Olaf')
        self.assertEqual(protocol.without_accents('محمد العلوي'), '')

    def test_latin_name(self):
        self.assertTrue(protocol.has_latin_name('Mohamed Alami'))
        self.assertFalse(protocol.has_latin_name('محمد العلوي'))
        self.assertFalse(protocol.has_latin_name(' - _ '))

    def test_phone_and_text(self):
        self.assertEqual(protocol.clean_phone(' +212 6-12.34.56 78 '), '+212 6123456 78')
        self.assertEqual(protocol.clean_text('<b>"Tom"</b>'), 'bTom/b')
        self.assertEqual(protocol.clean_text('my document x'), 'my document.x')
        self.assertEqual(protocol.clean_text('document.x'), 'document.x')

    def test_oid(self):
        self.assertEqual(protocol.sanitize_oid('CMD / 2026 # 0001!'), 'CMD20260001')
        self.assertEqual(protocol.sanitize_oid('COMMANDE-ÉTÉ-2026'), 'COMMANDE-ETE-2026')
        self.assertEqual(len(protocol.sanitize_oid('A' * 100)), 64)
        self.assertEqual(guard.apply_oid_prefix('OD7F3A-', 'S00012'), 'OD7F3A-S00012')
        self.assertEqual(guard.sanitize_oid_prefix('My Shop/1!'), 'MyShop1')
        self.assertEqual(len(guard.apply_oid_prefix('P' * 30, 'X' * 100)), 64)
        self.assertRegex(guard.generate_oid_prefix(), r'^OD[0-9A-F]{4}-$')

    def test_amounts(self):
        self.assertEqual(protocol.format_amount(2.675), '2.68')  # PHP rounding, not banker's
        self.assertEqual(protocol.format_amount(1250), '1250.00')
        self.assertTrue(protocol.amount_matches(100.0, 100.004))
        self.assertFalse(protocol.amount_matches(99.0, 100.0))

    def test_approval(self):
        self.assertTrue(protocol.is_approved({'ProcReturnCode': '00', 'Response': 'Approved'}))
        self.assertTrue(protocol.is_approved({'ProcReturnCode': '00'}))
        self.assertFalse(protocol.is_approved({'ProcReturnCode': '00', 'Response': 'Declined'}))
        self.assertFalse(protocol.is_approved({'ProcReturnCode': '00', 'Response': 'Error'}))
        self.assertFalse(protocol.is_approved({'ProcReturnCode': '05', 'Response': 'Approved'}))
        self.assertFalse(protocol.is_approved({}))
        self.assertEqual(guard.to_minor_units(1082.89), 108289)

    def test_log_safe(self):
        self.assertEqual(protocol.log_safe('OD20-S00042'), 'OD20-S00042')
        self.assertEqual(protocol.log_safe('X\n2026-12-08 INFO forged\r\x1b'), 'X?2026-12-08 INFO forged??')
        self.assertEqual(protocol.log_safe('A' * 70), 'A' * 64 + '...')
        self.assertEqual(protocol.log_safe(None), '')


class TestXml(unittest.TestCase):

    def test_requests(self):
        xml = protocol.xml_request('PostAuth', 'u<', 'p&', '600', 'OD-1', '50.00')
        self.assertIn('<Name>u&lt;</Name><Password>p&amp;</Password>', xml)
        self.assertIn('<Type>PostAuth</Type><OrderId>OD-1</OrderId><Total>50.00</Total>', xml)
        self.assertNotIn('<Total>', protocol.xml_request('PostAuth', 'u', 'p', '600', 'OD-1'))
        credit = protocol.xml_request('Credit', 'u', 'p', '600', 'OD-1', '150.00', '504')
        self.assertIn('<Total>150.00</Total><Currency>504</Currency>', credit)
        self.assertIn('<Extra><ORDERSTATUS>QUERY</ORDERSTATUS></Extra>',
                      protocol.xml_request('ORDERSTATUS', 'u', 'p', '600', 'OD-1'))
        self.assertIsNone(protocol.xml_request('Nope', 'u', 'p', '600', 'OD-1'))

    def test_parse_status(self):
        body = ('<?xml version="1.0" encoding="ISO-8859-9"?><CC5Response><ErrMsg>Record(s) found</ErrMsg>'
                '<ProcReturnCode>00</ProcReturnCode><Response>Approved</Response><OrderId>OD-1</OrderId>'
                '<Extra><AUTH_CODE>073085</AUTH_CODE><TRANS_ID>16056Q6HA17676</TRANS_ID><TRANS_STAT>C</TRANS_STAT>'
                '<CHARGE_TYPE_CD>S</CHARGE_TYPE_CD><CAPTURE_AMT>9196</CAPTURE_AMT>'
                '<PAN>4000 00** **** 0010</PAN></Extra></CC5Response>')
        result = api.parse_response(body)
        self.assertEqual(result['TRANS_STAT'], 'C')
        self.assertEqual(result['AuthCode'], '073085')
        self.assertEqual(result['TransId'], '16056Q6HA17676')
        self.assertEqual(result['PAN'], '4000 00** **** 0010')
        self.assertEqual(result['HISTORY'], [])

    def test_parse_history_and_status_text(self):
        body = ('<CC5Response><Response>Approved</Response><ProcReturnCode>00</ProcReturnCode><Extra>'
                '<TRX2>C\tC\t3000\t3000\t2017-05-20 14:20:15.118</TRX2>'
                '<TRX1>S C 10000 10000 2017-05-20 14:18:00.427</TRX1>'
                '<ORDERSTATUS>ORD_ID:x\tCHARGE_TYPE_CD:S\tTRANS_STAT:A\tAUTH_DTTM:2017-05-20 14:18:00.427</ORDERSTATUS>'
                '</Extra></CC5Response>')
        result = api.parse_response(body)
        self.assertEqual(result['HISTORY'][0], 'S C 10000 10000 2017-05-20 14:18:00.427')
        self.assertEqual(result['HISTORY'][1], 'C C 3000 3000 2017-05-20 14:20:15.118')
        self.assertEqual(result['TRANS_STAT'], 'A')
        self.assertEqual(result['AUTH_DTTM'], '2017-05-20 14:18:00.427')

    def test_refused_answers(self):
        for body in ('', '<html><body>est3Dgate</body></html>',
                     '<!DOCTYPE x [<!ENTITY a "b">]><CC5Response><Response>&a;</Response></CC5Response>',
                     '<CC5Response><Response>Approved</CC5Response>', '<Other/>', '<CC5Response></CC5Response>'):
            with self.subTest(body):
                with self.assertRaises(api.CmiApiError):
                    api.parse_response(body)

    def test_decode_body(self):
        self.assertEqual(api.decode_body('<?xml version="1.0" encoding="ISO-8859-9"?><a>\xfc</a>'.encode('iso-8859-9')),
                         '<?xml version="1.0" encoding="ISO-8859-9"?><a>\xfc</a>')
        self.assertEqual(api.decode_body(b'<a>\xc3\xa9</a>'), '<a>\xe9</a>')


SENT_AT = guard.parse_cmi_datetime('2026-10-29 10:00:00')
OURS_CALLBACK = {'ids': ['17201OMPE17205'], 'amount_minor': 10000, 'sent_at': SENT_AT}
OURS_POSTAUTH = {'ids': ['17201OMPE17205', '17201OSAE17750'], 'amount_minor': 10000, 'sent_at': SENT_AT}
STATUS_FOREIGN = {'Response': 'Approved', 'ProcReturnCode': '00', 'TransId': '16056Q6HA17676', 'HostRefNum': '605616000032',
                  'TRANS_STAT': 'C', 'CHARGE_TYPE_CD': 'S', 'ORIG_TRANS_AMT': '9196', 'AUTH_DTTM': '2016-02-25 16:56:06.995'}


class TestOwnership(unittest.TestCase):

    def test_own_preauthorization(self):
        status = {'Response': 'Approved', 'ProcReturnCode': '00', 'TransId': '17201OMPE17205', 'TRANS_ID': '17201OMPE17205',
                  'TRANS_STAT': 'A', 'CHARGE_TYPE_CD': 'S', 'ORIG_TRANS_AMT': '10000', 'AUTH_DTTM': '2026-10-29 10:01:00.000'}
        self.assertEqual(guard.ownership(status, [], OURS_CALLBACK), guard.OWNED)

    def test_after_postauth(self):
        status = {'Response': 'Approved', 'TransId': '17201OSAE17750', 'TRANS_ID': '17201OSAE17750', 'TRANS_STAT': 'C',
                  'CHARGE_TYPE_CD': 'S', 'ORIG_TRANS_AMT': '10000', 'AUTH_DTTM': '2026-10-29 10:05:00.000'}
        self.assertEqual(guard.ownership(status, [], OURS_POSTAUTH), guard.OWNED)
        self.assertEqual(guard.ownership(status, [], OURS_CALLBACK), guard.OWNED)  # captured by CMI itself

    def test_after_refund(self):
        status = {'Response': 'Approved', 'TransId': '17201OUPB17934', 'TRANS_STAT': 'C', 'CHARGE_TYPE_CD': 'C', 'ORIG_TRANS_AMT': '3000'}
        history = ['C C 3000 3000 2017-05-20 14:20:15.118 2017-05-20 14:20:15.118 720114004948 217255 00 17201OUPB17934',
                   'S C 10000 10000 2017-05-20 14:18:00.427 2017-05-20 14:18:00.427 720114004948 332816 00 17201OSAE17750']
        self.assertEqual(guard.ownership(status, [], OURS_POSTAUTH), guard.FOREIGN)
        self.assertEqual(guard.ownership(status, history, OURS_POSTAUTH), guard.OWNED)
        self.assertEqual(guard.history_totals(history), {'captured': 10000, 'refunded': 3000})

    def test_collision_with_another_website(self):
        history = ['S C 9196 9196 2016-02-25 16:56:06.995 2016-02-25 16:56:06.995 605616000032 073085 00 16056Q6HA17676']
        self.assertEqual(guard.ownership(STATUS_FOREIGN, history, OURS_CALLBACK), guard.FOREIGN)
        self.assertEqual(guard.ownership(STATUS_FOREIGN, history, dict(OURS_CALLBACK, amount_minor=9196)), guard.FOREIGN)
        self.assertEqual(guard.ownership(STATUS_FOREIGN, [], {'ids': ['X'], 'amount_minor': None, 'sent_at': None}), guard.FOREIGN)

    def test_callback_lost(self):
        ours = {'ids': [], 'amount_minor': 9196, 'sent_at': SENT_AT}
        recent = dict(STATUS_FOREIGN, AUTH_DTTM='2026-10-29 10:03:12.120')
        self.assertEqual(guard.ownership(STATUS_FOREIGN, [], ours), guard.FOREIGN)
        self.assertEqual(guard.ownership(recent, [], ours), guard.OWNED)
        self.assertEqual(guard.ownership(recent, [], dict(ours, amount_minor=15000)), guard.FOREIGN)
        self.assertEqual(guard.ownership(STATUS_FOREIGN, [], dict(ours, sent_at=None)), guard.OWNED)
        self.assertEqual(guard.ownership(recent, [], {'ids': [], 'amount_minor': None, 'sent_at': None}), guard.UNVERIFIED)
        self.assertEqual(guard.ownership(dict(STATUS_FOREIGN, AUTH_DTTM='2026-10-29 09:00:00.000'), [], ours), guard.OWNED)
        self.assertEqual(guard.ownership(dict(STATUS_FOREIGN, AUTH_DTTM='2026-10-29 07:00:00.000'), [], ours), guard.FOREIGN)

    def test_not_found(self):
        for reply in ({'Response': 'Error', 'ProcReturnCode': '', 'ErrMsg': 'Order not found'},
                      {'Response': 'Error', 'ProcReturnCode': '99', 'ErrMsg': 'No record found for X'},
                      {'Response': 'Declined', 'ProcReturnCode': '99', 'ErrMsg': 'Transaction not available'},
                      {'Response': 'Approved', 'ProcReturnCode': '00', 'TRANS_STAT': '', 'TransId': ''}):
            self.assertTrue(guard.is_not_found(reply))
        self.assertFalse(guard.is_not_found(STATUS_FOREIGN))

    def test_action_block_reason(self):
        cases = [('confirm', 'A', 'S', ''), ('void', 'A', 'S', ''), ('confirm', 'C', 'S', 'already_captured'),
                 ('void', 'S', 'S', 'already_captured'), ('confirm', 'V', 'S', 'voided'), ('refund', 'C', 'S', ''),
                 ('refund', 'S', 'S', ''), ('refund', 'C', 'C', ''), ('refund', 'A', 'S', 'not_captured'),
                 ('refund', '', '', 'unknown_state'), ('confirm', 'D', 'S', 'not_preauthorized')]
        for action, stat, charge, expected in cases:
            self.assertEqual(guard.action_block_reason(action, stat, charge), expected, (action, stat, charge))


class TestStates(unittest.TestCase):

    def test_callbacks(self):
        self.assertTrue(state.accepts_callback('', False))
        self.assertTrue(state.accepts_callback(state.FAILED, False))
        self.assertFalse(state.accepts_callback(state.PRE_CONFIRMATION_REQUIRED, False))
        self.assertFalse(state.accepts_callback(state.CONFIRMED, False))
        self.assertFalse(state.accepts_callback(state.CLIENT_CANCELLED, False))
        self.assertTrue(state.accepts_callback(state.FAILED, True))
        self.assertTrue(state.accepts_callback(state.PRE_CONFIRMATION_REQUIRED, True))
        self.assertFalse(state.accepts_callback(state.VOIDED, True))
        self.assertFalse(state.accepts_callback(state.REFUNDED, True))
        self.assertEqual(state.from_callback('00', True), state.PRE_CONFIRMATION_REQUIRED)
        self.assertEqual(state.from_callback('00', False), state.CONFIRMED)
        self.assertEqual(state.from_callback('05', False), state.FAILED)

    def test_pending_checks(self):
        self.assertEqual([state.pending_check_delay(i) for i in range(4)], [900, 3600, 21600, None])
        self.assertTrue(state.pending_check_applies('A'))
        self.assertTrue(state.pending_check_applies('v'))
        self.assertFalse(state.pending_check_applies('D'))
        self.assertTrue(state.pending_check_applies('D', last_check=True))
        self.assertTrue(state.pending_check_applies('', last_check=True, proc_code='05'))
        self.assertFalse(state.pending_check_applies('', last_check=True, proc_code='00'))
        self.assertFalse(state.pending_check_applies('PN', last_check=True))

    def test_preauth_age_and_cancel(self):
        now = 1_800_000_000
        self.assertEqual(state.preauth_warning_days(now - 5 * 86400, now), 0)
        self.assertEqual(state.preauth_warning_days(now - 6 * 86400 - 10, now), 6)
        self.assertEqual(state.preauth_warning_days(0, now), 0)
        self.assertTrue(state.customer_cancel_allowed('NOT_FOUND'))
        self.assertFalse(state.customer_cancel_allowed('PRE_AUTHORIZED'))
        self.assertFalse(state.customer_cancel_allowed('ERROR'))


class TestCurrency(unittest.TestCase):

    def test_rates(self):
        self.assertEqual(currency.parse_rate('10,8'), 10.8)
        self.assertEqual(currency.parse_rate(' 0.0926 '), 0.0926)
        for bad in ('', '0', '-5', 'abc', None, 'inf'):
            self.assertEqual(currency.parse_rate(bad), 0.0)
        self.assertAlmostEqual(currency.mad_per_unit_from_manual('0.0926'), 10.799136, places=6)
        self.assertEqual(currency.to_mad(100.0, 1 / 0.0926), 1079.91)  # README example
        self.assertEqual(currency.from_mad(1080.0, 10.8), 100.0)
        self.assertEqual(currency.from_mad(100.0, 0.0), 0.0)

    def test_refund_splits(self):
        full = currency.refund_from_mad(1080.0, 1080.0, 100.0, 10.8)
        self.assertEqual((full['mad'], full['order'], full['full']), (1080.0, 100.0, True))
        partial = currency.refund_from_mad(540.0, 1080.0, 100.0, 10.8)
        self.assertEqual((partial['mad'], partial['order'], partial['full']), (540.0, 50.0, False))
        rate = 10.83
        total_mad = currency.to_mad(99.99, rate)
        first = currency.refund_from_mad(333.33, total_mad, 99.99, rate)
        second = currency.refund_from_mad(total_mad - first['mad'], total_mad - first['mad'], 99.99 - first['order'], rate)
        self.assertEqual(round(first['mad'] + second['mad'], 2), total_mad)
        self.assertEqual(round(first['order'] + second['order'], 2), 99.99)
        native = currency.refund_from_order_currency(25.0, 100.0, 1080.0, 10.8)
        self.assertEqual((native['mad'], native['order']), (270.0, 25.0))
        native_full = currency.refund_from_order_currency(75.0, 75.0, 810.0, 10.8)
        self.assertEqual((native_full['mad'], native_full['full']), (810.0, True))


if __name__ == '__main__':
    unittest.main(verbosity=1)
