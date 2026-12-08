# CMI payment provider for Odoo

An Odoo payment provider for [CMI](https://www.cmi.co.ma/) (Centre Monétique Interbancaire, Morocco). Customers pay by bank card on CMI's secure 3-D Secure page, and merchants can confirm, void, refund and check payments directly from Odoo's sales orders.

## Which version do I need?

There is one module package per Odoo version, each on its own branch. Check your Odoo version (**Settings**, at the bottom, or `odoo --version`), then use the matching package: Odoo refuses to install a module made for another version.

| Your Odoo | Module | Download | Code and documentation |
| --- | --- | --- | --- |
| **17.0** | 2.0.0 | [Release `v2.0.0-odoo17`](https://github.com/cmi-solutions/odoo_cmi/releases/tag/v2.0.0-odoo17): file `cmi_odoo_v2.0.0-odoo17.zip` | branch [`version_17`](https://github.com/cmi-solutions/odoo_cmi/tree/version_17) |
| **18.0** | 2.0.0 | [Release `v2.0.0-odoo18`](https://github.com/cmi-solutions/odoo_cmi/releases/tag/v2.0.0-odoo18): file `cmi_odoo_v2.0.0-odoo18.zip` | branch [`version_18`](https://github.com/cmi-solutions/odoo_cmi/tree/version_18) |
| **19.0** | 2.0.0 | [Release `v2.0.0-odoo19`](https://github.com/cmi-solutions/odoo_cmi/releases/tag/v2.0.0-odoo19): file `cmi_odoo_v2.0.0-odoo19.zip` | branch [`version_19`](https://github.com/cmi-solutions/odoo_cmi/tree/version_19) |
| **20.0** | 2.0.0 | [Release `v2.0.0-odoo20`](https://github.com/cmi-solutions/odoo_cmi/releases/tag/v2.0.0-odoo20): file `cmi_odoo_v2.0.0-odoo20.zip` | branch [`version_20`](https://github.com/cmi-solutions/odoo_cmi/tree/version_20) |

All releases: **[Releases](https://github.com/cmi-solutions/odoo_cmi/releases)**. Module versions are released as `vX.Y.Z-odoo17`, `vX.Y.Z-odoo18`, and so on.

## Install or update

1. Open the release for your Odoo version (table above).
2. Under **Assets**, download the `cmi_odoo_...zip` file. Don't download **Source code (zip)** or **Source code (tar.gz)**: they contain the whole project, not an installable module.
3. Unzip it in one of your Odoo's addons folders (`--addons-path`): you get a `payment_cmi` folder.
4. Restart Odoo, then in **Apps** click **Update Apps List**, search for **CMI** and click **Activate** (or **Upgrade** if version 1.x is installed).
5. Configure it in **Invoicing > Configuration > Payment Providers > CMI** with the details provided by CMI.

Updating from version 1.x? Read the changelog of your version first ([Odoo 17](https://github.com/cmi-solutions/odoo_cmi/blob/version_17/CHANGELOG.md), [Odoo 18](https://github.com/cmi-solutions/odoo_cmi/blob/version_18/CHANGELOG.md), [Odoo 19](https://github.com/cmi-solutions/odoo_cmi/blob/version_19/CHANGELOG.md), [Odoo 20](https://github.com/cmi-solutions/odoo_cmi/blob/version_20/CHANGELOG.md)): version 2.0.0 changes how some things work. Then test a payment, a confirmation and a refund on CMI's test platform.

The configuration, the payment statuses and the payment management are described in the README of each version ([Odoo 17](https://github.com/cmi-solutions/odoo_cmi/blob/version_17/README.md), [Odoo 18](https://github.com/cmi-solutions/odoo_cmi/blob/version_18/README.md), [Odoo 19](https://github.com/cmi-solutions/odoo_cmi/blob/version_19/README.md), [Odoo 20](https://github.com/cmi-solutions/odoo_cmi/blob/version_20/README.md)).

## Features (2.0.0)

- Secure hosted payment on CMI's 3-D Secure page; automatic capture, or pre-authorization confirmed later.
- Test and production platforms (Odoo's **Test Mode** and **Enabled**).
- Confirm, void, refund (full or partial) and check payments from the **CMI Actions** of the sales orders, or Odoo's own **Capture**, **Void** and **Refund** buttons (Complete Kit), after checking with CMI that the payment belongs to the order.
- CMI calls the shop after each payment (server callback); every result is checked: signature, amount and currency.
- Payments in MAD; orders in other currencies converted to MAD, refunded with the rate applied at payment.
- Sync with the CMI back office, automatic checks of pending payments and of automatic captures, customer cancellations traced on the order.
- After a captured payment: confirm the order, invoice it, or also validate the delivery.
- English and French; multi-company.

## Older versions

Version 1.x was distributed as zip kits (up to Odoo 18) and is no longer maintained. Version 2.0.0 replaces it and carries its settings over when it is updated.

## License

[LGPL-3](LICENSE).
