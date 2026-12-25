# License: GNU General Public License v3. See license.txt

"""The generic ``status`` carried by each ``Timesheet Detail`` line.

A timesheet is a sheet of lines, and a line has a state of its own: the one of
its parent ``Timesheet``, or ``Declared`` once a declaration covering it was
confirmed. The custom field is named ``status`` and speaks exactly the
vocabulary of ``Timesheet.status`` (``Draft``, ``Sent``, ``Declared``,
``Submitted``, ``Billed``, ``Payslip``, ``Completed``, ``Cancelled``), so the
grid reads like its parent instead of inventing a second dictionary.

The declaration keeps its own vocabulary: ``DPAE.status`` is ``Brouillon``,
``Validé``, ``Test`` or ``Déclaré``, and it is the only place that tracks a
declaration. The two are separated on purpose:

* ``Brouillon``, ``Validé`` and ``Test`` are **never** copied onto a line — they
  describe the payroll document, not the work;
* ``Declared`` is the single value projected from a declaration, and only when
  the linked ``DPAE`` is ``Déclaré`` — a status
  :func:`hrms.hr.doctype.dpae.dpae.confirm_declaration` is the only path to
  write, server-side;
* every other line reads the ``status`` of its parent sheet.

The value is therefore **derived, never authored**: :func:`expected_line_status`
is the only mapping, every writer recomputes it from the linked ``DPAE`` and the
parent sheet (:func:`sync_detail_status`, :func:`reset_detail_status`,
:func:`backfill_detail_statuses`), and the field is ``read_only`` with
``no_copy``. Nothing here is whitelisted, so no client can ask for a write, and
the ``Timesheet`` validate hook rewrites whatever a payload pushed — in memory,
before the sheet is stored — so a saved grid cannot carry a ``Declared`` its
declaration does not prove.

An empty sheet is **not covered**: it carries no line, so no declaration can
prove anything about it. ``Declared`` is therefore refused on it at validation
(:func:`reconcile_timesheet_detail_statuses`) and never granted by promotion,
while :func:`uncovered_lines` reports it as uncovered so a withdrawal pulls it
back to ``Draft`` instead of leaving an aggregate nobody can open.

The field itself is installed by the ordinary HRMS path — it is returned by
:func:`hrms.setup.get_custom_fields` and the ``v16_0`` patch of the same name
creates it on existing sites — without touching ERPNext and without a network
call. Both are idempotent: the definition is rebuilt identically on every call
and the backfill only writes the rows whose value differs.
"""

from __future__ import annotations

import frappe
from frappe import _

TIMESHEET_DOCTYPE = "Timesheet"
TIMESHEET_DETAIL_DOCTYPE = "Timesheet Detail"
DPAE_DOCTYPE = "DPAE"

#: The custom fieldname. ``Timesheet Detail`` carries no native business status,
#: so the line can carry the generic one under its own name.
LINE_STATUS_FIELD = "status"

#: The options of ``Timesheet.status``, in its own order. A line speaks the
#: vocabulary of its parent; it does not define a second one.
TIMESHEET_STATUSES = (
	"Draft",
	"Sent",
	"Declared",
	"Submitted",
	"Billed",
	"Payslip",
	"Completed",
	"Cancelled",
)

LINE_STATUS_DRAFT = "Draft"
LINE_STATUS_DECLARED = "Declared"

#: The one declaration status that projects ``Declared`` on a line. The other
#: values of ``DPAE.status`` stay in the declaration: a line never claims a
#: draft, a validation or a test flow.
DECLARATION_DECLARED = "Déclaré"


def timesheet_detail_field() -> dict:
	"""The ``Timesheet Detail`` custom field, as a fresh dict on every call.

	Returned rather than shared so a caller may annotate its copy without
	altering what the next installation writes.
	"""

	return {
		"fieldname": LINE_STATUS_FIELD,
		"fieldtype": "Select",
		"label": _("Statut"),
		"options": "\n".join(TIMESHEET_STATUSES),
		"default": LINE_STATUS_DRAFT,
		"read_only": 1,
		"no_copy": 1,
		"in_list_view": 1,
		"insert_after": "sales_order",
		"description": _(
			"Statut de la ligne, tenu par le serveur : celui de la feuille, ou "
			"Declared quand une DPAE liée est déclarée."
		),
	}


def _parent_status(status) -> str:
	"""A parent status the line vocabulary knows, ``Draft`` otherwise."""

	return status if status in TIMESHEET_STATUSES else LINE_STATUS_DRAFT


