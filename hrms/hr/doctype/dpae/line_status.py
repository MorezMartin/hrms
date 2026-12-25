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

The ``Sent`` cycle has rules of its own, carried by the same module. A
promotion memorises the status the sheet carried in the technical
``pre_declared_status`` field of ``Timesheet``
(:func:`timesheet_pre_declared_field`), and a withdrawal restores it through
:func:`restorable_status` when it is a valid ``Timesheet`` status the promotion
could have memorised — ``Sent`` in particular — then clears the memorisation. A
sheet whose lines
changed since the promotion no longer says what a client was sent: the
``Timesheet`` validate hook :func:`settle_timesheet_lines` compares the grid
with the stored lines, returns the sheet to ``Draft`` and clears the memo, so a
later withdrawal answers ``Draft``. The comparison ignores the technical columns
and the derived ``status`` (:func:`changed_details`), which is what lets an
unchanged re-save — and the projection itself — invalidate nothing. And because
a declaration describes work the service already received, a save that touches
a line covered by a ``Déclaré`` declaration is refused outright, on the sheet
(:func:`settle_timesheet_lines`) as on a row saved on its own
(:func:`settle_direct_detail_change`): no write on the sheet, the line or the
declaration, and no automatic declaration-status change.

A row saved on its own follows the same division of labour the declaration
already obeys: the *refusal* happens in ``validate``, where nothing is stored
yet, and the *invalidation* of the parent waits for the event that follows the
write — ``after_insert`` for a fresh row, ``on_update`` for an existing one,
``after_delete`` for a deletion. A refused save therefore never announces a
change it did not make. Only a real change settles anything: the hook compares
the row with the one the database holds (:func:`detail_change_state`), so an
unchanged re-save or a technical-column rewrite is accepted and writes nothing.

The transaction is what makes the cycle atomic, and it has to span both halves:
:func:`begin_detail_transaction` opens it in ``validate`` (or ``on_trash``,
before the deletion), *before* the first write of the row, and
:func:`close_detail_transaction` ends it in the post-write event — released when
the cycle succeeded, rolled back when the settlement is refused. Opening it once
the row is stored would be a false safety: a savepoint cannot undo a row that is
already written, so a refused parent write would leave the edited line behind.

The field itself is installed by the ordinary HRMS path — it is returned by
:func:`hrms.setup.get_custom_fields` and the ``v16_0`` patches of the same names
create it on existing sites — without touching ERPNext and without a network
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
LINE_STATUS_SENT = "Sent"
LINE_STATUS_DECLARED = "Declared"

#: The one declaration status that projects ``Declared`` on a line. The other
#: values of ``DPAE.status`` stay in the declaration: a line never claims a
#: draft, a validation or a test flow.
DECLARATION_DECLARED = "Déclaré"

#: The technical ``Timesheet`` field memorising the status a sheet carried
#: before the aggregate promoted it to ``Declared``. Hidden, read-only and
#: server-owned: the desk never reads it, :func:`restorable_status` is the only
#: reader, and a withdrawal clears it once it has served.
PRE_DECLARED_STATUS_FIELD = "pre_declared_status"

#: Statuses a withdrawal never restores. ``Declared`` is the aggregate itself —
#: putting it back would announce a coverage that just left — and the closed
#: statuses are the ones the promotion refuses to overwrite, so a promotion can
#: never have memorised one: restoring it would invent a state nobody produced.
#: Every other option of ``Timesheet.status`` is valid: a sheet was a draft,
#: already ``Sent``, ``Submitted`` or on a ``Payslip`` before it was declared.
NON_RESTORABLE_STATUSES = (LINE_STATUS_DECLARED, "Billed", "Completed", "Cancelled")

#: Columns that describe the row rather than the work: a save that only touches
#: them, or the derived ``status``, has not changed what a client was sent. They
#: are excluded from the comparison :func:`changed_details` makes, so an
#: unchanged re-save — and the projection itself, which only writes ``status`` —
#: invalidates nothing.
TECHNICAL_DETAIL_FIELDS = frozenset(
	{
		"doctype",
		"name",
		"owner",
		"creation",
		"modified",
		"modified_by",
		"docstatus",
		"idx",
		"parent",
		"parenttype",
		"parentfield",
		"amended_from",
		"flags",
		LINE_STATUS_FIELD,
		PRE_DECLARED_STATUS_FIELD,
	}
)

