# License: GNU General Public License v3. See license.txt

"""DocType ``Etablissement``: the URSSAF subscriber account of one SIRET.

A company may declare its hires under several establishments, each with its own
SIRET, subscriber identity, service code and employer data. This DocType carries
exactly that, plus the subscriber password the deposit flow needs — and nothing
else: no deposit, no network call, no secret in a log.

The password is a Frappe ``Password`` field at ``permlevel: 1``. Frappe keeps it
encrypted in ``__Auth`` and hands the desk only the masked value, so the field is
absent from list views, standard filters, exports and reports; ``no_copy`` stops
it from being duplicated into another document. Only System Manager holds
``permlevel: 1`` permissions here, so only System Manager may set or read it: HR
Manager edits the non-secret data, HR User reads what it needs to pick an
establishment, and neither may export, print or report on it. ``track_changes`` is
disabled, so no ``Version`` payload is even produced — a version history that
carried the masked row would still describe an account, and there is no reason to
keep one. The server uses the secret through
:func:`hrms.hr.doctype.dpae.dpae.load_config_from_etablissement`, which calls
``doc.get_password("motdepasse")`` and returns a configuration whose ``repr``
carries the identifier but never the password.

Validation refuses a SIRET that is not 14 digits and a SIRET already carried by
another establishment. Nothing is logged on save: a rejected save never echoes,
names or logs the password.
"""

from __future__ import annotations

import re

import frappe
from frappe import _
from frappe.model.document import Document

from hrms.hr.dpae.constants import SERVICE_CODES

SIRET_RE = re.compile(r"^\d{14}$")

#: Fields a ``DPAE`` prefills from an establishment. Non-secret by
#: construction: ``motdepasse`` is deliberately absent, and so is anything a
#: declaration does not render.
PREFILL_FIELDS = (
	"siret",
	"ape_code",
	"urssaf_code",
	"employer_street_designation",
	"employer_postal_code",
	"employer_town",
	"employer_phone_number",
)


def _throw(field: str, message: str) -> None:
	"""Raise a validation error naming the offending Frappe field."""

	frappe.throw(
		_("Champ « {0} » : {1}").format(field, message),
		frappe.ValidationError,
		title=_("Établissement"),
	)


class Etablissement(Document):
	def validate(self):
		self.normalize_identity()
		self.validate_siret()
		self.validate_service()
		self.validate_unique_siret()

	def normalize_identity(self):
		"""Trim the identifiers an HR form may carry with stray spaces.

		The password is not touched here: a value the caller did not change stays
		the masked placeholder Frappe gave it, and trimming it would corrupt it.
		"""

		for fieldname in ("siret", "nom", "prenom"):
			value = getattr(self, fieldname, None)
			if isinstance(value, str):
				setattr(self, fieldname, value.strip())

	def validate_siret(self):
		"""A SIRET is the 14 digits of the subscriber account, nothing else."""

		siret = self.siret or ""
		if not siret:
			_throw("siret", _("le SIRET de l'établissement est requis"))
		if not SIRET_RE.match(siret):
			_throw("siret", _("le SIRET doit comporter 14 chiffres, reçu {0} caractère(s)").format(len(siret)))

	def validate_service(self):
		"""The service code is ``25`` (direct) or ``98`` (concentrator)."""

		service = (self.service or "").strip()
		if service not in SERVICE_CODES:
			_throw(
				"service",
				_("valeur {0} inconnue, attendu {1}").format(service, ", ".join(SERVICE_CODES)),
			)
		self.service = service

	def validate_unique_siret(self):
		"""One SIRET, one establishment: two accounts would be the same subscriber."""

		if not self.siret:
			return
		filters = {"siret": self.siret}
		if self.name:
			filters["name"] = ("!=", self.name)
		existing = frappe.db.exists("Etablissement", filters)
		if existing:
			_throw("siret", _("le SIRET {0} est déjà porté par {1}").format(self.siret, existing))
