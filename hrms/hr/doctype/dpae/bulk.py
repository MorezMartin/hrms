# License: GNU General Public License v3. See license.txt

"""Bulk operations on ``DPAE``: create a batch of drafts, deposit a selection.

Two separate actions, with two separate gates and two separate write paths:

1. :func:`create_dpae_batch` builds one draft per eligible ``Timesheet Detail``
   line, from an explicit ``Timesheet`` or from a period. It reuses
   :func:`~hrms.hr.doctype.dpae.dpae.create_from_timesheet_detail` for every
   line — the same prefilled values, the same links, the same ``Brouillon``
   status — and never writes ``Validé``, ``Test`` or ``Déclaré``. A line already
   covered by a declaration is skipped, never overwritten, and each attempt has
   its own savepoint, so a refused insertion leaves no declaration behind while
   the other lines continue. The answer is bounded to :data:`MAX_BATCH_LINES`
   lines and carries DPAE names and motifs only.
2. :func:`deposit_dpae_batch` deposits a selection of declarations that HR has
   already validated (``Validé``). The browser sends names and nothing else: the
   status of every declaration is re-read here, from the stored row.

The period of the first action is the ``start_date``/``end_date`` window of the
``Timesheet`` records, not the dates of the individual lines: a sheet is in the
period when its own window overlaps the requested one, both bounds included.
Using a Timesheet directly is what the Timesheet form does; the period is what
the ``Sales Order HR`` report offers, from its own date filters.

The second action is in **test mode only**, and it keeps three separate things
apart: the flow, the transport and the proof.

* A flow is built with ``Test.Indicator = 1`` and a real-mode flow is refused
  before it could be sent; ``allow_real_deposit`` is never set by this package.
* The transport (:func:`set_deposit_transport`, module-level, never whitelisted)
  answers a :class:`DepositResponse`: the raw HTTP status, headers, body and
  inflated payload the service returned. It carries **no** acceptance and **no**
  proof — a transport can only say what the socket got. A selection may mix
  establishments, so the adapter is resolved per declaration through
  :func:`transport_for` and the declaration's *stored* ``etablissement``: a flow
  is never sent with another establishment's account, and an establishment
  without an adapter answers ``transport_required`` without sending.
* A separate validator (:func:`set_deposit_validator`, module-level, never
  whitelisted) applies the confirmed response contract to that raw answer.
  :func:`validate_deposit_answer` — non-whitelisted too — runs it, builds a
  :class:`DepositProof` from a validated acceptance, and transmits **that
  object** to :func:`confirm_deposit`, the dedicated non-whitelisted step that
  verifies the proof and only then delegates to
  :func:`~hrms.hr.doctype.dpae.dpae.confirm_declaration`. The proof the
  validator builds is the proof the confirmation checks: it is never built and
  then ignored, and the adapter, not the validator, is what cannot declare.

Both are absent by default, which is the state of a bench whose subscriber
account and accepted-response schema are not confirmed: every item then answers
``transport_required`` (or ``validation_required`` when only the transport is
installed) and **nothing is written** — not even a flow is built. An adapter
alone can never declare a hire, and the tests inject the transport and the
validator separately. Any transport, validation, permission or confirmation
error annuls that one declaration — its status stays the one it had — and the
other items carry on with their own result.

Before any of that, the deposit **consults the persisted attempt** of the
declaration (:mod:`hrms.hr.doctype.dpae.attempts`) and lets it decide whether a
flow may leave at all. The consultation is fail-closed in both directions:

* a ``Confirmed`` attempt is ignored — the declaration was already declared, a
  second send would say the same thing twice;
* an ``AcceptedPendingConfirmation`` attempt resumes the *local* confirmation
  from the reference stored on it, without sending the flow again;
* a ``SentUnknown`` attempt answers ``reconciliation_required``: the previous
  flow may have reached the service, and no local state can prove it did not, so
  a human reconciles before anything else is sent;
* a ``Rejected`` attempt answers ``previously_rejected`` — a refusal is not a
  reason to retry automatically.

The attempt is opened only once a send is possible, and its state is committed
**before** the outgoing call: if that write does not commit, no call is made.
A transport that raises leaves the attempt ``SentUnknown``; an accepted answer
is recorded with its non-secret reference *before* the local confirmation, so a
crash between the two is resumable instead of resendable; and a local
confirmation that fails keeps the accepted attempt pending, with the
declaration ``Validé``.

No motif returned by this module is ever the text of an exception: every reason
is one of the module's own whitelisted messages (:data:`REASONS`), the field
name of a rejected column when the whitelist knows it, and nothing else. A
``frappe.ValidationError`` quoting a NIR or a password therefore cannot reach
the browser.
"""

from __future__ import annotations

import json
import re

import frappe
from frappe import _
from frappe.utils import getdate

from hrms.hr.doctype.dpae import attempts
from hrms.hr.doctype.dpae.declarations import HR_ROLES, declarations_for
from hrms.hr.doctype.dpae.dpae import (
	CONFIRMATION_ROLES,
	DECLARATION_CONFIRMATION,
	STATUS_VALIDATED,
	_throw,
	confirm_declaration,
	create_from_timesheet_detail,
)
from hrms.hr.dpae.xml_builder import payload_is_real_mode

# --- Bounds -----------------------------------------------------------------
#: One creation walks at most this many lines: the answer stays bounded.
MAX_BATCH_LINES = 200
#: A period longer than this is refused rather than walking years of sheets.
MAX_PERIOD_DAYS = 366
#: A deposit is a hand-checked act: a larger selection is refused.
MAX_BATCH_NAMES = 200
#: Longest motif returned for one line — a message, never a dump of values.
MAX_REASON_LENGTH = 200

#: The savepoint :func:`create_dpae_batch` opens around **one** line. A refused
#: insertion rolls it back, so no declaration of that line survives; a stored
#: one releases it. The confirmation opens its own savepoint, inside the
#: declaration controller, around the save, its projection and the promotion.
CREATE_SAVEPOINT = "dpae_batch_creation"

#: ``YYYY-MM-DD``: the only shape a period bound may take.
ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")

