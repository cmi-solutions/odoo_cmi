"""End-to-end scenarios of the CMI module against the mock of CMI.

Run inside the bench network (see README.md):
    docker compose run --rm -T --entrypoint python3 odoo /e2e/harness.py [scenario ...]

The customer side goes through Odoo's real HTTP routes (portal payment, CMI's payment page,
server callback, browser return, cancel link); the merchant side calls the CMI actions panel
and Odoo's own buttons over JSON-RPC, as the web client does.
"""
import html.parser
import json
import re
import sys
import time
import traceback
import urllib.parse

import requests

ODOO = 'http://odoo:8069'
MOCK = 'http://cmi-mock:8000'
DB = 'odoo20'
INTERNAL = {'localhost:8136': 'odoo:8069', 'localhost:8137': 'cmi-mock:8000'}


def internal(url):
    parts = urllib.parse.urlsplit(url)
    return urllib.parse.urlunsplit(('http', INTERNAL.get(parts.netloc, parts.netloc), parts.path, parts.query, ''))


class FormParser(html.parser.HTMLParser):
    def __init__(self):
        super().__init__()
        self.forms = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'form':
            self.forms.append({'action': attrs.get('action', ''), 'fields': []})
        elif tag == 'input' and self.forms and attrs.get('name'):
            self.forms[-1]['fields'].append((attrs['name'], attrs.get('value') or ''))


def parse_form(text):
    parser = FormParser()
    parser.feed(text)
    return parser.forms[0]


class Rpc:
    def __init__(self, login='admin', password='admin'):
        self.password = password
        self.uid = self._call('common', 'login', DB, login, password)

    @staticmethod
    def _call(service, method, *args):
        response = requests.post(ODOO + '/jsonrpc', json={
            'jsonrpc': '2.0', 'method': 'call', 'params': {'service': service, 'method': method, 'args': args}}, timeout=120)
        data = response.json()
        if 'error' in data:
            raise RpcError(data['error']['data'].get('message') or data['error']['message'])
        return data.get('result')

    def __call__(self, model, method, *args, **kwargs):
        return self._call('object', 'execute_kw', DB, self.uid, self.password, model, method, list(args), kwargs)

    def read(self, model, ids, fields):
        return self(model, 'read', ids, fields)


class RpcError(Exception):
    pass


rpc = Rpc()
PROVIDER = rpc('payment.provider', 'search', [('code', '=', 'cmi')], limit=1)[0]
CARD = rpc('payment.method', 'search', [('code', '=', 'card')], limit=1)[0]
PRODUCT = rpc('product.product', 'search', [('default_code', '=', 'CMI-BENCH')], limit=1)[0]
PARTNER = rpc('res.partner', 'search', [('email', '=', 'client@bench.test')], limit=1)[0]
EUR_PRICELIST = rpc('product.pricelist', 'search', [('currency_id.name', '=', 'EUR')], limit=1)[0]

RESULTS = []


def check(condition, label, detail=''):
    RESULTS.append((bool(condition), label))
    print(('  ok   ' if condition else '  FAIL ') + label + ('' if condition or not detail else '  -> %s' % (detail,)), flush=True)
    return condition


def mock(path, payload=None, **params):
    if payload is None and not params:
        return requests.get(MOCK + path, timeout=60).json()
    if payload is None:
        return requests.get(MOCK + path, params=params, timeout=60).json()
    return requests.post(MOCK + path, json=payload, timeout=60).json()


def provider(**values):
    rpc('payment.provider', 'write', [PROVIDER], values)


def new_order(qty=1, pricelist=None, partner=PARTNER, product=PRODUCT):
    values = {'partner_id': partner, 'prepayment_percent': 1.0,  # Odoo 20: online payment of 100%
              'order_line': [(0, 0, {'product_id': product, 'product_uom_qty': qty})]}
    if pricelist:
        values['pricelist_id'] = pricelist
    order_id = rpc('sale.order', 'create', values)
    url = rpc('sale.order', 'get_portal_url', [order_id])
    token = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)['access_token'][0]
    return order_id, token