#: The savepoint one direct ``Timesheet Detail`` write takes around its whole
#: cycle. It opens in the hook that runs **before** the row is written —
#: ``validate`` for a save, ``on_trash`` for a deletion — and closes in the hook
#: that follows the write (``after_insert``, ``on_update``, ``after_delete``).
#: Opening it any later would be useless: a savepoint cannot undo a row that was
#: already stored, so a settlement the post-write hook refuses has to roll back a
#: transaction that dates from before the row moved. Rolling it back restores the
#: row *and* the sheet together; releasing it commits both.
DIRECT_DETAIL_SAVEPOINT = "dpae_direct_detail_transaction"

#: The four answers the direct hooks take about a row saved on its own: a fresh
#: row, a real business change, a save that moved nothing the work is made of,
#: and a deletion.
DETAIL_ADDED = "added"
DETAIL_CHANGED = "changed"
DETAIL_UNCHANGED = "unchanged"
DETAIL_REMOVED = "removed"

#: Where ``validate`` leaves the answer it computed, for the hook that runs once
#: the row is stored. ``flags`` is an in-memory attribute no column stores, so
#: the memo cannot be persisted, sent by a client or read as a business value;
#: the post-write hook compares nothing again — it could not, the row already
#: carries the change — it reads this. A row written through its parent receives
#: none of these hooks, so no memo: the post-write hook settles nothing it was
#: not told about.
DETAIL_CHANGE_FLAG = "dpae_detail_change_state"

#: Where a document remembers that :data:`DIRECT_DETAIL_SAVEPOINT` is open for
#: its cycle, so the post-write hook closes the transaction the pre-write hook
#: opened instead of taking a second one over the same name.
DETAIL_SAVEPOINT_FLAG = "dpae_detail_transaction_open"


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