#: The outcome of one deposit, one per declaration.
OUTCOME_DEPOSITED = "deposited"
OUTCOME_TRANSPORT_REQUIRED = "transport_required"
OUTCOME_VALIDATION_REQUIRED = "validation_required"
OUTCOME_REFUSED = "refused"
OUTCOME_SKIPPED = "skipped"
OUTCOME_ERROR = "error"
#: The declaration's attempt says it is already declared: nothing to send.
OUTCOME_ALREADY_CONFIRMED = "already_confirmed"
#: The accepted answer was recorded and the local confirmation ran again, with
#: no flow sent.
OUTCOME_CONFIRMATION_RESUMED = "confirmation_resumed"
#: A previous flow may have reached the service: reconcile before sending.
OUTCOME_RECONCILIATION_REQUIRED = "reconciliation_required"
#: The service already refused this content: no automatic resend follows.
OUTCOME_PREVIOUSLY_REJECTED = "previously_rejected"

#: The savepoint around one local confirmation: the declaration save, the line
#: projection it runs, the parent promotion and the attempt write are one act.
DEPOSIT_CONFIRMATION_SAVEPOINT = "dpae_deposit_confirmation"


# --- Motif whitelist ---------------------------------------------------------
#: Every motif this module may return, by code. The browser only ever sees one
#: of these strings: an exception contributes at most a fieldname that appears
#: in :data:`SAFE_FIELDS`, never its own text. A message quoting a NIR, a
#: password or a token therefore has no way out of the server.
REASONS = {
	"cancelled_sheet": "feuille de temps annulée",
	"no_employee": "la feuille de temps ne porte aucun salarié",
	"no_company": "la feuille de temps ne porte aucune société",
	"duplicate": "{dpae} couvre déjà cette ligne",
	"unknown_dpae": "la déclaration demandée n'existe pas",
	"status_not_eligible": "statut {status} : seules les déclarations Validé sont déposées",
	"transport_required": "aucun transport URSSAF configuré côté serveur : aucun dépôt n'a été tenté",
	"etablissement_transport_required": (
		"aucun transport configuré pour l'établissement {etablissement} : aucun dépôt n'a été tenté"
	),
	"validator_required": ("aucun validateur de réponse confirmé côté serveur : aucun dépôt n'a été tenté"),
	"answer_invalid": "le transport n'a pas retourné une réponse HTTP brute exploitable",
	"answer_refused": "la réponse du service n'a pas été validée par le contrat de réponse",
	"validation_refused": "validation refusée par le serveur",
	"validation_refused_field": "validation refusée sur le champ « {field} »",
	"permission_refused": "opération refusée : permission insuffisante",
	"operation_refused": "opération refusée par le serveur",
	"already_confirmed": "cette déclaration a déjà été confirmée : aucun nouvel envoi",
	"confirmation_resumed": "réponse déjà acceptée : confirmation locale reprise sans nouvel envoi",
	"reconciliation_required": (
		"un envoi précédent n'a pas de réponse connue : réconciliation obligatoire avant tout nouvel envoi"
	),
	"previously_rejected": "le service a déjà refusé ce contenu : aucun renvoi automatique",
	"attempt_not_persisted": "la tentative n'a pas pu être enregistrée : aucun envoi n'a été fait",
	"answer_not_recorded": (
		"réponse acceptée mais non enregistrée : réconciliation obligatoire avant toute confirmation"
	),
	"transport_refused_before_send": "le transport a refusé avant tout envoi : aucun octet n'est parti",
	"content_changed": (
		"le contenu de la déclaration a changé alors qu'une tentative précédente n'est pas terminée : "
		"réconciliation obligatoire avant tout nouvel envoi"
	),
}

#: The only column names a motif may quote: the fields of the ``DPAE`` doctype
#: and the selectors of these endpoints. A fieldname outside this set is dropped
#: rather than echoed.
SAFE_FIELDS = frozenset(
	{
		"ape_code",
		"birth_date",
		"birth_department_code",
		"birth_town",
		"christian_name",
		"company",
		"contract_type",
		"declared_on",
		"employee",
		"employee_name",
		"employer_phone_number",
		"employer_postal_code",
		"employer_street_designation",
		"employer_town",
		"end_date",
		"etablissement",
		"health_service_code",
		"name",
		"names",
		"nature_code",
		"nir",
		"nir_key",
		"sales_order",
		"siret",
		"start_date",
		"start_time",
		"status",
		"timesheet",
		"timesheet_detail",
		"urssaf_code",
	}
)

#: ``Champ « field » : message`` — the prefix ``_throw`` writes. Only the field
#: is read from it, and only when :data:`SAFE_FIELDS` knows it.
FIELD_PREFIX = re.compile(r"^Champ « ([^»]{1,64}) »")


# --- One report line ---------------------------------------------------------


def motif(code: str, **values) -> str:
	"""The whitelisted motif of ``code``, formatted, and nothing else."""

	try:
		text = REASONS[code]
	except KeyError:
		text = REASONS["operation_refused"]
	if values:
		text = text.format(**values)
	return " ".join(str(text).split())[:MAX_REASON_LENGTH]


def _reason(exc) -> str:
	"""A whitelisted motif for a refusal, never the text an exception carried.

	The message of an exception is untrusted: a validation raised while a
	secret is in scope can quote it. So the text is *read* for one thing only —
	the Frappe fieldname of a ``Champ « … » : …`` rejection, kept when
	:data:`SAFE_FIELDS` knows it — and the motif is then built from
	:data:`REASONS`. Everything else, including the class of the exception,
	stays on the server.
	"""

	if isinstance(exc, frappe.PermissionError):
		return motif("permission_refused")
	if isinstance(exc, frappe.ValidationError):
		field = _safe_field(exc)
		return motif("validation_refused_field", field=field) if field else motif("validation_refused")
	return motif("operation_refused")


def _safe_field(exc) -> str | None:
	"""The whitelisted fieldname a validation error names, or ``None``."""

	match = FIELD_PREFIX.match(" ".join(str(exc).split()))
	if not match:
		return None
	field = match.group(1).strip()
	return field if field in SAFE_FIELDS else None


