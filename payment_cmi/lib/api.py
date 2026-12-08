# Part of the CMI payment provider for Odoo. See LICENSE file for full copyright and licensing details.
"""Reading the answers of CMI's XML API (CC5Response).

CMI's answers are flat: a <CC5Response> root, simple elements, and one <Extra> element whose
children are simple elements too. The reader below handles exactly that shape, with no XML
library: it refuses DOCTYPE and entity declarations, so no entity expansion (XXE, "billion
laughs") can happen (from the cmi-python SDK, MIT).
"""

import re

FIELDS = ('Response', 'ProcReturnCode', 'ErrMsg', 'OrderId', 'TransId', 'HostRefNum', 'AuthCode')
EXTRA_FIELDS = ('TRANS_STAT', 'CHARGE_TYPE_CD', 'AUTH_CODE', 'TRANS_ID', 'HOST_REF_NUM', 'CAPTURE_AMT',
                'ORIG_TRANS_AMT', 'CAPTURE_DTTM', 'AUTH_DTTM', 'PAN', 'ORDERSTATUS')


class CmiApiError(Exception):
    """CMI's API could not be reached or its answer could not be read."""


_NAME = re.compile(r'[A-Za-z_][\w.:\-]*', re.ASCII)
_ENTITY = re.compile(r'&(#x[0-9a-fA-F]+|#[0-9]+|lt|gt|amp|quot|apos);')
_NAMED = {'lt': '<', 'gt': '>', 'amp': '&', 'quot': '"', 'apos': "'"}


def _decode_entities(text):
    def decode(match):
        entity = match.group(1)
        if entity in _NAMED:
            return _NAMED[entity]
        code = int(entity[2:], 16) if entity[1] == 'x' else int(entity[1:], 10)
        try:
            return chr(code)
        except (ValueError, OverflowError):
            raise CmiApiError("The CMI answer contains an invalid character reference.") from None
    return _ENTITY.sub(decode, text) if '&' in text else text


class _Element:
    __slots__ = ('name', 'parts', 'children')

    def __init__(self, name):
        self.name = name
        self.parts = []
        self.children = []

    @property
    def text(self):
        return ''.join(self.parts)


def _not_well_formed(detail):
    return CmiApiError("The CMI answer is not well-formed XML (%s)." % detail)


def parse_cc5(xml):
    """Read a CC5Response into (fields, extra). Values are entity-decoded and trimmed of spaces
    and line breaks (tabs kept: ORDERHISTORY lines are tab-separated)."""
    source = xml[1:] if xml.startswith('﻿') else xml
    root = _Element('#document')
    stack = [root]
    length = len(source)
    i = 0
    while i < length:
        lt = source.find('<', i)
        text_end = length if lt == -1 else lt
        if text_end > i:
            stack[-1].parts.append(_decode_entities(source[i:text_end]))
        if lt == -1:
            break
        if source.startswith('<!--', lt):
            end = source.find('-->', lt + 4)
            if end == -1:
                raise _not_well_formed("unclosed comment")
            i = end + 3
            continue
        if source.startswith('<![CDATA[', lt):
            end = source.find(']]>', lt + 9)
            if end == -1:
                raise _not_well_formed("unclosed CDATA section")
            stack[-1].parts.append(source[lt + 9:end])
            i = end + 3
            continue
        if source.startswith('<?', lt):
            end = source.find('?>', lt + 2)
            if end == -1:
                raise _not_well_formed("unclosed processing instruction")
            i = end + 2
            continue
        if source.startswith('<!', lt):
            raise CmiApiError("The CMI answer contains a DOCTYPE or ENTITY declaration, which is refused.")

        gt = source.find('>', lt + 1)
        if gt == -1:
            raise _not_well_formed("unclosed tag")
        next_lt = source.find('<', lt + 1)
        if next_lt != -1 and next_lt < gt:
            raise _not_well_formed('"<" inside a tag')
        start, end = lt + 1, gt
        while start < end and source[start] in ' \t\n\r':
            start += 1
        closing = start < end and source[start] == '/'
        if closing:
            start += 1
        while start < end and source[end - 1] in ' \t\n\r':
            end -= 1
        self_closing = not closing and end > start and source[end - 1] == '/'
        if self_closing:
            end -= 1
        name_end = start
        while name_end < end and source[name_end] not in ' \t\n\r':
            name_end += 1
        name = source[start:name_end]
        if not _NAME.fullmatch(name):
            raise _not_well_formed("invalid tag")
        current = stack[-1]
        if closing:
            if current.name != name or len(stack) == 1:
                raise _not_well_formed("unexpected </%s>" % name)
            stack.pop()
        else:
            element = _Element(name)
            current.children.append(element)
            if not self_closing:
                stack.append(element)
        i = gt + 1

    if len(stack) != 1:
        raise _not_well_formed("<%s> is not closed" % stack[-1].name)
    top = root.children
    if len(top) != 1 or root.text.strip():
        raise CmiApiError("The CMI answer must have exactly one root element.")
    if top[0].name != 'CC5Response':
        raise CmiApiError("Expected a <CC5Response>, got <%s>." % top[0].name)
    fields, extra = {}, {}
    for child in top[0].children:
        if child.name == 'Extra':
            for item in child.children:
                extra[item.name] = item.text.strip(' \n\r')
        else:
            fields[child.name] = child.text.strip(' \n\r')
    return fields, extra