class Customer:
    """ A browser paying a sales order from the customer portal. """

    def __init__(self, order_id, token):
        self.order_id, self.token = order_id, token
        self.session = requests.Session()
        self.session.get('%s/my/orders/%s?access_token=%s' % (ODOO, order_id, token), timeout=60)
        self.oid = None

    def start(self):
        """ Click Pay: create the transaction and post the signed form to CMI's page. """
        amount = rpc.read('sale.order', [self.order_id], ['amount_total'])[0]['amount_total']
        response = self.session.post('%s/my/orders/%s/transaction' % (ODOO, self.order_id), json={
            'jsonrpc': '2.0', 'method': 'call', 'params': {
                'access_token': self.token, 'provider_id': PROVIDER, 'payment_method_id': CARD, 'token_id': None,
                'amount': amount, 'flow': 'redirect', 'tokenization_requested': False, 'is_validation': False,
                'landing_route': '/my/orders/%s?access_token=%s' % (self.order_id, self.token)}}, timeout=60).json()
        if 'error' in response:
            raise RpcError(response['error']['data'].get('message') or response['error']['message'])
        form = parse_form(response['result']['redirect_form_html'])
        self.request_fields = dict(form['fields'])
        page = self.session.post(internal(form['action']), data=form['fields'], timeout=60)
        self.page = page
        self.oid = self.request_fields.get('oid')
        return page

    def pay(self, outcome='approve', lose_callback=False, follow=True):
        """ Approve / decline / cancel on CMI's page, then come back to the shop. """
        data = {'oid': self.oid, 'outcome': outcome}
        if lose_callback:
            data['no_callback'] = '1'
        result = self.session.post(MOCK + '/mock/pay', data=data, allow_redirects=False, timeout=120)
        if outcome == 'cancel':
            location = result.headers['Location']
            return self.session.get(internal(location), timeout=120)
        self.callback_answer = re.search(r'id="callback">Callback answer: <b>(.*?)</b>', result.text).group(1)
        if not follow:
            return result
        back = parse_form(result.text)
        returned = self.session.post(internal(back['action']), data=back['fields'], allow_redirects=False, timeout=120)
        self.return_status = returned.status_code
        self.return_location = returned.headers.get('Location', '')
        return self.status_page()

    def status_page(self):
        """ The payment status page: since Odoo 20 its script calls /payment/process, which for a
        CMI payment runs Odoo's post-processing and notifies the page (no 10-second wait). """
        self.status_html = self.session.get(ODOO + '/payment/status', timeout=60).text
        return self.session.post(ODOO + '/payment/process', json={'jsonrpc': '2.0', 'method': 'call', 'params': {}}, timeout=60).json()


TX_FIELDS = ['state', 'cmi_payment_state', 'cmi_oid', 'cmi_amount_mad', 'cmi_mad_rate', 'cmi_refunded_mad', 'amount',
             'provider_reference', 'cmi_trans_stat', 'cmi_next_check', 'cmi_pending_checks', 'reference', 'operation']


def tx_of(order_id):
    ids = rpc('payment.transaction', 'search', [('sale_order_ids', 'in', [order_id]), ('operation', '!=', 'refund')], order='id desc')
    return rpc.read('payment.transaction', ids[:1], TX_FIELDS)[0] if ids else None


def refunds_of(tx_id):
    ids = rpc('payment.transaction', 'search', [('source_transaction_id', '=', tx_id), ('operation', '=', 'refund')])
    return rpc.read('payment.transaction', ids, ['state', 'amount', 'cmi_amount_mad', 'provider_reference', 'payment_id'])


def order_state(order_id):
    return rpc.read('sale.order', [order_id], ['name', 'state', 'cmi_payment_state', 'cmi_panel', 'cmi_oid'])[0]


def action(order_id, name, **kwargs):
    return rpc('sale.order', 'cmi_action', [order_id], name, **kwargs)


def ops(oid):
    return (mock('/mock/state', oid=oid) or {}).get('ops', [])


def notes(order_id, since_id=0):
    ids = rpc('mail.message', 'search', [('model', '=', 'sale.order'), ('res_id', '=', order_id), ('id', '>', since_id)])
    return ' | '.join(re.sub('<[^>]+>', '', m['body'] or '') for m in rpc.read('mail.message', ids, ['body']))


def run_checks(tx_id):
    """ Make the payment's next automatic check due and run the scheduled action, as Odoo's scheduler would. """
    cron = rpc('ir.model.data', 'check_object_reference', 'payment_cmi', 'cron_check_pending_payments')[1]
    rpc('payment.transaction', 'write', [tx_id], {'cmi_next_check': '2020-01-01 00:00:00'}, context={'payment_safe_write': True})
    rpc('ir.cron', 'method_direct_trigger', [cron])


def sql(query, params=()):
    """ Read the bench database directly (what no RPC user may read, such as the bus). """
    import psycopg2
    with psycopg2.connect(host='db', user='odoo', password='odoo', dbname=DB) as conn, conn.cursor() as cr:
        cr.execute(query, params)
        return cr.fetchall()


def activities(order_id):
    return rpc('mail.activity', 'search_count', [('res_model', '=', 'sale.order'), ('res_id', '=', order_id)])


def paid_order(manual=True, qty=1, pricelist=None):
    provider(capture_manually=manual)
    order_id, token = new_order(qty, pricelist)
    customer = Customer(order_id, token)
    customer.start()
    customer.pay('approve')
    return order_id, customer


# ── Scenarios ────────────────────────────────────────────────────────────────

