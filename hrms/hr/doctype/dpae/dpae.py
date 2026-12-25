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
   ``timesheet_detail``, then calls :func:`hrms.hr.dpae.validate_dues` with the
   declaration date carried by the document — never a hidden ``date.today()``.
   No network call happens on save.
3. :func:`generate_test_xml` renders the ``FR_DUE_Upload`` flow in test mode
   (``Test.Indicator = 1``) for an authorised HR user, without persisting it and
   without writing the NIR, a password or a token into a log, a message or a
   report.

The document is not submittable and its status stops at
``Brouillon``/``Validé``/``Test``/``Déclaré``. ``Déclaré`` is reserved for the
future deposit-confirmation workflow: no draft, no HR validation, no test flow and
no whitelisted method produces it, and :func:`sync_timesheet_declared_status` only
mirrors an existing declaration on the parent ``Timesheet``. No "deposited" or
"real" state exists, and no URSSAF deposit is implemented here.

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

#: The one Timesheet status :func:`sync_timesheet_declared_status` may write.
TIMESHEET_DECLARED_STATUS = "Declared"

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


class DPAE(Document):
	def validate(self):
		self.validate_status()
		self.validate_links()
		self.validate_unique_timesheet_detail()
		self.validate_etablissement()
		self.validate_declaration()

	def validate_status(self):
		if self.status not in STATUSES:
			_throw(
				"status",
				_("valeur {0} inconnue, attendu {1} — aucun statut de dépôt réel n'existe").format(
					self.status or "", ", ".join(STATUSES)
				),
			)
		if self.status == STATUS_DECLARED and self.stored_status() != STATUS_DECLARED:
			# ``Déclaré`` exists in the vocabulary but a save never produces it:
			# the deposit-confirmation workflow will write it once a real
			# declaration is confirmed, and nothing else may.
			_throw(
				"status",
				_("le statut Déclaré est réservé au workflow de confirmation de dépôt"),
			)

	def stored_status(self):
		"""Status the document already carries in the database, if it exists."""

		if not self.name:
			return None
		return frappe.db.get_value("DPAE", self.name, "status")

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
		"""The linked establishment must exist, be active and match the company.

		A draft may leave the link empty — HR picks the establishment while the
		declaration is being filled in. A declaration HR moves to ``Validé`` and
		every attempt to render a flow must carry one (``required=True``), and the
		establishment must then be active and belong to the document's company:
		neither the company nor the SIRET is ever guessed.
		"""

		if not self.etablissement:
			if required or self.status != STATUS_DRAFT:
				_throw(
					"etablissement",
					_("un établissement actif de la société est requis pour déclarer"),
				)
			return

		row = frappe.db.get_value("Etablissement", self.etablissement, ["company", "active"], as_dict=True)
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


def sync_timesheet_declared_status(timesheet: str) -> str:
	"""Move the parent ``Timesheet`` to ``Declared`` once every line is declared.

	Internal transition, not whitelisted: the desk cannot ask for it, and the DPAE
	status is only *read* here. A declaration becomes ``Déclaré`` through the
	future deposit-confirmation workflow, so this function never writes a
	declaration status; it only reflects the state of the lines on their parent.

	The parent status changes only when **every** ``time_logs`` line carries a
	``Déclaré`` DPAE. A line without a declaration, a draft, a ``Validé`` or a
	``Test`` declaration leaves the parent untouched: partial coverage is not a
	declaration. Returns the resulting Timesheet status.
	"""

	if not timesheet:
		_throw("timesheet", _("une feuille de temps est requise"))
	if not frappe.db.exists("Timesheet", timesheet):
		_throw("timesheet", _("la feuille de temps {0} n'existe pas").format(timesheet))

	current = frappe.db.get_value("Timesheet", timesheet, "status")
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

	frappe.db.set_value("Timesheet", timesheet, "status", TIMESHEET_DECLARED_STATUS)
	return TIMESHEET_DECLARED_STATUS