def _iso_date(value) -> str | None:
	"""A stored date as an ISO date, ``None`` when it is empty or unreadable."""

	if value in (None, ""):
		return None
	try:
		return getdate(value).isoformat()
	except (TypeError, ValueError):
		return None


# --- Creation ----------------------------------------------------------------


@frappe.whitelist()
def create_dpae_batch(timesheet=None, start_date=None, end_date=None) -> dict:
	"""Create one DPAE draft per eligible line of a sheet or of a period.

	At least one selector is required, and an explicit ``timesheet`` wins over a
	period: the form declares the sheet it displays, whatever dates the caller
	also sent. A period is two ISO bounds, inclusive, at most
	:data:`MAX_PERIOD_DAYS` long, and it selects ``Timesheet`` records whose own
	``start_date``/``end_date`` window overlaps it — the dates of the sheets, not
	the dates of their lines. ``end_date`` is not a required field of
	``Timesheet``: a sheet whose ``end_date`` is empty or SQL ``NULL`` is a
	one-day window at its ``start_date``, and the query asks the database for
	those rows explicitly rather than losing them on a ``NULL`` comparison.

	Eligible lines are the ``Timesheet Detail`` rows of those sheets that carry
	an employee and a company and no declaration yet. An already covered line is
	reported as a duplicate and left alone; a line without an employee or without
	a company is an error of its own and does not stop the others. Nothing here
	moves the status of a sheet or of a line: the drafts are ``Brouillon``, and
	only the confirmation of a deposit produces anything else.

	The answer is exactly ``{"created": [...], "skipped": [...], "errors": [...]}``
	with a DPAE name and a status per created line and an explicit motif per
	skipped or refused one — no NIR, no password, no token, no flow.
	"""

	frappe.only_for(HR_ROLES)

	if timesheet:
		sheets = _selected_sheet(timesheet)
	else:
		sheets = _sheets_within(*_period(start_date, end_date))

	lines = _lines_of(sheets)
	covered = declarations_for([line.get("name") for line in lines])

	created, skipped, errors = [], [], []
	for line in lines[:MAX_BATCH_LINES]:
		detail = line.get("name")
		sheet = sheets.get(line.get("parent")) or {}
		if sheet.get("docstatus") == 2:
			skipped.append({"timesheet_detail": detail, "reason": motif("cancelled_sheet")})
			continue
		if not sheet.get("employee"):
			errors.append(
				{
					"timesheet_detail": detail,
					"reason": motif("no_employee"),
				}
			)
			continue
		if not sheet.get("company"):
			errors.append(
				{
					"timesheet_detail": detail,
					"reason": motif("no_company"),
				}
			)
			continue
		declaration = covered.get(detail)
		if declaration:
			skipped.append(
				{
					"timesheet_detail": detail,
					"dpae": declaration.get("dpae"),
					"reason": motif("duplicate", dpae=declaration.get("dpae")),
				}
			)
			continue

		# One line, one transaction: the declaration and the line projection the
		# stored draft writes are both undone when this insertion is refused.
		frappe.db.savepoint(CREATE_SAVEPOINT)
		try:
			doc = create_from_timesheet_detail(detail)
		except Exception as exc:
			frappe.db.rollback(save_point=CREATE_SAVEPOINT)
			errors.append({"timesheet_detail": detail, "reason": _reason(exc)})
		else:
			frappe.db.release_savepoint(CREATE_SAVEPOINT)
			created.append({"timesheet_detail": detail, "dpae": doc.name, "status": doc.status})

	return {"created": created, "skipped": skipped, "errors": errors}


def _period(start_date, end_date) -> tuple[str, str]:
	"""Validate the two inclusive ISO bounds of a period and return them."""

	if not start_date or not end_date:
		_throw("start_date", _("une période exige une date de début et une date de fin"))

	bounds = []
	for fieldname, value in (("start_date", start_date), ("end_date", end_date)):
		text = str(value).strip()
		if not ISO_DATE.fullmatch(text):
			_throw(
				fieldname,
				_("la date {0} n'est pas une date ISO (AAAA-MM-JJ)").format(text),
			)
		try:
			bounds.append(getdate(text))
		except (TypeError, ValueError):
			_throw(fieldname, _("la date {0} n'existe pas").format(text))

	start, end = bounds
	if start > end:
		_throw(
			"start_date",
			_("la date de début {0} est postérieure à la date de fin {1}").format(
				start.isoformat(), end.isoformat()
			),
		)
	if (end - start).days > MAX_PERIOD_DAYS:
		_throw("end_date", _("la période dépasse {0} jours").format(MAX_PERIOD_DAYS))
	return start.isoformat(), end.isoformat()


def _selected_sheet(timesheet: str) -> dict:
	"""The one sheet an explicit selector names, refused when it cannot be used."""

	row = frappe.db.get_value(
		"Timesheet",
		timesheet,
		["name", "docstatus", "employee", "company"],
		as_dict=True,
	)
	if not row or not row.get("name"):
		_throw("timesheet", _("la feuille de temps {0} n'existe pas").format(timesheet))
	if row.get("docstatus") == 2:
		_throw("timesheet", _("la feuille de temps {0} est annulée").format(timesheet))
	return {
		row.get("name"): {
			"name": row.get("name"),
			"docstatus": row.get("docstatus"),
			"employee": row.get("employee"),
			"company": row.get("company"),
		}
	}