def expected_line_status(declaration_status, parent_status) -> str:
	"""Return the status a line must carry.

	``Declared`` when the declaration covering the line is ``Déclaré`` — the
	state :func:`~hrms.hr.doctype.dpae.dpae.confirm_declaration` alone produces —
	and the status of the parent sheet otherwise. An unknown declaration status
	never grants anything: the line falls back to its sheet.

	``Declared`` is an aggregate of the parent, so it is never inherited: a line
	whose declaration does not prove it reads ``Draft`` instead, which is what
	keeps the parent from declaring lines the service never received.
	"""

	if str(declaration_status or "").strip() == DECLARATION_DECLARED:
		return LINE_STATUS_DECLARED
	status = _parent_status(parent_status)
	return LINE_STATUS_DRAFT if status == LINE_STATUS_DECLARED else status


def declaration_statuses(detail_names) -> dict:
	"""Map each ``Timesheet Detail`` name to the status of its declaration.

	One query for the whole batch. A line without a declaration is absent from
	the mapping, and only the two columns needed for the status are read: no
	NIR, no password, no token.
	"""

	names = sorted({str(name) for name in (detail_names or []) if name})
	if not names:
		return {}

	rows = (
		frappe.db.get_all(
			DPAE_DOCTYPE,
			filters={"timesheet_detail": ["in", names]},
			fields=["timesheet_detail", "status"],
		)
		or []
	)

	statuses = {}
	for row in rows:
		detail = row.get("timesheet_detail")
		if detail:
			statuses[detail] = row.get("status")
	return statuses


def detail_parents(detail_names) -> dict:
	"""Map each ``Timesheet Detail`` name to the ``Timesheet`` that carries it."""

	names = sorted({str(name) for name in (detail_names or []) if name})
	if not names:
		return {}

	rows = (
		frappe.db.get_all(
			TIMESHEET_DETAIL_DOCTYPE,
			filters={"name": ["in", names]},
			fields=["name", "parent"],
		)
		or []
	)

	parents = {}
	for row in rows:
		name = row.get("name")
		if name:
			parents[name] = row.get("parent")
	return parents


def parent_statuses(timesheet_names) -> dict:
	"""Map each ``Timesheet`` name to its own ``status``."""

	names = sorted({str(name) for name in (timesheet_names or []) if name})
	if not names:
		return {}

	rows = (
		frappe.db.get_all(
			TIMESHEET_DOCTYPE, filters={"name": ["in", names]}, fields=["name", "status"]
		)
		or []
	)

	return {row.get("name"): row.get("status") for row in rows if row.get("name")}


def _line_status_of(detail_name, declaration_status) -> str:
	"""The status ``detail_name`` must carry, read from its sheet once."""

	parent = detail_parents([detail_name]).get(detail_name)
	parent_status = parent_statuses([parent]).get(parent) if parent else None
	return expected_line_status(declaration_status, parent_status)


def line_status(detail_name) -> str:
	"""Return the status the line ``detail_name`` must carry, as stored."""

	if not detail_name:
		return LINE_STATUS_DRAFT
	statuses = declaration_statuses([detail_name])
	return _line_status_of(detail_name, statuses.get(detail_name))


def sync_detail_status(detail_name, declaration_status=None) -> str | None:
	"""Recompute and store the status of one ``Timesheet Detail`` line.

	Server-side only, not whitelisted: the caller is a declaration or a sheet
	being saved, never a client. ``declaration_status`` is the status that save
	is writing — given by the caller so an insertion, whose row does not exist
	yet, is not read back as "no declaration"; when it is ``None`` the status is
	read from the linked ``DPAE``. The parent sheet's own status is always read
	from the ``Timesheet`` it belongs to.

	A line that no longer exists is left alone: the declaration points at a row
	somebody removed, which is not this function's business. Returns the value
	written, ``None`` when there was nothing to write.
	"""

	if not detail_name:
		return None
	if not frappe.db.exists(TIMESHEET_DETAIL_DOCTYPE, detail_name):
		return None

	expected = (
		_line_status_of(detail_name, declaration_status)
		if declaration_status is not None
		else line_status(detail_name)
	)
	frappe.db.set_value(TIMESHEET_DETAIL_DOCTYPE, detail_name, LINE_STATUS_FIELD, expected)
	return expected


def reset_detail_status(detail_name) -> str | None:
	"""Put one line back to the status of its sheet, for a declaration removed.

	The declaration that used to cover the line is gone, so nothing proves
	``Declared`` any more: the line reads the status of its parent again. Its
	value is recomputed, never hard-coded, so a sheet sent or billed keeps
	saying so on its lines.
	"""

	if not detail_name or not frappe.db.exists(TIMESHEET_DETAIL_DOCTYPE, detail_name):
		return None

	expected = _line_status_of(detail_name, None)
	frappe.db.set_value(TIMESHEET_DETAIL_DOCTYPE, detail_name, LINE_STATUS_FIELD, expected)
	return expected