def s_manual_flow():
    """ Manual confirmation: pre-authorization, Confirm, partial and full refunds, back-office refund. """
    order_id, customer = paid_order(manual=True, qty=2)
    tx = tx_of(order_id)
    check(customer.callback_answer == '200 APPROVED', 'callback answers APPROVED in manual mode', customer.callback_answer)
    check(customer.return_status in (302, 303) and customer.return_location.endswith('/payment/status'),
          'browser return redirects to /payment/status', (customer.return_status, customer.return_location))
    check(tx['state'] == 'authorized' and tx['cmi_payment_state'] == 'pre_confirmation_required', 'payment pre-authorized', tx)
    check(tx['cmi_oid'] == customer.oid and tx['cmi_oid'].startswith('OD20'), 'OrderId = prefix + reference', tx['cmi_oid'])
    check(order_state(order_id)['name'] == tx['cmi_oid'], 'the order is known by its OrderId', order_state(order_id)['name'])
    check(abs(tx['cmi_amount_mad'] - 300.0) < 0.001 and customer.request_fields['amount'] == '300.00', 'MAD amount sent', tx['cmi_amount_mad'])
    check('amountCur' not in customer.request_fields, 'no amountCur for an order in MAD')
    check(customer.request_fields['BillToName'] == 'Mohamed Alami' and customer.request_fields['tel'] == '+212 6 12 34 56 78',
          'customer fields cleaned', (customer.request_fields['BillToName'], customer.request_fields['tel']))
    so = order_state(order_id)
    check(so['state'] == 'sale', 'sales order confirmed on the pre-authorization', so['state'])
    check(so['cmi_panel']['actions'] == ['confirm', 'void', 'check'], 'panel offers Confirm, Void, Check', so['cmi_panel']['actions'])
    check(ops(tx['cmi_oid'])[0]['stat'] == 'A', 'CMI holds a pre-authorization')

    age = action(order_id, 'preauth_age')
    check(age['ok'] and age['days'] == 0, 'fresh pre-authorization: no warning', age)
    mock('/mock/age', {'oid': tx['cmi_oid'], 'days': 7})
    age = action(order_id, 'preauth_age')
    check(age['days'] == 7, 'pre-authorization of 7 days: warning', age)

    result = action(order_id, 'confirm')
    tx = tx_of(order_id)
    check(result['ok'] and tx['state'] == 'done' and tx['cmi_payment_state'] == 'confirmed', 'Confirm captures', (result, tx['state']))
    check(ops(tx['cmi_oid'])[0]['stat'] == 'C', 'CMI captured (PostAuth)')
    customer.status_page()
    payment = rpc('account.payment', 'search_count', [('payment_transaction_id', '=', tx['id'])])
    check(payment == 1, 'accounting payment created after capture', payment)
    again = action(order_id, 'confirm')
    check(not again['ok'] or 'already' in again['message'], 'second Confirm refused', again)

    result = action(order_id, 'refund', amount=100.0, reason='Damaged <b>item</b>')
    tx = tx_of(order_id)
    refunds = refunds_of(tx['id'])
    check(result['ok'] and tx['cmi_payment_state'] == 'partially_refunded' and abs(tx['cmi_refunded_mad'] - 100) < 0.001,
          'partial refund of 100 MAD', (result, tx['cmi_payment_state'], tx['cmi_refunded_mad']))
    check(len(refunds) == 1 and refunds[0]['state'] == 'done' and abs(refunds[0]['amount'] + 100) < 0.001,
          'refund transaction recorded', refunds)
    check(rpc('account.payment', 'search_count', [('payment_transaction_id', '=', refunds[0]['id'])]) == 1,
          'refund accounting entry created')
    over = action(order_id, 'refund', amount=250.0)
    check(not over['ok'] and over.get('code') == 'amount_exceeded', 'refund above the balance refused', over)

    mock('/mock/back-office', {'oid': tx['cmi_oid'], 'action': 'refund', 'amount': 5000})
    blocked = action(order_id, 'refund', amount=10.0)
    check(not blocked['ok'] and blocked.get('code') == 'out_of_sync', 'refund refused while a back-office refund is unknown', blocked)
    checked = action(order_id, 'check')
    tx = tx_of(order_id)
    check(checked['status'] == 'PARTIALLY_REFUNDED' and abs(tx['cmi_refunded_mad'] - 150) < 0.001,
          'Check CMI imports the back-office refund', (checked, tx['cmi_refunded_mad']))
    check(len(refunds_of(tx['id'])) == 2, 'back-office refund recorded as a refund transaction')
    result = action(order_id, 'refund')
    tx = tx_of(order_id)
    check(result['ok'] and tx['cmi_payment_state'] == 'refunded' and abs(tx['cmi_refunded_mad'] - 300) < 0.001,
          'refund of the remaining balance', (result, tx['cmi_payment_state']))
    credits = [op for op in ops(tx['cmi_oid']) if op['type'] == 'C']
    check(sum(op['capture'] for op in credits) == 30000, 'CMI refunded 300 MAD in total', credits)
    so = order_state(order_id)
    check(so['cmi_panel']['actions'] == ['check'], 'nothing left to do but Check', so['cmi_panel']['actions'])