def _sheets_within(start: str, end: str) -> dict:
	"""Sheets whose own ``start_date``/``end_date`` window overlaps the period.

	The SQL filter asks the database for the same overlap, inclusive on both
	bounds, and it explicitly includes the sheets whose ``end_date`` is empty or
	SQL ``NULL``: a comparison against ``NULL`` is never true, so without that
	branch the very sheets the one-day rule is about would never come back and
	the Python fallback could not rescue them. ``end_date`` is not a required
	field of ``Timesheet``, so this is the normal case, not an edge one.

	The filter is the canonical nested form Frappe parses —
	``[condition, "and", [condition, "or", condition]]`` — and not
	``["or", [condition, condition]]``, which ``_parse_nested_filters`` refuses:
	a group starts with a condition, so a leading ``"or"`` would reach
	``apply_list_filters`` as the clause ``["or", [...]]`` and Frappe would refuse
	the fieldname ``"or"``. The syntax is pinned by the harness, which runs the
	clauses through a transcription of the server's own parser.

	The overlap is then checked again, in Python and inclusive, so the bound is
	proven rather than inferred from the operator a database happens to support
	— and a sheet without an end date counts as a one-day window at its start.
	A cancelled sheet is kept here, so its lines are reported as skipped with a
	motif instead of disappearing from the answer.
	"""

	rows = (
		frappe.db.get_all(
			"Timesheet",
			filters=[
				["Timesheet", "start_date", "<=", end],
				"and",
				[
					["Timesheet", "end_date", ">=", start],
					"or",
					["Timesheet", "end_date", "is", "not set"],
				],
			],
			fields=["name", "docstatus", "employee", "company", "start_date", "end_date"],
			limit_page_length=MAX_BATCH_LINES,
		)
		or []
	)

	sheets = {}
	for row in rows:
		name = row.get("name")
		if not name:
			continue
		first = _iso_date(row.get("start_date"))
		if not first:
			continue
		last = _iso_date(row.get("end_date")) or first
		if first > end or last < start:
			continue
		sheets[name] = {
			"name": name,
			"docstatus": row.get("docstatus"),
			"employee": row.get("employee"),
			"company": row.get("company"),
		}
	return sheets


def _lines_of(sheets: dict) -> list[dict]:
	"""The ``Timesheet Detail`` rows of these sheets, in the order they are read."""

	names = list(sheets)
	if not names:
		return []
	rows = (
		frappe.db.get_all(
			"Timesheet Detail",
			filters={"parent": ["in", names], "parenttype": "Timesheet"},
			fields=["name", "parent", "parenttype"],
			limit_page_length=0,
		)
		or []
	)
	return [
		row
		for row in rows
		if row.get("name") and row.get("parenttype") == "Timesheet" and row.get("parent") in sheets
	]


# --- Transport boundary ------------------------------------------------------


class DepositResponse:
	"""The raw HTTP answer of the service for one flow, and nothing else.

	``status_code``, ``headers`` and ``body`` are what the socket returned;
	``payload`` is the document to read — the body once a
	``Content-Encoding: gzip`` was inflated, the body itself when it was not.
	The two are kept apart on purpose: the raw bytes prove what arrived, the
	payload is what a validator parses, and neither is an acceptance. The class
	carries **no** ``accepted`` flag and **no** proof, by construction: a
	transport reports what the service answered, it never decides whether the
	declaration is true. Only :func:`validate_deposit_answer` reads this object,
	and only through the confirmed response contract.

	``body`` is kept out of ``__repr__``: a service answer is not a secret, but
	it is not a log line either.
	"""

	__slots__ = ("body", "headers", "payload", "status_code")

	def __init__(self, status_code=0, headers=None, body=b"", payload=None):
		self.status_code = status_code
		self.headers = dict(headers or {})
		if isinstance(body, (bytes, bytearray)):
			self.body = bytes(body)
		else:
			self.body = str(body).encode("utf-8")
		if payload is None:
			self.payload = self.body
		elif isinstance(payload, (bytes, bytearray)):
			self.payload = bytes(payload)
		else:
			self.payload = str(payload).encode("utf-8")

	def __repr__(self) -> str:
		return f"<DepositResponse status_code={self.status_code!r} size={len(self.body)}>"


class DepositVerdict:
	"""What a server-side response validator answers for one raw response.

	``accepted`` must be the boolean ``True``: a truthy string, a dict or a
	missing attribute is read as a refusal, so no look-alike can declare a hire.
	``reference`` is the opaque, non-secret identifier the contract allows; it
	stays on the server and never reaches the browser.
	"""

	__slots__ = ("accepted", "reference")

	def __init__(self, accepted=False, reference=None):
		self.accepted = accepted
		self.reference = reference

	def __repr__(self) -> str:
		return f"<DepositVerdict accepted={self.accepted!r}>"


#: The token a :class:`DepositProof` is built from. It never leaves this module,
#: so no caller can assemble a proof of its own.
_PROOF_TOKEN = object()


class DepositProof:
	"""The server-side proof that one response was validated and confirmed.

	It is built by :func:`validate_deposit_answer` alone, after the validator
	accepted the raw response, and it is verified by :func:`confirm_deposit`
	before any write. An adapter cannot manufacture one: the token is
	module-private and :func:`_is_deposit_proof` checks its identity, so a
	look-alike class, a foreign instance or a hand-made token is refused.
	"""

	__slots__ = ("_token", "reference")

	def __init__(self, token, reference=None):
		self._token = token
		self.reference = reference

	def __repr__(self) -> str:
		return "<DepositProof validated=True>"


def _is_deposit_proof(proof) -> bool:
	"""Whether ``proof`` is one this module built, not a look-alike."""

	return isinstance(proof, DepositProof) and proof._token is _PROOF_TOKEN


#: The transport adapter and the response validator configured for this
#: process, if any. Both are set by server-side code only — an app hook or a
#: test — and never by a request.
_TRANSPORT = None
_VALIDATOR = None


def set_deposit_transport(transport) -> None:
	"""Install the server-side transport adapter. Not whitelisted, on purpose.

	The only way in is code running inside the application: an HTTP parameter
	cannot reach this function, so a browser cannot decide where a flow is sent
	nor bypass the gate. The adapter answers a :class:`DepositResponse` and
	nothing more; it cannot declare anything by itself. A test installs a local
	adapter here to replay the loop without any network.
	"""

	global _TRANSPORT
	_TRANSPORT = transport


def clear_deposit_transport() -> None:
	"""Remove the installed adapter, putting the process back to the default."""

	global _TRANSPORT
	_TRANSPORT = None


def deposit_transport():
	"""The adapter currently installed, or ``None`` when none is configured."""

	return _TRANSPORT


