# Part of the CMI payment provider for Odoo. See LICENSE file for full copyright and licensing details.
"""CMI message formats: signatures ("ver3" hash), cleaned values and API request XML.

The signature rules follow CMI's reference PHP scripts (2.SendData.php and callback.php), like
the WooCommerce, PrestaShop and Magento CMI modules 2.0.0.
"""

import base64
import hashlib
import hmac
import re
import unicodedata
from decimal import ROUND_HALF_UP, Decimal
from functools import cmp_to_key

from .php import php_html_entity_decode, php_strip_trailing_newline, php_strnatcasecmp, php_trim

OID_MAX_LENGTH = 64
MAD_ISO_NUMBER = '504'

_natcase_key = cmp_to_key(php_strnatcasecmp)


# ── Amounts ──────────────────────────────────────────────────────────────

def round2(amount):
    """Round half away from zero to 2 decimals, like PHP's round() (Python's round() is
    banker's rounding)."""
    return float(Decimal(repr(float(amount))).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))


def format_amount(amount):
    """"150.00": the amount format CMI expects."""
    return '%.2f' % round2(amount)


def amount_matches(approved, sent):
    """Whether the amount in a CMI answer is the amount sent (to the cent)."""
    if sent <= 0:
        return False
    return abs(round2(approved) - round2(sent)) <= 0.009


def is_approved(fields):
    """Whether a signed CMI result reports an approved payment: ProcReturnCode 00, and Response
    Approved when CMI sends it (another Response, such as Declined or Error, is never an
    approval)."""
    if str(fields.get('ProcReturnCode', '')).strip() != '00':
        return False
    response = str(fields.get('Response', '')).strip().lower()
    return response in ('', 'approved')


# ── Signatures ───────────────────────────────────────────────────────────

def _escape(value):
    return value.replace('\\', '\\\\').replace('|', '\\|')


def _hash(fields, store_key, prepare):
    plain = ''
    for name in sorted((str(n) for n in fields), key=_natcase_key):
        if name.lower() in ('hash', 'encoding'):
            continue
        plain += _escape(prepare(fields[name])) + '|'
    plain += _escape(store_key or '')
    return base64.b64encode(hashlib.sha512(plain.encode('utf-8')).digest()).decode('ascii')


def _text(value):
    if value is None:
        return ''
    if isinstance(value, (list, tuple)):  # a repeated field keeps its last value, like PHP
        value = value[-1] if value else ''
    return str(value)


def request_hash(fields, store_key):
    """Signature of the payment request posted to CMI, as CMI's 2.SendData.php computes it:
    fields in natural order, values trimmed, "hash" and "encoding" left out. The form must
    post the same trimmed values."""
    return _hash(fields, store_key, lambda value: php_trim(_text(value)))


def callback_hash(fields, store_key):
    """Signature CMI puts on a callback or customer return: one trailing line break removed
    and HTML entities decoded, nothing trimmed."""
    def prepare(value):
        return php_html_entity_decode(php_strip_trailing_newline(_text(value)))
    return _hash(fields, store_key, prepare)


def is_valid_callback(fields, store_key):
    """Whether a callback or customer return carries CMI's signature (constant-time compare)."""
    received = ''
    for name, value in fields.items():
        if str(name).lower() == 'hash':
            received = _text(value)
    if not received or not store_key:
        return False
    return hmac.compare_digest(callback_hash(fields, store_key).encode(), received.encode())


def is_valid_store_key(key):
    """CMI rule: the Store Key must not contain the word "SKS", in any letter case."""
    return 'sks' not in (key or '').lower()


# ── Cleaned values ───────────────────────────────────────────────────────

# Letters PHP's htmlentities() turns into an entity that CMI's str_without_accents() reduces
# to plain letters, besides the usual accent entities.
_SPECIAL_LETTERS = {
    'Æ': 'AE', 'æ': 'ae', 'Œ': 'OE', 'œ': 'oe', 'ß': 'sz', 'Ø': 'O', 'ø': 'o', 'ð': 'e',
}
_KEPT = re.compile(r'[a-zA-Z0-9_ -]', re.ASCII)
_LETTER = re.compile(r'[a-zA-Z]', re.ASCII)
_COMBINING = re.compile('[̀-ͯ]')
_SPACES = re.compile(r'\s+')
_DOCUMENT = re.compile(r'(document)[\s\S]', re.ASCII | re.IGNORECASE)