def s_automatic_flow():
    """ Automatic confirmation: the callback answers ACTION=POSTAUTH. """
    order_id, customer = paid_order(manual=False)
    tx = tx_of(order_id)
    check(customer.callback_answer == '200 ACTION=POSTAUTH', 'callback answers ACTION=POSTAUTH', customer.callback_answer)
    check(tx['state'] == 'done' and tx['cmi_payment_state'] == 'confirmed', 'payment captured', tx)
    check(ops(tx['cmi_oid'])[0]['stat'] == 'C', 'CMI captured by itself')
    # Odoo 20's status page waits for this notification (sent when it calls /payment/process).
    notified = sql("SELECT count(*) FROM bus_bus WHERE message LIKE %s AND message LIKE %s",
                   ['%payment.transaction_status%', '%"' + tx['cmi_oid'] + '"%'])[0][0]
    check(notified >= 1, 'status page notified at once (no 10-second wait)', notified)
    check(tx['cmi_next_check'], 'capture check scheduled', tx)
    replay = mock('/mock/callback', oid=tx['cmi_oid'])
    check(replay['body'] == 'ACTION=POSTAUTH', 'capture not verified yet: a repeated callback is still answered ACTION=POSTAUTH', replay)
    run_checks(tx['id'])
    tx = tx_of(order_id)
    check(tx['cmi_trans_stat'] == 'C' and not tx['cmi_next_check'] and len(ops(tx['cmi_oid'])) == 1,
          'capture check: CMI shows the payment captured, nothing else done', tx)
    replay = mock('/mock/callback', oid=tx['cmi_oid'])
    check(replay['body'] == 'APPROVED', 'capture verified: replayed callback only acknowledged', replay)
    so = order_state(order_id)
    check(so['state'] == 'sale' and so['cmi_panel']['actions'] == ['refund', 'check'], 'panel offers Refund, Check', so['cmi_panel'])
    # Odoo's own Refund button, in the order's currency.
    rpc('payment.transaction', 'action_refund', [tx['id']], amount_to_refund=50.0)
    tx = tx_of(order_id)
    check(tx['cmi_payment_state'] == 'partially_refunded' and abs(tx['cmi_refunded_mad'] - 50) < 0.001,
          "Odoo's Refund button refunds on CMI", tx)


def s_decline_then_retry():
    """ A declined card, then a successful second attempt on the same order. """
    provider(capture_manually=True)
    order_id, token = new_order()
    customer = Customer(order_id, token)
    customer.start()
    customer.pay('decline')
    tx = tx_of(order_id)
    check(tx['state'] == 'error' and tx['cmi_payment_state'] == 'failed', 'declined payment in error', tx)
    check(order_state(order_id)['state'] == 'draft', 'order stays a quotation')
    customer2 = Customer(order_id, token)
    customer2.start()
    check(customer2.oid == customer.oid + '-1', 'second attempt gets a new OrderId', (customer.oid, customer2.oid))
    check(order_state(order_id)['name'] == customer.oid, 'the order keeps its number', order_state(order_id)['name'])
    customer2.pay('approve')
    tx2 = tx_of(order_id)
    check(tx2['state'] == 'authorized', 'second attempt pre-authorized', tx2)
    # A late copy of the declined attempt's callback must not touch anything.
    late = mock('/mock/callback', oid=customer.oid)
    check(late['body'] == 'APPROVED' and tx_of(order_id)['state'] == 'authorized', 'late decline callback ignored', late)


def s_lost_callback():
    """ The server callback is lost: the browser return pre-authorizes, even in automatic mode. """
    provider(capture_manually=False)
    order_id, token = new_order()
    customer = Customer(order_id, token)
    customer.start()
    customer.pay('approve', lose_callback=True)
    tx = tx_of(order_id)
    check(tx['state'] == 'authorized' and tx['cmi_payment_state'] == 'pre_confirmation_required',
          'return without callback: pre-authorized, nothing captured', tx)
    check(ops(tx['cmi_oid'])[0]['stat'] == 'A', 'CMI still holds the pre-authorization')
    late = mock('/mock/callback', oid=tx['cmi_oid'])
    tx = tx_of(order_id)
    check(late['body'] == 'ACTION=POSTAUTH' and tx['state'] == 'done', 'late callback captures (automatic mode)', (late, tx['state']))

    # No callback at all: never captured by the module itself, the merchant confirms or voids.
    order_id, token = new_order()
    customer = Customer(order_id, token)
    customer.start()
    customer.pay('approve', lose_callback=True)
    run_checks(tx_of(order_id)['id'])
    tx = tx_of(order_id)
    check(tx['state'] == 'authorized' and tx['cmi_payment_state'] == 'pre_confirmation_required'
          and ops(tx['cmi_oid'])[0]['stat'] == 'A', 'automatic checks leave it pre-authorized, as at CMI', tx)
    check(order_state(order_id)['cmi_panel']['actions'] == ['confirm', 'void', 'check'], 'panel offers Confirm, Void, Check')


