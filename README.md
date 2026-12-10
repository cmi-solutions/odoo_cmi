# CMI payment provider for Odoo

An Odoo payment provider for [CMI](https://www.cmi.co.ma/) (Centre Monétique Interbancaire, Morocco). Customers pay by bank card on CMI's secure 3-D Secure page, and merchants can confirm, void, refund and check payments directly from Odoo's sales orders.

Updating from version 1.x? Read [Update from version 1.x](#update-from-version-1x) and the [changelog](CHANGELOG.md) first: version 2.0.0 changes how some things work.

## Which version do I need?

There is one package per Odoo version. Download the one matching your Odoo from the **[releases](https://github.com/cmi-solutions/odoo_cmi/releases)**: Odoo refuses to install a module made for another version.

| Your Odoo | Branch | Release | File to download |
| --- | --- | --- | --- |
| 17.0 | [`version_17`](https://github.com/cmi-solutions/odoo_cmi/tree/version_17) | `v2.0.0-odoo17` | `cmi_odoo_v2.0.0-odoo17.zip` |
| 18.0 | [`version_18`](https://github.com/cmi-solutions/odoo_cmi/tree/version_18) | `v2.0.0-odoo18` | `cmi_odoo_v2.0.0-odoo18.zip` |
| 19.0 | [`version_19`](https://github.com/cmi-solutions/odoo_cmi/tree/version_19) | `v2.0.0-odoo19` | `cmi_odoo_v2.0.0-odoo19.zip` |
| 20.0 | [`version_20`](https://github.com/cmi-solutions/odoo_cmi/tree/version_20) | `v2.0.0-odoo20` | `cmi_odoo_v2.0.0-odoo20.zip` |

This branch is the **Odoo 20.0** module, tested on Odoo 20.0 Community with PostgreSQL 16. It uses no Enterprise-only feature, but it has not been tested on Odoo 20.0 Enterprise.

## Features

- **Secure hosted payment:** customers enter their card details on CMI's 3-D Secure page, never on your shop. Works with the website shop, the customer portal and payment links.
- **CMI and card logos at checkout:** like the WooCommerce plugin, the CMI payment option shows the VISA, Maestro, MasterCard and CMI logos, whatever card brands are enabled in Odoo.
- **Test and production platforms:** Odoo's **Live** switch (off: test mode), each with CMI's matching addresses.
- **Automatic or manual capture:** capture the payment immediately, or pre-authorize it and confirm it later (Odoo's **Capture Amount Manually**).
- **CMI status and actions on the sales orders:** a **CMI Status** column shows each order's CMI payment (Authorized (to confirm), Captured, Partially refunded, Refunded, Voided…), with the MAD amount of an order in another currency and what was refunded. With the Complete Kit, a **CMI Actions** column shows the buttons **Check CMI** (always), **Confirm** and **Void** for a pre-authorized payment, and **Refund** for a captured one (a window to enter the amount: all of it or a part). The same status and buttons are in the order's **CMI Payment** section (**Other Info** tab) and on the payment transaction. Odoo's own **Capture**, **Void** and **Refund** buttons do the same, with the same checks.
- **Invoicing follows the money:** a pre-authorized order shows **Nothing to Invoice** until its payment is captured.
- **After a captured payment, your choice:** confirm the order (Odoo's usual behaviour), confirm and invoice (the invoice is created and paid by the CMI payment), or also validate the delivery (with the Inventory app).
- **Payments in MAD:** orders in other currencies are converted to MAD with Odoo's exchange rates or your own manual rates, show both amounts on CMI's page, and are refunded using the rate applied at payment.
- **One identifier everywhere:** like the WooCommerce module, an order paid with CMI is known by its CMI OrderId: your shop's prefix + the order number (for example `OD7F3A-S00042`), in the orders list, on the order, its invoice and delivery, the e-mails and the customer portal, as in the CMI back office. The order takes it when its first payment is sent to CMI, with a note in its history; it is still found by its former number. A new attempt on the same order is sent as `OD7F3A-S00042-1`.
- **Results recorded even when CMI can't call the shop:** the customer's return from CMI's page (signed by CMI) records a declined payment or a pre-authorization, and the Complete Kit's automatic checks find lost payments.
- **Captures verified with CMI** (automatic capture, Complete Kit): a few minutes after a payment is recorded as captured, the module checks that CMI really captured it, and alerts you if not. It never captures by itself.
- **Safe with several websites:** if one CMI account is used by several websites, the module never acts on another website's payment.
- **Stays in sync with the CMI back office:** a payment confirmed, voided or refunded in the CMI back office updates Odoo when you click **Check CMI**. A refund from Odoo is refused until it does, so it can't use a wrong balance.
- **Automatic status checks** (Complete Kit) of payments left pending, 15 minutes, 1 hour and 6 hours after they were sent to CMI.
- **Old pre-authorization warning:** before confirming a pre-authorization older than 5 days, you're advised to inform the customer, to reduce the risk of chargebacks.
- **Every step in the chatter** of the transaction and its sales orders: payment, confirmation, void, refund and every check.
- **English and French.**
- **Multi-company:** each company has its own CMI provider and credentials.

## Installation

1. Download `cmi_odoo_v2.0.0-odoo20.zip` from the [releases](https://github.com/cmi-solutions/odoo_cmi/releases) (not GitHub's "Source code" archives).
2. Unzip it in one of your Odoo's addons folders (`--addons-path`). You get a `payment_cmi` folder.
3. Restart Odoo, then in **Apps** click **Update Apps List**, search for **CMI** and click **Activate** (or **Upgrade** if version 1.x is installed).

From the command line: `odoo -d <database> -i payment_cmi --stop-after-init` (`-u payment_cmi` to update).

The module depends on **Payment** and **Sales**.

## Configuration

**Invoicing / Website > Configuration > Payment Providers > CMI**.

### Credentials

| Setting | |
| --- | --- |
| **Client ID** | Your merchant Client ID, provided by CMI |
| **Store Key** | The secret key set in your CMI Merchant Center. It must not contain the word "SKS" |
| **Payment Page URL** | Test: `https://testpayment.cmi.co.ma/fim/est3Dgate`. Production: `https://payment.cmi.co.ma/fim/est3Dgate`. Suggested when the field is empty and you switch **Live** on or off. When the provider is **Live**, this URL and the CMI API URL must start with `https://` (test mode also accepts `http://`, for local test benches) |
| **CMI Kit** | **Standard Kit:** CMI's payment page only; you confirm, void and refund in the CMI back office. **Complete Kit:** adds the CMI actions and automatic checks, and requires the API credentials below |
| **CMI API URL, API Username, API Password** | Complete Kit only, provided by CMI. Test: `https://testpayment.cmi.co.ma/fim/api`. Production: `https://payment.cmi.co.ma/fim/api` |

### Configuration tab

| Setting | |
| --- | --- |
| **Capture Amount Manually** | Off: the payment is captured as soon as the customer pays. On: it is only pre-authorized, and you confirm it later (Complete Kit: **Confirm**; Standard Kit: in the CMI back office) |
| **Invoice Captured Payments Only** | Checked (default): Odoo confirms the order as soon as the card is pre-authorized, but the order shows **Nothing to Invoice** until CMI has captured the payment (**Confirm**); then it is **To Invoice**. Unchecked: Odoo's default, **To Invoice** from the pre-authorization |
| **After a Captured Payment** | **Confirm the order** (Odoo's usual behaviour); **Confirm and invoice**: the invoice is created, posted and marked as paid by the CMI payment (**Paid**, or **In Payment** until the bank statement is reconciled, depending on your accounting settings), and e-mailed if an invoice e-mail template is set in the Sales settings; **Confirm, invoice and deliver** (offered with the Inventory app): the delivery is validated too. A delivery that needs a manual step (lot or serial numbers, for example), or a stocked product that is not available, is left to you with a note on the order: the module never validates a delivery into negative stock. In automatic capture with the Complete Kit, the delivery waits until CMI shows the payment captured (capture check). It applies when the payment is captured: at once in automatic capture, when you click **Confirm** in manual capture. If Sales' own **Automatic Invoice** setting is on, Odoo does the invoicing itself |
| **Payment Page Language** | Auto (the customer's language), French, English or Arabic |
| **Automatic Redirect** | On: CMI sends the customer back to your shop as soon as the payment is finished. Off: the customer stays on CMI's result page |
| **Order Identifier Prefix** | Put before the number of the orders paid with CMI: the result is their OrderId at CMI. New installs get a random one, for example `OD7F3A-`. Orders already sent to CMI keep their number. If you use one CMI account on several websites, give each a different prefix. Letters, digits, `-` and `_`, 20 characters at most |

### Currencies

CMI charges in MAD. For an order in another currency, the module uses, in this order:

1. a **manual rate** from the provider's **Currencies** table (1 MAD = how much of the currency; for 1 MAD = 0.0926 EUR enter `0.0926`);
2. Odoo's own rates (**Accounting > Configuration > Currencies**), when MAD and the currency both have a rate. Odoo counts a currency without any rate as worth 1, which would charge a wrong amount, so it's never used that way.

Without a valid rate CMI is not offered for that currency (a warning is logged), and a payment already started is refused. CMI's page shows both amounts. The rate is kept on the payment, so refunds are converted at the rate the customer paid with.

### Payment methods

CMI takes cards: **Card**, **Visa**, **Mastercard** and **Maestro** are activated with the provider.

## How payments work

| Step | Automatic capture | Manual capture |
| --- | --- | --- |
| The customer pays on CMI's page | CMI calls the shop (`/payment/cmi/callback`); the module checks CMI's signature and the amount, and answers `ACTION=POSTAUTH`: CMI captures the payment | The module answers `APPROVED`: the payment stays pre-authorized |
| In Odoo | The transaction is **Confirmed** and the sales order is confirmed. With the Complete Kit, the capture is checked with CMI a few minutes later (see below) | The transaction is **Authorized** and the sales order is confirmed. **Confirm** captures it on CMI, **Void** cancels the pre-authorization (and the order, if nothing was delivered or invoiced) |
| CMI's callback doesn't arrive, the customer comes back | CMI has not confirmed the payment, it only holds a pre-authorization: the transaction is **Authorized**, as at CMI. You decide: **Confirm** or **Void** in the CMI Actions (Complete Kit), or in the CMI back office | Same as above |
| Declined | The transaction is in **Error**; the customer can pay again | |

**Capture check (automatic capture, Complete Kit).** CMI captures a payment only when CMI itself receives the answer `ACTION=POSTAUTH`. If that answer is lost (a timeout, or a copy of the signed result posted to the callback by someone else), the order would look paid while CMI only holds a pre-authorization. So, about 5 minutes after a payment is recorded as captured, the module asks CMI for its state (it only reads it, it never captures): captured, nothing to do; not reachable or still processing, it checks again later (15 minutes, 1 hour, 6 hours); not captured (only pre-authorized, voided or expired at CMI), the order shows **Not captured (check CMI)**, with a note and a to-do for the salesperson: don't deliver it before checking the payment in the CMI back office. If CMI still holds the pre-authorization, **Confirm** captures it. Until CMI shows the payment captured, a repeated callback from CMI is still answered `ACTION=POSTAUTH`. With **Confirm, invoice and deliver**, the delivery is validated only once CMI shows the payment captured.

Refunds (Complete Kit): **Refund** in the CMI Actions, or Odoo's **Refund** button on the payment. Each refund creates a refund transaction (and its payment in Accounting, as for every provider). A partial refund leaves the payment **Partially refunded**; once fully refunded it is **Refunded**. A refund doesn't create a credit note: if the order was invoiced, add one from the invoice (**Credit Note**) when you need it.

**Cancel** on CMI's page cancels the transaction only when CMI has no payment for it. CMI's back office doesn't show these cancellations, so the module traces them in Odoo: the order's CMI Status is **Cancelled by the customer**, a note on the order gives the OrderId, and the filter **CMI: cancelled by the customer** lists them. It never voids or refunds a payment: if a customer asks to cancel after paying, void or refund it yourself. The sales order is not cancelled either: Odoo keeps it as a quotation the customer can pay again.

If the customer cancelled, then went back to CMI's page and paid anyway, CMI's approval is answered `APPROVED`, never `ACTION=POSTAUTH`: the payment stays pre-authorized at CMI and is not recorded as paid in Odoo. The order gets a note and a to-do: **Void** in the CMI Actions releases the pre-authorization (the quotation is left as it is), or capture it in the CMI back office if you accept the order.

A late or repeated message from CMI never changes a payment that was already captured, authorized, voided or refunded.

The filters of the sales orders (**CMI: to confirm**, which includes **Not captured (check CMI)**, **CMI: captured**, **CMI: refunded**, **CMI: cancelled by the customer**) and the CMI OrderId search help find payments.

## Test mode

Leave **Live** off (test mode), with CMI's test Payment Page URL and test credentials (and test API credentials for the Complete Kit). CMI provides test cards. Before going live: test a payment, a confirmation and a refund, then switch **Live** on with your production URL and credentials. Since Odoo 20 a provider you no longer use is archived (there is no "Disabled" state any more).

## Callback address

CMI calls `https://<your-shop>/payment/cmi/callback` after each payment. The shop must be reachable from the internet over HTTPS, and its **web.base.url** system parameter must be its public address (set `web.base.url.freeze` if a proxy changes it). The customer comes back to `/payment/cmi/return`; Cancel on CMI's page goes to `/payment/cmi/cancel`, signed for each payment. The 1.x addresses (`/payment/cmi/webhook`, `/payment/cmi/error`) still work for payments started before an update.

These addresses are public, as for every payment provider. Every message is checked (CMI's signature, then the amount and the currency) before anything changes, but the module doesn't limit how often they are called: set a rate limit on them in your reverse proxy (nginx, Apache, a CDN), as for Odoo's other public routes.

## Automatic checks

With the Complete Kit, the scheduled action **CMI: check pending payments** (every 5 minutes) checks each payment left pending 15 minutes, 1 hour and 6 hours after it was sent to CMI. It records a payment CMI has but the shop never heard of (pre-authorized or captured), and marks a declined one in error at the last check. The same action runs the capture check of automatic capture (see **How payments work**). It never confirms, voids or refunds. If CMI can't be reached, it tries again at the next step.

## Update from version 1.x

Version 1.x was not published for Odoo 20: this applies to a database upgraded from Odoo 18 (with 1.x) by Odoo's upgrade service. Put this version in the addons folder in place of 1.x, then update the module. Updating keeps your credentials and your payments:

- **Automatic confirmation mode** becomes Odoo's **Capture Amount Manually** (unchecked automatic confirmation = manual capture). Version 1.x ignored this setting and always captured: check it after the update.
- An **Order Identifier Prefix** is generated. Orders and payments started with 1.x keep their number and OrderId (the Odoo reference) and are still found; only new orders get the prefix.
- The provider's payment methods are set to cards (1.x listed unrelated methods).
- The module now depends on **Sales**.
- Choose the **CMI Kit**: the update starts with the Standard Kit. For the CMI actions, choose the Complete Kit and enter the API credentials provided by CMI.

After updating, test a payment, a confirmation and a refund using CMI's test environment.

## Troubleshooting

| Symptom | |
| --- | --- |
| CMI is not offered at checkout | The order's currency has no valid rate to MAD (see the server log), the provider is not published, or it belongs to another company |
| "Please enter your first and last name in Latin letters" | CMI receives names in Latin letters only: the customer's name has none (for example typed in Arabic) |
| Payments stay pending | CMI can't reach `/payment/cmi/callback`: check the **web.base.url** parameter and that the shop is reachable over HTTPS. With the Complete Kit, the automatic checks and **Check CMI** record them |
| An order shows **Not captured (check CMI)** | CMI approved the payment but did not capture it, and it could not be captured any more. Check the payment in the CMI back office before delivering; if CMI still holds the pre-authorization, **Confirm** captures it |
| "INVALID HASH" in CMI's back office | The Store Key differs from the one in the CMI Merchant Center |
| A refund is refused as out of sync | A refund or capture was made in the CMI back office: click **Check CMI**, then refund again |

The module logs every message from CMI and every API call (logger `odoo.addons.payment_cmi`), without card numbers or credentials. The raw answers of CMI's API, which can hold the masked card number, are logged at DEBUG level only. The raw last message from CMI (**Last CMI message** on the payment, developer mode) is readable by administrators only.

## Uninstallation

Uninstalling disables the CMI provider and removes the module's data: the credentials, the manual rates and the CMI details of payments (OrderId, MAD amount, CMI status). Payments, orders and their history are kept.

## Support

Contact CMI's e-commerce support for your credentials and test cards. Report a problem with the module in the repository's issues.

## License

[LGPL-3](LICENSE), like Odoo's own payment providers.

## Development

- `payment_cmi/lib/`: the CMI protocol (signature, XML API, status rules), without Odoo. `python tests/unit/test_lib.py` runs its tests, including signatures computed by CMI's PHP code (`tests/unit/fixtures/php_parity.json`).
- `payment_cmi/tests/`: Odoo tests with a fake CMI API (`odoo -d <db> -i payment_cmi --test-tags /payment_cmi --stop-after-init`). Run them on a **new, empty database**: Odoo's accounting test base, used by `test_cmi_after_capture.py`, fails on a database that already has journal entries.
- `tests/e2e/`: a test bench with Odoo 20 and a mock of CMI, see its [README](tests/e2e/README.md).
- `payment_cmi/NOTICE`: the license of the code taken from the cmi-python SDK (MIT).
- Translations: `tests/e2e/export_pot.sh` regenerates `payment_cmi/i18n/payment_cmi.pot`; update `fr.po` from it.
