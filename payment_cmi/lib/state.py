# Part of the CMI payment provider for Odoo. See LICENSE file for full copyright and licensing details.
"""CMI payment states and the rules between them.

The CMI state is stored on each transaction next to Odoo's own transaction state: it says what
CMI knows (a pre-authorization to confirm, a captured payment, a refund...).
"""

INITIATED = 'initiated'
FAILED = 'failed'
CLIENT_CANCELLED = 'client_cancelled'
VOIDED = 'voided'
PRE_CONFIRMATION_REQUIRED = 'pre_confirmation_required'
CONFIRMED = 'confirmed'
PARTIALLY_REFUNDED = 'partially_refunded'
REFUNDED = 'refunded'
CAPTURE_FAILED = 'capture_failed'

SELECTION = [
    (INITIATED, "Sent to CMI"),
    (PRE_CONFIRMATION_REQUIRED, "Authorized (to confirm)"),
    (CONFIRMED, "Captured"),
    (PARTIALLY_REFUNDED, "Partially refunded"),
    (REFUNDED, "Refunded"),
    (VOIDED, "Voided"),
    (CLIENT_CANCELLED, "Cancelled by the customer"),
    (FAILED, "Failed"),
    (CAPTURE_FAILED, "Not captured (check CMI)"),
]

# Past this age, the merchant is advised to inform the customer before capturing.
PREAUTH_WARNING_DAYS = 5

# Seconds before each automatic status check of a transaction left pending.
PENDING_CHECK_DELAYS = (900, 3600, 21600)

# Seconds after a capture (answer ACTION=POSTAUTH) before checking with CMI that it really
# captured the payment (Complete Kit). The check only reads CMI's status.
CAPTURE_CHECK_DELAY = 300


def from_callback(proc_return_code, capture_manually):
    if proc_return_code != '00':
        return FAILED
    return PRE_CONFIRMATION_REQUIRED if capture_manually else CONFIRMED


def is_captured_state(state):
    return state in (CONFIRMED, PARTIALLY_REFUNDED, REFUNDED)


def preauth_warning_days(preauth_at, now):
    """Full days since the pre-authorization if it is past the warning age, else 0."""
    if not preauth_at or now - preauth_at <= PREAUTH_WARNING_DAYS * 86400:
        return 0
    return int((now - preauth_at) // 86400)


def pending_check_delay(checks_done):
    """Delay before the next automatic check, or None when all attempts have been made."""
    return PENDING_CHECK_DELAYS[checks_done] if 0 <= checks_done < len(PENDING_CHECK_DELAYS) else None


def pending_check_applies(trans_stat, last_check=False, proc_code=''):
    """Whether an automatic check should update a pending transaction from CMI's status.

    A final state of a real payment (pre-authorized, captured, settled, voided) always does.
    A declined payment only on the last check: until then the customer may still retry.
    "Not found" and in-progress results never do (nothing was paid).
    """
    trans_stat = (trans_stat or '').strip().upper()
    if trans_stat in ('A', 'C', 'S', 'V'):
        return True
    proc_code = (proc_code or '').strip()
    return bool(last_check and (trans_stat == 'D' or (proc_code and proc_code != '00')))


def customer_cancel_allowed(check_status):
    """Whether the customer's Cancel link may cancel the payment, given the status check.

    Only when CMI confirms there is no live payment. A pre-authorization, a capture or a
    transaction in progress is never undone by this link; when the status is unknown ('' means
    no check was possible) the link may cancel only what has no CMI payment recorded.
    """
    return check_status in ('', 'NOT_FOUND', 'DECLINED', 'FOREIGN', 'VOIDED')


def accepts_callback(current_state, approved):
    """Whether a signed CMI callback may still change a transaction in the given CMI state.

    Callbacks can arrive late or be replayed (e.g. the failUrl POST of an earlier declined
    attempt). A decline must never overwrite an authorized, paid or closed payment, and an
    approval must never reopen a voided or refunded one.
    """
    if approved:
        return current_state not in (VOIDED, REFUNDED, PARTIALLY_REFUNDED)
    return current_state in (False, None, '', INITIATED, FAILED)


def is_captured_trans_stat(trans_stat):
    """Whether an ORDERSTATUS TRANS_STAT proves the payment was captured.
    Response=Approved / ProcReturnCode=00 alone only means the status query worked."""
    return (trans_stat or '').strip().upper() in ('C', 'S')
