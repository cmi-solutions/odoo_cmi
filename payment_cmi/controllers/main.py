# Part of the CMI payment provider for Odoo. See LICENSE file for full copyright and licensing details.

import logging
import time

from odoo import http
from odoo.exceptions import ValidationError
from odoo.http import request
from odoo.tools import consteq

from odoo.addons.payment.controllers.payment_status import PaymentStatus
from odoo.addons.payment_cmi import const
from odoo.addons.payment_cmi.lib.protocol import log_safe

_logger = logging.getLogger(__name__)


class CmiController(http.Controller):

    @http.route(
        [const.CALLBACK_ROUTE, const.CALLBACK_ROUTE_LEGACY], type='http', auth='public', methods=['POST'],
        csrf=False, save_session=False)
    def cmi_callback(self, **data):
        """ CMI's server callback after each payment. The answer decides the capture:
        "ACTION=POSTAUTH" makes CMI capture the payment, "APPROVED" only acknowledges it. """
        started = time.monotonic()
        # Anyone can post here: what is logged is made safe first.
        oid = log_safe(data.get('oid') or data.get('ReturnOid'))
        _logger.info("CMI server callback received: OrderId %s, ProcReturnCode %s.", oid, log_safe(data.get('ProcReturnCode')))
        try:
            tx_sudo = request.env['payment.transaction'].sudo().with_context(
                payment_safe_write=True)._cmi_tx_from_message(data)
            answer = tx_sudo._cmi_process_message(data, is_server_callback=True)
        except ValidationError as error:
            request.env.cr.rollback()
            _logger.warning("CMI server callback refused (OrderId %s): %s", oid, log_safe(error, 300))
            return self._cmi_text('INVALID HASH', 400)
        except Exception:  # noqa: BLE001 - CMI retries a failed callback; never answer APPROVED here
            request.env.cr.rollback()
            _logger.exception("CMI server callback failed (OrderId %s).", oid)
            return self._cmi_text('', 500)
        _logger.info("CMI server callback answered %s after %.1f seconds (OrderId %s).",
                     answer, time.monotonic() - started, oid)
        return self._cmi_text(answer)

    @http.route(
        [const.RETURN_ROUTE, const.RETURN_ROUTE_LEGACY], type='http', auth='public', methods=['GET', 'POST'],
        csrf=False, save_session=False)
    def cmi_return(self, **data):
        """ The customer comes back from CMI's page (okUrl and failUrl).

        CMI posts the result from its own site, so the browser does not send the session cookie
        here (SameSite=Lax): the customer is redirected (GET) to the payment status page, which
        reads their session again. The server callback normally updates the payment first.
        """
        if data:
            oid = log_safe(data.get('oid') or data.get('ReturnOid'))
            _logger.info("CMI browser return received: OrderId %s, ProcReturnCode %s.", oid, log_safe(data.get('ProcReturnCode')))
            try:
                tx_sudo = request.env['payment.transaction'].sudo().with_context(
                    payment_safe_write=True)._cmi_tx_from_message(data)
                tx_sudo._cmi_process_message(data, is_server_callback=False)
            except ValidationError as error:
                request.env.cr.rollback()
                _logger.warning("CMI browser return refused (OrderId %s): %s", oid, log_safe(error, 300))
            except Exception:  # noqa: BLE001 - the status page shows the saved state
                request.env.cr.rollback()
                _logger.exception("CMI browser return failed (OrderId %s).", oid)
        return request.redirect('/payment/status')

    @http.route(const.CANCEL_ROUTE, type='http', auth='public', methods=['GET'])
    def cmi_cancel(self, reference=None, access_token=None, **_kwargs):
        """ The customer clicked Cancel on CMI's page. It never undoes a payment. """
        tx_sudo = request.env['payment.transaction'].sudo().with_context(payment_safe_write=True).search(
            [('reference', '=', reference or ''), ('provider_code', '=', 'cmi')], limit=1)
        if not tx_sudo or not access_token or not consteq(str(access_token), tx_sudo._cmi_cancel_token()):
            return request.make_response('Invalid CMI cancellation request.', status=400)
        try:
            tx_sudo._cmi_customer_cancel()
        except Exception:  # noqa: BLE001 - the customer still gets to the status page
            request.env.cr.rollback()
            _logger.exception("CMI: customer cancellation of %s failed.", log_safe(reference))
        return request.redirect('/payment/status')

    @staticmethod
    def _cmi_text(text, status=200):
        return request.make_response(text, headers=[('Content-Type', 'text/plain; charset=utf-8')], status=status)


class CmiPaymentStatus(PaymentStatus):

    @http.route()
    def payment_process(self):
        """ Override of `payment`: Odoo 20's status page waits for the notification of the
        payment's processing. CMI's result is already applied when the customer lands there (from
        CMI's callback or the customer's return), so nothing would notify it: the page would wait
        10 seconds. For a CMI payment, finish the post-processing and notify the page now. """
        super().payment_process()
        tx_sudo = self._get_monitored_transaction()
        if tx_sudo.provider_code == 'cmi':
            tx_sudo._try_post_process()
