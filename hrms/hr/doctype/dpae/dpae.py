# License: GNU General Public License v3. See license.txt

"""DocType ``DPAE``: an editable draft, then a test flow on demand.

The parcours this DocType implements, and nothing beyond it:

1. :func:`create_from_timesheet_detail` creates a draft from one ``Timesheet
   Detail`` line. Only values that are really read are prefilled: the identity
   and the sex carried by ``Employee``, the date and time of the line, the links
   (``timesheet``, ``employee``, ``sales_order``, ``company``) and, when the
   company has exactly one active establishment, that establishment and its
   non-secret employer data (:func:`apply_etablissement_defaults`). Several
   active establishments mean an HR choice, so the link stays empty. The NIR and
   its key, the birth town and department, the occupational health service and
   the unconfirmed vocabulary (``nature_code``) stay empty: HR fills them,
   nothing is deduced.
2. ``validate`` checks the coherence of the links, the uniqueness of
   ``timesheet_detail``, the declaration itself, then the establishment: the
   linked establishment is canonical for the SIRET and for
   ``PREFILL_FIELDS``, so re-pointing the link to another establishment of the
   same company cannot leave the previous SIRET or the previous employer block
   behind. A validated declaration and every flow require exact equality; a
   draft tolerates an empty field but not a contradicting value. No network call
   happens on save.
3. :func:`generate_test_xml` renders the ``FR_DUE_Upload`` flow in test mode
   (``Test.Indicator = 1``) for an authorised HR user, without persisting it and
   without writing the NIR, a password or a token into a log, a message or a
   report.

The document is not submittable and its status stops at
``Brouillon``/``Validé``/``Test``/``Déclaré``. ``Déclaré`` is reserved for an
effective declaration: no draft, no HR validation, no test flow and no
whitelisted method produces it. :func:`confirm_declaration` writes it from a
server-side, non-whitelisted proof (:data:`DECLARATION_CONFIRMATION`) whose
``flags`` guard is not persisted, and then promotes the parent ``Timesheet``
through :func:`sync_timesheet_declared_status` in the same server workflow, after
the save: a confirmation that declared every line must leave the sheet
``Declared`` without a second call. Promotion and withdrawal both require one of
:data:`AGGREGATE_ROLES` and the ``write`` permission on the sheet, an empty sheet
is never ``Declared``, and a refused promotion rolls the confirmation back. No
"deposited" or "real" state exists, and no URSSAF deposit is implemented here.

Each stored save also projects the state of the line it declares, in the generic
custom field ``status`` described by :mod:`hrms.hr.doctype.dpae.line_status`: a
line reads the ``status`` of its parent ``Timesheet``, or ``Declared`` once the
declaration covering it is ``Déclaré``. The ``Brouillon``, ``Validé`` and
``Test`` values stay in ``DPAE.status`` — they describe the payroll document,
not the work — so a partially covered timesheet still says which lines are
declared without duplicating the declaration vocabulary. The projection is
written from ``on_update``, therefore **after** the row is stored, and never from
``validate``: an insert or an update this DocType refuses leaves every line
status untouched, where a projection written during ``validate`` would have
declared the line of a declaration that never existed. It is one-way —
:meth:`DPAE.project_line_status` writes the line, nothing on the line is read
back into the declaration — and the parent aggregate keeps reading the
declaration statuses themselves, so a line value forced into a payload can never
declare a timesheet. A line loses ``Declared`` as soon as it loses its
declaration: removing the document recomputes the line from its sheet and
withdraws a parent ``Declared`` the declarations no longer prove, and moving the
link to another line of the same sheet resets the line it leaves, using the
previous link captured before the update. Once it is ``Déclaré`` the declaration
is frozen:
changing its line, its status or any field of the statement is refused before
the save, so a ``Déclaré`` never reaches a line the service did not receive, and
an unchanged re-save stays accepted.

The subscriber account is not carried by this DocType: it lives on
``Etablissement``, one SIRET per establishment, the password in a ``Password``
field at ``permlevel: 1``. :func:`load_config_from_etablissement` reads it
server-side for HR Manager and System Manager and never returns the secret;
:func:`load_config_from_environment` is kept for offline tests only and is not the
production path.

A draft is allowed to be **incomplete**. Criterion 3 requires
``create_from_timesheet_detail`` to return the created draft, and the prefilled
document legitimately misses the NIR, the employer address and the health service
that only HR can supply, so ``validate`` tolerates the issues reported by the
socle while the status is ``Brouillon``. Those issues are enforced, field by
field, when HR moves the declaration to ``Validé`` and by every attempt to render
the XML — the two points where an incomplete declaration would become a false
statement.
"""

from __future__ import annotations

import json
import os
import re

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import get_datetime, getdate, nowdate

from hrms.hr.doctype.dpae.declarations import HR_ROLES, declarations_for
from hrms.hr.doctype.dpae.line_status import (
	AGGREGATE_ROLES,
	PRE_DECLARED_STATUS_FIELD,
	reset_detail_status,
	restorable_status,
	sheet_lines,
	sync_detail_status,
	uncovered_lines,
)
from hrms.hr.doctype.etablissement.etablissement import PREFILL_FIELDS
from hrms.hr.dpae.config import DpaeConfig
from hrms.hr.dpae.constants import MODE_TEST, SERVICE_DIRECT, XML_ENCODING
from hrms.hr.dpae.errors import DpaeConfigError, DpaeValidationError
from hrms.hr.dpae.models import Contract, DpaeDues, Employee, EmployeeGroup, Employer
from hrms.hr.dpae.validation import validate_dues
from hrms.hr.dpae.xml_builder import build_dpae_xml

STATUS_DRAFT = "Brouillon"
STATUS_VALIDATED = "Validé"
STATUS_TEST = "Test"
#: Produced only by the future deposit-confirmation workflow: no draft, no HR
#: validation and no test flow may set it, and no whitelisted method offers it.
STATUS_DECLARED = "Déclaré"
STATUSES = (STATUS_DRAFT, STATUS_VALIDATED, STATUS_TEST, STATUS_DECLARED)