def s_replay():
    """ The customer's copy of the result reaches the callback first: CMI is still asked to capture; the check reports the rest. """
    provider(capture_manually=False)

    def replayed():
        order_id, token = new_order()
        customer = Customer(order_id, token)
        customer.start()
        customer.pay('approve', lose_callback=True, follow=False)  # paid; CMI's callback not sent yet
        fields = mock('/mock/state', oid=customer.oid)['last_result']
        answer = requests.post(ODOO + '/payment/cmi/callback', data=fields, timeout=60)
        return order_id, tx_of(order_id), answer.text

    # 1. CMI's own callback comes after the replay: it still gets ACTION=POSTAUTH, so CMI captures.
    order_id, tx, answer = replayed()
    check(answer == 'ACTION=POSTAUTH' and tx['state'] == 'done', 'replayed result recorded as captured', (answer, tx))
    check(ops(tx['cmi_oid'])[0]['stat'] == 'A', 'but CMI did not capture (the answer went to the customer)')
    late = mock('/mock/callback', oid=tx['cmi_oid'])
    check(late['body'] == 'ACTION=POSTAUTH' and ops(tx['cmi_oid'])[0]['stat'] == 'C',
          "CMI's callback still answered ACTION=POSTAUTH: CMI captures", late)
    run_checks(tx['id'])
    tx = tx_of(order_id)
    check(tx['cmi_trans_stat'] == 'C' and not tx['cmi_next_check'], 'capture check verified it', tx)

    # 2. CMI's callback never arrives: Odoo shows captured, CMI only pre-authorized. The check
    #    reports it (it never captures); the merchant decides.
    order_id, tx, answer = replayed()
    run_checks(tx['id'])
    tx = tx_of(order_id)
    so = order_state(order_id)
    check(ops(tx['cmi_oid'])[0]['stat'] == 'A', 'capture check did not capture')
    check(tx['cmi_payment_state'] == 'capture_failed' and so['cmi_payment_state'] == 'capture_failed',
          'status Not captured (check CMI)', (tx, so['cmi_payment_state']))
    check('did not capture' in notes(order_id) and activities(order_id) == 1, 'merchant alerted (note and to-do)')
    found = rpc('sale.order', 'search', [('cmi_payment_state', 'in', ['pre_confirmation_required', 'capture_failed']), ('id', '=', order_id)])
    check(found == [order_id], 'found by the filter "CMI: to confirm"', found)
    result = action(order_id, 'confirm')
    tx = tx_of(order_id)
    check(result['ok'] and ops(tx['cmi_oid'])[0]['stat'] == 'C' and tx['cmi_payment_state'] == 'confirmed',
          'Confirm by the merchant captures it', (result, tx))


def s_pending_checks():
    """ Callback lost and customer gone: the automatic checks find the payment. """
    provider(capture_manually=True)
    order_id, token = new_order()
    customer = Customer(order_id, token)
    customer.start()
    tx = tx_of(order_id)
    check(tx['state'] == 'draft' and tx['cmi_next_check'], 'pending payment has a check scheduled', tx)
    customer.pay('approve', lose_callback=True, follow=False)
    cron = rpc('ir.model.data', 'check_object_reference', 'payment_cmi', 'cron_check_pending_payments')[1]
    rpc('payment.transaction', 'write', [tx['id']], {'cmi_next_check': '2020-01-01 00:00:00'}, context={'payment_safe_write': True})
    rpc('ir.cron', 'method_direct_trigger', [cron])
    tx = tx_of(order_id)
    check(tx['state'] == 'authorized' and tx['cmi_payment_state'] == 'pre_confirmation_required' and not tx['cmi_next_check'],
          'automatic check found the pre-authorization', tx)

    # Never paid: the checks stop after the last one, leaving the payment pending.
    order_id, token = new_order()
    Customer(order_id, token).start()
    tx = tx_of(order_id)
    for _i in range(3):
        rpc('payment.transaction', 'write', [tx['id']], {'cmi_next_check': '2020-01-01 00:00:00'}, context={'payment_safe_write': True})
        rpc('ir.cron', 'method_direct_trigger', [cron])
    tx = tx_of(order_id)
    check(tx['state'] == 'draft' and tx['cmi_pending_checks'] == 3 and not tx['cmi_next_check'],
          'unpaid payment: three checks, then none', tx)


def s_customer_cancel():
    """ Cancel on CMI's page: cancels an unpaid payment, never a paid one. """
    provider(capture_manually=True)
    order_id, token = new_order()
    customer = Customer(order_id, token)
    customer.start()
    customer.pay('cancel')
    tx = tx_of(order_id)
    check(tx['state'] == 'cancel' and tx['cmi_payment_state'] == 'client_cancelled', 'unpaid payment cancelled', tx)
    so = order_state(order_id)
    check(so['state'] == 'draft', 'the quotation stays (customer can pay again)')
    check(so['cmi_payment_state'] == 'client_cancelled' and 'clicked Cancel' in notes(order_id),
          'cancel traced on the order (CMI Status and a note)', so)
    found = rpc('sale.order', 'search', [('cmi_payment_state', '=', 'client_cancelled'), ('id', '=', order_id)])
    check(found == [order_id], 'found by the filter "CMI: cancelled by the customer"', found)

    # Then the customer goes back to CMI's page and pays: never captured, the merchant decides.
    customer.pay('approve')
    tx = tx_of(order_id)
    check(customer.callback_answer == '200 APPROVED', 'approval after the cancel answered APPROVED, not ACTION=POSTAUTH',
          customer.callback_answer)
    check(ops(tx['cmi_oid'])[0]['stat'] == 'A', 'CMI only holds a pre-authorization')
    check(tx['state'] == 'cancel' and tx['cmi_payment_state'] == 'pre_confirmation_required', 'payment kept cancelled, pre-authorized', tx)
    check('after the customer cancelled' in notes(order_id) and activities(order_id) == 1,
          'merchant alerted once (note and to-do), also after the browser return', activities(order_id))
    check(order_state(order_id)['cmi_panel']['actions'] == ['void', 'check'], 'panel offers Void, Check',
          order_state(order_id)['cmi_panel'])
    result = action(order_id, 'void')
    tx = tx_of(order_id)
    check(result['ok'] and ops(tx['cmi_oid'])[0]['stat'] == 'V' and tx['cmi_payment_state'] == 'voided',
          'Void releases the pre-authorization', (result, tx))
    check(order_state(order_id)['state'] == 'draft', 'the quotation is left as it is')

    order_id, token = new_order()
    customer = Customer(order_id, token)
    customer.start()
    customer.pay('approve', lose_callback=True, follow=False)  # paid on CMI, Odoo not told yet
    cancel_url = customer.request_fields['shopurl']
    customer.session.get(internal(cancel_url), timeout=60)
    tx = tx_of(order_id)
    check(tx['state'] == 'authorized', 'Cancel after paying: the payment is found, not cancelled', tx)

    bad = requests.get(internal(re.sub(r'access_token=[^&]+', 'access_token=forged', cancel_url)), timeout=60)
    check(bad.status_code == 400, 'forged cancel link refused', bad.status_code)