def transport_for(doc):
	"""The adapter to use for ``doc``, chosen from its stored establishment.

	A batch may mix establishments, so the installed adapter is never taken as
	is and applied to every flow: it is asked for the adapter of the
	declaration's *stored* ``etablissement``. Two shapes are accepted, and
	neither can borrow another account:

	* a resolver (``for_etablissement``) — the registry of
	  :mod:`~hrms.hr.doctype.dpae.transport`, which answers the adapter
	  registered for that establishment and ``None`` for any other;
	* a single adapter bound to one establishment (``etablissement``), which
	  answers itself for that one and ``None`` for every other, so a
	  mono-establishment install can never send one establishment's flow with
	  another's account.

	An adapter that answers neither shape — no resolver, no non-empty
	``etablissement`` — says nothing about whose account it holds, so it is
	**refused**: there is no fallback that would hand it the whole batch. A
	selection of two establishments must never leave on whichever account
	happens to be installed, so an unscoped adapter answers ``None`` and the
	declaration is refused before any flow is built.

	``None`` means no adapter for this declaration: nothing is built and
	nothing is sent.
	"""

	installed = deposit_transport()
	if installed is None:
		return None
	resolver = getattr(installed, "for_etablissement", None)
	if callable(resolver):
		return resolver(getattr(doc, "etablissement", None))
	bound = getattr(installed, "etablissement", None)
	if isinstance(bound, str) and bound.strip():
		declared = getattr(doc, "etablissement", None)
		declared = declared.strip() if isinstance(declared, str) else ""
		return installed if bound.strip() == declared else None
	return None


def set_deposit_validator(validator) -> None:
	"""Install the server-side response validator. Not whitelisted either.

	The validator receives ``(response, doc)`` — the raw :class:`DepositResponse`
	and the declaration it belongs to — and answers a :class:`DepositVerdict`
	when the answer satisfies the confirmed response contract. It is a second,
	independent piece: a transport alone never declares anything, and a
	validator alone has no flow to read.
	"""

	global _VALIDATOR
	_VALIDATOR = validator


def clear_deposit_validator() -> None:
	"""Remove the installed validator, putting the process back to the default."""

	global _VALIDATOR
	_VALIDATOR = None


def deposit_validator():
	"""The validator currently installed, or ``None`` when none is configured."""

	return _VALIDATOR


def validate_deposit_answer(response, doc=None, *, on_accepted=None, on_refused=None):
	"""Validate a raw response, build the proof, and confirm through it.

	The **only** path to ``Déclaré`` outside the controller itself, and a
	server-side one: nothing here can be reached from a request. It applies the
	installed validator to the raw response, builds the :class:`DepositProof` from
	a validated acceptance, and hands **that very object** to
	:func:`confirm_deposit`, which verifies it before delegating to
	:func:`~hrms.hr.doctype.dpae.dpae.confirm_declaration`. A proof built and then
	discarded would be no proof at all, so the object the validator produced is
	the one the confirmation receives.

	``on_accepted`` is the deposit's own record of the acceptance: it runs with
	``(verdict, response)`` after the validator accepted and **before** the
	confirmation, which is where ``AcceptedPendingConfirmation`` and the
	non-secret reference are persisted. An exception raised there stops the
	confirmation: an accepted answer that could not be recorded must not produce
	a local ``Déclaré``, because nothing would then be resumable.

	``on_refused`` runs with ``(verdict, response)`` when the answer was *not*
	accepted, which lets the caller tell a refusal the response contract
	pronounced — a well-formed :class:`DepositVerdict` with ``accepted`` not
	``True``, a definitive answer — from a validator that answered something the
	contract does not recognise. The first is a rejection to record; the second
	is a local contract violation, which must leave the attempt unknown.

	Returns the proof it built, so a caller — and a test — can tell the proof that
	was transmitted from the one that was not. ``None`` means **no write**: no
	validator installed, a response that is not a :class:`DepositResponse`, or a
	verdict that is not ``accepted is True``.
	"""

	validator = deposit_validator()
	if validator is None:
		return None
	if not isinstance(response, DepositResponse):
		return None
	if doc is None or not getattr(doc, "name", None):
		_throw("status", _("une déclaration enregistrée est requise"))

	verdict = validator(response, doc)
	if not isinstance(verdict, DepositVerdict) or verdict.accepted is not True:
		if on_refused is not None:
			on_refused(verdict, response)
		return None

	proof = DepositProof(_PROOF_TOKEN, verdict.reference)
	if on_accepted is not None:
		on_accepted(verdict, response)
	return confirm_deposit(doc, proof)


def confirm_deposit(doc, proof):
	"""Confirm one declaration from a validated deposit proof. Not whitelisted.

	The dedicated server-side step the deposit proof needs: it verifies the proof
	it is handed — the module-private token, not a name or a truthy value — and
	only then delegates to
	:func:`~hrms.hr.doctype.dpae.dpae.confirm_declaration`, which requires its own
	:data:`~hrms.hr.doctype.dpae.dpae.DECLARATION_CONFIRMATION` token. Both tokens
	stay inside the process: neither is a parameter, a return value or a log line,
	and no caller can assemble either.

	A forged proof — another module's object, a look-alike class, the real class
	built on a token the caller made up, ``None`` — is refused *before* anything
	is written, so the declaration keeps the status it had. Returns the proof it
	verified, which is the one it received.
	"""

	if not _is_deposit_proof(proof):
		_throw("status", _("la preuve de déclaration côté serveur est invalide"))

	confirm_declaration(doc, DECLARATION_CONFIRMATION)
	return proof


# --- Deposit -----------------------------------------------------------------