def sheet_lines(timesheet) -> list[str]:
	"""The ``Timesheet Detail`` names ``timesheet`` carries, in table order.

	An empty sheet returns ``[]``: that is the whole point of the helper, since a
	sheet without a line is not covered by anything and no aggregate can be
	proven about it.
	"""

	if not timesheet:
		return []

	rows = (
		frappe.db.get_all(
			TIMESHEET_DETAIL_DOCTYPE,
			filters={"parent": timesheet, "parenttype": "Timesheet"},
			fields=["name"],
		)
		or []
	)
	return [row.get("name") for row in rows if row.get("name")]


def uncovered_lines(timesheet, undeclared_details=(), lines=None) -> list[str]:
	"""The lines of ``timesheet`` a ``Déclaré`` declaration does not prove.

	Read from the declarations themselves, never from the line field: the field
	is derived, so a value a client pushed into a grid payload proves nothing.
	``undeclared_details`` lists lines whose declaration is leaving — a removal
	or a move this function is called from, where the row still exists in the
	table and would otherwise look covered. ``lines`` lets a caller that already
	read the lines of the sheet (:func:`sheet_lines`) pass them instead of paying
	a second query.

	An empty sheet returns ``[]`` because it has no line to report — the caller
	reads :func:`sheet_lines` to tell "nothing is uncovered" from "nothing is
	there at all", and an empty sheet is never covered either.
	"""

	if not timesheet:
		return []

	names = list(lines) if lines is not None else sheet_lines(timesheet)
	forced = {str(name) for name in (undeclared_details or ()) if name}
	statuses = declaration_statuses(names)
	return [
		name
		for name in names
		if name in forced or statuses.get(name) != DECLARATION_DECLARED
	]


def reconcile_timesheet_detail_statuses(doc, method=None) -> None:
	"""Rewrite every line status of ``doc`` from its declaration and its status.

	This is the ``Timesheet`` validate hook; ``method`` is the event name Frappe
	passes to every handler. It is also the reason a client cannot force the
	field: a value pushed into the grid payload is overwritten, in memory, before
	the parent is stored. The rows are not read back from the database, so a
	timesheet save costs one query whatever the number of lines.

	A sheet claiming ``Declared`` is refused here unless every one of its lines
	carries a ``Déclaré`` declaration, and a sheet **without any line** is
	refused as well: ``Declared`` aggregates proven declarations, so an empty
	sheet proves nothing and would announce a coverage that does not exist. The
	parent status is an aggregate of proven declarations, and a payload cannot
	grant it either.
	"""

	rows = doc.get("time_logs") or []
	parent_status = doc.get("status")

	if parent_status == LINE_STATUS_DECLARED and not rows:
		frappe.throw(
			_(
				"une feuille Declared exige au moins une ligne : une feuille vide "
				"ne déclare rien"
			),
			frappe.ValidationError,
		)

	statuses = declaration_statuses([row.get("name") for row in rows if row.get("name")])

	if parent_status == LINE_STATUS_DECLARED and any(
		statuses.get(row.get("name")) != DECLARATION_DECLARED for row in rows
	):
		frappe.throw(
			_(
				"une feuille Declared exige une DPAE Déclaré sur chacune de ses "
				"lignes : ce statut ne se saisit pas"
			),
			frappe.ValidationError,
		)

	for row in rows:
		row.status = expected_line_status(statuses.get(row.get("name")), parent_status)


def backfill_detail_statuses() -> int:
	"""Initialise every existing line from its sheet and its declaration.

	Three queries — the lines with their current value, the declarations of those
	lines and the sheets they belong to — and a write only where the value
	differs, so a second run writes nothing. None of them reads a secret: the
	employer account, the NIR and the token stay in the ``DPAE`` document.
	"""

	details = (
		frappe.db.get_all(TIMESHEET_DETAIL_DOCTYPE, fields=["name", LINE_STATUS_FIELD]) or []
	)
	names = [detail.get("name") for detail in details if detail.get("name")]
	statuses = declaration_statuses(names)
	parents = detail_parents(names)
	sheets = parent_statuses(set(parents.values()))

	written = 0
	for detail in details:
		name = detail.get("name")
		if not name:
			continue
		expected = expected_line_status(statuses.get(name), sheets.get(parents.get(name)))
		if detail.get(LINE_STATUS_FIELD) == expected:
			continue
		frappe.db.set_value(TIMESHEET_DETAIL_DOCTYPE, name, LINE_STATUS_FIELD, expected)
		written += 1
	return written


def install_custom_field(create_custom_fields=None) -> None:
	"""Create the custom field through Frappe's own installer.

	``create_custom_fields`` upserts by ``(dt, fieldname)``, so calling this on a
	site that already carries the field leaves the record as it is: the
	installation is idempotent by construction. No network call, no fork change.
	"""

	if create_custom_fields is None:
		from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

	create_custom_fields(
		{TIMESHEET_DETAIL_DOCTYPE: [timesheet_detail_field()]}, ignore_validate=True
	)