#: Roles allowed to build the URSSAF configuration from an establishment. The
#: secret is used server-side and never travels back to the caller.
CONFIG_ROLES = ("HR Manager", "System Manager")

#: Roles allowed to confirm an effective declaration server-side. The desk never
#: reaches that path: :func:`confirm_declaration` is not whitelisted.
CONFIRMATION_ROLES = ("HR Manager", "System Manager")

#: ``AGGREGATE_ROLES`` — the roles that may move the parent aggregate: promotion
#: to ``Declared`` as well as withdrawal, on top of the ``write`` permission of
#: the very timesheet — is imported from
#: :mod:`hrms.hr.doctype.dpae.line_status`, where the invalidation hook that
#: writes the same parent also lives, so the list exists once. It follows the
#: confirmation roles and adds ``HR User``, who may record a declaration but
#: cannot confirm one: moving the aggregate of a sheet they work on is their
#: business, granting ``Déclaré`` is not.

#: The savepoint :func:`confirm_declaration` opens around its save, the
#: projection of that save and the promotion that follows. Any exception rolls
#: all three back — a refusal of the save or of its projection no more leaves a
#: declaration behind than a refused promotion; a successful confirmation
#: releases it.
CONFIRMATION_SAVEPOINT = "dpae_declaration_confirmation"

#: The one Timesheet status :func:`sync_timesheet_declared_status` may write. A
#: withdrawal takes it back to whatever
#: :func:`hrms.hr.doctype.dpae.line_status.restorable_status` restores.
TIMESHEET_DECLARED_STATUS = "Declared"

#: Timesheet statuses the transition must never overwrite: the work is cancelled,
#: already billed or closed. A cancelled document is also caught by ``docstatus``.
TIMESHEET_LOCKED_STATUSES = ("Cancelled", "Billed", "Completed")

#: The statement a ``Déclaré`` document froze: once the deposit is recorded, none
#: of these values may move without a new server-side confirmation, because each
#: of them describes what was declared to the service. Layout breaks are absent —
#: they carry no value — and so is ``name``: the declaration is identified by it.
DECLARED_FIELDS = (
	"timesheet_detail",
	"timesheet",
	"employee",
	"employee_name",
	"sales_order",
	"company",
	"etablissement",
	"status",
	"declared_on",
	"employer_postal_code",
	"employer_phone_number",
	"employer_street_designation",
	"employer_town",
	"siret",
	"ape_code",
	"urssaf_code",
	"surname",
	"christian_name",
	"sex_code",
	"nir",
	"nir_key",
	"birth_date",
	"birth_town",
	"birth_department_code",
	"contract_type",
	"nature_code",
	"health_service_code",
	"start_date",
	"start_time",
	"end_date",
)

#: ``Employee.gender`` -> DSN sex code (``1`` male, ``2`` female). The labels are
#: the ones of the standard ``Gender`` records. Any other value leaves
#: ``sex_code`` empty: it is never guessed from a first name.
GENDER_SEX_CODES = {"Male": "1", "Female": "2"}

#: Environment variables holding the URSSAF subscriber account. They are read at
#: the moment a real deposit is attempted, never stored in the database.
CREDENTIAL_ENV_VARS = ("DPAE_SIRET", "DPAE_NOM", "DPAE_PRENOM", "DPAE_MOTDEPASSE")
SERVICE_ENV_VAR = "DPAE_SERVICE"

#: Socle field -> Frappe fieldname, so every rejection names the form field HR
#: has to fix. Keys are the last two segments of the socle dotted path.
_EMPLOYER_FIELDS = {
	"siret": "siret",
	"ape_code": "ape_code",
	"urssaf_code": "urssaf_code",
	"street_designation": "employer_street_designation",
	"town": "employer_town",
	"postal_code": "employer_postal_code",
	"phone_number": "employer_phone_number",
}
_EMPLOYEE_FIELDS = {
	"surname": "surname",
	"christian_name": "christian_name",
	"sex_code": "sex_code",
	"nir": "nir",
	"nir_key": "nir_key",
	"birth_date": "birth_date",
	"birth_town": "birth_town",
	"birth_department_code": "birth_department_code",
}
_CONTRACT_FIELDS = {
	"start_date": "start_date",
	"start_time": "start_time",
	"contract_type": "contract_type",
	"nature_code": "nature_code",
	"health_service_code": "health_service_code",
	"end_date": "end_date",
}
#: Issues about the payload as a whole land on the line that carries it.
_DOCUMENT_FIELDS = {"dues": "timesheet_detail", "employee_groups": "timesheet_detail"}


def frappe_field_for(issue_field: str) -> str:
	"""Return the Frappe fieldname carrying a socle issue path.

	``employer.postal_code`` becomes ``employer_postal_code``,
	``employee_groups[0].contract.start_date`` becomes ``start_date``. An
	unmapped leaf is returned as is, so a new socle field is never silently
	swallowed by the mapping.
	"""

	parts = str(issue_field).split(".")
	leaf = re.sub(r"\[\d+\]$", "", parts[-1])
	scope = parts[-2] if len(parts) > 1 else ""
	if scope == "employer":
		return _EMPLOYER_FIELDS.get(leaf, leaf)
	if scope == "employee":
		return _EMPLOYEE_FIELDS.get(leaf, leaf)
	if scope == "contract":
		return _CONTRACT_FIELDS.get(leaf, leaf)
	return _DOCUMENT_FIELDS.get(leaf, leaf)


def _field_message(field: str, message: str) -> str:
	"""One rejection line, Frappe fieldname first so the form can be fixed."""

	return _("Champ « {0} » : {1}").format(field, message)


def _throw(field: str, message: str) -> None:
	"""Raise a validation error naming the offending Frappe field."""

	frappe.throw(_field_message(field, message), frappe.ValidationError, title=_("DPAE"))


def _throw_issues(issues) -> None:
	"""Raise one error listing every issue, Frappe fieldname first on each line."""

	lines = [_field_message(frappe_field_for(issue.field), issue.message) for issue in issues]
	frappe.throw(
		_("Déclaration DPAE incomplète ou incohérente ({0} point(s)) :").format(len(lines))
		+ "<br>"
		+ "<br>".join(lines),
		frappe.ValidationError,
		title=_("DPAE"),
	)