def _clean(value):
    """A value as WooCommerce's sanitize_text_field() leaves it: one line, trimmed."""
    return re.sub(r'\s+', ' ', value or '').strip()


def parse_response(body):
    """CMI's answer as one flat dict, like the WooCommerce module: the main fields, the
    <Extra> fields, HISTORY (the ORDERHISTORY lines TRX1..TRXn, in order) and the values
    found in the ORDERSTATUS text when <Extra> doesn't list them.

    :raise CmiApiError: empty, HTML or unreadable answer.
    """
    body = (body or '').strip()
    if not body:
        raise CmiApiError("CMI's API returned an empty answer. Check the CMI API URL in the settings.")
    lowered = body[:2000].lower()
    if '<html' in lowered or '<!doctype' in lowered or '<head' in lowered:
        raise CmiApiError(
            "CMI's API returned an HTML page instead of XML. The \"CMI API URL\" must be the XML API "
            "address (for example https://testpayment.cmi.co.ma/fim/api), not the payment page "
            "(which ends with est3Dgate).")
    fields, extra = parse_cc5(body)

    result = {name: _clean(fields.get(name, '')) for name in FIELDS}
    for name in EXTRA_FIELDS:
        result[name] = _clean(extra.get(name, ''))
    numbered = []
    for key, value in extra.items():
        match = re.fullmatch(r'TRX([0-9]+)', key)
        if match and value.strip():
            numbered.append((int(match.group(1)), _clean(value)))
    result['HISTORY'] = [line for _, line in sorted(numbered)]

    # Aliases of <Extra> at the root when the root leaves them empty.
    for root_name, extra_name in (('AuthCode', 'AUTH_CODE'), ('TransId', 'TRANS_ID'), ('HostRefNum', 'HOST_REF_NUM')):
        if not result[root_name] and result[extra_name]:
            result[root_name] = result[extra_name]

    # Some answers only give the status as text: "ORD_ID:x CHARGE_TYPE_CD:S TRANS_STAT:A ...".
    status_text = result['ORDERSTATUS']
    if status_text:
        patterns = {
            'TRANS_STAT': r'TRANS_STAT:([A-Za-z0-9_]+)',
            'CHARGE_TYPE_CD': r'CHARGE_TYPE_CD:([A-Za-z0-9_]+)',
            'CAPTURE_AMT': r'CAPTURE_AMT:([0-9.]+)',
            'ORIG_TRANS_AMT': r'ORIG_TRANS_AMT:([0-9]+)',
            'AUTH_DTTM': r'AUTH_DTTM:(\d{4}-\d{2}-\d{2} [0-9:.]+)',
            'TRANS_ID': r'TRANS_ID:([A-Za-z0-9]+)',
        }
        for name, pattern in patterns.items():
            if not result[name]:
                match = re.search(pattern, status_text, re.IGNORECASE)
                if match:
                    value = match.group(1).strip()
                    result[name] = value.upper() if name in ('TRANS_STAT', 'CHARGE_TYPE_CD') else value

    if not result['Response'] and not result['ProcReturnCode']:
        raise CmiApiError("CMI's API returned an unexpected answer: %s" % _clean(re.sub(r'<[^>]+>', ' ', body))[:150])
    return result


def decode_body(raw, content_type=''):
    """Text of an API answer, in the encoding its XML prolog or HTTP header declares."""
    if isinstance(raw, str):
        return raw
    encoding = None
    match = re.match(rb'\s*<\?xml[^>]*encoding=["\']([A-Za-z0-9._-]+)["\']', raw)
    if match:
        encoding = match.group(1).decode('ascii')
    elif 'charset=' in (content_type or ''):
        encoding = content_type.split('charset=', 1)[1].split(';')[0].strip(' "\'')
    try:
        return raw.decode(encoding or 'utf-8')
    except (LookupError, UnicodeDecodeError):
        return raw.decode('utf-8', 'replace')
