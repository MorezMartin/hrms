# License: GNU General Public License v3. See license.txt

"""DPAE status carried by each ``Timesheet Detail`` line.

A declaration is one line of a timesheet (``DPAE.timesheet_detail``), and the
contract asks for that state on the line itself, so a partially covered
timesheet says which lines are declared instead of hiding behind a parent
status. The field is named ``dpae_status`` and not ``status``: the business
status of the parent ``Timesheet`` is another thing, and the two must not be
confused.

Five values, and what produces each of them:

===================  ==========================================================
``Non déclaré``      no declaration is linked to the line, or the linked one
                     carries a state this module does not recognise
``Brouillon``        the linked declaration is a draft
``Validé``           HR validated the linked declaration
``Test``             the linked declaration is marked as the test flow
``Déclaré``          :func:`hrms.hr.doctype.dpae.dpae.confirm_declaration`
                     confirmed an effective declaration server-side
===================  ==========================================================

The status is **derived, never authored**: :func:`dpae_status_for` is the only
mapping, every writer recomputes it from the linked ``DPAE``
(:func:`sync_detail_status`, :func:`backfill_detail_statuses`,
:func:`reconcile_timesheet_detail_statuses`), and the field is ``read_only`` with
``no_copy``. Nothing here is whitelisted, so no client can ask for a write, and
the ``Timesheet`` validate hook rewrites whatever a payload pushed, so a saved
grid cannot carry a ``Déclaré`` its declaration does not prove.

The field itself is installed by the ordinary HRMS path — it is returned by
:func:`hrms.setup.get_custom_fields` and the ``v16_0`` patch of the same name
creates it on existing sites — without touching ERPNext and without a network
call. Both are idempotent: the definition is rebuilt identically on every call
and the backfill only writes the rows whose value differs.
"""

from __future__ import annotations

import frappe
from frappe import _

TIMESHEET_DETAIL_DOCTYPE = "Timesheet Detail"
DPAE_DOCTYPE = "DPAE"

#: The custom fieldname. Deliberately not ``status``: see the module docstring.
LINE_STATUS_FIELD = "dpae_status"

LINE_STATUS_UNDECLARED = "Non déclaré"
LINE_STATUS_DRAFT = "Brouillon"
LINE_STATUS_VALIDATED = "Validé"
LINE_STATUS_TEST = "Test"
LINE_STATUS_DECLARED = "Déclaré"

#: The Select options, in display order.
LINE_STATUSES = (
	LINE_STATUS_UNDECLARED,
	LINE_STATUS_DRAFT,
	LINE_STATUS_VALIDATED,
	LINE_STATUS_TEST,
	LINE_STATUS_DECLARED,
)

#: Declaration status -> line status. A value outside this table reads as
#: ``Non déclaré``: the line never claims more than its declaration proves.
DECLARATION_LINE_STATUSES = {
	LINE_STATUS_DRAFT: LINE_STATUS_DRAFT,
	LINE_STATUS_VALIDATED: LINE_STATUS_VALIDATED,
	LINE_STATUS_TEST: LINE_STATUS_TEST,
	LINE_STATUS_DECLARED: LINE_STATUS_DECLARED,
}


def dpae_status_for(declaration_status) -> str:
	"""Return the line status a declaration status stands for."""

	if not declaration_status:
		return LINE_STATUS_UNDECLARED
	return DECLARATION_LINE_STATUSES.get(str(declaration_status).strip(), LINE_STATUS_UNDECLARED)


def timesheet_detail_field() -> dict:
	"""The ``Timesheet Detail`` custom field, as a fresh dict on every call.

	Returned rather than shared so a caller may annotate its copy without
	altering what the next installation writes.
	"""

	return {
		"fieldname": LINE_STATUS_FIELD,
		"fieldtype": "Select",
		"label": _("Statut DPAE"),
		"options": "\n".join(LINE_STATUSES),
		"default": LINE_STATUS_UNDECLARED,
		"read_only": 1,
		"no_copy": 1,
		"in_list_view": 1,
		"insert_after": "sales_order",
		"description": _("Statut de la déclaration DPAE de la ligne, tenu par le serveur."),
	}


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


def line_status(detail_name) -> str:
	"""Return the status the line ``detail_name`` must carry."""

	if not detail_name:
		return LINE_STATUS_UNDECLARED
	rows = (
		frappe.db.get_all(
			DPAE_DOCTYPE,
			filters={"timesheet_detail": detail_name},
			fields=["status"],
			limit_page_length=1,
		)
		or []
	)
	return dpae_status_for(rows[0].get("status") if rows else None)


def sync_detail_status(detail_name, declaration_status=None) -> str | None:
	"""Recompute and store the status of one ``Timesheet Detail`` line.

	Server-side only, not whitelisted: the caller is a declaration being saved,
	never a client. ``declaration_status`` is the status that save is writing —
	given by the caller so an insertion, whose row does not exist yet, is not
	read back as "no declaration"; when it is ``None`` the status is read from
	the linked ``DPAE``. A line that no longer exists is left alone: the
	declaration points at a row somebody removed, which is not this function's
	business. Returns the value written, ``None`` when there was nothing to
	write.
	"""

	if not detail_name:
		return None
	if not frappe.db.exists(TIMESHEET_DETAIL_DOCTYPE, detail_name):
		return None

	expected = (
		dpae_status_for(declaration_status)
		if declaration_status is not None
		else line_status(detail_name)
	)
	frappe.db.set_value(TIMESHEET_DETAIL_DOCTYPE, detail_name, LINE_STATUS_FIELD, expected)
	return expected


def reset_detail_status(detail_name) -> None:
	"""Put one line back to ``Non déclaré``, for a declaration being removed."""

	if detail_name and frappe.db.exists(TIMESHEET_DETAIL_DOCTYPE, detail_name):
		frappe.db.set_value(
			TIMESHEET_DETAIL_DOCTYPE, detail_name, LINE_STATUS_FIELD, LINE_STATUS_UNDECLARED
		)


def reconcile_timesheet_detail_statuses(doc, method=None) -> None:
	"""Rewrite every line status of ``doc`` from its declaration.

	This is the ``Timesheet`` validate hook; ``method`` is the event name Frappe
	passes to every handler. It is also the reason a client cannot force the
	field: a value pushed into the grid payload is overwritten, in memory, before
	the parent is stored. The rows are not read back from the database, so a
	timesheet save costs one query whatever the number of lines.
	"""

	rows = doc.get("time_logs") or []
	statuses = declaration_statuses([row.get("name") for row in rows if row.get("name")])
	for row in rows:
		row.dpae_status = dpae_status_for(statuses.get(row.get("name")))


def backfill_detail_statuses() -> int:
	"""Initialise every existing line from its declaration, idempotently.

	Two queries — the declarations of the lines, then the lines themselves with
	their current value — and a write only where the value differs, so a second
	run writes nothing. Neither query reads a secret: the employer account, the
	NIR and the token stay in the ``DPAE`` document.
	"""

	details = (
		frappe.db.get_all(TIMESHEET_DETAIL_DOCTYPE, fields=["name", LINE_STATUS_FIELD]) or []
	)
	statuses = declaration_statuses([detail.get("name") for detail in details if detail.get("name")])

	written = 0
	for detail in details:
		name = detail.get("name")
		if not name:
			continue
		expected = dpae_status_for(statuses.get(name))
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