def _as_iso(value) -> str | None:
	"""Return a Frappe ``Date`` value as an ISO date, ``None`` when it is empty."""

	if value in (None, ""):
		return None
	return getdate(value).isoformat()


def _text(value) -> str:
	"""Normalise a prefilled value for comparison: no value is an empty string."""

	return "" if value is None else str(value).strip()


def _same_value(left, right) -> bool:
	"""Whether two prefilled values are the same, ignoring padding and ``None``."""

	return _text(left) == _text(right)


#: The token a :class:`DeclarationConfirmation` is built from. It never leaves
#: this module, and it is not JSON-serialisable, so no request payload can carry it.
_CONFIRMATION_TOKEN = object()


class DeclarationConfirmation:
	"""Proof that an effective declaration was confirmed server-side.

	Only code running inside this module can build one: the constructor refuses
	any token but the private module object, and a proof is checked by identity
	of that token, so an RPC argument, a form value or a JSON body can never be
	mistaken for a confirmation. The object is deliberately not a boolean: a
	``True`` smuggled through a payload is not a proof, and a plain save
	therefore still cannot produce ``Déclaré``.
	"""

	__slots__ = ("_proof",)

	def __init__(self, token):
		if token is not _CONFIRMATION_TOKEN:
			raise ValueError("a declaration confirmation cannot be fabricated outside this module")
		self._proof = token

	def __repr__(self) -> str:
		return "<DeclarationConfirmation>"


#: The ready-made proof the future deposit workflow passes to
#: :func:`confirm_declaration`. Importing it is a server-side act: the module is
#: not reachable from a whitelisted endpoint, so the desk cannot ask for it.
DECLARATION_CONFIRMATION = DeclarationConfirmation(_CONFIRMATION_TOKEN)


def _is_declaration_confirmation(value) -> bool:
	"""Whether ``value`` is the module's proof and not a look-alike."""

	return type(value) is DeclarationConfirmation and getattr(value, "_proof", None) is _CONFIRMATION_TOKEN


