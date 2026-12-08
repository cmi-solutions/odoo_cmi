# Part of the CMI payment provider for Odoo. See LICENSE file for full copyright and licensing details.

{
    'name': "Payment Provider: CMI",
    'version': '20.0.2.0.0',
    'category': 'Accounting/Payment Providers',
    'sequence': 370,
    'summary': "Card payments in Morocco with CMI (Centre Monétique Interbancaire).",
    'description': " ",  # Non-empty string to avoid loading the README file.
    'author': "CMI",
    'website': 'https://www.cmi.co.ma',
    'depends': ['payment', 'sale'],
    'data': [
        'security/ir.access.csv',

        'views/payment_cmi_templates.xml',
        'views/payment_provider_views.xml',
        'views/payment_transaction_views.xml',
        'views/sale_order_views.xml',

        'data/payment_provider_data.xml',
        'data/payment_method_data.xml',
        'data/payment_cmi_migration.xml',
        'data/ir_cron_data.xml',
    ],
    'post_init_hook': 'post_init_hook',
    'uninstall_hook': 'uninstall_hook',
    'assets': {
        'web.assets_backend': [
            'payment_cmi/static/src/cmi_actions/*',
        ],
    },
    'license': 'LGPL-3',
}
