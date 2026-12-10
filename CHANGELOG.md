# Changelog

## 2.0.0 (Odoo 17)

A major update. Some things now work differently, so please read **Before you update** and **Changes to how the module works** before installing it.

### Before you update

- The module now requires the **Sales** app (installed with it if needed).
- Orders paid with CMI get a prefix in their number, which is their OrderId at CMI, for example `OD7F3A-S00042`. You can change it in the provider's settings.
- Check **Capture Amount Manually** after the update: version 1.x always captured payments, whatever its "Automatic confirmation mode" said.
- After updating, test a payment, a confirmation and a refund using CMI's test environment.

### New

- **CMI and card logos at checkout** (as in the WooCommerce plugin): VISA, Maestro, MasterCard and CMI on the CMI payment option.
- **Manage payments from Odoo** (Complete Kit): confirm, void, refund (full or partial) and check a payment's status at CMI, from the **CMI Actions** column of the sales orders, the order's **CMI Payment** section, or Odoo's own **Capture**, **Void** and **Refund** buttons.
- **Manual capture:** with **Capture Amount Manually**, payments are only pre-authorized, and you confirm them later.
- **After a Captured Payment** setting: confirm the order, confirm and invoice (invoice paid by the CMI payment), or confirm, invoice and deliver (with the Inventory app).
- **CMI Status** column in the sales orders, next to the **CMI Actions** column.
- **Invoice Captured Payments Only** (on by default): an order whose payment is only pre-authorized shows **Nothing to Invoice**, and **To Invoice** once the payment is captured.
- **Safety checks before every action:** before confirming, voiding or refunding, the module checks with CMI that the payment belongs to the order, so it won't act on another website's payment.
- **Stays in sync with the CMI back office:** a payment confirmed, voided or refunded in the CMI back office updates Odoo when you click **Check CMI**.
- **Payments in other currencies** are converted to MAD with Odoo's rates or your own manual rates, both amounts are shown on CMI's page, and refunds use the rate applied at payment.
- **Automatic status checks** (Complete Kit) of payments left pending: a payment CMI has but the shop never heard of is recorded, and one still declined at the last check is marked in error.
- **Capture check** (automatic capture, Complete Kit): a few minutes after a payment is recorded as captured, the module checks with CMI that it was captured. If not, the order shows **Not captured (check CMI)**, with a note and a to-do; the check never captures by itself. **Confirm, invoice and deliver** validates the delivery only once CMI shows the payment captured.
- **Customer cancellations traced:** CMI's back office doesn't show a Cancel on its payment page, so Odoo does: CMI Status **Cancelled by the customer**, a note with the OrderId, and the filter **CMI: cancelled by the customer**.
- **Old pre-authorization warning:** before confirming a pre-authorization older than 5 days, you're advised to inform the customer, to reduce the risk of chargebacks.
- **Automatic Redirect** and **Payment Page Language** settings.
- **Orders known by their CMI OrderId** (as in WooCommerce): an order paid with CMI takes the prefix in its number when its first payment is sent to CMI (`S00042` becomes `OD7F3A-S00042`), so the orders list, the order, its invoice, e-mails and the customer portal show the identifier of the CMI back office. It is also shown on the transaction, searchable, with filters for payments to confirm, captured and refunded.
- **Every step in the chatter** of the transaction and its sales orders.
- **English and French.**

### Changes to how the module works

| Change | What you may need to do |
| --- | --- |
| Orders paid with CMI are numbered with the prefix (their OrderId at CMI): `OD7F3A-S00042` instead of `S00042` | Choose a readable prefix if you prefer, such as your shop's initials. If you use one CMI account on several websites, give each a different prefix |
| "Automatic confirmation mode" was replaced by Odoo's **Capture Amount Manually** (converted by the update) | Check it: unchecked automatic confirmation now means manual capture |
| The **Complete Kit** requires the API credentials (API URL, username, password). Without the Complete Kit the module never calls the CMI API | Choose the Complete Kit and enter the API credentials provided by CMI to use the CMI actions |
| In automatic capture, CMI captures the payment itself when it notifies your shop | Your shop must be reachable from the internet (`/payment/cmi/callback`) |
| Payments in another currency are converted to MAD, and refused if no valid exchange rate is found | Add MAD and its rate in Odoo's currencies, or a manual rate in the provider's settings |
| **Cancel** on CMI's page can no longer cancel a payment that CMI has | If a customer asks to cancel after paying, void or refund the payment yourself |
| A customer whose name has no Latin letter (for example typed in Arabic) is asked to enter it in Latin letters: CMI receives names in Latin letters only | Nothing |
| The provider offers card payment methods only (Card, Visa, Mastercard, Maestro), set by the update | Nothing |
| The customer comes back to `/payment/cmi/return` and CMI calls `/payment/cmi/callback`. The 1.x addresses still work | Nothing |
| Texts are in English with a French translation; the Arabic translation of 1.x was removed | Custom translations made for an earlier version need to be redone |

### Fixes

- **No customer data in the server log:** Odoo logs the details of every payment form; the customer's e-mail, name, address and phone, and the token of their cancel link, are no longer written there. The CMI API never follows a redirect (it would resend the API credentials), and what CMI's addresses receive is logged safely.
- **CMI's messages are verified:** version 1.x checked CMI's signature in methods Odoo 17 no longer calls, so a message posted to the callback address could mark an order paid without a payment. Every message is now checked (signature, then amount) before anything changes.
- Orders in another currency were charged their amount as MAD (100 EUR charged 100 MAD): they are now converted.
- A message from CMI is matched to its own payment only: 1.x could pick another payment whose reference starts the same way.
- A late or repeated message from CMI can no longer change a payment that was already captured, authorized, voided or refunded.
- A payment is recorded even when CMI's callback doesn't reach the shop: from the customer's return (signed by CMI) or by the automatic checks.
- In automatic capture, an order could show as paid while CMI had only pre-authorized the payment: when CMI's callback timed out, or when a copy of the signed result reached the callback before CMI's own call (CMI then got `APPROVED` and never captured). CMI's callback is now answered `ACTION=POSTAUTH` until CMI shows the payment captured, and the capture check reports the rest.
- A payment approved after the customer cancelled it on CMI's page (the customer went back to the page and paid) is no longer captured: it stays pre-authorized, and the order gets a note and a to-do to void it or capture it in the CMI back office.
- A refund is no longer sent when CMI's refund history can't be read: a refund CMI made but Odoo didn't record could otherwise be sent twice. Try again a moment later.
- An approval is applied only when CMI reports `Response` Approved (with ProcReturnCode 00), a readable amount equal to the amount sent, and the currency MAD (504). Anything else leaves the payment as it is, with a note.
- When the provider is **Enabled**, the Payment Page URL and the CMI API URL must use HTTPS.
- **Confirm, invoice and deliver** never validates a delivery into negative stock: a stocked product that isn't available leaves the delivery to you, with a note on the order.
- The CMI actions of a sales order follow the order's access rules (a salesperson restricted to their own orders can't act on another's).
- CMI's raw API answers (which can hold the masked card number) are logged at DEBUG level only, and the raw last message from CMI on the payment is readable by administrators only.
- Changing **Invoice Captured Payments Only** updates only the orders of pre-authorized payments, not every order paid with CMI.
- A missing exchange rate is logged once per currency, not at every checkout.
- An error during an automatic check no longer stops the later checks of that payment.
- The customer's name, address and city are sent to CMI without accents (Hélène becomes Helene) instead of losing their accented letters (Hlne).
- The customer no longer sees an error page if the return to the shop runs into an error.
