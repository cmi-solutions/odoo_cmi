# Test bench

An Odoo 19 shop and a mock of CMI, to test the module end to end without CMI credentials:

| Service | Address | |
| --- | --- | --- |
| `odoo` | http://localhost:8134 (database `odoo19`) | Odoo 19.0 with the Website shop, Inventory (`sale_stock`) and this module (`payment_cmi/`, mounted read-only) |
| `cmi-mock` | http://localhost:8135/fim/est3Dgate | mock payment page (Approve / Decline / Cancel) and XML API (`/fim/api`) |
| `db` | | PostgreSQL 16 |

Admin login: `admin` / `admin` (test values of this bench only).

The mock signs callbacks with the module's own signature code (`payment_cmi/lib`) and keeps its transactions in memory, so captures, voids, refunds and status queries behave like CMI's. It also has helpers for the tests: `/mock/state`, `/mock/reset`, `/mock/back-office` (a refund, capture or void made in CMI's back office, or the API down), `/mock/seed` (another website's transaction), `/mock/callback`, `/mock/sign` and `/mock/age` (an old pre-authorization). Never deploy it.

## Use

```
cd tests/e2e
./install.sh                     # fresh database: installs Odoo, the shop and the module, then configure.py
docker compose run --rm -T --entrypoint python3 odoo /e2e/harness.py              # every scenario
docker compose run --rm -T --entrypoint python3 odoo /e2e/harness.py manual_flow  # some scenarios
docker compose run --rm -T odoo odoo -d odoo19 -u payment_cmi --test-tags /payment_cmi --stop-after-init   # Odoo tests
./upgrade.sh                     # upgrade test: a database upgraded from Odoo 18 with 1.x
./export_pot.sh                  # regenerate payment_cmi/i18n/payment_cmi.pot
docker compose down -v           # remove everything
```

On Windows (Git Bash), set `MSYS_NO_PATHCONV=1` for the `docker compose run` commands. Restart `odoo` (`docker compose restart odoo`) after changing Python files or assets.

`configure.py` sets the shop up against the mock: `web.base.url` frozen at http://localhost:8134, MAD company currency with EUR (1 MAD = 0.0926 EUR) and an EUR pricelist, the CMI provider in Test Mode with the Complete Kit and the prefix `OD19`, the product **CMI-BENCH** (150 MAD) and the customer Mohamed Alami.

## Scenarios (`harness.py`)

The customer side goes through Odoo's real routes (portal payment, CMI's page, callback, return, cancel link); the merchant side calls the CMI actions and Odoo's own buttons over JSON-RPC, as the web client does.

| Scenario | Checks |
| --- | --- |
| `manual_flow` | pre-authorization (`APPROVED`), OrderId = prefix + reference, order confirmed, old pre-authorization warning, Confirm (accounting payment), second Confirm refused, partial refund (refund transaction and payment), over-refund refused, refund refused while a back-office refund is unknown, then recorded by Check CMI, refund of the rest |
| `automatic_flow` | callback answers `ACTION=POSTAUTH`, CMI captures, a capture check is scheduled; until it verified the capture a repeated callback still gets `ACTION=POSTAUTH`, then it is only acknowledged; partial refund |
| `decline_then_retry` | declined card (the order stays a quotation), second attempt with a new OrderId, late decline ignored |
| `lost_callback` | the callback never comes: the customer's return records the pre-authorization, also in automatic capture; a late callback captures it; without one, it stays pre-authorized (the checks never capture), Confirm / Void offered |
| `replay` | the customer's copy of the signed result posted to the callback first: CMI's own callback still gets `ACTION=POSTAUTH` and CMI captures, verified by the capture check; without CMI's callback, the check doesn't capture: **Not captured (check CMI)**, note and to-do, in the filter CMI: to confirm, then Confirm by the merchant captures it |
| `pending_checks` | callback lost and customer gone: the automatic checks find the payment, then stop |
| `customer_cancel` | Cancel on CMI's page cancels an unpaid payment (traced: CMI Status, note, filter), never a paid one; paying after the cancel is answered `APPROVED` (kept pre-authorized, one note and to-do, Void releases it, the quotation stays); forged link refused |
| `void` | Void: CMI voids, the payment and the order are cancelled |
| `back_office_state` | the payment was captured or voided in the CMI back office: the action is refused and the payment synced |
| `collision` | another website's transaction under the same OrderId: no action reaches it |
| `security` | unsigned callback refused (also on the 1.x address), approval of a different amount not applied and noted on the order, name without Latin letters refused |
| `currency` | EUR order charged in MAD with both amounts shown, refunds in MAD at the rate of the payment |
| `api_down` | CMI's API unreachable: the action fails cleanly, nothing changes |
| `standard_kit` | Standard Kit: no CMI Actions column, actions refused without the API |
| `after_capture` | "After a Captured Payment": three choices with Inventory; confirm only (no invoice); a pre-authorized order is Nothing to Invoice, To Invoice once confirmed; invoice (one invoice, paid by the CMI payment, delivery left to do); in manual capture, invoiced only by Confirm; deliver (the delivery waits for the capture check, then invoice paid, delivery validated, noted on the order); a stocked product out of stock: delivery left to the merchant with a note (never negative stock) |

`upgrade.sh`: there is no version 1.x for this Odoo version; a shop comes with its Odoo 18 database upgraded by Odoo's upgrade service, with 1.x's settings and payments. The test installs this version in a separate database (`odoo19v1`), puts it in that state (`upgrade_prepare.py`: the 1.x "Automatic confirmation mode" column, no prefix, unrelated payment methods, 1.x's redirect form, a payment sent by 1.x), updates the module and checks what was carried over (`upgrade_check.py`): credentials, "Automatic confirmation mode" turned into manual capture, a prefix generated, card methods only, 1.x payments still found by their reference.
