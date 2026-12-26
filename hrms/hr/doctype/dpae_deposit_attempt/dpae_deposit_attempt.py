# License: GNU General Public License v3. See license.txt

"""Controller of ``DPAE Deposit Attempt``: a server-side record, never a document.

One row per declaration content, written by
:mod:`hrms.hr.doctype.dpae.attempts` around a deposit. The desk may read it and
must not edit it: every field is read-only and the state machine of the module
is the only writer of ``state``, so a hand edit cannot turn a ``SentUnknown``
attempt into a ``Confirmed`` one.

What this controller refuses is what must never be stored here: a payload, a
flow, a NIR, a password, a token or a raw answer body. The row carries a
one-way digest, a bounded error code and a non-secret reference — nothing that
could be replayed or read as a secret. :meth:`validate` enforces that by
refusing a document that carries one of the forbidden attributes at all.
"""

from __future__ import annotations

import frappe
from frappe.model.document import Document

from hrms.hr.doctype.dpae.attempts import ATTEMPT_DOCTYPE, ERROR_CODES, STATES

#: Attributes a caller may never set on an attempt: they name the things this
#: DocType exists to keep out. Refusing them is cheaper than auditing every
#: future caller.
FORBIDDEN_ATTRIBUTES = (
	"payload",
	"xml",
	"flow",
	"flux",
	"body",
	"raw_body",
	"response_body",
	"nir",
	"nir_key",
	"password",
	"motdepasse",
	"token",
	"jeton",
	"secret",
)


class DPAEDepositAttempt(Document):
	def validate(self):
		"""Refuse a secret-shaped attribute, an unknown state or error code."""

		self.validate_no_secret()
		self.validate_state()

	def validate_no_secret(self) -> None:
		"""Refuse any attribute naming a payload, a flow or a secret."""

		carried = [
			name
			for name in FORBIDDEN_ATTRIBUTES
			if getattr(self, name, None) not in (None, "")
		]
		if carried:
			frappe.throw(
				f"une tentative ne stocke ni flux, ni NIR, ni secret (champs refusés : {', '.join(carried)})"
			)

	def validate_state(self) -> None:
		"""Refuse a state outside the six the machine defines, and stray codes."""

		if self.state and self.state not in STATES:
			frappe.throw(f"état de tentative inconnu : {self.state}")
		if self.error_code and self.error_code not in ERROR_CODES:
			frappe.throw(f"code d'erreur inconnu : {self.error_code}")


def attempt_states() -> tuple:
	"""The six states, for callers that display or assert them."""

	return STATES


__all__ = ["ATTEMPT_DOCTYPE", "DPAEDepositAttempt", "attempt_states"]
