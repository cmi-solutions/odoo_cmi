"""Mock of CMI for the test bench: hosted payment page, server callback, XML API, plus test
helpers (/mock/*). It reuses the module's signature code, so it signs like CMI's examples.
Never deploy it: it accepts any card.
"""
import html
import json
import os
import random
import secrets
import threading
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from zoneinfo import ZoneInfo

from cmilib import protocol  # the module's lib/, mounted read-only

STORE_KEY = os.environ.get('CMI_STORE_KEY', '')
API_USER = os.environ.get('CMI_API_USER', '')
API_PASSWORD = os.environ.get('CMI_API_PASSWORD', '')
# The shops as seen from inside the network: "public=internal,..."
SHOP_HOSTS = dict(pair.split('=', 1) for pair in os.environ.get('SHOP_HOSTS', '').split(',') if '=' in pair)

LOCK = threading.RLock()
STATE = {'orders': {}, 'api_log': []}


def cmi_now(offset=0):
    moment = datetime.now(timezone.utc) + timedelta(seconds=offset)
    return moment.astimezone(ZoneInfo('Africa/Casablanca')).strftime('%Y-%m-%d %H:%M:%S') + '.000'


def new_id(prefix):
    return prefix + secrets.token_hex(5).upper()


def order(oid):
    return STATE['orders'].setdefault(oid, {'ops': []})


def payment_operation(ops):
    """ The payment operation (CHARGE_TYPE_CD S) of an OrderId. """
    for op in reversed(ops):
        if op['type'] == 'S':
            return op
    return None


def post_to_shop(url, fields):
    parts = urllib.parse.urlsplit(url)
    target = urllib.parse.urlunsplit(('http', SHOP_HOSTS.get(parts.netloc, parts.netloc), parts.path, parts.query, ''))
    request = urllib.request.Request(target, data=urllib.parse.urlencode(fields).encode(), method='POST',
                                     headers={'Host': parts.netloc, 'Content-Type': 'application/x-www-form-urlencoded'})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return {'status': response.status, 'body': response.read().decode('utf-8', 'replace').strip()}
    except urllib.error.HTTPError as error:
        return {'status': error.code, 'body': error.read().decode('utf-8', 'replace').strip()}
    except OSError as error:
        return {'status': 0, 'body': str(error)}


def capture_preauth(oid, minor=None):
    for op in order(oid)['ops']:
        if op['type'] == 'S' and op['stat'] == 'A':
            op.update(stat='C', capture=op['amount'] if minor is None else minor, transid=new_id('P'))


