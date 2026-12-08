# Part of the CMI payment provider for Odoo. See LICENSE file for full copyright and licensing details.
"""Rules that protect CMI back-office operations against order-ID collisions.

CMI's Void, PostAuth and Credit requests identify a transaction by OrderId only. When the
merchant's CMI account is also used by another system (an older website, another shop), an
OrderId may already belong to that system's transaction. Before any operation, the module
checks with the read-only ORDERSTATUS / ORDERHISTORY queries that the transaction exists and
is this order's own payment.
"""

import re
import secrets
from datetime import datetime, timedelta, timezone

from . import protocol

OWNED = 'owned'
FOREIGN = 'foreign'
UNVERIFIED = 'unverified'

# Allowed difference between CMI's and the shop's clocks when comparing dates: wide enough for
# a time zone difference. Another site's old transactions are normally far older than this.
CLOCK_MARGIN_SECONDS = 7200
PREFIX_MAX_LENGTH = 20


# ── Order-ID prefix ──────────────────────────────────────────────────────

def generate_oid_prefix():
    """Random prefix for a new install, e.g. "OD7F3A-"."""
    return 'OD' + secrets.token_hex(2).upper() + '-'


def sanitize_oid_prefix(prefix):
    """Keep only the characters CMI accepts in an OrderId; 20 characters at most."""
    return re.sub(r'[^a-zA-Z0-9_-]', '', prefix or '')[:PREFIX_MAX_LENGTH]


def apply_oid_prefix(prefix, base):
    """Prefix + base, trimming the base (never the prefix) to CMI's 64-character limit."""
    prefix = sanitize_oid_prefix(prefix)
    return prefix + (base or '')[:protocol.OID_MAX_LENGTH - len(prefix)]


# ── CMI answers ──────────────────────────────────────────────────────────

def has_transaction(status):
    """Whether an ORDERSTATUS answer describes an actual transaction."""
    return any((status.get(key) or '').strip() for key in ('TRANS_STAT', 'TRANS_ID', 'TransId', 'ORIG_TRANS_AMT'))


def is_not_found(status):
    """Whether an ORDERSTATUS answer says no transaction exists for the OrderId.

    A customer who cancels on CMI's page leaves no transaction. CMI's wording varies ("not
    found", "No record found", ProcReturnCode 99...), so any answer without transaction data
    counts as not found. Such an answer cannot be another system's transaction either.
    """
    err_msg = (status.get('ErrMsg') or '').lower()
    response = (status.get('Response') or '').strip().lower()
    proc_code = (status.get('ProcReturnCode') or '').strip()
    if 'not found' in err_msg or 'no record' in err_msg or (response == 'error' and not proc_code):
        return True
    return not has_transaction(status)


def to_minor_units(amount):
    """MAD amount in centimes, the unit of ORIG_TRANS_AMT / CAPTURE_AMT."""
    return int(round(protocol.round2(amount) * 100))


def _cmi_timezone():
    """CMI's back-office times are Moroccan local time. Without the time zone database, UTC+1
    (Morocco outside Ramadan): the hour of difference is within the clock margin."""
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo('Africa/Casablanca')
    except Exception:  # noqa: BLE001 - no tz database on this system
        return timezone(timedelta(hours=1))


def parse_cmi_datetime(value):
    """CMI date ("2017-05-20 14:18:00.427", Moroccan time) as a Unix timestamp, or None."""
    value = re.sub(r'\.\d+$', '', (value or '').strip())
    if not value:
        return None
    try:
        local = datetime.strptime(value, '%Y-%m-%d %H:%M:%S')
    except ValueError:
        return None
    return local.replace(tzinfo=_cmi_timezone()).timestamp()


def history_tokens(lines):
    """Split ORDERHISTORY lines (TRX1..TRXn) into tokens. Each line starts with CHARGE_TYPE_CD,
    TRANS_STAT, ORIG_TRANS_AMT, CAPTURE_AMT."""
    rows = []
    for line in lines or []:
        tokens = str(line).split()
        if tokens:
            rows.append(tokens)
    return rows