class DPAE(Document):
	def validate(self):
		self.validate_declared_content()
		self.validate_status()
		self.validate_links()
		self.validate_declared_timesheet_access()
		self.validate_unique_timesheet_detail()
		self.validate_declaration()
		self.validate_etablissement()
		self.remember_previous_line()

	def validate_status(self):
		if self.status not in STATUSES:
			_throw(
				"status",
				_("valeur {0} inconnue, attendu {1} — aucun statut de dépôt réel n'existe").format(
					self.status or "", ", ".join(STATUSES)
				),
			)
		if self.status == STATUS_DECLARED and not self.declaration_confirmed():
			# ``Déclaré`` exists in the vocabulary but a save never produces it:
			# :func:`confirm_declaration` writes it from a server-side proof, and
			# nothing else may.
			_throw(
				"status",
				_("le statut Déclaré est réservé au workflow de confirmation de dépôt"),
			)

	def declaration_confirmed(self) -> bool:
		"""Whether this save is the one a server-side confirmation is performing.

		Two ways only: the column already says ``Déclaré`` (a re-save of a
		confirmed declaration), or :func:`confirm_declaration` set the
		non-persisted ``flags.dpae_declaration_confirmed`` with the module's
		proof for the duration of its own save. ``flags`` is not a column and the
		proof is not a boolean, so a form value or a payload key can produce
		neither.
		"""

		if self.stored_status() == STATUS_DECLARED:
			return True
		flags = getattr(self, "flags", None)
		if flags is None:
			return False
		proof = flags.get("dpae_declaration_confirmed") if isinstance(flags, dict) else None
		if proof is None:
			proof = getattr(flags, "dpae_declaration_confirmed", None)
		return _is_declaration_confirmation(proof)

	def stored_status(self):
		"""Status the document already carries in the database, if it exists."""

		if not self.name:
			return None
		return frappe.db.get_value("DPAE", self.name, "status")

	def stored_row(self, fields):
		"""The stored values of this declaration, read before the update writes them.

		One read of the row the service already received, taken while the database
		still holds it — ``validate`` runs before the write, so the previous
		document is the one compared. The values never leave this module: a
		mismatch is reported by fieldname only, never by quoting a value.
		"""

		if not self.name:
			return None
		return frappe.db.get_value("DPAE", self.name, list(fields), as_dict=True)

	def validate_declared_content(self):
		"""A ``Déclaré`` declaration is frozen: it never moves without confirmation.

		The recorded declaration describes one line and one statement. Pointing it
		at another line would project ``Déclaré`` on a line the service never
		received while leaving the original behind; leaving the status, or editing
		any field of the statement, would make the document describe something
		that was not declared. All of them are refused here — in ``validate``,
		therefore before the save and before any line is written — so only
		:func:`confirm_declaration` (``Validé`` to ``Déclaré``, with its
		server-side proof) produces such a document.

		An unchanged re-save stays accepted: that is what saving a loaded document
		without touching it does, and it leaves the declaration and its line
		exactly as they are. Only fieldnames are reported, never values: the row
		carries the NIR, and a rejection message must not quote it.
		"""

		row = self.stored_row(DECLARED_FIELDS)
		if not row or row.get("status") != STATUS_DECLARED:
			return
		for fieldname in DECLARED_FIELDS:
			if _same_value(getattr(self, fieldname, None), row.get(fieldname)):
				continue
			_throw(
				fieldname,
				_(
					"la déclaration {0} est Déclaré : ce champ ne peut plus être modifié "
					"sans une nouvelle confirmation serveur"
				).format(self.name),
			)

	def on_update(self):
		"""Project this declaration on its line, once the save is really stored.

		Frappe calls ``on_update`` on an insert as well as on an update, and only
		after the row was written, so this is the first point where the
		declaration exists to be projected. ``validate`` writes nothing: an
		insert or an update it refuses — a missing employee or company, a link
		that does not describe the same line, a status no save may produce —
		leaves every line status exactly as it was.
		"""

		self.project_line_status()

	def project_line_status(self) -> None:
		"""Mirror this declaration's state on its ``Timesheet Detail`` line.

		The line field is derived, never an input: each stored save recomputes it
		from the status this document really carries and from the status of the
		sheet it belongs to, so ``Declared`` only ever reaches the line through
		:func:`confirm_declaration` — the single path that writes ``Déclaré``.

		The write is a column update on the line, not a save of the parent
		``Timesheet``: a declaration never rewrites the sheet it belongs to, and
		:func:`sync_timesheet_declared_status` stays the only promotion. What a
		save does withdraw is a ``Declared`` aggregate the declarations no longer
		prove — a sheet left ``Declared`` by a declaration that moved away would
		otherwise describe a coverage that is gone — and it does so before the
		line is recomputed, so the line reads the sheet it ends up under.
		"""

		previous_detail, previous_timesheet = self.take_previous_link()
		if previous_detail and previous_detail != self.timesheet_detail:
			self.withdraw_timesheet_status(
				previous_timesheet or self.timesheet,
				undeclared_details=(previous_detail,),
			)
			reset_detail_status(previous_detail)
		self.withdraw_timesheet_status(self.timesheet)
		sync_detail_status(self.timesheet_detail, self.status)

	def withdraw_timesheet_status(self, timesheet, undeclared_details=()) -> str | None:
		"""Withdraw a parent ``Declared`` the declarations no longer prove."""

		return withdraw_timesheet_declared_status(
			timesheet, undeclared_details=undeclared_details
		)

	def remember_previous_line(self) -> None:
		"""Capture the links this save is about to replace, before it is written.

		Read at the end of ``validate``, where the stored row still is the
		previous one, and kept on ``flags`` — an attribute no column stores — so
		:meth:`take_previous_link` never has to read the new links back after the
		update. The projection consumes them, so a completed save leaves no trace
		on ``flags``, and a refused ``validate`` never reaches this call at all —
		a refused save does not even project.
		"""

		self.flags.dpae_previous_timesheet_detail = (
			frappe.db.get_value("DPAE", self.name, "timesheet_detail") if self.name else None
		)
		self.flags.dpae_previous_timesheet = (
			frappe.db.get_value("DPAE", self.name, "timesheet") if self.name else None
		)

	def take_previous_link(self):
		"""Consume the links :meth:`remember_previous_line` captured."""

		flags = getattr(self, "flags", None)
		if flags is None:
			return None, None
		detail = flags.pop("dpae_previous_timesheet_detail", None)
		timesheet = flags.pop("dpae_previous_timesheet", None)
		return detail, timesheet

	def on_trash(self):
		"""A deleted declaration withdraws what it gave its line and its sheet.

		The row still exists while ``on_trash`` runs, so the sheet is asked to
		withdraw ``Declared`` as if this line were already uncovered, and the
		line is then recomputed from its sheet — never read back from the
		declaration being removed. A deletion therefore leaves no ``Declared``
		behind, on the line or on the aggregate.
		"""

		self.withdraw_timesheet_status(
			self.timesheet, undeclared_details=(self.timesheet_detail,)
		)
		reset_detail_status(self.timesheet_detail)

	def validate_links(self):
		"""Refuse a declaration whose links do not describe the same line."""

		if not self.timesheet_detail or not self.timesheet:
			# Missing values are reported by the socle (on a validated
			# declaration) and by Frappe's own mandatory check.
			return

		detail = frappe.db.get_value(
			"Timesheet Detail",
			self.timesheet_detail,
			["parent", "parenttype", "sales_order"],
			as_dict=True,
		)
		if not detail:
			_throw(
				"timesheet_detail",
				_("la ligne {0} n'existe pas").format(self.timesheet_detail),
			)
		if detail.parenttype != "Timesheet" or detail.parent != self.timesheet:
			_throw(
				"timesheet",
				_("la ligne {0} appartient à {1} {2}, pas à {3}").format(
					self.timesheet_detail, detail.parenttype, detail.parent, self.timesheet
				),
			)

		# The order is coherent in both directions, whatever the status is: a
		# declaration that empties or substitutes the order carried by its line
		# describes a link that cannot be verified.
		if detail.sales_order:
			if not self.sales_order:
				_throw(
					"sales_order",
					_("la ligne {0} porte la commande {1} : la déclarer vide est refusé").format(
						self.timesheet_detail, detail.sales_order
					),
				)
			if detail.sales_order != self.sales_order:
				_throw(
					"sales_order",
					_("la ligne {0} porte la commande {1}, pas {2}").format(
						self.timesheet_detail, detail.sales_order, self.sales_order
					),
				)
		elif self.sales_order:
			_throw(
				"sales_order",
				_("la ligne {0} ne porte aucune commande : la commande {1} n'est pas vérifiable").format(
					self.timesheet_detail, self.sales_order
				),
			)

		timesheet = frappe.db.get_value("Timesheet", self.timesheet, ["employee", "company"], as_dict=True)
		if not timesheet:
			_throw("timesheet", _("la feuille de temps {0} n'existe pas").format(self.timesheet))
		if self.employee and timesheet.employee != self.employee:
			_throw(
				"employee",
				_("la feuille de temps {0} porte le salarié {1}, pas {2}").format(
					self.timesheet, timesheet.employee, self.employee
				),
			)
		if self.company and timesheet.company and timesheet.company != self.company:
			_throw(
				"company",
				_("la feuille de temps {0} porte la société {1}, pas {2}").format(
					self.timesheet, timesheet.company, self.company
				),
			)

	def validate_declared_timesheet_access(self):
		"""Refuse a declaration write on a ``Declared`` sheet the caller cannot move.

		A save on an already declared sheet touches the aggregate: the projection
		withdraws a ``Declared`` the new state no longer proves, and that
		withdrawal is a write on the parent ``Timesheet``. It checks the roles and
		the ``write`` permission — and it used to check them from ``on_update``,
		that is once the row was stored: a refused check then left the
		declaration behind, on a sheet that denies precisely the write it needed.

		The gate therefore runs here, in ``validate``, before anything is
		persisted: refused, it reaches neither the row nor the projection, so a
		draft refused on a ``Declared`` sheet leaves the same declarations and the
		same line statuses as before the attempt. The check itself is the one the
		aggregate transitions use (:data:`AGGREGATE_ROLES` and the document-level
		``write`` permission), read from the stored sheet and never from the
		document being saved.

		Only the sheet this save targets can need that check: a sheet is
		``Declared`` when every one of its lines carries a ``Déclaré``
		declaration, and such a declaration is frozen — it cannot move away. A
		save on a ``Declared`` sheet is therefore either a re-save of a frozen
		declaration or a new one on a line it does not cover, and both are decided
		here.
		"""

		if not self.timesheet:
			return
		sheet_status = frappe.db.get_value("Timesheet", self.timesheet, "status")
		if sheet_status != TIMESHEET_DECLARED_STATUS:
			return
		frappe.only_for(AGGREGATE_ROLES)
		frappe.has_permission("Timesheet", "write", doc=self.timesheet, throw=True)

	def validate_unique_timesheet_detail(self):
		"""One line, one declaration: a second DPAE would declare the hire twice."""

		if not self.timesheet_detail:
			return
		filters = {"timesheet_detail": self.timesheet_detail}
		if self.name:
			filters["name"] = ("!=", self.name)
		existing = frappe.db.exists("DPAE", filters)
		if existing:
			_throw(
				"timesheet_detail",
				_("la ligne {0} est déjà déclarée par {1}").format(self.timesheet_detail, existing),
			)

	def validate_declaration(self):
		"""Run the socle validation on the values HR filled in."""

		issues = validate_dues(self.dpae_dues(), declared_on=self.declared_date())
		if not issues or self.status == STATUS_DRAFT:
			# A draft may be saved incomplete; see the module docstring.
			return
		_throw_issues(issues)

	def validate_etablissement(self, required: bool = False):
		"""The linked establishment must exist, be active, match the company, and
		be the source of the SIRET and of the prefilled employer data.

		A draft may leave the link empty — HR picks the establishment while the
		declaration is being filled in. A declaration HR moves to ``Validé`` and
		every attempt to render a flow must carry one (``required=True``), and the
		establishment must then be active and belong to the document's company:
		neither the company nor the SIRET is ever guessed.

		The establishment is also canonical: :data:`PREFILL_FIELDS` carry its
		values and nothing else. A validated declaration and every flow require
		each field to hold exactly the establishment's value; a draft tolerates an
		empty field, because HR has not filled it yet, but never a contradicting
		one. Re-pointing the link to another establishment of the same company
		therefore cannot leave the previous SIRET or the previous employer block
		behind.
		"""

		if not self.etablissement:
			if required or self.status != STATUS_DRAFT:
				_throw(
					"etablissement",
					_("un établissement actif de la société est requis pour déclarer"),
				)
			return

		row = frappe.db.get_value(
			"Etablissement",
			self.etablissement,
			["company", "active", *PREFILL_FIELDS],
			as_dict=True,
		)
		if not row:
			_throw("etablissement", _("l'établissement {0} n'existe pas").format(self.etablissement))
		if not row.get("active"):
			_throw("etablissement", _("l'établissement {0} est inactif").format(self.etablissement))
		if self.company and row.get("company") and row.get("company") != self.company:
			_throw(
				"etablissement",
				_("l'établissement {0} appartient à la société {1}, pas à {2}").format(
					self.etablissement, row.get("company"), self.company
				),
			)
		self.validate_etablissement_data(
			row, strict=bool(required) or self.status != STATUS_DRAFT
		)

	def validate_etablissement_data(self, row, *, strict: bool):
		"""Refuse a value the linked establishment does not carry.

		``strict`` is the declaration HR validated and every rendered flow: each
		prefilled field must equal the establishment's value exactly. A draft
		tolerates an empty field but not a contradicting value, so a draft that
		changed the link cannot keep the previous SIRET or employer block.
		"""

		for fieldname in PREFILL_FIELDS:
			expected = row.get(fieldname)
			actual = self.get(fieldname)
			if _same_value(actual, expected):
				continue
			if not strict and not _text(actual):
				continue
			_throw(
				fieldname,
				_(
					"la valeur {0} ne correspond pas à l'établissement {1}, qui porte {2}"
				).format(_text(actual) or _("(vide)"), self.etablissement, _text(expected) or _("(vide)")),
			)

	def declared_date(self) -> str:
		"""Declaration date of the document, never an implicit ``today``."""

		return self.declared_on or nowdate()

	def dpae_dues(self) -> DpaeDues:
		"""Build the socle payload from the document, without defaulting anything."""

		return DpaeDues(
			employer=Employer(
				siret=self.siret,
				ape_code=self.ape_code,
				urssaf_code=self.urssaf_code,
				street_designation=self.employer_street_designation,
				town=self.employer_town,
				postal_code=self.employer_postal_code,
				phone_number=self.employer_phone_number,
			),
			employee_groups=[
				EmployeeGroup(
					employee=Employee(
						surname=self.surname,
						christian_name=self.christian_name,
						sex_code=self.sex_code,
						nir=self.nir,
						nir_key=self.nir_key,
						birth_date=_as_iso(self.birth_date),
						birth_town=self.birth_town,
						birth_department_code=self.birth_department_code,
					),
					contract=Contract(
						start_date=_as_iso(self.start_date),
						start_time=self.start_time,
						contract_type=self.contract_type,
						nature_code=self.nature_code,
						health_service_code=self.health_service_code,
						end_date=_as_iso(self.end_date),
					),
				)
			],
		)

	def build_test_xml(self) -> str:
		"""Render the test flow (``Test.Indicator = 1``) as a string, never stored.

		The socle validates again and its issues are re-raised with the Frappe
		fieldname in front, so an incomplete declaration cannot produce a flow
		claiming to be a deposition. A flow always names its establishment: the
		link must be set, active and coherent with the company whatever the status
		is, so an unattached draft is refused here and not only on ``Validé``.
		"""

		self.validate_etablissement(required=True)
		try:
			payload = build_dpae_xml(self.dpae_dues(), MODE_TEST, declared_on=self.declared_date())
		except DpaeValidationError as exc:
			_throw_issues(exc.issues)
			raise
		return payload.decode(XML_ENCODING)


