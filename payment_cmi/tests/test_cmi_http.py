# Part of the CMI payment provider for Odoo. See LICENSE file for full copyright and licensing details.

from odoo.tests import tagged

from odoo.addons.payment.tests.http_common import PaymentHttpCommon
from odoo.addons.payment_cmi import const
from odoo.addons.payment_cmi.tests.common import CmiCommon


@tagged('post_install', '-at_install')
class TestCmiRoutes(CmiCommon, PaymentHttpCommon):

    def test_callback_route(self):
        tx = self._create_sent_transaction()
        response = self._make_http_post_request(self._build_url(const.CALLBACK_ROUTE), data=self._callback_data(tx))
        self.assertEqual((response.status_code, response.text), (200, 'APPROVED'))
        self.assertEqual(tx.state, 'authorized')

    def test_callback_route_automatic(self):
        self.cmi.capture_manually = False
        tx = self._create_sent_transaction()
        response = self._make_http_post_request(self._build_url(const.CALLBACK_ROUTE_LEGACY), data=self._callback_data(tx))
        self.assertEqual(response.text, 'ACTION=POSTAUTH')
        self.assertEqual(tx.state, 'done')

    def test_callback_route_refuses_invalid_signature(self):
        tx = self._create_sent_transaction()
        data = dict(self._callback_data(tx), HASH='forged')
        response = self._make_http_post_request(self._build_url(const.CALLBACK_ROUTE), data=data)
        self.assertEqual((response.status_code, response.text), (400, 'INVALID HASH'))
        self.assertEqual(tx.state, 'draft')

    def test_return_route_redirects_to_status(self):
        tx = self._create_sent_transaction()
        response = self.opener.post(self._build_url(const.RETURN_ROUTE), data=self._callback_data(tx), allow_redirects=False)
        self.assertIn(response.status_code, (302, 303))
        self.assertTrue(response.headers['Location'].endswith('/payment/status'))
        self.assertEqual(tx.state, 'authorized')

    def test_cancel_route(self):
        tx = self._create_sent_transaction()
        url = self._build_url(const.CANCEL_ROUTE)
        response = self.opener.get(url, params={'reference': tx.reference, 'access_token': 'forged'}, allow_redirects=False)
        self.assertEqual(response.status_code, 400)
        token = tx._cmi_cancel_token()
        self.opener.get(url, params={'reference': tx.reference, 'access_token': token}, allow_redirects=False)
        self.assertEqual(tx.state, 'cancel')
