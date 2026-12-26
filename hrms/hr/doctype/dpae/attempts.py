# License: GNU General Public License v3. See license.txt

"""One persisted attempt per declaration content: the key, the states, the lock.

A deposit is an act that leaves the building. Once a flow may have been sent, no
local state can prove the service did not receive it, so the local record of the
*attempt* — not the business status of the declaration — is what decides whether
a second call may send again. This module holds that record's rules: a stable
key, a state machine, a uniqueness constraint and a row lock.

## What ERPNext actually does (read on this forge, not assumed)

The pattern this package borrows is the Work Order one, and it is **not** an
``exists`` check before an insert. Read from the local ERPNext tree:

* ``erpnext/selling/doctype/sales_order/sales_order.py`` — ``make_work_orders``
  (lines 1894-1924) builds one ``Work Order`` per selected Sales Order item and
  inserts it with ``frappe.get_doc({...}).insert()``. There is no uniqueness
  test, no key and no lock at that point: the creation path is deliberately
  dumb.
* ``erpnext/manufacturing/doctype/work_order/work_order.py`` —
  ``validate_work_order_against_so`` (lines 664-701) is where the protection
  lives. It sums ``qty - process_loss_qty`` over the *submitted, non-Closed*
  Work Orders of the same ``production_item`` and ``sales_order``, excluding
  the row itself by name, adds the quantity being saved, and refuses with
  ``OverProductionError`` when the total exceeds the Sales Order quantity plus
  the overproduction allowance. The guard is an aggregate over the rows that
  already carry a commitment — never "does a row exist for this item".
* ``erpnext/manufacturing/doctype/production_plan/work_order_quantities.py`` —
  the aggregate alone would race. ``lock_plan_row`` (lines 49-82) re-reads the
  plan row with ``frappe.db.get_value(..., as_dict=True, for_update=True)`` to
  serialize concurrent submissions on that row, and
  ``get_committed_quantities(..., for_update=True)`` (lines 101-139) adds
  ``.for_update()`` to the query so a concurrent submission sees the committed
  quantities. ``get_pending_quantities`` then subtracts the committed ones from
  the planned ones; ``production_plan.py::onload`` (lines 124-134) exposes the
  same computation as ``pending_work_order_qty``.
* ``work_order.json`` declares **no** ``unique`` field: the committed total is
  protected by the row lock and the aggregate, not by a database constraint.

Three consequences for DPAE, and they are why this module exists:

1. **An aggregate has no equivalent here.** A DPAE is not consumed against a
   planned quantity: the same content may legitimately be sent again only after
   the previous answer is known. The state itself is the invariant, so it has to
   be stored — hence a DocType of attempts and a state machine, not a counter.
2. **A lock alone is not enough either.** The plan-row lock serializes one
   submission against another, but a timed-out answer leaves no row to compare
   with, and ``exists``-then-insert has a window between the two statements. A
   unique ``attempt_key`` turns that window into a refused insert, and the
   second caller then reloads the stored state instead of trusting its own read.
3. **The commit point matters.** ERPNext commits its Work Order in the same
   transaction as the plan rollup. A DPAE that may already be in the service's
   hands cannot wait for the local confirmation: ``SentUnknown`` is committed
   **before** the outgoing call, in its own transaction, so a crash after the
   call leaves a row saying "unknown" instead of an invitation to retry.

## Key

``attempt_key = <DPAE name>:<payload_hash>`` where ``payload_hash`` is the
SHA-256 of the canonical business values (see :data:`BUSINESS_FIELDS`). The set
excludes ``status``, ``declared_on``, the administrative links and every
standard technical column, so a change of status, of modification date or of
the linked timesheet keeps the key and a change of content produces a new one.
The digest is one-way and no field value — in particular no NIR — is stored.

## States

``Prepared`` → ``SentUnknown`` → ``AcceptedPendingConfirmation`` → ``Confirmed``,
with ``Rejected`` and ``FailedBeforeSend`` as the two other exits. The
transitions are enumerated in :data:`TRANSITIONS` and nothing outside them is
accepted: ``Confirmed`` and ``Rejected`` are terminal, and a ``SentUnknown``
attempt never returns to ``Prepared`` because that would be a licence to resend.
The single re-arm is ``FailedBeforeSend`` → ``Prepared``, which only a proof
that no byte left the process can produce.

## Who may write

The DocType grants no ``create``, ``write`` nor ``delete`` to any role, so the
desk and the REST API cannot produce, move or delete an attempt — a role check,
not a form property. Two things are true on top of that and justify the private
token below:

* ``frappe.permissions.has_permission`` returns ``True`` unconditionally for the
  built-in ``Administrator`` user (``frappe/permissions.py``), so a role-level
  refusal alone would leave that one session able to hand-edit a state;
* ``Document.has_permission`` short-circuits on ``flags.ignore_permissions``,
  which is exactly what a server write sets.

So this module owns a module-private object, :data:`_ATTEMPT_WRITE`, puts it on
``doc.flags`` before every write (:func:`authorise_write`) and the DocType
controller refuses any save or deletion that does not carry it. ``flags`` is
never a column and an HTTP payload cannot carry an object identity, so the token
is not reachable from a request. ``Authorise`` is the one gate: every writer in
this module passes through it.

## The locking read

``find_unfinished`` asks for a lock on purpose, and it cannot use
``frappe.db.get_all`` to do it: ``frappe.get_all`` runs through
``frappe/model/db_query.py`` into
``frappe/model/qb_query.py::DatabaseQuery.execute``, whose signature has no
``for_update`` parameter (read in ``frappe@local``: ``execute`` takes
``fields, filters, or_filters, group_by, order_by, limit, …, distinct``). The
lock-capable API is ``frappe.db.get_values``, which takes ``for_update`` and
passes it to ``frappe.qb.get_query(...)``. A suite pins both signatures against
the Frappe source, so the wrong one cannot come back unnoticed.
"""