def active_etablissements(company: str):
	"""Active establishments of ``company``, read for their non-secret data only.

	Two rows are enough to tell "exactly one" from "several": the caller never
	needs the full list, and a password is not in the field list.
	"""

	if not company:
		return []
	return (
		frappe.db.get_all(
			"Etablissement",
			filters={"company": company, "active": 1},
			fields=["name", *PREFILL_FIELDS],
			limit_page_length=2,
		)
		or []
	)


def apply_etablissement_defaults(doc) -> None:
	"""Prefill ``doc`` from the single active establishment of its company.

	One match: the establishment and its non-secret employer data are copied, so
	HR does not retype a SIRET that SIRET-uniqueness already pins. Zero or several
	matches: nothing is copied and the link stays empty — picking one among
	several SIRETs is an HR decision, never a guess.
	"""

	rows = active_etablissements(doc.company)
	if len(rows) != 1:
		return
	row = rows[0]
	doc.etablissement = row.get("name")
	for fieldname in PREFILL_FIELDS:
		setattr(doc, fieldname, row.get(fieldname))


@frappe.whitelist()
def create_from_timesheet_detail(timesheet_detail: str, timesheet: str | None = None):
	"""Create a DPAE draft from one ``Timesheet Detail`` line and return it.

	The line, its ``Timesheet``, the employee carried by that timesheet and the
	sales order carried by the line are read and re-checked here, so a caller
	cannot declare a line against another employee, another timesheet or another
	order. A line already declared is refused instead of overwritten.
	"""

	frappe.only_for(HR_ROLES)

	if not timesheet_detail:
		_throw("timesheet_detail", _("une ligne de feuille de temps est requise"))

	detail = frappe.db.get_value(
		"Timesheet Detail",
		timesheet_detail,
		["parent", "parenttype", "sales_order", "from_time"],
		as_dict=True,
	)
	if not detail or detail.parenttype != "Timesheet" or not detail.parent:
		_throw(
			"timesheet_detail",
			_("la ligne {0} n'appartient à aucune feuille de temps").format(timesheet_detail),
		)
	if timesheet and timesheet != detail.parent:
		_throw(
			"timesheet",
			_("la ligne {0} appartient à {1}, pas à {2}").format(timesheet_detail, detail.parent, timesheet),
		)

	parent = frappe.db.get_value(
		"Timesheet",
		detail.parent,
		["employee", "employee_name", "company"],
		as_dict=True,
	)
	if not parent or not parent.employee:
		_throw("employee", _("la feuille de temps {0} ne porte aucun salarié").format(detail.parent))

	existing = frappe.db.exists("DPAE", {"timesheet_detail": timesheet_detail})
	if existing:
		_throw(
			"timesheet_detail",
			_("la ligne {0} est déjà déclarée par {1}").format(timesheet_detail, existing),
		)

	employee = (
		frappe.db.get_value(
			"Employee",
			parent.employee,
			["employee_name", "first_name", "last_name", "gender", "date_of_birth"],
			as_dict=True,
		)
		or frappe._dict()
	)

	doc = frappe.new_doc("DPAE")
	doc.timesheet_detail = timesheet_detail
	doc.timesheet = detail.parent
	doc.employee = parent.employee
	doc.employee_name = parent.employee_name or employee.get("employee_name")
	doc.company = parent.company
	doc.sales_order = detail.sales_order
	doc.status = STATUS_DRAFT
	doc.declared_on = nowdate()

	# The establishment and its employer data, when the company has exactly one
	# active one. Several SIRETs mean an HR choice: the link stays empty.
	apply_etablissement_defaults(doc)

	# Identity and sex, as Employee really carries them. An unknown gender leaves
	# the sex code empty rather than picking one.
	doc.surname = employee.get("last_name")
	doc.christian_name = employee.get("first_name")
	doc.sex_code = GENDER_SEX_CODES.get((employee.get("gender") or "").strip())
	doc.birth_date = employee.get("date_of_birth")

	# The hire date and time are the ones of the declared line.
	if detail.from_time:
		moment = get_datetime(detail.from_time)
		doc.start_date = moment.date().isoformat()
		doc.start_time = moment.strftime("%H:%M")

	doc.insert()
	return doc


