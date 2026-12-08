"""Print a .pot without the provider record's own messages (Odoo's defaults, owned by `payment`)."""
import re
import sys

blocks = open(sys.argv[1], encoding='utf-8').read().split('\n\n')
# Odoo 19's extractor also takes the technical code just before a _() call, as in
# ('invoice', _("Confirm and invoice")): never shown, so not to translate.
CODES = ('FIRST_COMMIT', 'REVERSAL', 'invoice')
keep = [b for b in blocks if not re.search(r'model(_terms)?:payment.provider,(pre|pending|auth|done|cancel)_msg:', b)
        and not re.search(r'^msgid "(%s)"$' % '|'.join(CODES), b, re.M)]
sys.stdout.write('\n\n'.join(keep))
