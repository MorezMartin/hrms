# License: GNU General Public License v3. See license.txt

"""Controller of ``DPAE Deposit Attempt``: a server-side record, never a document.

One row per declaration content, written by
:mod:`hrms.hr.doctype.dpae.attempts` around a deposit. The desk may read it and
must never edit it, and that is enforced three times over, because each layer
alone is not enough:

* the DocType grants no ``create``, ``write`` nor ``delete`` to any role, so the
  form and the REST API refuse the operation whatever the user's roles;
* ``frappe.permissions.has_permission`` bypasses every role check for the
  built-in ``Administrator`` user (``frappe/permissions.py``), and Frappe's own
  ``Document.has_permission`` returns ``True`` as soon as
  ``flags.ignore_permissions`` is set — so this controller refuses any write
  that does not carry the module-private token
  :data:`~hrms.hr.doctype.dpae.attempts._ATTEMPT_WRITE` on ``flags``
  (:meth:`validate_server_write`);
* ``read_only`` fields and a read-only form are display properties: they never
  reach the API. So the controller compares the stored row with the one being
  saved, through ``get_doc_before_save()`` — Frappe loads it in
  ``check_if_latest()`` *before* ``validate`` runs — and refuses any change of
  ``dpae``, ``attempt_key`` or ``payload_hash``, and any state change the
  machine does not have (:meth:`validate_immutable`, :meth:`validate_transition`).

``on_trash`` refuses deletion outright: a ``SentUnknown`` attempt is the only
local trace that a flow may have reached the service, and a ``Confirmed`` one is
the proof that it did. There is no legitimate deletion, so there is no
authorised one.

What this controller refuses is what must never be stored here: a payload, a
flow, a NIR, a password, a token or a raw answer body. The row carries a
one-way digest, a bounded error code and a non-secret reference — nothing that
could be replayed or read as a secret. :meth:`validate` enforces that by
refusing a document that carries one of the forbidden attributes at all.
"""

from __future__ import annotations

import frappe
from frappe.model.document import Document

from hrms.hr.doctype.dpae.attempts import (
	_ATTEMPT_WRITE,
	ATTEMPT_DOCTYPE,
	ERROR_CODES,
	STATE_PREPARED,
	STATES,
	TRANSITIONS,
)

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

#: The fields that name what the row is the record *of*. Changing one would
#: point an existing attempt at another declaration or another content, which is
#: precisely how a second send gets authorised: a new attempt is inserted, an
#: existing one never becomes another.
IMMUTABLE_FIELDS = ("attempt_key", "dpae", "payload_hash")


class DPAEDepositAttempt(Document):
	def validate(self):
		"""Refuse a write that is not the module's, then an invalid one."""

		self.validate_server_write()
		self.validate_no_secret()
		self.validate_state()
		self.validate_immutable()
		self.validate_transition()

	def validate_server_write(self) -> None:
		"""Refuse any save that does not carry this module's private token.

		First check on purpose: a desk edit, an API call or a third-party script
		must be refused before the rest of ``validate`` reads the document, so no
		other refusal can be mistaken for an authorisation. The token is an
		object identity kept in memory — ``flags`` is never a column, and an HTTP
		payload cannot carry one — so it cannot be reproduced from outside.
		"""

		if getattr(self.flags, "attempt_write", None) is not _ATTEMPT_WRITE:
			frappe.throw("une tentative ne s'écrit que par le dépôt côté serveur")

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

	def validate_immutable(self) -> None:
		"""Refuse a change of the declaration, the key or the content digest.

		``get_doc_before_save()`` is the stored row as Frappe read it under a lock
		in ``check_if_latest()`` before this save: ``None`` means the row is new,
		and a new row may of course name its declaration. On an existing row the
		three fields are frozen — a hand edit that moves ``attempt_key`` would
		otherwise turn one attempt into another and legalise a second send.
		"""

		previous = self.get_doc_before_save()
		if previous is None:
			return
		changed = [
			fieldname
			for fieldname in IMMUTABLE_FIELDS
			if previous.get(fieldname) != self.get(fieldname)
		]
		if changed:
			frappe.throw(
				f"un champ de tentative est immuable (refusés : {', '.join(changed)})"
			)

	def validate_transition(self) -> None:
		"""Refuse a state change the machine of :data:`TRANSITIONS` does not have.

		The comparison is against the *stored* state, never against a value the
		document carries, so an edit of ``state`` alone is refused where it
		happens — a ``SentUnknown`` cannot become ``Confirmed`` while the service
		has not answered, and a ``Confirmed`` cannot leave its terminal state. The
		module checks the transition it asks for as well; this is the check that
		covers every other caller.
		"""

		previous = self.get_doc_before_save()
		state = self.get("state")
		if previous is None:
			if state != STATE_PREPARED:
				frappe.throw(
					f"une tentative naît Prepared, pas {state or '(vide)'}"
				)
			return
		stored = previous.get("state")
		if state == stored:
			return
		if state not in TRANSITIONS.get(stored, frozenset()):
			frappe.throw(
				f"transition {stored} → {state} refusée par la machine d'état"
			)

	def on_trash(self):
		"""Refuse deletion: the row *is* the record of the attempt.

		A ``SentUnknown`` row is the only local evidence that a flow may have
		reached the service; deleting it would make the declaration look never
		sent, and the next deposit would send it a second time. No flag, no role
		and no administrator shortcut reopens this.
		"""

		frappe.throw("une tentative ne se supprime pas : elle est la preuve de l'envoi")


def attempt_states() -> tuple:
	"""The six states, for callers that display or assert them."""

	return STATES


__all__ = ["ATTEMPT_DOCTYPE", "DPAEDepositAttempt", "attempt_states"]