@frappe.whitelist()
def get_declarations(timesheet_details) -> dict:
	"""Return the declarations of these lines to an authorised HR caller.

	The Timesheet form asks for the state of the lines it displays, so it can
	offer the creation only on a line that has none and open the existing draft
	otherwise. The answer carries a name and a status per line and nothing else:
	the NIR, the password and the token of a draft never leave it.

	HR only, checked here and not only in the form: the name and the status of a
	payroll declaration are HR data, and this endpoint must not become a way
	around the permissions of the DocType.
	"""

	frappe.only_for(HR_ROLES)

	if timesheet_details in (None, ""):
		# Nothing displayed, nothing to declare: the form asks with its own lines.
		return {}
	if isinstance(timesheet_details, str):
		try:
			timesheet_details = json.loads(timesheet_details or "[]")
		except ValueError:
			_throw("timesheet_detail", _("la liste des lignes de feuille de temps est illisible"))
	if not isinstance(timesheet_details, (list, tuple)):
		_throw("timesheet_detail", _("une liste de lignes de feuille de temps est requise"))

	return declarations_for(timesheet_details)


@frappe.whitelist()
def generate_test_xml(name: str) -> str:
	"""Return the test flow of ``name`` for an authorised HR user.

	The flow is returned to the caller and nothing else happens: it is not
	stored, not messaged and not logged. The only log line carries the document
	name and the size — never the NIR, a password or a token. The rendered flow
	itself necessarily carries the NIR and the birth data, because the service
	reads them from the declaration: it reaches the authorised HR caller and stops
	there.
	"""

	frappe.only_for(HR_ROLES)
	if not name:
		_throw("name", _("un DPAE est requis"))

	doc = frappe.get_doc("DPAE", name)
	frappe.has_permission("DPAE", "read", doc=doc, throw=True)
	xml = doc.build_test_xml()
	frappe.logger("dpae").info(f"DPAE {doc.name}: test flow rendered ({len(xml)} characters), not stored")
	return xml