def timesheet_pre_declared_field() -> dict:
	"""The technical ``pre_declared_status`` custom field of ``Timesheet``.

	Same options as ``Timesheet.status`` so the value it memorises is one the
	sheet can carry back, ``read_only`` and ``no_copy`` because only
	:func:`~hrms.hr.doctype.dpae.dpae.sync_timesheet_declared_status` writes it,
	and ``hidden`` so the desk never offers it. Returned as a fresh dict on every
	call, like the line field: a caller may annotate its copy.
	"""

	return {
		"fieldname": PRE_DECLARED_STATUS_FIELD,
		"fieldtype": "Select",
		"label": _("Statut avant déclaration"),
		"options": "\n".join(TIMESHEET_STATUSES),
		"read_only": 1,
		"no_copy": 1,
		"hidden": 1,
		"print_hide": 1,
		"insert_after": "status",
		"description": _(
			"Technique : statut de la feuille avant sa promotion en Declared, "
			"restauré au retrait. Masqué, tenu par le serveur."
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


def restorable_status(prior) -> str:
	"""The status a withdrawal restores from the memorised ``prior``.

	A valid ``Timesheet.status`` is restored as it is — ``Draft``, ``Sent``,
	``Submitted``, ``Payslip`` — because that is what the sheet carried before the
	promotion, and the information did not change in between. ``Declared`` and the
	closed statuses (:data:`NON_RESTORABLE_STATUSES`) are not: the first is the
	aggregate being withdrawn, the others are states the promotion refuses to
	overwrite, so a promotion cannot have memorised one. Anything else — a
	missing value, a value the vocabulary does not know — falls back to
	``Draft``, the safe answer.
	"""

	if prior in TIMESHEET_STATUSES and prior not in NON_RESTORABLE_STATUSES:
		return prior
	return LINE_STATUS_DRAFT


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


#: Roles allowed to move the parent aggregate — the promotion to ``Declared``,
#: the withdrawal and the invalidation of a stale claim — on top of the ``write``
#: permission of the very timesheet. A declaration is recorded by an ``HR User``
#: but confirmed by an ``HR Manager`` or a ``System Manager``; moving the
#: aggregate of a sheet they work on is the ``HR User``'s business, granting
#: ``Déclaré`` is not. Defined here because the invalidation hook lives in this
#: module and the aggregate transitions import it, so the list exists once.
AGGREGATE_ROLES = ("HR User", "HR Manager", "System Manager")


def _row_dict(row) -> dict:
	"""One ``Timesheet Detail`` row as a plain dict, whatever it is."""

	if isinstance(row, dict):
		return dict(row)
	as_dict = getattr(row, "as_dict", None)
	if callable(as_dict):
		return dict(as_dict())
	return {key: value for key, value in vars(row).items() if not key.startswith("_")}


def _comparable(value):
	"""One cell as a value two saves can be compared on."""

	if value is None:
		return None
	if isinstance(value, str):
		return value.strip() or None
	return str(value)


def _business_state(row) -> dict:
	"""The columns of ``row`` that describe the work, not the row itself."""

	return {
		key: _comparable(value)
		for key, value in _row_dict(row).items()
		if key not in TECHNICAL_DETAIL_FIELDS and not key.startswith("_")
	}


def changed_details(previous_rows, current_rows) -> list:
	"""Names of the lines a save changed, added or removed.

	``previous_rows`` is what the database holds — the state a client was sent —
	and ``current_rows`` the grid being saved. A row is *modified* when one of its
	business columns differs, *removed* when it is absent from the grid, and
	*added* when the grid carries a row without a name, since a fresh row has
	none until the save autoname it. Technical columns and the derived ``status``
	are ignored (:data:`TECHNICAL_DETAIL_FIELDS`), so an unchanged re-save — and
	the projection itself, which only writes ``status`` — changes nothing. An
	added row is reported as ``None``: it has no name to name.
	"""

	before = {}
	for row in previous_rows or ():
		name = _row_dict(row).get("name")
		if name:
			before[name] = _business_state(row)

	after = {}
	added = 0
	for row in current_rows or ():
		name = _row_dict(row).get("name")
		if not name:
			added += 1
			continue
		after[name] = _business_state(row)

	changed = [name for name, state in after.items() if before.get(name) != state]
	changed += [name for name in before if name not in after]
	if added:
		changed += [None] * added
	return changed


def stored_detail_row(name) -> dict | None:
	"""The row ``name`` the database holds, or ``None`` when there is none.

	Read before the save writes it — ``validate`` runs first — so this is the
	state a client was sent. Every column is read: the comparison needs the
	business ones, and their list is the row's, not a constant that could drift
	from the meta. One row, one query, no secret.
	"""

	if not name or not frappe.db.exists(TIMESHEET_DETAIL_DOCTYPE, name):
		return None
	rows = (
		frappe.db.get_all(
			TIMESHEET_DETAIL_DOCTYPE, filters={"name": name}, fields=["*"]
		)
		or []
	)
	return dict(rows[0]) if rows else None


def detail_change_state(doc) -> str:
	"""How a row saved on its own differs from the row the database holds.

	``added`` when there is no stored counterpart — an insert has not written
	anything yet — ``changed`` when a business column differs, and ``unchanged``
	when only technical columns or the derived ``status`` moved
	(:data:`TECHNICAL_DETAIL_FIELDS`): a re-save of a loaded row, or the
	projection rewriting the line, changes nothing.

	The doc is the one Frappe hands to the hook, so it carries every column of
	the row; the comparison walks the union of both sides so a column only one
	of them has counts as a change instead of vanishing from the answer.
	"""

	name = doc.get("name") if hasattr(doc, "get") else None
	stored = stored_detail_row(name)
	if stored is None:
		return DETAIL_ADDED

	before = _business_state(stored)
	after = _business_state(doc)
	for key in set(before) | set(after):
		if before.get(key) != after.get(key):
			return DETAIL_CHANGED
	return DETAIL_UNCHANGED


def previous_detail_rows(doc) -> list:
	"""The lines the database holds for ``doc``, before this save writes them.

	``get_doc_before_save()`` is Frappe's own previous document, so a loaded
	sheet answers from memory. A document the grid built — and the offline
	double, whose documents are plain mappings — falls back to the stored rows of
	the same parent, which is the same state: ``validate`` runs before the write,
	so the table still holds the previous lines.
	"""

	getter = getattr(doc, "get_doc_before_save", None)
	if callable(getter):
		before = getter()
		rows = before.get("time_logs") if before is not None and hasattr(before, "get") else None
		if rows is not None:
			return list(rows)

	name = doc.get("name") if hasattr(doc, "get") else None
	if not name or not frappe.db.exists(TIMESHEET_DOCTYPE, name):
		return []
	return (
		frappe.db.get_all(
			TIMESHEET_DETAIL_DOCTYPE,
			filters={"parent": name, "parenttype": "Timesheet"},
			# Every column: the comparison needs the business ones, and their
			# list is the row's, not a constant that could drift from the meta.
			fields=["*"],
		)
		or []
	)


def settle_timesheet_lines(doc, method=None) -> None:
	"""Settle a ``Timesheet`` save against the lines it already stored.

	This is the first ``Timesheet`` validate hook, and it does the two things the
	contract asks, in this order:

	* **Refuse** a save that changes, removes or adds a line whose linked
	  ``DPAE`` is ``Déclaré``. The declaration describes what the service
	  received; editing the line under it would make the declaration describe
	  work nobody declared. The refusal happens in ``validate``, before the row is
	  stored, so nothing is written on the sheet, the line or the declaration —
	  and the ``DPAE`` status is left as it is: withdrawing a declared line stays
	  an explicit server act, never a side effect of a grid edit.
	* **Invalidate** a ``Sent`` or ``Declared`` sheet the save really changed:
	  the information a client received is gone, so the sheet falls back to
	  ``Draft`` and its memorised status is cleared — which is what makes a later
	  withdrawal answer ``Draft`` instead of restoring a ``Sent`` that no longer
	  describes the lines.

	A save that only touches technical columns, or re-saves the grid unchanged,
	settles nothing: :func:`changed_details` ignores them. A sheet that is
	neither ``Sent`` nor ``Declared`` keeps its status — there is nothing to
	invalidate.
	"""

	changes = changed_details(
		previous_detail_rows(doc),
		doc.get("time_logs") if hasattr(doc, "get") else [],
	)
	if not changes:
		return

	names = [name for name in changes if name]
	statuses = declaration_statuses(names) if names else {}
	declared = [name for name in names if statuses.get(name) == DECLARATION_DECLARED]
	if declared:
		frappe.throw(
			_(
				"la ligne {0} est couverte par une DPAE Déclaré : elle ne peut plus "
				"être modifiée, supprimée ni déplacée avant un retrait serveur explicite"
			).format(", ".join(sorted(declared))),
			frappe.ValidationError,
		)

	status = doc.get("status") if hasattr(doc, "get") else None
	if status not in (LINE_STATUS_SENT, LINE_STATUS_DECLARED):
		return
	doc.status = LINE_STATUS_DRAFT
	setattr(doc, PRE_DECLARED_STATUS_FIELD, None)


def _detail_flags(doc):
	"""The in-memory ``flags`` of ``doc``, ``None`` when it has none.

	``flags`` is not a column: Frappe keeps it for the duration of one save, and
	the offline double strips it from the row. A plain mapping handed to a hook
	directly has none, which is why every reader tolerates ``None``.
	"""

	flags = getattr(doc, "flags", None)
	return flags if isinstance(flags, dict) else None


def _remember_change_state(doc, state) -> None:
	"""Leave ``state`` for the post-write hook, in memory only."""

	flags = _detail_flags(doc)
	if flags is not None:
		flags[DETAIL_CHANGE_FLAG] = state


def _remembered_change_state(doc) -> str | None:
	"""The answer ``validate`` computed, or ``None`` when it left none."""

	flags = _detail_flags(doc)
	if flags is None:
		return None
	return flags.get(DETAIL_CHANGE_FLAG)


def begin_detail_transaction(doc) -> bool:
	"""Open the transaction one direct row write needs, before its first write.

	The savepoint must cover the row itself. A settlement the post-write hook
	refuses has to take the row back with it, and a savepoint opened once the row
	is stored can no longer undo that row — the probe that skips this step leaves
	the edited hours in the table after the rollback. Frappe runs ``validate``
	before it writes anything, and ``on_trash`` before it deletes, so those are
	the two places this opens; :func:`close_detail_transaction` ends it in the
	event that follows the write.

	One row, one cycle: the flag kept on the non-persisted ``flags`` mapping says
	the transaction is already open, so a hook that runs twice in one save reuses
	it instead of nesting a second savepoint over the same name. A document with
	no ``flags`` — a plain mapping handed straight to a hook — takes no
	transaction at all: Frappe always provides one, and opening a savepoint
	nothing could then close would leak it. Returns whether this call opened it.
	"""

	flags = _detail_flags(doc)
	if flags is None or flags.get(DETAIL_SAVEPOINT_FLAG):
		return False
	frappe.db.savepoint(DIRECT_DETAIL_SAVEPOINT)
	flags[DETAIL_SAVEPOINT_FLAG] = True
	return True


def close_detail_transaction(doc, *, failed: bool) -> bool:
	"""End the transaction :func:`begin_detail_transaction` opened for ``doc``.

	``failed`` rolls it back — the row that was written and the sheet it settled
	both return to what they held before the cycle began — and a success releases
	it, committing both. Returns whether there was a transaction to close, so a
	caller may tell a full cycle from a hook invoked on its own.
	"""

	flags = _detail_flags(doc)
	if flags is None or not flags.get(DETAIL_SAVEPOINT_FLAG):
		return False
	flags[DETAIL_SAVEPOINT_FLAG] = False
	if failed:
		frappe.db.rollback(save_point=DIRECT_DETAIL_SAVEPOINT)
	else:
		frappe.db.release_savepoint(DIRECT_DETAIL_SAVEPOINT)
	return True


def settle_direct_detail_change(doc, method=None) -> str | None:
	"""Settle a ``Timesheet Detail`` row saved on its own, event by event.

	Frappe saves a child row through its parent, where this hook never runs and
	:func:`settle_timesheet_lines` covers the save. A row saved directly — the
	desk, a script, an API — still obeys the same rules, hence the
	``Timesheet Detail`` doc_events, and the events do not do the same thing:

	* ``validate`` compares the row with the one the database holds
	  (:func:`detail_change_state`) and refuses a real business change of a row a
	  ``Déclaré`` declaration covers. An unchanged re-save, and a save that only
	  moves technical columns or the derived ``status``, are accepted and write
	  nothing. ``validate`` never writes the parent: the row is not stored yet,
	  so a write there would announce a change that a refused save never made. It
	  does open the transaction, though, before the row exists — that is the only
	  way a later refusal can take the row back.
	* ``after_insert``, ``on_update`` and ``after_delete`` run once the row is
	  stored, updated or gone. The parent is invalidated there, through
	  :func:`settle_stored_detail`, inside the transaction ``validate`` opened.
	* ``on_trash`` refuses the deletion of a row a ``Déclaré`` declaration covers,
	  while the row still exists to be read, and writes nothing. It opens the
	  same transaction the deletion will need.

	An event this hook does not know settles nothing.
	"""

	if method == "on_trash":
		refuse_declared_detail_delete(doc)
		_remember_change_state(doc, DETAIL_REMOVED)
		begin_detail_transaction(doc)
		return None
	if method in ("after_insert", "on_update", "after_delete"):
		return settle_stored_detail(doc)
	if method in (None, "validate"):
		state = refuse_declared_detail_edit(doc)
		if state != DETAIL_UNCHANGED:
			# Nothing of the work moved on an unchanged re-save, so there is
			# nothing a refusal could leave half-done: no transaction is taken.
			begin_detail_transaction(doc)
		return state
	return None


def refuse_declared_detail_edit(doc) -> str:
	"""Refuse a real business change of a row a ``Déclaré`` declaration covers.

	``validate`` only, and only after the comparison: an unchanged re-save, or a
	save that only rewrites technical columns, is accepted and writes nothing —
	which is what the desk does when it saves a loaded row without touching it.

	The refusal happens before the row is stored, so nothing is written on the
	sheet, the row or the declaration, and the ``DPAE`` keeps the status it has:
	withdrawing a declared line stays an explicit server act, never a side
	effect of an edit. Returns the comparison's answer, so a caller may tell a
	change from a re-save without comparing twice.
	"""

	state = detail_change_state(doc)
	_remember_change_state(doc, state)
	if state == DETAIL_UNCHANGED:
		return state

	name = doc.get("name") if hasattr(doc, "get") else None
	if name and declaration_statuses([name]).get(name) == DECLARATION_DECLARED:
		frappe.throw(
			_(
				"la ligne {0} est couverte par une DPAE Déclaré : elle ne peut plus "
				"être modifiée, supprimée ni déplacée avant un retrait serveur explicite"
			).format(name),
			frappe.ValidationError,
		)
	return state


def refuse_declared_detail_delete(doc) -> str | None:
	"""Refuse deleting a row a ``Déclaré`` declaration covers.

	``on_trash`` only: the row still exists while the hook runs, so the
	declaration that covers it can be read. Nothing is written — the deletion is
	simply refused, and the statement stays what the service received. Returns
	the name of the row the hook was given, removed or not.
	"""

	name = doc.get("name") if hasattr(doc, "get") else None
	if name and declaration_statuses([name]).get(name) == DECLARATION_DECLARED:
		frappe.throw(
			_(
				"la ligne {0} est couverte par une DPAE Déclaré : elle ne peut plus "
				"être supprimée avant un retrait serveur explicite"
			).format(name),
			frappe.ValidationError,
		)
	return name


def settle_stored_detail(doc) -> str | None:
	"""Invalidate the parent of a row that is now stored, updated, or gone.

	``after_insert``, ``on_update`` and ``after_delete`` only: the parent is
	rewritten once the row really moved, never ahead of the write it describes.
	A save ``validate`` already answered ``unchanged`` settles nothing — the row
	carries the same work it did, so no claim of the sheet became false — and
	neither does a row no pre-write hook of ours prepared: a row written through
	its parent has a hook of its own, and a memo left by nobody is not a change.

	The parent write is an aggregate transition, so it is gated like the others
	(:func:`downgrade_timesheet_status`). It runs inside the transaction
	:func:`begin_detail_transaction` opened *before* the row was written, and
	closes it: a refusal rolls that transaction back — the row and the sheet
	return together to the state they held before the cycle — while a settlement
	that reached its end releases it. Returns the resulting parent status,
	``None`` when there was nothing to settle.
	"""

	state = _remembered_change_state(doc)
	if state not in (DETAIL_ADDED, DETAIL_CHANGED, DETAIL_REMOVED):
		# Nothing of the work moved, or the cycle was not ours to settle: the
		# sheet still says what a client was sent, and no transaction was opened.
		close_detail_transaction(doc, failed=False)
		return None

	parent = doc.get("parent") if hasattr(doc, "get") else None
	if not parent:
		close_detail_transaction(doc, failed=False)
		return None

	try:
		status = downgrade_timesheet_status(parent)
	except Exception:
		close_detail_transaction(doc, failed=True)
		raise
	close_detail_transaction(doc, failed=False)
	return status


def downgrade_timesheet_status(timesheet) -> str | None:
	"""Put a ``Sent`` or ``Declared`` sheet back to ``Draft``, clearing its memo.

	The lines it carries changed, so the status a client was told is no longer
	true. Only a sheet claiming ``Sent`` or ``Declared`` is touched; a cancelled
	document and every other status are left exactly as they are, and ``Draft``
	stays ``Draft``. Writing the parent is an aggregate transition, so it is
	gated like the promotion and the withdrawal: the caller must hold one of
	:data:`AGGREGATE_ROLES` and the ``write`` permission on this very sheet, and
	both are checked before anything is written.

	The caller is always a hook that runs *after* the write it settles —
	:func:`settle_stored_detail` for a row saved on its own, never ``validate`` —
	so this function never announces a change that was not stored. Returns the
	resulting status, ``None`` when there is no sheet.
	"""

	if not timesheet:
		return None

	row = (
		frappe.db.get_value(
			TIMESHEET_DOCTYPE, timesheet, ["status", "docstatus"], as_dict=True
		)
		or {}
	)
	status = row.get("status")
	if row.get("docstatus") == 2 or status not in (LINE_STATUS_SENT, LINE_STATUS_DECLARED):
		return status

	frappe.only_for(AGGREGATE_ROLES)
	frappe.has_permission(TIMESHEET_DOCTYPE, "write", doc=timesheet, throw=True)

	frappe.db.set_value(
		TIMESHEET_DOCTYPE,
		timesheet,
		{"status": LINE_STATUS_DRAFT, PRE_DECLARED_STATUS_FIELD: None},
	)
	return LINE_STATUS_DRAFT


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


def install_pre_declared_field(create_custom_fields=None) -> None:
	"""Create the technical ``pre_declared_status`` field on ``Timesheet``.

	Same installation path as the line field: ``create_custom_fields`` upserts by
	``(dt, fieldname)``, so a site that already carries the record keeps it as it
	is and a second call adds nothing. No network call, no ERPNext change, and no
	column dropped — the field is added, never rewritten.
	"""

	if create_custom_fields is None:
		from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

	create_custom_fields(
		{TIMESHEET_DOCTYPE: [timesheet_pre_declared_field()]}, ignore_validate=True
	)