def history_totals(lines):
    """Captured and refunded totals (centimes) from ORDERHISTORY lines."""
    captured = refunded = 0
    for tokens in history_tokens(lines):
        if len(tokens) < 4 or tokens[1].upper() not in ('C', 'S') or not tokens[3].isdigit():
            continue
        if tokens[0].upper() == 'S':
            captured += int(tokens[3])
        elif tokens[0].upper() == 'C':
            refunded += int(tokens[3])
    return {'captured': captured, 'refunded': refunded}


# ── Ownership ────────────────────────────────────────────────────────────

def ownership(status, history, ours):
    """Decide whether the CMI transaction behind an OrderId is this order's own payment.

    :param dict status: parsed ORDERSTATUS answer.
    :param list history: ORDERHISTORY lines (may be empty when not fetched).
    :param dict ours: ``ids`` (TransId / HostRefNum values from our signed callback and our own
        API requests), ``amount_minor`` (MAD centimes sent, or None), ``sent_at`` (timestamp of
        the first sending to CMI, or None).
    :return: OWNED, FOREIGN or UNVERIFIED.
    """
    own_ids = [str(i) for i in (ours.get('ids') or []) if i]

    # 1. Identifiers we received ourselves: the transaction carries one of them.
    if own_ids:
        cmi_ids = [status.get('TransId') or '', status.get('TRANS_ID') or '',
                   status.get('HostRefNum') or '', status.get('HOST_REF_NUM') or '']
        for tokens in history_tokens(history):
            cmi_ids.extend(tokens)
        if set(own_ids) & {i for i in cmi_ids if i}:
            return OWNED

    # 2. No identifier matches. That alone doesn't prove it is foreign: each operation gets a
    # new TransId, the PreAuth's is no longer listed after a PostAuth, and CMI itself captures
    # when answered ACTION=POSTAUTH. Compare the amount and date of the payment transaction
    # (CHARGE_TYPE_CD S), from ORDERSTATUS or, after a refund, the history.
    amount_minor = ours.get('amount_minor')
    if amount_minor is None:
        return FOREIGN if own_ids else UNVERIFIED
    candidates = []
    if (status.get('CHARGE_TYPE_CD') or '').strip().upper() != 'C':
        candidates.append(((status.get('ORIG_TRANS_AMT') or ''), (status.get('AUTH_DTTM') or '')))
    for tokens in history_tokens(history):
        if len(tokens) >= 6 and tokens[0].upper() == 'S':
            candidates.append((tokens[2], tokens[4] + ' ' + tokens[5]))
    sent_at = ours.get('sent_at')
    for cmi_amount, auth_dttm in candidates:
        cmi_amount = cmi_amount.strip()
        if not cmi_amount.isdigit() or int(cmi_amount) != int(amount_minor):
            continue
        auth_time = parse_cmi_datetime(auth_dttm)
        if sent_at is not None and auth_time is not None and auth_time < sent_at - CLOCK_MARGIN_SECONDS:
            continue
        return OWNED
    return FOREIGN


# ── Action eligibility ───────────────────────────────────────────────────

def action_block_reason(action, trans_stat, charge_type_cd):
    """Why CMI's current transaction state does not allow an action ('' when allowed).

    :param str action: confirm | void | refund
    :return: '' | not_preauthorized | already_captured | not_captured | voided | unknown_state
    """
    trans_stat = (trans_stat or '').strip().upper()
    charge_type_cd = (charge_type_cd or '').strip().upper()
    if not trans_stat:
        return 'unknown_state'
    if trans_stat == 'V':
        return 'voided'
    captured = trans_stat in ('C', 'S')
    if action == 'refund':
        # After a partial refund the last transaction is a Credit (CHARGE_TYPE_CD C): still refundable.
        return '' if captured else 'not_captured'
    if trans_stat == 'A':
        return ''
    return 'already_captured' if captured and charge_type_cd != 'C' else 'not_preauthorized'