def load_config_from_environment(environment=None) -> DpaeConfig:
	"""Build the subscriber-account configuration from the environment only.

	Offline and test path, never the production one: in production the account of
	a declaration is the one of its establishment, read through
	:func:`load_config_from_etablissement`. The five authentication values live in
	``DPAE_SIRET``, ``DPAE_NOM``, ``DPAE_PRENOM``, ``DPAE_MOTDEPASSE`` and
	``DPAE_SERVICE``. A missing variable is reported by name, without echoing any
	other value.
	"""

	env = os.environ if environment is None else environment
	values = {name: (env.get(name) or "").strip() for name in CREDENTIAL_ENV_VARS}
	missing = [name for name, value in values.items() if not value]
	if missing:
		raise DpaeConfigError(f"missing environment variable(s): {', '.join(missing)}")

	return DpaeConfig(
		siret=values["DPAE_SIRET"],
		nom=values["DPAE_NOM"],
		prenom=values["DPAE_PRENOM"],
		motdepasse=values["DPAE_MOTDEPASSE"],
		service=(env.get(SERVICE_ENV_VAR) or SERVICE_DIRECT).strip(),
	)

def load_config_from_etablissement(etablissement: str) -> DpaeConfig:
	"""Build the subscriber configuration of an establishment, server-side only.

	HR Manager and System Manager only, checked here and not only in the form: the
	password is read with ``doc.get_password("motdepasse")`` and stays inside the
	returned :class:`~hrms.hr.dpae.config.DpaeConfig`, whose ``repr`` hides it.
	The function is deliberately **not** whitelisted, so the secret never reaches
	a response, a report, a message or a log — the desk asks for a declaration, not
	for an account.
	"""

	frappe.only_for(CONFIG_ROLES)
	if not etablissement:
		_throw("etablissement", _("un établissement est requis"))

	doc = frappe.get_doc("Etablissement", etablissement)
	frappe.has_permission("Etablissement", "read", doc=doc, throw=True)

	motdepasse = doc.get_password("motdepasse", raise_exception=False)
	if not motdepasse:
		raise DpaeConfigError(f"no motdepasse set on Etablissement {doc.name}")

	return DpaeConfig(
		siret=doc.siret,
		nom=doc.nom,
		prenom=doc.prenom,
		motdepasse=motdepasse,
		service=(doc.service or SERVICE_DIRECT).strip(),
	)


def confirm_declaration(doc, confirmation, *, declared_on: str | None = None):
	"""Record an effective declaration and move the document to ``Déclaré``.

	The only path that produces ``Déclaré``, and a server-side one: the caller
	must hold the module's :data:`DECLARATION_CONFIRMATION` proof, be HR Manager
	or System Manager, and the declaration must be ``Validé``, complete and
	attached to a canonical establishment. The ``validate_status`` guard is
	lifted for the duration of this save only, through the non-persisted
	``flags`` attribute carrying that proof — a plain save still cannot produce
	the status, and no whitelisted endpoint exists to ask for this function.

	The same workflow then promotes the parent ``Timesheet`` through
	:func:`sync_timesheet_declared_status`: a confirmation that declared every
	line of a sheet must leave that sheet ``Declared``, without the caller having
	to remember a second call. The promotion is a refusal like any other — it
	checks its own roles and the ``write`` permission on the sheet — so the save,
	the projection it runs and the promotion all sit inside
	:data:`CONFIRMATION_SAVEPOINT`. **Any** exception takes the whole workflow
	down: the savepoint is rolled back and the exception re-raised, leaving the
	declaration ``Validé``, its line untouched and the sheet as it was — whether
	the refusal came from the promotion, from ``doc.save()`` or from the
	``on_update`` projection. A confirmation that reaches the end releases the
	savepoint. No half-state, where the service holds a declaration the sheet
	denies, can be stored.
	"""

	if not _is_declaration_confirmation(confirmation):
		_throw("status", _("une confirmation de déclaration côté serveur est requise"))

	frappe.only_for(CONFIRMATION_ROLES)

	if isinstance(doc, str):
		doc = frappe.get_doc("DPAE", doc)
	if doc is None or not getattr(doc, "name", None):
		_throw("status", _("une déclaration enregistrée est requise"))
	frappe.has_permission("DPAE", "write", doc=doc, throw=True)

	if doc.status != STATUS_VALIDATED:
		_throw(
			"status",
			_("seule une déclaration Validé peut être confirmée, statut {0}").format(doc.status or ""),
		)
	if declared_on:
		doc.declared_on = declared_on

	# The declaration must still be complete and its establishment canonical:
	# confirming an incomplete or mis-linked statement would claim a deposit that
	# would be refused by the service.
	doc.validate()

	doc.flags.dpae_declaration_confirmed = confirmation
	previous_status = doc.status
	frappe.db.savepoint(CONFIRMATION_SAVEPOINT)
	try:
		doc.status = STATUS_DECLARED
		doc.save()
		sync_timesheet_declared_status(doc.timesheet)
	except Exception:
		# The save, the projection it triggers and the promotion are one
		# workflow: any refusal — from ``sync_timesheet_declared_status``, from
		# ``doc.save()`` itself or from the ``on_update`` projection — takes all
		# of them down, so no state where the service holds a declaration the
		# sheet denies can be stored.
		doc.status = previous_status
		frappe.db.rollback(save_point=CONFIRMATION_SAVEPOINT)
		raise
	else:
		# Only a confirmation that reached the end of the workflow releases its
		# savepoint: nothing is left to roll back.
		frappe.db.release_savepoint(CONFIRMATION_SAVEPOINT)
		return doc.status
	finally:
		doc.flags.pop("dpae_declaration_confirmed", None)