def _is_accent_entity_letter(char):
    code = ord(char)
    return 0xC0 <= code <= 0xFF or code in (0x160, 0x161, 0x178)


def without_accents(text):
    """CMI's str_without_accents(): accents removed (é -> e, Æ -> AE), every character other
    than a-z, A-Z, 0-9, "_", space and "-" dropped, spaces collapsed. Text with no Latin
    letter, such as Arabic, comes out empty."""
    out = []
    for char in text or '':
        if _KEPT.fullmatch(char):
            out.append(char)
        elif char in _SPECIAL_LETTERS:
            out.append(_SPECIAL_LETTERS[char])
        elif _is_accent_entity_letter(char):
            base = _COMBINING.sub('', unicodedata.normalize('NFD', char))
            if _LETTER.fullmatch(base):
                out.append(base)
        elif char.isspace():
            out.append(' ')
    return _SPACES.sub(' ', ''.join(out)).strip()


def has_latin_name(name):
    """Whether a customer name keeps at least one Latin letter or digit for CMI."""
    return without_accents(name).strip(' -_') != ''


def clean_phone(phone):
    """Digits and spaces, with a leading "+" kept."""
    phone = (phone or '').strip()
    plus = '+' if phone.startswith('+') else ''
    return plus + re.sub(r'[^0-9 ]', '', phone).strip()


def clean_text(value, max_length=255):
    """Free text sent to CMI: trimmed, without < > ' " and cut to max_length. CMI's anti-XSS
    filter changes the character after "document" into "."; doing it here keeps the posted
    value and the signed value identical."""
    value = re.sub(r'[<>\'"]', '', (value or '').strip())[:max_length]
    return _DOCUMENT.sub(r'\1.', value)


def sanitize_oid(raw_oid):
    """An order identifier CMI accepts: letters, digits, "-" and "_", 64 characters at most."""
    ascii_text = unicodedata.normalize('NFKD', raw_oid or '').encode('ascii', 'ignore').decode()
    return re.sub(r'[^a-zA-Z0-9_-]', '', ascii_text)[:OID_MAX_LENGTH]


def is_well_formed_oid(oid):
    return bool(re.fullmatch(r'[A-Za-z0-9_-]{1,%d}' % OID_MAX_LENGTH, oid or ''))


def log_safe(value, max_length=64):
    """A value received from outside, made safe for a log line: no line breaks or other control
    characters (they could forge log entries), and cut to max_length."""
    text = ''.join(char if char.isprintable() else '?' for char in str('' if value is None else value))
    return text if len(text) <= max_length else text[:max_length] + '...'


# ── XML API requests ─────────────────────────────────────────────────────

_INVALID_XML_CHARS = re.compile('[\x00-\x08\x0b\x0c\x0e-\x1f￾￿]')


def escape_xml(value):
    value = _INVALID_XML_CHARS.sub('', str(value))
    return (value.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
            .replace('"', '&quot;').replace("'", '&apos;'))


def xml_request(request_type, username, password, client_id, order_id, total=None, currency=None):
    """XML request for CMI's API (CC5Request), every value escaped.

    :param str request_type: PostAuth, Void, Credit, ORDERSTATUS or ORDERHISTORY.
    :param str total: amount in MAD ("150.00"): partial PostAuth, Credit (required).
    :param str currency: ISO number of the currency, for Credit ("504").
    :return: the XML, or None for an unknown type.
    """
    e = escape_xml
    head = ('<?xml version="1.0" encoding="UTF-8"?><CC5Request>'
            '<Name>%s</Name><Password>%s</Password><ClientId>%s</ClientId>'
            % (e(username), e(password), e(client_id)))
    oid = '<OrderId>%s</OrderId>' % e(order_id)
    if request_type == 'Void':
        return head + '<Type>Void</Type>' + oid + '</CC5Request>'
    if request_type == 'PostAuth':
        return (head + '<Type>PostAuth</Type>' + oid
                + ('<Total>%s</Total>' % e(total) if total is not None else '')
                + '</CC5Request>')
    if request_type == 'Credit':
        return (head + '<Type>Credit</Type><Total>%s</Total><Currency>%s</Currency>'
                % (e(total or ''), e(currency or MAD_ISO_NUMBER)) + oid + '</CC5Request>')
    if request_type in ('ORDERSTATUS', 'ORDERHISTORY'):
        return head + oid + '<Extra><%s>QUERY</%s></Extra></CC5Request>' % (request_type, request_type)
    return None
