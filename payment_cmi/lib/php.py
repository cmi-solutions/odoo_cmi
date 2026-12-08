# Part of the CMI payment provider for Odoo. See LICENSE file for full copyright and licensing details.
"""PHP functions used by CMI's reference scripts, reproduced byte for byte so that the
signatures computed here match CMI's (from the cmi-python SDK, MIT)."""

import re
from html.entities import name2codepoint

# name2codepoint is the HTML 4.01 entity table, the one PHP's html_entity_decode() uses by
# default (252 names, no &apos;).
_ENTITY = re.compile(r"&(?:#([0-9]+)|#[xX]([0-9a-fA-F]+)|([A-Za-z][A-Za-z0-9]*));")
_PHP_TRIM = " \t\n\r\0\x0b"


def php_trim(value):
    """PHP's trim(): unlike str.strip(), it keeps non-breaking and Unicode spaces."""
    return value.strip(_PHP_TRIM)


def _is_decodable_code_point(cp):
    """Code points PHP decodes from numeric entities with the HTML 4.01 doctype."""
    if cp in (0x09, 0x0A, 0x0D):
        return True
    if 0x20 <= cp <= 0x7E:
        return True
    return 0xA0 <= cp <= 0x10FFFF and not 0xD800 <= cp <= 0xDFFF


def _decode_entity(match):
    dec, hexa, name = match.group(1), match.group(2), match.group(3)
    if name is not None:
        cp = name2codepoint.get(name)
        return match.group(0) if cp is None else chr(cp)
    cp = int(dec, 10) if dec is not None else int(hexa, 16)
    return chr(cp) if _is_decodable_code_point(cp) else match.group(0)


def php_html_entity_decode(value):
    """PHP's html_entity_decode($value, ENT_QUOTES, 'UTF-8') with the HTML 4.01 table."""
    if "&" not in value:
        return value
    return _ENTITY.sub(_decode_entity, value)


_TRAILING_NEWLINE = re.compile(r"\n(?=\n?\Z)")


def php_strip_trailing_newline(value):
    """CMI's callback.php preg_replace("/\\n$/", "", $value): PCRE $ also matches before a
    final newline."""
    return _TRAILING_NEWLINE.sub("", value)


def _is_digit(c):
    return 0x30 <= c <= 0x39


def _is_space(c):
    return c == 0x20 or 0x09 <= c <= 0x0D


def _to_upper(c):
    return c - 0x20 if 0x61 <= c <= 0x7A else c


def php_strnatcasecmp(left, right):
    """PHP's strnatcasecmp() (ext/standard/strnatcmp.c), on the UTF-8 bytes of both strings.

    natcasesort() orders the signed field names with it: "item2" before "item10", letters
    compared in upper case (so "_" sorts after letters).
    """
    a = left.encode("utf-8", "surrogatepass")
    b = right.encode("utf-8", "surrogatepass")
    la, lb = len(a), len(b)
    if la == 0 or lb == 0:
        return 0 if la == lb else (1 if la > lb else -1)

    pos = [0, 0]

    def at(buf, i):
        return buf[i] if i < len(buf) else 0

    def compare_right():
        bias = 0
        while True:
            a_end = pos[0] == la or not _is_digit(a[pos[0]])
            b_end = pos[1] == lb or not _is_digit(b[pos[1]])
            if a_end and b_end:
                return bias
            if a_end:
                return -1
            if b_end:
                return 1
            if a[pos[0]] < b[pos[1]] and not bias:
                bias = -1
            elif a[pos[0]] > b[pos[1]] and not bias:
                bias = 1
            pos[0] += 1
            pos[1] += 1

    def compare_left():
        while True:
            a_end = pos[0] == la or not _is_digit(a[pos[0]])
            b_end = pos[1] == lb or not _is_digit(b[pos[1]])
            if a_end and b_end:
                return 0
            if a_end:
                return -1
            if b_end:
                return 1
            if a[pos[0]] < b[pos[1]]:
                return -1
            if a[pos[0]] > b[pos[1]]:
                return 1
            pos[0] += 1
            pos[1] += 1

    leading = True
    while True:
        ca = at(a, pos[0])
        cb = at(b, pos[1])

        while leading and ca == 0x30 and pos[0] + 1 < la and _is_digit(a[pos[0] + 1]):
            pos[0] += 1
            ca = at(a, pos[0])
        while leading and cb == 0x30 and pos[1] + 1 < lb and _is_digit(b[pos[1] + 1]):
            pos[1] += 1
            cb = at(b, pos[1])
        leading = False

        while _is_space(ca):
            pos[0] += 1
            ca = at(a, pos[0])
        while _is_space(cb):
            pos[1] += 1
            cb = at(b, pos[1])

        if _is_digit(ca) and _is_digit(cb):
            fractional = ca == 0x30 or cb == 0x30
            result = compare_left() if fractional else compare_right()
            if result != 0:
                return result
            if pos[0] == la and pos[1] == lb:
                return 0
            if pos[0] == la:
                return -1
            if pos[1] == lb:
                return 1
            ca = at(a, pos[0])
            cb = at(b, pos[1])

        ca = _to_upper(ca)
        cb = _to_upper(cb)
        if ca < cb:
            return -1
        if ca > cb:
            return 1

        pos[0] += 1
        pos[1] += 1
        if pos[0] >= la and pos[1] >= lb:
            return 0
        if pos[0] >= la:
            return -1
        if pos[1] >= lb:
            return 1