def sync_timesheet_declared_status(timesheet: str) -> str:
	"""Move the parent ``Timesheet`` to ``Declared`` once every line is declared.

	Internal transition, not whitelisted: the desk cannot ask for it, and the DPAE
	status is only *read* here. A declaration becomes ``Déclaré`` through the
	future deposit-confirmation workflow, so this function never writes a
	declaration status; it only reflects the state of the lines on their parent.

	The parent status changes only when **every** ``time_logs`` line carries a
	``Déclaré`` DPAE. A line without a declaration, a draft, a ``Validé`` or a
	``Test`` declaration leaves the parent untouched: partial coverage is not a
	declaration.

	The rule is read from the declarations themselves and not from the
	``status`` projection of the lines: the projection is derived, so a value a
	client managed to force into a grid payload proves nothing, and this
	transition never writes a line field either — a parent status never replaces
	the line statuses it aggregates.

	A closed timesheet is never rewritten either: a cancelled (``docstatus 2``),
	billed or completed sheet keeps the status it has and the function returns it
	unchanged — declaring work that is already invoiced would be a false
	statement. An **empty** sheet is never promoted: it carries no line, so no
	declaration proves anything about it and ``Declared`` would announce a
	coverage that does not exist. The caller must hold one of
	:data:`AGGREGATE_ROLES` and the write permission on this very timesheet,
	otherwise the function raises before reading anything else. Returns the
	resulting Timesheet status.
	"""

	frappe.only_for(AGGREGATE_ROLES)
	if not timesheet:
		_throw("timesheet", _("une feuille de temps est requise"))
	if not frappe.db.exists("Timesheet", timesheet):
		_throw("timesheet", _("la feuille de temps {0} n'existe pas").format(timesheet))

	# The transition moves a parent document: the caller must be allowed to write
	# this one, not merely to read a declaration.
	frappe.has_permission("Timesheet", "write", doc=timesheet, throw=True)

	sheet = frappe.db.get_value("Timesheet", timesheet, ["status", "docstatus"], as_dict=True) or {}
	current = sheet.get("status")
	if sheet.get("docstatus") == 2 or current in TIMESHEET_LOCKED_STATUSES:
		return current
	if current == TIMESHEET_DECLARED_STATUS:
		# Already promoted: rewriting it would overwrite the status memorised by
		# the promotion that produced it, and lose what a withdrawal restores.
		return current
	lines = (
		frappe.db.get_all(
			"Timesheet Detail",
			filters={"parent": timesheet, "parenttype": "Timesheet"},
			fields=["name"],
		)
		or []
	)
	line_names = [row.get("name") for row in lines if row.get("name")]
	if not line_names:
		# No line, no proof: an empty sheet is never promoted.
		return current

	rows = (
		frappe.db.get_all(
			"DPAE",
			filters={"timesheet_detail": ["in", line_names]},
			fields=["timesheet_detail", "status"],
		)
		or []
	)
	statuses = {row.get("timesheet_detail"): row.get("status") for row in rows}
	if any(statuses.get(name) != STATUS_DECLARED for name in line_names):
		return current

	frappe.db.set_value(
		"Timesheet",
		timesheet,
		{
			"status": TIMESHEET_DECLARED_STATUS,
			# The status this sheet carried before the aggregate: memorised so a
			# withdrawal can restore it — ``Sent`` in particular — as long as no
			# line changed in between. The line-change hook clears it otherwise.
			PRE_DECLARED_STATUS_FIELD: current,
		},
	)
	return TIMESHEET_DECLARED_STATUS


def withdraw_timesheet_declared_status(timesheet: str, *, undeclared_details=()) -> str | None:
	"""Withdraw a parent ``Declared`` the declarations no longer prove.

	``Declared`` is only ever an aggregate of proven ``Déclaré`` declarations, so
	it must not outlive them: a sheet left ``Declared`` while one of its lines is
	no longer covered returns to ``Draft``. This is what a removal, a
	cancellation or a move calls, through :meth:`DPAE.project_line_status` and
	:meth:`DPAE.on_trash`. An **empty** sheet is uncovered by definition — no
	line, no declaration — so a withdrawal pulls it back to ``Draft`` as well
	instead of leaving an aggregate nothing can justify. ``undeclared_details``
	names the lines whose declaration is leaving and would still look covered in
	the table.

	Dropping a claim nobody can prove still moves a parent document, so the write
	is gated exactly like the promotion: the caller must hold one of
	:data:`AGGREGATE_ROLES` and the ``write`` permission on this very timesheet.
	The gate is checked before the write and only when there is something to
	withdraw — a sheet that is not ``Declared`` needs no permission to stay as it
	is — and a refused withdrawal raises before writing anything, so neither the
	sheet nor its lines change.

	A cancelled document, and a sheet that is cancelled, billed or completed, is
	left exactly as it is. Otherwise the withdrawal restores the status the
	promotion memorised in ``pre_declared_status`` — ``Sent`` reinstated over a
	sheet nobody touched since, ``Draft`` for a sheet that was a draft — through
	:func:`hrms.hr.doctype.dpae.line_status.restorable_status`, which answers a
	valid status of the vocabulary other than ``Declared`` and the closed
	states: those are the ones a promotion can have memorised. The
	memorisation is cleared once it has served, so the next promotion records the
	status afresh, and a sheet whose lines changed since the promotion no longer
	carries one — the line-change hook cleared it, and the withdrawal answers
	``Draft``. Returns the resulting status, ``None`` when there was nothing to
	do.
	"""

	if not timesheet:
		return None

	sheet = frappe.db.get_value(
		"Timesheet",
		timesheet,
		["status", "docstatus", PRE_DECLARED_STATUS_FIELD],
		as_dict=True,
	)
	if not sheet:
		return None
	current = sheet.get("status")
	if sheet.get("docstatus") == 2 or current != TIMESHEET_DECLARED_STATUS:
		return current

	lines = sheet_lines(timesheet)
	if lines and not uncovered_lines(timesheet, undeclared_details, lines=lines):
		return current

	# A withdrawal is a write on a ``Timesheet``: the caller must be allowed to
	# make it, exactly as for the promotion, and the check precedes the write.
	frappe.only_for(AGGREGATE_ROLES)
	frappe.has_permission("Timesheet", "write", doc=timesheet, throw=True)

	restored = restorable_status(sheet.get(PRE_DECLARED_STATUS_FIELD))
	frappe.db.set_value(
		"Timesheet",
		timesheet,
		{"status": restored, PRE_DECLARED_STATUS_FIELD: None},
	)
	return restored