@frappe.whitelist()
def deposit_dpae_batch(names) -> dict:
	"""Deposit a selection of ``Validé`` declarations, in test mode only.

	``names`` is the multi-selection of the list view: a list, or its JSON text.
	An empty list, a list longer than :data:`MAX_BATCH_NAMES` and a malformed
	one are refused before anything is read; duplicates are folded, so a name
	selected twice is deposited once. Nothing else is accepted from the caller:
	no status, no proof, no transport.

	Every declaration is re-read server-side — its stored status decides whether
	it is eligible — and the flow is rebuilt from the document, never supplied.
	Without an adapter every item answers ``transport_required``; with an adapter
	but no response validator every item answers ``validation_required`` and not
	even a flow is built, because an adapter alone can never declare a hire. With
	both, a raw answer no validator accepts ends as ``refused``. Only a validated
	acceptance reaches
	:func:`~hrms.hr.doctype.dpae.dpae.confirm_declaration`, through
	:func:`validate_deposit_answer` — which stores ``Déclaré``, projects the line
	and promotes the parent sheet when every line is covered. Any failure annuls
	that one declaration, leaving its previous status, and the remaining items
	continue.

	The answer is ``{"results": [...]}``, one ``{"dpae", "outcome", "status"}``
	per selection — plus a ``reason`` — with no NIR, no password, no token and no
	flow.
	"""

	frappe.only_for(CONFIRMATION_ROLES)
	selected = _selected_names(names)
	return {"results": [_deposit_one(name) for name in selected]}


def _selected_names(names) -> list[str]:
	"""The bounded, de-duplicated selection a deposit works on."""

	if isinstance(names, str):
		try:
			names = json.loads(names)
		except ValueError:
			_throw("names", _("la liste des DPAE sélectionnés est illisible"))
	if not isinstance(names, (list, tuple)):
		_throw("names", _("une liste de DPAE sélectionnés est requise"))

	selected, seen = [], set()
	for value in names:
		name = str(value or "").strip()
		if not name or name in seen:
			continue
		seen.add(name)
		selected.append(name)

	if not selected:
		_throw("names", _("au moins un DPAE est requis"))
	if len(selected) > MAX_BATCH_NAMES:
		_throw(
			"names",
			_("au plus {0} DPAE par dépôt").format(MAX_BATCH_NAMES),
		)
	return selected


def _test_flow(doc) -> str:
	"""Render the test flow of ``doc``, the only mode this package sends.

	``build_test_xml`` renders ``Test.Indicator = 1`` and refuses an incomplete
	declaration or an establishment that is not canonical. The indicator is read
	back before anything is handed over: a real-mode flow is refused here, and
	``allow_real_deposit`` is never turned on by this package.
	"""

	flow = doc.build_test_xml()
	if payload_is_real_mode(flow):
		_throw("status", _("un flux en mode réel ne peut pas être déposé par ce lot"))
	return flow


class AcceptanceNotRecorded(Exception):
	"""An accepted answer whose acceptance could not be stored.

	Raised by the deposit's own ``on_accepted`` hook, so the answer can say
	"reconcile" instead of "error": the service accepted a flow the local store
	cannot account for, which is exactly the case a second send would duplicate.
	"""


class TransportRefusedBeforeSend(Exception):
	"""A transport that knows no byte left the process.

	An adapter may raise this — and only this — when it refused *before*
	connecting: an unset endpoint, a refused credential read, a local rendering
	failure. Every other exception means the flow may have been written, so the
	attempt stays ``SentUnknown``.
	"""


class _Confirmation:
	"""The savepoint that makes a confirmation and its attempt write one act.

	``confirm_declaration`` already wraps the save, the projection and the parent
	promotion in its own savepoint. That is not enough here: the attempt write
	``Confirmed`` happens *after* it returns, outside it, and a refusal between
	the two would leave a ``Déclaré`` declaration beside an attempt still
	``AcceptedPendingConfirmation`` — a state whose next resumption cannot even
	confirm, because the declaration is no longer ``Validé``. So the deposit opens
	this one around the whole act and releases it only at the end.

	It is opened *after* the acceptance is recorded, for two reasons: the
	``AcceptedPendingConfirmation`` row and its reference must survive a failed
	confirmation — that is what makes a resumption possible — and
	``frappe.db.commit()`` releases every savepoint of the transaction, so a
	savepoint opened before that commit would have nothing left to roll back to.

	It is a context manager, and that is what makes the act whole: an exception
	*inside* the block is undone by :meth:`undo`, and so is an exception raised
	while *releasing* the savepoint at the end. A release that fails is a failure
	of the act like any other — the rows it would have released are still
	uncommitted, neither released nor undone — so :meth:`close` rolls them back
	before re-raising. Writing ``with confirmation:`` is therefore the only way
	to use it: a bare ``close()`` in the ``else`` branch of a ``try`` would let a
	refused release escape with the declaration left ``Déclaré``.
	"""

	def __init__(self):
		self.opened = False

	def __enter__(self):
		return self

	def __exit__(self, exc_type, exc, traceback):
		if exc_type is not None:
			# The act failed: put the declaration, its line, the parent and the
			# attempt back together, then let the refusal reach the caller.
			self.undo()
			return False
		# The act reached its end: release the savepoint, and roll the act back
		# if the release itself fails.
		self.close()
		return False

	def open(self) -> None:
		frappe.db.savepoint(DEPOSIT_CONFIRMATION_SAVEPOINT)
		self.opened = True

	def close(self) -> None:
		"""Release the savepoint; a release that fails undoes the act first.

		``release_savepoint`` can refuse — a connection lost between the write and
		the release, a savepoint the server no longer holds. Leaving that
		exception to propagate on its own would commit nothing but roll nothing
		back either: the declaration would stay ``Déclaré`` with the attempt still
		``AcceptedPendingConfirmation``. So the rollback runs here, and the
		release failure is the error the caller finally sees.
		"""

		if not self.opened:
			return
		try:
			frappe.db.release_savepoint(DEPOSIT_CONFIRMATION_SAVEPOINT)
		except BaseException:
			try:
				self.undo()
			except Exception:
				# The rollback could not be issued either. The release failure is
				# still the one that explains why, so it is what propagates.
				pass
			raise
		self.opened = False

	def undo(self) -> None:
		"""Take the declaration, its line, the parent and the attempt back together."""

		if not self.opened:
			return
		self.opened = False
		frappe.db.rollback(save_point=DEPOSIT_CONFIRMATION_SAVEPOINT)