def s_void():
    """ Void a pre-authorization: CMI voids, the payment and the order are cancelled. """
    order_id, _customer = paid_order(manual=True)
    result = action(order_id, 'void')
    tx = tx_of(order_id)
    check(result['ok'] and tx['state'] == 'cancel' and tx['cmi_payment_state'] == 'voided', 'Void cancels the payment', (result, tx))
    check(ops(tx['cmi_oid'])[0]['stat'] == 'V', 'CMI voided')
    check(order_state(order_id)['state'] == 'cancel', 'order cancelled')
    again = action(order_id, 'confirm')
    check(not again['ok'], 'Confirm after Void refused', again)

    # Odoo's own Capture button, guarded the same way.
    order_id, _customer = paid_order(manual=True)
    tx = tx_of(order_id)
    rpc('payment.transaction', 'action_capture', [tx['id']])
    check(tx_of(order_id)['state'] == 'done', "Odoo's Capture button confirms on CMI")


def s_back_office_state():
    """ The merchant acted in the CMI back office: the action is refused and the payment synced. """
    order_id, _customer = paid_order(manual=True)
    tx = tx_of(order_id)
    mock('/mock/back-office', {'oid': tx['cmi_oid'], 'action': 'capture'})
    result = action(order_id, 'void')
    tx = tx_of(order_id)
    check(not result['ok'] and result.get('code') == 'already_captured' and 'updated' in result['message'],
          'Void refused, captured in the back office', result)
    check(tx['state'] == 'done' and tx['cmi_payment_state'] == 'confirmed', 'payment synced to captured', tx)

    order_id, _customer = paid_order(manual=True)
    tx = tx_of(order_id)
    mock('/mock/back-office', {'oid': tx['cmi_oid'], 'action': 'void'})
    result = action(order_id, 'confirm')
    tx = tx_of(order_id)
    check(not result['ok'] and result.get('code') == 'voided', 'Confirm refused, voided in the back office', result)
    check(tx['state'] == 'cancel' and tx['cmi_payment_state'] == 'voided', 'payment synced to voided', tx)


def s_collision():
    """ Another website used the same OrderId: no action reaches its transaction. """
    provider(capture_manually=True)
    order_id, token = new_order()
    customer = Customer(order_id, token)
    customer.start()
    mock('/mock/seed', {'oid': customer.oid, 'amount': 99900, 'days_ago': 30})
    result = action(order_id, 'check')
    tx = tx_of(order_id)
    check(result['status'] == 'FOREIGN' and tx['state'] == 'draft', "another site's transaction is not this payment's", (result, tx['state']))
    check(not [line for line in mock('/mock/state')['api_log'] if line.split()[0] in ('PostAuth', 'Void', 'Credit') and customer.oid in line],
          'nothing sent to CMI for it')


def s_security():
    """ Signatures, amounts and the Latin name. """
    order_id, customer = paid_order(manual=True)
    tx = tx_of(order_id)
    fields = dict(mock('/mock/state', oid=tx['cmi_oid'])['last_result'])
    forged = dict(fields, HASH='AAAA')
    answer = requests.post(ODOO + '/payment/cmi/callback', data=forged, timeout=60)
    check(answer.status_code == 400 and answer.text == 'INVALID HASH', 'unsigned callback refused', (answer.status_code, answer.text))
    legacy = requests.post(ODOO + '/payment/cmi/webhook', data=forged, timeout=60)
    check(legacy.status_code == 400, 'legacy callback route kept, also verified', legacy.status_code)

    order_id, token = new_order()
    customer = Customer(order_id, token)
    customer.start()
    signed = mock('/mock/sign', dict(customer.request_fields, hash=None, Response='Approved', ProcReturnCode='00',
                                     TransId='TX1', amount='1.00', ReturnOid=customer.oid))
    signed.pop('hash', None)
    answer = requests.post(ODOO + '/payment/cmi/callback', data=signed, timeout=60)
    tx = tx_of(order_id)
    check(answer.text == 'APPROVED' and tx['state'] == 'draft', 'approval of a different amount not applied', (answer.text, tx['state']))
    check('1.00 MAD' in notes(order_id), 'amount mismatch noted on the order')

    arabic = rpc('res.partner', 'create', {'name': 'محمد العلمي', 'email': 'ar@bench.test', 'country_id': rpc(
        'res.country', 'search', [('code', '=', 'MA')])[0]})
    order_id, token = new_order(partner=arabic)
    try:
        Customer(order_id, token).start()
        check(False, 'name without Latin letters refused')
    except RpcError as error:
        check('Latin' in str(error), 'name without Latin letters refused', error)