from __future__ import annotations

import hashlib
import json

import frappe
from frappe import _

from hrms.hr.doctype.dpae.dpae import _throw

#: The DocType holding one row per attempt.
ATTEMPT_DOCTYPE = "DPAE Deposit Attempt"

#: The token a write of this module carries on ``doc.flags``. It never leaves
#: this process: an identity, not a name, so a value read from a request or
#: copied from the source cannot stand in for it.
_ATTEMPT_WRITE = object()

#: The exact six states of the machine, in the order the flow walks them.
STATE_PREPARED = "Prepared"
STATE_SENT_UNKNOWN = "SentUnknown"
STATE_ACCEPTED_PENDING_CONFIRMATION = "AcceptedPendingConfirmation"
STATE_CONFIRMED = "Confirmed"
STATE_REJECTED = "Rejected"
STATE_FAILED_BEFORE_SEND = "FailedBeforeSend"

STATES = (
	STATE_PREPARED,
	STATE_SENT_UNKNOWN,
	STATE_ACCEPTED_PENDING_CONFIRMATION,
	STATE_CONFIRMED,
	STATE_REJECTED,
	STATE_FAILED_BEFORE_SEND,
)

#: States a new send may start from: nothing was sent, or the previous send is
#: proven not to have left the process.
SENDABLE_STATES = (STATE_PREPARED, STATE_FAILED_BEFORE_SEND)

#: States that forbid a new send *whatever the key*: the flow may be at the
#: service, or the service accepted it. A different content on the same
#: declaration must be reconciled against them, not sent beside them.
UNFINISHED_STATES = (STATE_SENT_UNKNOWN, STATE_ACCEPTED_PENDING_CONFIRMATION)

#: The only transitions the machine accepts. ``Confirmed`` and ``Rejected`` are
#: terminal; ``SentUnknown`` never goes back to ``Prepared``.
TRANSITIONS = {
	STATE_PREPARED: frozenset({STATE_SENT_UNKNOWN, STATE_FAILED_BEFORE_SEND}),
	STATE_SENT_UNKNOWN: frozenset(
		{STATE_ACCEPTED_PENDING_CONFIRMATION, STATE_REJECTED, STATE_FAILED_BEFORE_SEND}
	),
	STATE_ACCEPTED_PENDING_CONFIRMATION: frozenset({STATE_CONFIRMED, STATE_REJECTED}),
	STATE_FAILED_BEFORE_SEND: frozenset({STATE_PREPARED}),
	STATE_CONFIRMED: frozenset(),
	STATE_REJECTED: frozenset(),
}

