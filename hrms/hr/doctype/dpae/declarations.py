# License: GNU General Public License v3. See license.txt

"""Read-only projection of the declarations carried by ``Timesheet Detail`` lines.

The Timesheet form and the ``Sales Order HR`` report need one thing from a
declaration: its name and its status. They must never receive the NIR, the
password or the token carried by the draft, so this module reads exactly three
columns and returns one dict per line.

Nothing here creates, saves or renders a declaration: the creation path stays
:func:`hrms.hr.doctype.dpae.dpae.create_from_timesheet_detail` and the render
path stays ``generate_test_xml``. There is no deposit and no network call.
"""

from __future__ import annotations

import frappe

#: Roles allowed to see a declaration. HR only: a timesheet user sees the line,
#: not the payroll document it becomes. The same tuple gates the DocType actions.
HR_ROLES = ("HR User", "HR Manager")

#: The only columns read from a ``DPAE``. Adding a field here means showing it to
#: the report and to the form: the payroll identifiers are deliberately absent.
DECLARATION_COLUMNS = ("name", "timesheet_detail", "status")

#: Statuses a declaration may carry, as displayed by the report and the form.
#: ``Déclaré`` is displayed as is and is never produced by this projection.
DECLARATION_STATUSES = ("Brouillon", "Validé", "Test", "Déclaré")


def is_hr_user() -> bool:
	"""Whether the session holds one of :data:`HR_ROLES`.

	The report is also open to sales and accounts roles: they see the line and
	never the declaration, so the caller asks this before attaching a name or a
	status to a row.
	"""

	return bool(set(frappe.get_roles()) & set(HR_ROLES))


def _column(row, key: str):
	"""Read one column of a row, dict or record, without guessing anything."""

	if isinstance(row, dict):
		return row.get(key)
	return getattr(row, key, None)


def declarations_for(timesheet_details) -> dict:
	"""Map each ``Timesheet Detail`` name to ``{"dpae": name, "status": status}``.

	A line without a declaration is absent from the mapping, so a caller can
	tell "already declared" from "to declare" without a second query. An empty or
	``None`` input returns ``{}`` without reaching the database.
	"""

	names = sorted({str(name) for name in (timesheet_details or []) if name})
	if not names:
		return {}

	rows = frappe.db.get_all(
		"DPAE",
		filters={"timesheet_detail": ["in", names]},
		fields=list(DECLARATION_COLUMNS),
	) or []

	declarations = {}
	for row in rows:
		detail = _column(row, "timesheet_detail")
		if not detail:
			continue
		declarations[detail] = {
			"dpae": _column(row, "name"),
			"status": _column(row, "status"),
		}
	return declarations