def _deposit_one(name: str) -> dict:
	"""Deposit one declaration, and answer what happened to it.

	Every refusal is caught here: the declaration keeps the status it had — read
	back from the database, never from the request — and the caller gets a motif
	instead of an exception, so the other selected declarations still run.

	The order is the contract: lock the declaration, re-read its stored status,
	then consult the persisted attempt and let it forbid the send, then gate on
	the transport and the validator, then render the flow, then record the
	attempt, commit it, and only then call the transport.
	"""

	try:
		if not frappe.db.exists("DPAE", name):
			return _result(name, None, OUTCOME_ERROR, motif("unknown_dpae"))

		# ``FOR UPDATE`` on the declaration: from here on no other session can
		# commit a send for it without this read seeing the stored attempt. A
		# lock that cannot be taken is an operational refusal, and no flow is
		# built — the failure reaches the caller as a bounded error, not a send.
		doc = attempts.locked_declaration(name)
		frappe.has_permission("DPAE", "read", doc=doc, throw=True)
		frappe.has_permission("DPAE", "write", doc=doc, throw=True)

		# The stored status decides, not a value carried by the request.
		status = _stored_status(name)
		if status != STATUS_VALIDATED:
			return _result(
				name,
				status,
				OUTCOME_SKIPPED,
				motif("status_not_eligible", status=status or _("(vide)")),
			)

		# Before any transport: what the attempt record says about this content.
		key = attempts.attempt_key(doc)
		existing = attempts.find_attempt(key, for_update=True)
		blocked = _attempt_verdict(name, existing)
		if blocked is not None:
			return blocked

		# The content may have changed since a send that never finished: a new
		# key is a new attempt locally, not a licence to send it beside one that
		# may still be with the service.
		if attempts.find_unfinished(name, for_update=True, exclude_key=key):
			return _result(
				name,
				status,
				OUTCOME_RECONCILIATION_REQUIRED,
				motif("content_changed"),
			)

		# The adapter is the one of *this* declaration's establishment: a batch
		# may mix establishments, so a process-wide adapter is never applied to
		# a flow that is not its own. No adapter for this establishment means no
		# flow is built and nothing is sent.
		transport = transport_for(doc)
		if transport is None:
			if deposit_transport() is None:
				return _result(name, status, OUTCOME_TRANSPORT_REQUIRED, motif("transport_required"))
			return _result(
				name,
				status,
				OUTCOME_TRANSPORT_REQUIRED,
				motif("etablissement_transport_required", etablissement=doc.etablissement or ""),
			)

		# An adapter on its own is not a proof: without a validator for the
		# confirmed response contract, no flow is even built.
		if deposit_validator() is None:
			return _result(name, status, OUTCOME_VALIDATION_REQUIRED, motif("validator_required"))

		# Rendering comes first: a declaration that cannot produce a flow has
		# nothing to send, so no attempt row is opened for it.
		flow = _test_flow(doc)

		attempt, failure = _attempt_for_send(doc, existing)
		if failure is not None:
			return failure

		# The commitment, in its own transaction, before any outgoing call. A
		# write that does not commit means no call at all.
		try:
			attempts.register_send(attempt)
		except Exception as exc:
			_annotate(attempt, attempts.ERROR_OUTBOX_NOT_PERSISTED)
			_remember_failure(name, exc)
			return _result(
				name, status, OUTCOME_ERROR, motif("attempt_not_persisted")
			)

		try:
			response = transport.deposit(flow)
		except TransportRefusedBeforeSend:
			# Proven local refusal: nothing left the process, so the attempt is
			# re-armable instead of unknown.
			attempts.record_failed_before_send(attempt, error_code=attempts.ERROR_TRANSPORT_RAISED)
			return _result(name, status, OUTCOME_ERROR, motif("transport_refused_before_send"))
		except Exception as exc:
			# The flow may have been written and the answer is unknown, not
			# absent: the attempt stays ``SentUnknown`` and blocks any resend.
			_annotate(attempt, attempts.ERROR_TRANSPORT_RAISED)
			raise exc

		if not isinstance(response, DepositResponse):
			# Nothing can be read from that answer: no declaration, and no
			# licence to send again — the attempt stays unknown.
			_annotate(attempt, attempts.ERROR_ANSWER_INVALID)
			return _result(name, status, OUTCOME_REFUSED, motif("answer_invalid"))

		accepted, refused = [], []
		confirmation = _Confirmation()

		def record_acceptance(verdict, raw):
			# Persisted before the local confirmation, in its own transaction: an
			# accepted answer that is not recorded would be neither resumable nor
			# safe to resend.
			accepted.append(True)
			try:
				attempts.record_accepted(
					attempt,
					response_status=getattr(raw, "status_code", None),
					reference=verdict.reference,
				)
			except Exception as exc:
				raise AcceptanceNotRecorded(str(type(exc).__name__)) from exc
			# The acceptance is committed: the savepoint that will carry the
			# confirmation can only be opened now, never before that commit.
			confirmation.open()

		def record_refusal(verdict, raw):
			# Only a well-formed verdict is a refusal the service pronounced. Any
			# other shape is a local contract violation, which says nothing about
			# what the service received.
			if isinstance(verdict, DepositVerdict):
				refused.append(True)

		try:
			# ``validate_deposit_answer`` is the only path to ``Déclaré``: it
			# applies the validator, builds the proof and only then confirms. The
			# context manager owns the savepoint, so an exception inside the act
			# and a release of that savepoint which itself refuses both roll the
			# declaration, its line, the parent and the attempt back together
			# before the refusal propagates.
			with confirmation:
				proof = validate_deposit_answer(
					response, doc, on_accepted=record_acceptance, on_refused=record_refusal
				)
				if proof is not None:
					# Inside the confirmation's own savepoint: an attempt that
					# cannot be marked ``Confirmed`` takes the declaration, its
					# projection and the parent promotion back with it.
					attempts.record_confirmed(attempt)
		except AcceptanceNotRecorded as exc:
			_annotate(attempt, attempts.ERROR_ANSWER_REFUSED)
			_remember_failure(name, exc)
			return _result(
				name,
				status,
				OUTCOME_RECONCILIATION_REQUIRED,
				motif("answer_not_recorded"),
			)
		except Exception as exc:
			# The answer was accepted, and the local confirmation, the attempt
			# write or the savepoint release refused: the savepoint has already
			# put the declaration back to ``Validé`` and kept the accepted attempt
			# pending, so a retry confirms without resending.
			_annotate(
				attempt,
				attempts.ERROR_CONFIRMATION_FAILED if accepted else attempts.ERROR_ANSWER_REFUSED,
			)
			raise exc

		if proof is None:
			if refused:
				# A definitive refusal: recorded as such, and never retried by
				# itself.
				_annotate(attempt, attempts.ERROR_ANSWER_REFUSED)
				attempts.record_rejected(
					attempt,
					response_status=getattr(response, "status_code", None),
					error_code=attempts.ERROR_REJECTED_BY_SERVICE,
				)
			else:
				# A validator answering something the contract does not
				# recognise: the attempt stays unknown, so nothing is resent.
				_annotate(attempt, attempts.ERROR_ANSWER_REFUSED)
			return _result(name, status, OUTCOME_REFUSED, motif("answer_refused"))

		return _result(name, doc.status, OUTCOME_DEPOSITED)
	except Exception as exc:
		_remember_failure(name, exc)
		return _result(name, _stored_status(name), OUTCOME_ERROR, _reason(exc))