#: Why an attempt ended where it did. A code, never the text of an exception:
#: an error message raised while a NIR or a password is in scope would quote it.
ERROR_PAYLOAD_INVALID = "payload_invalid"
ERROR_OUTBOX_NOT_PERSISTED = "outbox_not_persisted"
ERROR_TRANSPORT_RAISED = "transport_raised"
ERROR_ANSWER_INVALID = "answer_invalid"
ERROR_ANSWER_REFUSED = "answer_refused"
ERROR_CONFIRMATION_FAILED = "confirmation_failed"
ERROR_REJECTED_BY_SERVICE = "rejected_by_service"

ERROR_CODES = (
	ERROR_PAYLOAD_INVALID,
	ERROR_OUTBOX_NOT_PERSISTED,
	ERROR_TRANSPORT_RAISED,
	ERROR_ANSWER_INVALID,
	ERROR_ANSWER_REFUSED,
	ERROR_CONFIRMATION_FAILED,
	ERROR_REJECTED_BY_SERVICE,
)

#: The fields whose value goes into the declaration content, in a fixed order:
#: the payload fields of :meth:`DPAE.dpae_dues` plus the employee the person is
#: declared for. Excluded on purpose: ``status`` and ``declared_on`` (one is the
#: business status the attempt must not follow, the other a technical date
#: defaulted to today), the administrative links (``timesheet``,
#: ``timesheet_detail``, ``sales_order``, ``company``, ``etablissement``, whose
#: employer data is already copied into the payload fields) and every standard
#: column Frappe writes itself (``name``, ``creation``, ``modified``, ``owner``,
#: ``modified_by``, ``docstatus``, ``idx``).
BUSINESS_FIELDS = (
	"employee",
	"siret",
	"ape_code",
	"urssaf_code",
	"employer_street_designation",
	"employer_postal_code",
	"employer_town",
	"employer_phone_number",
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

#: Longest ``attempt_key`` a ``DPAE`` name plus a SHA-256 can produce.
MAX_ATTEMPT_KEY_LENGTH = 140

#: The columns the deposit reads from an attempt, and nothing else.
ATTEMPT_COLUMNS = (
	"name",
	"dpae",
	"attempt_key",
	"payload_hash",
	"state",
	"transport_reference",
	"response_status",
	"error_code",
)


# --- Key ---------------------------------------------------------------------


def _text(value) -> str:
	"""One business value as the canonical text the digest is built from.

	A date is rendered ISO and a missing value is the empty string, so two
	documents that differ only by a ``None`` against a ``""`` — or by a
	``datetime.date`` against its ISO text — share a key.
	"""

	if value is None:
		return ""
	if hasattr(value, "isoformat"):
		return value.isoformat()
	return str(value).strip()


def business_values(doc) -> dict:
	"""The business values of ``doc``, keyed in the fixed order of the tuple."""

	return {field: _text(getattr(doc, field, None)) for field in BUSINESS_FIELDS}


def payload_hash(doc) -> str:
	"""SHA-256 of the canonical business values of ``doc``.

	The digest is one-way: it names the content without storing any of it, so an
	attempt can carry it while the NIR stays in the declaration.
	"""

	canonical = json.dumps(business_values(doc), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
	return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def attempt_key(doc) -> str:
	"""The stable key of the attempt for ``doc``: its name and its content hash."""

	name = getattr(doc, "name", None)
	if not name:
		_throw("name", _("une déclaration enregistrée est requise pour une tentative"))
	key = f"{name}:{payload_hash(doc)}"
	if len(key) > MAX_ATTEMPT_KEY_LENGTH:
		_throw("name", _("la clé de tentative dépasse {0} caractères").format(MAX_ATTEMPT_KEY_LENGTH))
	return key


# --- Reading -----------------------------------------------------------------


def locked_declaration(name: str):
	"""The declaration ``name``, read under a ``FOR UPDATE`` row lock.

	``frappe.get_doc(doctype, name, for_update=True)`` is the form ERPNext itself
	uses to serialize a submission on the row it is about to commit against
	(``production_plan.py``, ``Bin`` read). The lock is what makes the read of
	the attempt and the write of a new one atomic together: a second caller
	waits for the first transaction instead of reading a state that is about to
	change.
	"""

	return frappe.get_doc("DPAE", name, for_update=True)


def find_attempt(key: str, *, for_update: bool = False):
	"""The attempt stored for ``key``, or ``None``.

	Read by key — never by a filter on the declaration — so a business change
	(and therefore a new key) is visibly a different attempt. ``for_update``
	re-reads the row under a lock, exactly as
	``ProductionPlanWorkOrderQuantities.get_committed_quantities`` does with its
	query.
	"""

	if not key:
		return None
	row = frappe.db.get_value(
		ATTEMPT_DOCTYPE,
		{"attempt_key": key},
		list(ATTEMPT_COLUMNS),
		as_dict=True,
		for_update=for_update,
	)
	if not row:
		return None
	if not row.get("name"):
		return None
	return row


def find_unfinished(dpae_name: str, *, for_update: bool = False, exclude_key=None):
	"""An unfinished attempt of ``dpae_name`` other than ``exclude_key``, or ``None``.

	The content may change between two deposits — a corrected SIRET, another
	start date — and the new content then has a new key and no row of its own.
	It still must not be sent beside an attempt that may be at the service, so
	the deposit asks for any attempt of that declaration left in
	``SentUnknown`` or ``AcceptedPendingConfirmation``. A different key is only
	a new attempt *viewed from the local store*; from the service's side it is
	the same declaration, and the reconciliation is what tells them apart.

	``frappe.db.get_values`` and not ``frappe.db.get_all``: only the former
	takes ``for_update`` and forwards it to ``frappe.qb.get_query`` — ``get_all``
	ends in ``DatabaseQuery.execute``, which has no such parameter and would
	raise on the server. The lock is what makes the answer mean "no other send
	can be committed beside this read".
	"""

	if not dpae_name:
		return None
	rows = (
		frappe.db.get_values(
			ATTEMPT_DOCTYPE,
			filters={"dpae": dpae_name, "state": ["in", list(UNFINISHED_STATES)]},
			fieldname=list(ATTEMPT_COLUMNS),
			as_dict=True,
			for_update=for_update,
			order_by="creation asc",
		)
		or []
	)
	for row in rows:
		if not row.get("name"):
			continue
		if exclude_key and row.get("attempt_key") == exclude_key:
			continue
		return row
	return None


# --- Writing -----------------------------------------------------------------


def authorise_write(attempt):
	"""Mark ``attempt`` as a write of this module, then hand it back.

	The one way to make an attempt writable. ``flags`` lives in memory for one
	save and is never a column, and the value is an object identity, so no
	request, no desk form and no other module can produce it: the controller
	compares it with ``is`` and refuses everything else. ``ignore_permissions``
	comes with it because the DocType grants no role a ``write`` — the token,
	not a role, is what authorises the write.
	"""

	attempt.flags.attempt_write = _ATTEMPT_WRITE
	attempt.flags.ignore_permissions = True
	return attempt


def _save(attempt, state, *, error_code=None, reference=None, response_status=None) -> None:
	"""Move ``attempt`` to ``state`` after checking the transition is legal."""

	if state not in STATES:
		_throw("state", _("état de tentative inconnu : {0}").format(state))
	current = getattr(attempt, "state", None)
	if current and current != state and state not in TRANSITIONS.get(current, frozenset()):
		_throw(
			"state",
			_("transition {0} → {1} refusée par la machine d'état").format(current, state),
		)
	if error_code is not None and error_code not in ERROR_CODES:
		_throw("error_code", _("code d'erreur inconnu : {0}").format(error_code))

	attempt.state = state
	attempt.error_code = error_code
	if reference is not None:
		attempt.transport_reference = reference
	if response_status is not None:
		attempt.response_status = response_status
	authorise_write(attempt)
	attempt.save()


def open_attempt(doc):
	"""Create the ``Prepared`` attempt of ``doc`` and return it.

	Nothing is sent here: the row records the key and the content digest, which
	is what a later call compares against before deciding to send at all.
	"""

	attempt = frappe.new_doc(ATTEMPT_DOCTYPE)
	attempt.dpae = doc.name
	attempt.attempt_key = attempt_key(doc)
	attempt.payload_hash = payload_hash(doc)
	attempt.state = STATE_PREPARED
	authorise_write(attempt)
	attempt.insert()
	return attempt


def register_send(attempt):
	"""Commit ``SentUnknown`` for ``attempt`` before any outgoing call.

	Returns the attempt when the state is safely stored. An exception here is
	the caller's signal to **not** send: the whole point of the state is that it
	must be durable *before* the flow leaves the process, otherwise a crash
	leaves an unknown answer with no local trace of it. The commit is a
	deliberate second transaction, separate from the confirmation savepoint.
	"""

	_save(attempt, STATE_SENT_UNKNOWN, error_code=None)
	frappe.db.commit()
	return attempt


def record_accepted(attempt, *, response_status=None, reference=None):
	"""Persist ``AcceptedPendingConfirmation`` and the non-secret reference.

	Called after a validator accepted the raw answer and **before** the local
	confirmation: a confirmed declaration whose answer was never recorded could
	not be resumed, and a crash between the two would lose the reference. The
	commit makes the resumption possible from another request.
	"""

	_save(
		attempt,
		STATE_ACCEPTED_PENDING_CONFIRMATION,
		response_status=response_status,
		reference=reference,
	)
	frappe.db.commit()
	return attempt


def record_confirmed(attempt):
	"""Move ``attempt`` to ``Confirmed`` once the declaration really is declared."""

	_save(attempt, STATE_CONFIRMED)
	return attempt


def record_rejected(attempt, *, response_status=None, error_code=ERROR_REJECTED_BY_SERVICE):
	"""Record a refusal the service returned. No automatic resend follows it."""

	_save(attempt, STATE_REJECTED, error_code=error_code, response_status=response_status)
	frappe.db.commit()
	return attempt


def record_error(attempt, *, error_code):
	"""Write ``error_code`` on the row **without** changing its state.

	For the two cases where the state must not move: a transport that raised
	leaves the attempt ``SentUnknown`` (the answer is unknown, not absent), and a
	local confirmation that failed leaves it ``AcceptedPendingConfirmation``
	(the flow was accepted, the local write was not). Writing the code is an
	annotation, not a transition.

	The state is re-read from the database first. A transition that failed
	*inside* ``save`` leaves the in-memory document carrying the state it tried
	to reach; saving that document as-is would then complete the very write that
	just failed — a ``Confirmed`` attempt beside a declaration the rollback put
	back to ``Validé``. The annotation therefore restores the stored state
	before it touches anything.
	"""

	if error_code not in ERROR_CODES:
		_throw("error_code", _("code d'erreur inconnu : {0}").format(error_code))
	stored = frappe.db.get_value(ATTEMPT_DOCTYPE, attempt.name, "state")
	if stored:
		attempt.state = stored
	attempt.error_code = error_code
	authorise_write(attempt)
	attempt.save()
	return attempt


def record_failed_before_send(attempt, *, error_code=ERROR_OUTBOX_NOT_PERSISTED):
	"""Record that no byte left the process, and why.

	Only for a proven local failure: a payload that could not be rendered, an
	outbox write that did not commit, a transport that refused before
	connecting. Anything less certain stays ``SentUnknown``.
	"""

	_save(attempt, STATE_FAILED_BEFORE_SEND, error_code=error_code)
	frappe.db.commit()
	return attempt


def rearm(attempt):
	"""Re-open a ``FailedBeforeSend`` attempt for a new send, keeping its key.

	The key is what makes the retry safe: the row is reused, so the unique
	constraint keeps a single attempt per content and a second caller still
	reloads it rather than inserting a second one.

	A ``Prepared`` row comes back untouched: it is already the state a send
	starts from, and replaying ``Prepared → Prepared`` is not a transition the
	machine has. Only a proven ``FailedBeforeSend`` needs moving.
	"""

	if getattr(attempt, "state", None) == STATE_PREPARED:
		return attempt
	_save(attempt, STATE_PREPARED)
	return attempt