def s_currency():
    """ An order in EUR: converted with the rate, refunds in MAD at the frozen rate. """
    rpc('payment.cmi.rate', 'unlink', rpc('payment.cmi.rate', 'search', []))
    order_id, customer = paid_order(manual=False, pricelist=EUR_PRICELIST)
    tx = tx_of(order_id)
    expected = round(tx['amount'] / 0.0926, 2)
    check(abs(tx['cmi_amount_mad'] - expected) < 0.011 and customer.request_fields['amountCur'] == '%.2f' % tx['amount']
          and customer.request_fields['symbolCur'] == 'EUR', "converted with Odoo's rate", (tx['amount'], tx['cmi_amount_mad'], expected))
    result = action(order_id, 'refund', amount=100.0)
    refunds = refunds_of(tx['id'])
    check(result['ok'] and abs(refunds[0]['amount'] + round(100 * 0.0926, 2)) < 0.011, 'MAD refund recorded in EUR', refunds)
    rpc('payment.transaction', 'action_refund', [tx['id']])  # Odoo's button, full remaining amount
    tx = tx_of(order_id)
    check(tx['cmi_payment_state'] == 'refunded' and abs(tx['cmi_refunded_mad'] - tx['cmi_amount_mad']) < 0.001,
          'full refund in EUR refunds the exact MAD balance', tx)

    rpc('payment.cmi.rate', 'create', {'provider_id': PROVIDER, 'currency_id': rpc('res.currency', 'search', [('name', '=', 'EUR')])[0], 'rate': 0.1})
    order_id, customer = paid_order(manual=True, pricelist=EUR_PRICELIST)
    tx = tx_of(order_id)
    check(abs(tx['cmi_amount_mad'] - round(tx['amount'] * 10, 2)) < 0.011, 'manual rate takes precedence', tx)
    rpc('payment.cmi.rate', 'unlink', rpc('payment.cmi.rate', 'search', []))


def s_api_down():
    """ CMI's API unreachable: the action fails cleanly, nothing changes. """
    order_id, _customer = paid_order(manual=True)
    mock('/mock/back-office', {'action': 'api_down', 'value': True})
    try:
        result = action(order_id, 'confirm')
        tx = tx_of(order_id)
        check(not result['ok'] and result.get('code') == 'verification_failed' and tx['state'] == 'authorized',
              'Confirm with the API down: refused, unchanged', (result, tx['state']))
        checked = action(order_id, 'check')
        check(checked['status'] == 'ERROR', 'Check CMI reports the error', checked)
    finally:
        mock('/mock/back-office', {'action': 'api_down', 'value': False})


def s_standard_kit():
    """ Standard Kit: no CMI Actions column, no API call. """
    provider(cmi_kit_type='standard')
    try:
        views = rpc('sale.order', 'get_views', [[False, 'list']])
        arch = views['views']['list']['arch']
        check('cmi_panel' not in arch, 'no CMI Actions column with the Standard Kit')
        order_id, _customer = paid_order(manual=True)
        result = action(order_id, 'confirm')
        check(not result['ok'] and result.get('code') == 'api_not_configured', 'actions refused without the API', result)
        check(order_state(order_id)['cmi_panel']['actions'] == [], 'panel shows the status only')
    finally:
        provider(cmi_kit_type='complete')
    arch = rpc('sale.order', 'get_views', [[False, 'list']])['views']['list']['arch']
    check('cmi_panel' in arch, 'CMI Actions column back with the Complete Kit')


def invoices_of(order_id):
    ids = rpc.read('sale.order', [order_id], ['invoice_ids'])[0]['invoice_ids']
    return rpc.read('account.move', ids, ['state', 'payment_state', 'amount_total'])