def _attempt_verdict(name, existing):
	"""What a stored attempt forbids, or ``None`` when a send may proceed.

	``Confirmed`` is ignored, ``AcceptedPendingConfirmation`` resumes the local
	confirmation from the stored reference without sending, ``SentUnknown``
	requires a reconciliation, and ``Rejected`` refuses an automatic resend.
	``FailedBeforeSend`` and ``Prepared`` are the two states a send may start
	from — nothing left the process in either.
	"""

	if not existing:
		return None
	state = existing.get("state")

	if state == attempts.STATE_CONFIRMED:
		return _result(name, _stored_status(name), OUTCOME_ALREADY_CONFIRMED, motif("already_confirmed"))

	if state == attempts.STATE_ACCEPTED_PENDING_CONFIRMATION:
		return _resume_confirmation(name, existing)

	if state == attempts.STATE_SENT_UNKNOWN:
		return _result(
			name,
			_stored_status(name),
			OUTCOME_RECONCILIATION_REQUIRED,
			motif("reconciliation_required"),
		)

	if state == attempts.STATE_REJECTED:
		return _result(
			name,
			_stored_status(name),
			OUTCOME_PREVIOUSLY_REJECTED,
			motif("previously_rejected"),
		)

	# ``Prepared`` or ``FailedBeforeSend``: nothing was sent, so the flow may go.
	return None


def _resume_confirmation(name, existing) -> dict:
	"""Confirm locally from an accepted attempt, without sending anything.

	The flow is *not* rebuilt and never re-sent: the stored attempt carries the
	non-secret reference and the declaration is re-read here. The resumption is
	the same act as the original confirmation, so it takes the same savepoint:
	the declaration, its projection, the parent promotion and the attempt write
	either all land or all come back. A confirmation that refuses keeps the
	attempt pending and answers ``error``; one that succeeds moves it to
	``Confirmed`` and answers ``confirmation_resumed``.
	"""

	confirmation = _Confirmation()
	try:
		doc = frappe.get_doc("DPAE", name)
		proof = DepositProof(_PROOF_TOKEN, existing.get("transport_reference"))
		confirmation.open()
		# The same context manager as the deposit: a refused confirmation and a
		# refused release of the savepoint both undo the declaration, its line,
		# the parent promotion and the attempt together.
		with confirmation:
			confirm_deposit(doc, proof)
			attempts.record_confirmed(
				frappe.get_doc(attempts.ATTEMPT_DOCTYPE, existing.get("name"))
			)
	except Exception as exc:
		_remember_failure(name, exc)
		return _result(name, _stored_status(name), OUTCOME_ERROR, _reason(exc))

	return _result(name, doc.status, OUTCOME_CONFIRMATION_RESUMED, motif("confirmation_resumed"))


def _attempt_for_send(doc, existing):
	"""The attempt to commit before sending, or a refusal to answer instead.

	A ``FailedBeforeSend`` attempt is re-armed rather than duplicated: the key is
	what the unique constraint protects, so reusing the row keeps a single
	attempt per content and a second caller still reloads it.
	"""

	try:
		if existing:
			attempt = frappe.get_doc(attempts.ATTEMPT_DOCTYPE, existing.get("name"))
			attempts.rearm(attempt)
			return attempt, None
		return attempts.open_attempt(doc), None
	except Exception as exc:
		_remember_failure(doc.name, exc)
		return None, _result(
			doc.name,
			_stored_status(doc.name),
			OUTCOME_ERROR,
			motif("attempt_not_persisted"),
		)


def _annotate(attempt, error_code) -> None:
	"""Write an error code on the attempt, and never fail the deposit for it."""

	try:
		attempts.record_error(attempt, error_code=error_code)
	except Exception:
		pass


def _remember_failure(name, exc) -> None:
	"""Keep the class of a refusal on the server, never in the answer.

	The motif returned to the browser comes from :data:`REASONS`; the type name
	is useful to an operator reading the log and is useless to an attacker, so it
	goes there. A logging failure is never a reason to abandon the selection.
	"""

	try:
		frappe.logger("dpae-bulk").error(f"depot refuse pour {name} : {type(exc).__name__}")
	except Exception:
		pass


def _stored_status(name):
	"""The status of a declaration as the database holds it, never as sent."""

	try:
		return frappe.db.get_value("DPAE", name, "status")
	except Exception:
		# A read that fails is no reason to abandon the rest of the selection.
		return None


def _result(name, status, outcome, reason=None) -> dict:
	"""One bounded answer line: the declaration, its outcome and its motif."""

	result = {"dpae": name, "outcome": outcome, "status": status}
	if reason:
		result["reason"] = reason
	return result
