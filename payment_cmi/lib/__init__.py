# Part of the CMI payment provider for Odoo. See LICENSE file for full copyright and licensing details.
"""CMI rules with no Odoo import, so the unit tests run this exact code.

- ``protocol``: signatures, cleaned values, API request XML.
- ``api``: reading CMI's XML API answers.
- ``guard``: proof that a CMI transaction is this order's own, and which actions CMI allows.
- ``state``: CMI payment states and the rules between them.
- ``currency``: MAD conversion and refund splits.
"""
