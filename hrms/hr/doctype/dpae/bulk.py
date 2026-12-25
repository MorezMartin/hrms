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

The second action is in **test mode only**, and the URSSAF transport stays
server-side. A flow is built with ``Test.Indicator = 1`` and a real-mode flow is
refused before it could be sent; ``allow_real_deposit`` is never set by this
package. The transport itself lives behind :func:`set_deposit_transport`: a
module-level registry, not whitelisted, that no HTTP parameter can reach.
Without an adapter — the default, and the state of a bench whose subscriber
account and accepted-response schema are not confirmed — every item answers
``transport_required`` and **nothing is written**. An adapter injected
server-side may answer; only an explicit ``accepted is True``
(:class:`DepositAnswer`) then calls the existing
:func:`~hrms.hr.doctype.dpae.dpae.confirm_declaration` with its server-side
proof, which stores ``Déclaré``, projects the line and promotes the parent
``Timesheet`` once every line is covered. Any transport, validation, permission
or confirmation error annuls that one declaration — its status stays the one it
had — and the other items carry on with their own result.
"""

from __future__ import annotations

import json
import re

import frappe
from frappe import _
from frappe.utils import getdate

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
OUTCOME_REFUSED = "refused"
OUTCOME_SKIPPED = "skipped"
OUTCOME_ERROR = "error"

#: Motif carried by every element while no transport is configured.
TRANSPORT_REQUIRED_REASON = "aucun transport URSSAF configuré côté serveur : aucun dépôt n'a été tenté"


# --- One report line ---------------------------------------------------------


def _reason(exc) -> str:
	"""A motif safe to return for a refusal, never a raw payload.

	Only this package's own validation messages are echoed: they name Frappe
	fields and never quote the NIR, a password or a token. Any other exception
	is reported by its class, because an unexpected message could carry a value
	the caller has no business seeing.
	"""

	if isinstance(exc, frappe.ValidationError):
		message = str(exc)
	else:
		message = _("opération refusée ({0})").format(type(exc).__name__)
	return " ".join(str(message).split())[:MAX_REASON_LENGTH]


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
	the dates of their lines.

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
			skipped.append({"timesheet_detail": detail, "reason": _("feuille de temps annulée")})
			continue
		if not sheet.get("employee"):
			errors.append(
				{
					"timesheet_detail": detail,
					"reason": _("la feuille de temps {0} ne porte aucun salarié").format(line.get("parent")),
				}
			)
			continue
		if not sheet.get("company"):
			errors.append(
				{
					"timesheet_detail": detail,
					"reason": _("la feuille de temps {0} ne porte aucune société").format(line.get("parent")),
				}
			)
			continue
		declaration = covered.get(detail)
		if declaration:
			skipped.append(
				{
					"timesheet_detail": detail,
					"dpae": declaration.get("dpae"),
					"reason": _("{0} couvre déjà cette ligne").format(declaration.get("dpae")),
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

	The SQL filter narrows on the same two bounds; the overlap is checked again,
	in Python and inclusive, so the bound is proven rather than inferred from the
	operator a database happens to support — and a sheet without an end date
	counts as a one-day window. A cancelled sheet is kept here, so its lines are
	reported as skipped with a motif instead of disappearing from the answer.
	"""

	rows = (
		frappe.db.get_all(
			"Timesheet",
			filters={
				"start_date": ("<=", end),
				"end_date": (">=", start),
			},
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


class DepositAnswer:
	"""The answer a server-side transport hands back for one flow.

	``accepted`` must be the boolean ``True`` to count as an accepted response:
	any other value — a truthy string, a dict, a missing attribute — is read as a
	refusal, so no look-alike can declare a hire. ``reference`` is the opaque
	identifier of the flow, non-secret by construction; it is never stored on the
	declaration and never returned to the browser.
	"""

	__slots__ = ("accepted", "reference")

	def __init__(self, accepted=False, reference=None):
		self.accepted = accepted
		self.reference = reference

	def __repr__(self) -> str:
		return f"<DepositAnswer accepted={self.accepted!r}>"


#: The transport adapter configured for this process, if any. It is set by
#: server-side code only — an app hook or a test — and never by a request.
_TRANSPORT = None


def set_deposit_transport(transport) -> None:
	"""Install the server-side transport adapter. Not whitelisted, on purpose.

	The only way in is code running inside the application: an HTTP parameter
	cannot reach this function, so a browser cannot decide where a flow is sent
	nor bypass the gate. A test installs a local adapter here to replay the loop
	without any network.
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
	Without an adapter every item answers ``transport_required`` and no write
	happens at all; with one, an accepted answer is the only thing that reaches
	:func:`~hrms.hr.doctype.dpae.dpae.confirm_declaration`, which stores
	``Déclaré``, projects the line and promotes the parent sheet when every line
	is covered. Any failure annuls that one declaration, leaving its previous
	status, and the remaining items continue.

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


def _deposit_one(name: str) -> dict:
	"""Deposit one declaration, and answer what happened to it.

	Every refusal is caught here: the declaration keeps the status it had — read
	back from the database, never from the request — and the caller gets a motif
	instead of an exception, so the other selected declarations still run.
	"""

	if not frappe.db.exists("DPAE", name):
		return _result(name, None, OUTCOME_ERROR, _("la déclaration {0} n'existe pas").format(name))

	try:
		doc = frappe.get_doc("DPAE", name)
		frappe.has_permission("DPAE", "read", doc=doc, throw=True)
		frappe.has_permission("DPAE", "write", doc=doc, throw=True)

		# The stored status decides, not a value carried by the request.
		status = _stored_status(name)
		if status != STATUS_VALIDATED:
			return _result(
				name,
				status,
				OUTCOME_SKIPPED,
				_("statut {0} : seules les déclarations Validé sont déposées").format(status or _("(vide)")),
			)

		transport = deposit_transport()
		if transport is None:
			return _result(name, status, OUTCOME_TRANSPORT_REQUIRED, TRANSPORT_REQUIRED_REASON)

		answer = transport.deposit(_test_flow(doc))
		if getattr(answer, "accepted", None) is not True:
			return _result(name, status, OUTCOME_REFUSED, _("le transport n'a pas accepté ce flux"))

		return _result(
			name,
			confirm_declaration(doc, DECLARATION_CONFIRMATION),
			OUTCOME_DEPOSITED,
		)
	except Exception as exc:
		return _result(name, _stored_status(name), OUTCOME_ERROR, _reason(exc))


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