def xml_answer(fields, extra=None, history=()):
    out = '<?xml version="1.0" encoding="ISO-8859-9"?><CC5Response>'
    out += ''.join('<%s>%s</%s>' % (k, html.escape(str(v), quote=False), k) for k, v in fields.items())
    if extra or history:
        out += '<Extra>'
        out += ''.join('<%s>%s</%s>' % (k, html.escape(str(v), quote=False), k) for k, v in (extra or {}).items())
        out += ''.join('<TRX%d>%s</TRX%d>' % (i + 1, html.escape(line, quote=False), i + 1) for i, line in enumerate(history))
        out += '</Extra>'
    return out + '</CC5Response>'


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, fmt, *args):
        print('%s %s' % (self.command, fmt % args), flush=True)

    def send(self, body, status=200, content_type='text/html; charset=utf-8', headers=()):
        data = body.encode('utf-8') if isinstance(body, str) else body
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(data)))
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def body(self):
        return self.rfile.read(int(self.headers.get('Content-Length') or 0))

    def form(self):
        return dict(urllib.parse.parse_qsl(self.body().decode('utf-8'), keep_blank_values=True))

    def json_body(self):
        raw = self.body()
        return json.loads(raw or b'{}')

    def do_GET(self):
        self.route()

    def do_POST(self):
        self.route()

    def route(self):
        url = urllib.parse.urlsplit(self.path)
        query = dict(urllib.parse.parse_qsl(url.query))
        handler = {
            '/fim/est3Dgate': self.payment_page, '/mock/pay': self.pay, '/fim/api': self.api,
            '/mock/state': lambda: self.state_(query), '/mock/reset': self.reset, '/mock/back-office': self.back_office,
            '/mock/seed': self.seed, '/mock/callback': lambda: self.callback(query), '/mock/sign': self.sign,
            '/mock/age': self.age,
        }.get(url.path)
        if not handler:
            return self.send('{"error":"not found"}', 404, 'application/json')
        if url.path in ('/mock/pay', '/mock/callback'):
            return handler()  # they wait for the shop, which may call the API meanwhile
        with LOCK:
            return handler()

    # ── Payment page ─────────────────────────────────────────────────────
    def payment_page(self):
        fields = self.form()
        if not secrets.compare_digest(protocol.request_hash(fields, STORE_KEY), fields.get('hash', '')):
            return self.send('<h1>Mock CMI: invalid request signature</h1><pre>%s</pre>' % html.escape(json.dumps(list(fields))), 400)
        oid = fields['oid']
        order(oid)['request'] = fields
        e = lambda v: html.escape(str(v or ''))  # noqa: E731
        converted = ' (%s %s)' % (e(fields.get('amountCur')), e(fields.get('symbolCur'))) if 'amountCur' in fields else ''
        self.send(
            '<!doctype html><meta charset="utf-8"><title>Mock CMI payment</title>'
            '<body style="font-family:sans-serif;max-width:640px;margin:40px auto"><h1>Mock CMI payment page</h1>'
            f'<p id="summary">OrderId <b id="oid">{e(oid)}</b> &middot; <b id="amount">{e(fields.get("amount"))}</b> '
            f'(currency {e(fields.get("currency"))}){converted} &middot; client {e(fields.get("clientid"))} &middot; '
            f'{e(fields.get("storetype"))} &middot; lang {e(fields.get("lang"))}</p>'
            f'<p>Customer: {e(fields.get("BillToName"))} &middot; {e(fields.get("email"))} &middot; tel {e(fields.get("tel"))}</p>'
            f'<form method="post" action="/mock/pay"><input type="hidden" name="oid" value="{e(oid)}">'
            '<button name="outcome" value="approve" id="approve">Approve</button> '
            '<button name="outcome" value="decline" id="decline">Decline</button> '
            '<button name="outcome" value="cancel" id="cancel">Cancel</button>'
            '<p><label><input type="checkbox" name="no_callback" value="1"> Lose the server callback</label></p>'
            '</form></body>')

    def pay(self):
        data = self.form()
        oid, outcome = data.get('oid', ''), data.get('outcome', '')
        request = order(oid).get('request')
        if not request:
            return self.send('unknown oid', 404, 'text/plain')
        if outcome == 'cancel':
            return self.send('', 302, headers=[('Location', request['shopurl'])])
        approved = outcome == 'approve'
        trans_id = new_id('T')
        result = {k: v for k, v in request.items() if k != 'hash'}
        result.update({
            'Response': 'Approved' if approved else 'Declined',
            'ProcReturnCode': '00' if approved else '05',
            'ErrMsg': '' if approved else 'Not sufficient funds',
            'TransId': trans_id,
            'AuthCode': str(random.randint(100000, 999999)) if approved else '',
            'HostRefNum': str(random.randint(10**11, 10**12 - 1)),
            'ReturnOid': oid,
            'MaskedPan': '411111***1111',
            'EXTRA.CARDBRAND': 'VISA',
            'mdStatus': '1',
            'EXTRA.TRXDATE': datetime.now().strftime('%Y%m%d %H:%M:%S'),
        })
        result['HASH'] = protocol.callback_hash(result, STORE_KEY)
        minor = round(float(request['amount']) * 100)
        order(oid)['ops'].append({'type': 'S', 'stat': 'A' if approved else 'D', 'amount': minor, 'capture': 0,
                                  'date': cmi_now(), 'transid': trans_id, 'hostref': result['HostRefNum'],
                                  'auth': result['AuthCode']})
        callback = None
        if not data.get('no_callback') and request.get('CallbackResponse') == 'true' and request.get('callbackUrl'):
            callback = post_to_shop(request['callbackUrl'], result)
            if approved and callback['body'] == 'ACTION=POSTAUTH':
                capture_preauth(oid)  # CMI captures by itself, under a new TransId
        order(oid)['last_result'] = result
        order(oid).setdefault('callbacks', []).append(callback)
        target = request['okUrl'] if approved else request['failUrl']
        inputs = ''.join('<input type="hidden" name="%s" value="%s">' % (html.escape(k), html.escape(str(v))) for k, v in result.items())
        auto = '<script>setTimeout(function(){document.getElementById("back").submit();}, 800);</script>' \
            if request.get('AutoRedirect', 'true') == 'true' else ''
        answer = '%s %s' % (callback['status'], callback['body']) if callback else 'none'
        self.send('<!doctype html><meta charset="utf-8"><title>Mock CMI result</title>'
                  f'<body style="font-family:sans-serif;max-width:640px;margin:40px auto"><p id="callback">Callback answer: <b>{html.escape(answer)}</b></p>'
                  f'<form id="back" method="post" action="{html.escape(target)}">{inputs}<button id="return">Return to the shop</button></form>{auto}')

    # ── XML API ──────────────────────────────────────────────────────────
    def api(self):
        try:
            root = ET.fromstring(self.body())
        except ET.ParseError:
            root = None
        reply = lambda *args: self.send(xml_answer(*args), content_type='text/xml; charset=UTF-8')  # noqa: E731
        if root is None or root.findtext('Name') != API_USER or root.findtext('Password') != API_PASSWORD:
            return reply({'Response': 'Error', 'ProcReturnCode': '99', 'ErrMsg': 'Authentication failed'})
        oid = root.findtext('OrderId') or ''
        extra = root.find('Extra')
        rtype = 'ORDERSTATUS' if extra is not None and extra.find('ORDERSTATUS') is not None else \
            'ORDERHISTORY' if extra is not None and extra.find('ORDERHISTORY') is not None else root.findtext('Type') or ''
        ops = STATE['orders'].get(oid, {}).get('ops', [])
        STATE['api_log'].append('%s %s %s' % (rtype, oid, root.findtext('Total') or ''))
        if STATE.get('api_down'):
            return self.send('<html><body>Service Unavailable</body></html>', 503)

        if rtype == 'ORDERSTATUS':
            last = None
            for op in ops:  # the last successful transaction (or the last attempt when none succeeded)
                if op['stat'] != 'D' or last is None or last['stat'] == 'D':
                    last = op
            if last is None:
                return reply({'ErrMsg': 'No record found for ' + oid, 'ProcReturnCode': '99', 'Response': 'Declined', 'OrderId': oid})
            return reply(
                {'ErrMsg': 'Record(s) found for ' + oid, 'ProcReturnCode': '05' if last['stat'] == 'D' else '00',
                 'Response': 'Approved', 'OrderId': oid, 'TransId': last['transid']},
                {'AUTH_CODE': last['auth'], 'HOST_REF_NUM': last['hostref'], 'AUTH_DTTM': last['date'], 'TRANS_ID': last['transid'],
                 'CHARGE_TYPE_CD': last['type'], 'TRANS_STAT': last['stat'], 'ORIG_TRANS_AMT': last['amount'],
                 'CAPTURE_AMT': last['capture']})
        if rtype == 'ORDERHISTORY':
            lines = [' '.join(str(x) for x in (op['type'], op['stat'], op['amount'], op['capture'], op['date'], op['date'],
                                               op['hostref'], op['auth'] or '1', '00', op['transid'])) for op in ops]
            return reply({'ErrMsg': '', 'ProcReturnCode': '00', 'Response': 'Approved', 'OrderId': oid}, {'TRXCOUNT': len(lines)}, lines)

        payment = payment_operation(ops)
        trans_id = new_id('X')
        decline = lambda message: reply({'OrderId': oid, 'Response': 'Declined', 'ProcReturnCode': '99', 'ErrMsg': message})  # noqa: E731
        if payment is None:
            return decline('No such order')
        total = root.findtext('Total')
        if rtype == 'PostAuth':
            if payment['stat'] != 'A':
                return decline('Not a preauthorization')
            payment.update(stat='C', capture=round(float(total) * 100) if total else payment['amount'], transid=trans_id)
        elif rtype == 'Void':
            if payment['stat'] != 'A':
                return decline('Cannot void')
            payment.update(stat='V', transid=trans_id)
        elif rtype == 'Credit':
            refunded = sum(op['capture'] for op in ops if op['type'] == 'C' and op['stat'] == 'C')
            amount = round(float(total or 0) * 100)
            if payment['stat'] not in ('C', 'S') or amount <= 0 or refunded + amount > payment['capture']:
                return decline('Credit amount exceeds captured amount')
            if root.findtext('Currency') != STATE['orders'][oid].get('request', {}).get('currency', '504'):
                return decline('Wrong currency')
            ops.append({'type': 'C', 'stat': 'C', 'amount': amount, 'capture': amount, 'date': cmi_now(), 'transid': trans_id,
                        'hostref': str(random.randint(10**11, 10**12 - 1)), 'auth': ''})
        else:
            return decline('Unknown type ' + rtype)
        return reply({'OrderId': oid, 'Response': 'Approved', 'ProcReturnCode': '00', 'ErrMsg': '', 'TransId': trans_id,
                      'HostRefNum': str(random.randint(10**11, 10**12 - 1)), 'AuthCode': str(random.randint(100000, 999999))})

    # ── Test helpers ─────────────────────────────────────────────────────
    def json(self, value, status=200):
        return self.send(json.dumps(value), status, 'application/json')

    def state_(self, query):
        oid = query.get('oid')
        return self.json(STATE['orders'].get(oid) if oid else STATE)

    def reset(self):
        STATE.clear()
        STATE.update({'orders': {}, 'api_log': []})
        return self.json({'ok': True})

    def back_office(self):
        """ An operation made by the merchant in the CMI back office, or API availability. """
        data = self.json_body()
        if data.get('action') == 'api_down':
            STATE['api_down'] = bool(data.get('value', True))
            return self.json({'api_down': STATE['api_down']})
        oid = data['oid']
        ops = order(oid)['ops']
        if data['action'] == 'refund':
            ops.append({'type': 'C', 'stat': 'C', 'amount': int(data['amount']), 'capture': int(data['amount']),
                        'date': cmi_now(), 'transid': new_id('B'), 'hostref': '1', 'auth': ''})
        else:
            payment = payment_operation(ops)
            payment.update(stat='C' if data['action'] == 'capture' else 'V', capture=payment['amount'], transid=new_id('B'))
        return self.json(order(oid))

    def seed(self):
        """ Another website's transaction under an OrderId (collision test). """
        data = self.json_body()
        order(data['oid'])['ops'].append({
            'type': 'S', 'stat': data.get('stat', 'C'), 'amount': int(data['amount']),
            'capture': int(data['amount']) if data.get('stat', 'C') != 'A' else 0,
            'date': cmi_now(-86400 * int(data.get('days_ago', 30))), 'transid': new_id('F'), 'hostref': '2', 'auth': '777777'})
        return self.json(order(data['oid']))

    def age(self):
        """ Make the pre-authorization of an OrderId older (days). """
        data = self.json_body()
        for op in order(data['oid'])['ops']:
            if op['type'] == 'S':
                op['date'] = cmi_now(-86400 * int(data['days']))
        return self.json(order(data['oid']))

    def callback(self, query):
        """ CMI sends its server callback (again) with the last result of an OrderId. """
        oid = query.get('oid', '')
        result, request = order(oid).get('last_result'), order(oid).get('request')
        if not result or not request:
            return self.json({'error': 'unknown oid'}, 404)
        answer = post_to_shop(request['callbackUrl'], result)
        if answer['body'] == 'ACTION=POSTAUTH':
            capture_preauth(oid)
        return self.json(answer)

    def sign(self):
        """ Sign arbitrary callback fields with the store key (harness). """
        fields = self.json_body()
        fields.pop('HASH', None)
        fields['HASH'] = protocol.callback_hash(fields, STORE_KEY)
        return self.json(fields)


if __name__ == '__main__':
    print('Mock CMI listening on :8000', flush=True)
    ThreadingHTTPServer(('0.0.0.0', 8000), Handler).serve_forever()
