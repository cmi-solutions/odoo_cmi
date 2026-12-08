"""Print a .pot without the provider record's own messages (Odoo's defaults, owned by `payment`)."""
import re
import sys

blocks = open(sys.argv[1], encoding='utf-8').read().split('\n\n')
keep = [b for b in blocks if not re.search(r'model(_terms)?:payment.provider,(pre|pending|auth|done|cancel)_msg:', b)]
sys.stdout.write('\n\n'.join(keep))