def s_after_capture():
    """ "After a Captured Payment": confirm only, invoice, or invoice and deliver. """
    choices = [value for value, _label in rpc('payment.provider', 'fields_get', ['cmi_after_capture'])['cmi_after_capture']['selection']]
    check(choices == ['confirm', 'invoice', 'deliver'], 'three choices offered with Inventory', choices)
    try:
        provider(cmi_after_capture='confirm')
        order_id, _customer = paid_order(manual=False)
        check(order_state(order_id)['state'] == 'sale' and not invoices_of(order_id), 'confirm: order confirmed, no invoice')

        provider(cmi_after_capture='invoice')
        order_id, _customer = paid_order(manual=False)
        invoices = invoices_of(order_id)
        check(len(invoices) == 1 and invoices[0]['state'] == 'posted' and invoices[0]['payment_state'] in ('paid', 'in_payment'),
              'invoice: one posted invoice, paid by the CMI payment', invoices)
        pickings = rpc.read('sale.order', [order_id], ['picking_ids'])[0]['picking_ids']
        states = [p['state'] for p in rpc.read('stock.picking', pickings, ['state'])]
        check(states and 'done' not in states, 'invoice: delivery left to do', states)

        provider(cmi_after_capture='confirm')
        order_id, _customer = paid_order(manual=True)
        status = lambda: rpc.read('sale.order', [order_id], ['invoice_status'])[0]['invoice_status']  # noqa: E731
        check(status() == 'no', 'pre-authorized: Nothing to Invoice', status())
        action(order_id, 'confirm')
        check(status() == 'to invoice' and not invoices_of(order_id), 'confirm only: To Invoice once captured, left to the merchant', status())

        provider(cmi_after_capture='invoice')
        order_id, _customer = paid_order(manual=True)
        check(not invoices_of(order_id), 'pre-authorized: not invoiced yet')
        result = action(order_id, 'confirm')
        invoices = invoices_of(order_id)
        check(result['ok'] and len(invoices) == 1 and invoices[0]['payment_state'] in ('paid', 'in_payment'),
              'Confirm: invoiced and paid at once', (result, invoices))

        provider(cmi_after_capture='deliver')
        order_id, _customer = paid_order(manual=False)
        pickings = rpc.read('sale.order', [order_id], ['picking_ids'])[0]['picking_ids']
        states = [p['state'] for p in rpc.read('stock.picking', pickings, ['state'])]
        check(states and 'done' not in states, 'deliver: delivery waits until CMI shows the capture', states)
        run_checks(tx_of(order_id)['id'])
        invoices = invoices_of(order_id)
        states = [p['state'] for p in rpc.read('stock.picking', pickings, ['state'])]
        check(len(invoices) == 1 and invoices[0]['payment_state'] in ('paid', 'in_payment'), 'deliver: invoiced and paid', invoices)
        check(states and set(states) == {'done'}, 'deliver: delivery validated', states)
        check('validated after the CMI payment' in notes(order_id), 'deliver: noted on the order')

        # A stocked product out of stock: never validated into negative stock, left to the merchant.
        stocked = rpc('product.product', 'search', [('default_code', '=', 'CMI-STOCK')], limit=1) or [rpc(
            'product.product', 'create', {'name': 'Stocked lamp', 'default_code': 'CMI-STOCK', 'type': 'consu', 'is_storable': True,
                                          'list_price': 100.0, 'taxes_id': [(5, 0, 0)]})]
        order_id, token = new_order(product=stocked[0])
        customer = Customer(order_id, token)
        customer.start()
        customer.pay('approve')
        run_checks(tx_of(order_id)['id'])
        pickings = rpc.read('sale.order', [order_id], ['picking_ids'])[0]['picking_ids']
        states = [p['state'] for p in rpc.read('stock.picking', pickings, ['state'])]
        check(states and 'done' not in states and 'not enough stock' in notes(order_id),
              'deliver: out of stock, delivery left to the merchant with a note', (states, notes(order_id)[-300:]))
    finally:
        provider(cmi_after_capture='confirm', capture_manually=True)


def s_checkout_logos():
    """ Checkout: the CMI option shows VISA, Maestro, MasterCard and CMI, as the WooCommerce plugin. """
    order_id, token = new_order()
    rpc('sale.order', 'write', [order_id], {'require_signature': False})  # the payment options at once
    page = requests.get('%s/my/orders/%s?access_token=%s' % (ODOO, order_id, token), timeout=60).text
    start = page.find('data-provider-code="cmi"')
    end = page.find('name="o_payment_radio"', start + 1)
    option = page[start:end if end > 0 else len(page)]
    logos = re.findall(r'src="(/payment_cmi/static/src/img/[a-z]+\.png)"', option)
    expected = ['/payment_cmi/static/src/img/%s.png' % name for name in ('visacard', 'maestrocard', 'mastercard', 'cmicard')]
    check(start > 0 and logos == expected, 'checkout: VISA, Maestro, MasterCard and CMI logos on the CMI option', logos)
    check('/web/image/payment.method/' not in option, "checkout: no Odoo card logo on the CMI option")
    statuses = [requests.get(ODOO + logo, timeout=60).status_code for logo in logos]
    check(statuses == [200] * 4, 'checkout: the logos load', statuses)


SCENARIOS = [
    s_manual_flow, s_automatic_flow, s_decline_then_retry, s_lost_callback, s_replay, s_pending_checks, s_customer_cancel,
    s_void, s_back_office_state, s_collision, s_security, s_currency, s_api_down, s_standard_kit,
    s_after_capture, s_checkout_logos,
]

if __name__ == '__main__':
    wanted = sys.argv[1:]
    started = time.time()
    for scenario in SCENARIOS:
        if wanted and scenario.__name__ not in wanted and scenario.__name__[2:] not in wanted:
            continue
        print('\n== %s: %s' % (scenario.__name__[2:], scenario.__doc__.strip()), flush=True)
        try:
            scenario()
        except Exception:  # noqa: BLE001 - report and go on
            check(False, 'scenario raised', traceback.format_exc())
    failed = [label for ok, label in RESULTS if not ok]
    print('\n%d checks, %d failed (%.0fs)' % (len(RESULTS), len(failed), time.time() - started))
    sys.exit(1 if failed else 0)
