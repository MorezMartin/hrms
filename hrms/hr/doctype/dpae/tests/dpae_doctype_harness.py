# License: GNU General Public License v3. See license.txt

"""Offline harness for the ``DPAE`` and ``Etablissement`` DocTypes.

``bench`` is not installed on this forge, so the suite is replayed with a Python
harness (contract criterion 8): Frappe is replaced by an in-memory double and the
controllers are loaded by file path, exactly as ``hrms/hr/dpae/tests`` already
does for the socle.

What the double does and does not do:

* it reads the real ``dpae.json`` and ``etablissement.json`` for the field list,
  the ``default`` values and the ``reqd`` flags, so a test cannot pass against a
  metadata the DocTypes do not declare;
* it applies the operation permission, then reads the stored row into
  ``_doc_before_save``, then defaults, ``validate``, the mandatory check and the
  autoname — the order Frappe uses, where ``check_if_latest`` loads the before-save
  copy *before* ``validate`` runs, so a controller can compare the two. ``create``
  is required for a new row, ``write`` for an existing one, ``delete`` for a
  deletion and ``on_trash`` runs on the row before it goes; ``flags.ignore_permissions``
  short-circuits the check, exactly as ``Document.has_permission`` does;
* it stores the row, then runs the hooks Frappe runs *after* the store —
  ``after_insert`` on a new row, ``on_update`` on both an insert and an update.
  A save the double refuses reaches neither, so a projection written from
  ``on_update`` is proven to be gated on the persistence, and a test can show
  what a projection hidden in ``validate`` would have written instead;
* it evaluates a list filter through :mod:`frappe_filter_syntax`, a transcription
  of ``frappe/database/query.py``: the canonical nested form, the refusal of a
  ``["or", [...]]`` group whose first element is not a condition, the refusal of
  a fieldname the DocType does not declare, and the SQL semantics of a comparison
  against a missing column. A query the server would throw on fails here instead
  of passing green;
* it stores rows in memory only, with no database, no permission cache and no
  network. ``frappe.db``, ``frappe.throw``, ``frappe.only_for``,
  ``frappe.has_permission``, ``frappe.new_doc``, ``frappe.get_doc`` and
  ``frappe.logger`` are the only Frappe surfaces the controllers may use; an
  attribute outside that set fails loudly instead of being tolerated. The
  ``frappe.db`` double also carries ``savepoint``, ``rollback(save_point=)`` and
  ``release_savepoint``, with the semantics Frappe gives them: a snapshot of the
  tables is taken, a rollback restores it and a release forgets it, so a workflow
  that rolls its own work back — or that releases what it no longer needs to roll
  back — can be proven offline instead of trusted. The direct ``Timesheet
  Detail`` helpers (:func:`save_direct_detail`, :func:`delete_direct_detail`)
  take no savepoint of their own: they replay ``validate`` → write → post-write
  event and hand any exception straight back, so the transaction that restores a
  refused settlement has to be the controller's, opened before the row moved;
* it mirrors the Frappe ``Password`` storage: the row keeps the masked
  placeholder (``*****``) and the value goes to a ``__Auth``-like side table that
  only ``Document.get_password`` reads. A controller that prints, copies or
  exports the row therefore cannot leak the secret;
* it mirrors two more Frappe behaviours the contract depends on: ``doc.flags`` is
  an in-memory attribute that no column stores, and a ``Version`` payload is only
  written for a metadata that enables ``track_changes`` — captured in
  ``Store.versions`` so a test can prove the absence instead of trusting the flag;
* it carries ``frappe.custom.doctype.custom_field.custom_field`` so the custom
  field of ``Timesheet Detail`` can be installed, keyed by ``(dt, fieldname)`` as
  ``create_custom_fields`` upserts it — a second installation updates the same
  record and never adds a duplicate;
* it applies the metadata's ``unique: 1`` columns as a unique index: the second
  row carrying the same value is refused with ``DuplicateEntryError``, which is
  *not* a ``ValidationError`` — a refusal written in ``validate`` and a refusal
  produced by the index stay distinguishable, and an ``attempt_key`` cannot be
  duplicated even if a caller forgot to look first;
* it models the locking reads the deposit needs. ``frappe.get_doc(doctype, name,
  for_update=True)``, ``frappe.db.get_value(..., for_update=True)`` and
  ``frappe.db.get_values(..., for_update=True)`` record the row they lock in
  :attr:`Store.locks` and refuse a row another session holds
  (:class:`LockHeldError`): a single process cannot suspend a thread the way
  ``SELECT … FOR UPDATE`` waits, so the wait is modelled as a refusal — what the
  suite proves is that a caller which cannot hold the lock sends nothing at all.
  ``frappe.db.get_all`` accepts **no** ``for_update``: ``frappe.get_all`` ends in
  ``DatabaseQuery.execute``, whose signature has none, so the double raises the
  server's ``TypeError`` instead of honouring a keyword the real API never sees.
  ``frappe.db.commit()`` releases the session's locks, as ending a transaction
  does, and is recorded in :attr:`Store.commits` so the order "stored before
  sent" is readable. It also **drops every savepoint**, as MariaDB does on
  ``COMMIT``: a savepoint opened before a commit is gone, and the rollback that
  follows restores nothing — which is how a workflow that opened its savepoint
  on the wrong side of a commit is caught, by what its rollback leaves behind;
* it loads the attempt DocType and the socle module ``attempts.py`` beside the
  declaration, so the persisted attempt, its state machine and the deposit run
  against one ``frappe`` double and one set of tables.

Every fixture value is fictive: a SIRET, an address, an identity and a NIR built
for the person of the socle fixture (male, born 1970-01-01 in Paris, department
``75``, key ``40``). No real credential, no real employee.
"""

from __future__ import annotations

import datetime
import importlib
import importlib.util
import json
import os
import sys
import types

import frappe_filter_syntax as filter_syntax

DPAE_DOCTYPE = "DPAE"
ETABLISSEMENT_DOCTYPE = "Etablissement"
ATTEMPT_DOCTYPE = "DPAE Deposit Attempt"

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
DOCTYPE_DIR = os.path.dirname(TESTS_DIR)
ETABLISSEMENT_DIR = os.path.join(os.path.dirname(DOCTYPE_DIR), "etablissement")
ATTEMPT_DIR = os.path.join(os.path.dirname(DOCTYPE_DIR), "dpae_deposit_attempt")
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(DOCTYPE_DIR))))

#: The attempt machinery of the socle: the key, the states and the writes.
ATTEMPTS_MODULE = "hrms.hr.doctype.dpae.attempts"
ATTEMPTS_PATH = os.path.join(DOCTYPE_DIR, "attempts.py")
#: The dotted name the attempt controller imports its socle through.
DPAE_MODULE = "hrms.hr.doctype.dpae.dpae"

METADATA_PATHS = {
	DPAE_DOCTYPE: os.path.join(DOCTYPE_DIR, "dpae.json"),
	ETABLISSEMENT_DOCTYPE: os.path.join(ETABLISSEMENT_DIR, "etablissement.json"),
	ATTEMPT_DOCTYPE: os.path.join(ATTEMPT_DIR, "dpae_deposit_attempt.json"),
}
CONTROLLER_PATHS = {
	DPAE_DOCTYPE: os.path.join(DOCTYPE_DIR, "dpae.py"),
	ETABLISSEMENT_DOCTYPE: os.path.join(ETABLISSEMENT_DIR, "etablissement.py"),
	ATTEMPT_DOCTYPE: os.path.join(ATTEMPT_DIR, "dpae_deposit_attempt.py"),
}
CONTROLLER_MODULES = {
	DPAE_DOCTYPE: "dpae_doctype_under_test",
	ETABLISSEMENT_DOCTYPE: "etablissement_doctype_under_test",
	ATTEMPT_DOCTYPE: "dpae_deposit_attempt_doctype_under_test",
}

#: The columns a filter may name on the DocTypes the harness has no JSON for.
#: A DocType JSON is authoritative when the harness holds one; these are the real
#: columns of the ERPNext DocTypes the fixtures stand for, so a filter on
#: ``Timesheet.end_date`` is accepted here as it is on a bench — and a fieldname
#: outside them, such as ``"or"``, is refused there as it is here.
FILTER_FIELDS = {
	"Timesheet": {
		"name",
		"employee",
		"employee_name",
		"company",
		"start_date",
		"end_date",
		"status",
		"salary_slip",
		"total_hours",
	},
	"Timesheet Detail": {
		"name",
		"activity_type",
		"from_time",
		"to_time",
		"hours",
		"project",
		"sales_order",
		"status",
		"description",
		"is_billable",
	},
	"Employee": {
		"name",
		"employee_name",
		"first_name",
		"last_name",
		"gender",
		"date_of_birth",
		"company",
		"status",
		"user_id",
	},
	"Company": {"name", "company_name", "default_currency", "country"},
	"Sales Order": {"name", "customer", "company", "transaction_date", "status"},
}

#: The historical single-DocType entry points stay: ``dpae.json`` and ``dpae.py``.
METADATA_PATH = METADATA_PATHS[DPAE_DOCTYPE]
CONTROLLER_PATH = CONTROLLER_PATHS[DPAE_DOCTYPE]
CONTROLLER_MODULE = CONTROLLER_MODULES[DPAE_DOCTYPE]

#: The masked value a Frappe ``Password`` field carries in its row.
MASKED_PASSWORD = "*****"

# --- Fictive fixtures --------------------------------------------------------
COMPANY = "_Test Company DPAE"
OTHER_COMPANY = "_Other Company DPAE"
EMPLOYEE = "HR-EMP-DPAE-0001"
EMPLOYEE_NAME = "Jean Dupont"
OTHER_EMPLOYEE = "HR-EMP-DPAE-0002"
TIMESHEET = "TS-DPAE-0001"
OTHER_TIMESHEET = "TS-DPAE-0002"
DETAIL = "dpae-line-0001"
OTHER_DETAIL = "dpae-line-0002"
SALES_ORDER = "SO-DPAE-0001"
OTHER_SALES_ORDER = "SO-DPAE-0002"

ETABLISSEMENT = "ETB-FICTIF-0001"
OTHER_COMPANY_ETABLISSEMENT = "ETB-FICTIF-0002"
INACTIVE_ETABLISSEMENT = "ETB-FICTIF-0003"
FICTIVE_PASSWORD = "motdepasse-fictif"

#: Male, born 1970-01 in Paris (department ``75``), INSEE key ``40``.
FICTIVE_NIR = "1700175000000"
FICTIVE_NIR_KEY = "40"
DECLARED_ON = "2026-12-25"
START_DATE = "2026-12-01"
START_TIME = "09:00"

#: Non-secret employer data of the active establishment of ``COMPANY``. A DPAE
#: created from a line of that company prefills exactly these values.
ETABLISSEMENT_DATA = {
	"siret": "12345678901234",
	"ape_code": "6201Z",
	"urssaf_code": "751",
	"employer_street_designation": "1 RUE FICTIVE",
	"employer_postal_code": "75001",
	"employer_town": "PARIS",
	"employer_phone_number": "0102030405",
}

#: Every DPAE field HR must fill in for the declaration to be renderable. The
#: employer block is the one of :data:`ETABLISSEMENT_DATA`, so a declaration that
#: carries the establishment is coherent by construction.
COMPLETE_DECLARATION = {
	**ETABLISSEMENT_DATA,
	"surname": "DUPONT",
	"christian_name": "JEAN",
	"sex_code": "1",
	"nir": FICTIVE_NIR,
	"nir_key": FICTIVE_NIR_KEY,
	"birth_date": "1970-01-01",
	"birth_town": "PARIS",
	"birth_department_code": "75",
	"contract_type": "2",
	"nature_code": "CDI",
	"health_service_code": "MT01",
	"start_date": START_DATE,
	"start_time": START_TIME,
}


class FrappeException(Exception):
	"""Base of the exceptions the double raises."""


class ValidationError(FrappeException):
	pass


class MandatoryError(ValidationError):
	pass


class PermissionError(FrappeException):
	pass


class DoesNotExistError(FrappeException):
	pass


class DuplicateEntryError(FrappeException):
	"""A ``unique`` column of the metadata already holds this value.

	Frappe answers a duplicated unique index with this class, which is *not* a
	``ValidationError``: the constraint fires at the database, after the
	document's own checks. The double keeps that distinction, so a test can tell
	a refusal written in ``validate`` from one the unique index produced.
	"""


class LockHeldError(FrappeException):
	"""Another session holds the row lock a ``for_update`` read asked for.

	A single-process double cannot suspend a thread the way ``SELECT … FOR
	UPDATE`` blocks on a server, so the wait is modelled as this refusal: what
	the caller must prove is that it sends nothing at all when it cannot hold
	the lock.
	"""


class _dict(dict):
	"""``frappe._dict``: a dict whose keys are also attributes."""

	__getattr__ = dict.get
	__setattr__ = dict.__setitem__


def _nowdate() -> str:
	return datetime.date.today().isoformat()


def _getdate(value) -> datetime.date:
	if isinstance(value, datetime.datetime):
		return value.date()
	if isinstance(value, datetime.date):
		return value
	if isinstance(value, str):
		return datetime.date.fromisoformat(value.strip()[:10])
	raise ValueError(f"cannot read {value!r} as a date")


def _get_datetime(value) -> datetime.datetime:
	if isinstance(value, datetime.datetime):
		return value
	if isinstance(value, datetime.date):
		return datetime.datetime(value.year, value.month, value.day)
	if isinstance(value, str):
		text = value.strip().replace("T", " ")
		for pattern in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
			try:
				return datetime.datetime.strptime(text, pattern)
			except ValueError:
				continue
	raise ValueError(f"cannot read {value!r} as a datetime")


def _is_masked(value) -> bool:
	"""Whether ``value`` is the placeholder a ``Password`` field carries."""

	return bool(value) and "".join(set(str(value))) == "*"


class FakeDB:
	"""The ``frappe.db`` surface the controllers are allowed to use."""

	#: The operators the filter transcription accepts, mirrored so a test can
	#: pin the set without reaching into the module's private names.
	OPERATORS = filter_syntax.OPERATORS

	def __init__(self, store):
		self.store = store

	def _fields_of(self, doctype) -> frozenset:
		"""The fieldnames a filter may name on ``doctype``.

		The metadata when the harness holds it — the real DocType JSON — else the
		columns the seeded rows carry, which is the only schema the double owns
		for ``Timesheet`` and its child table. A fieldname outside that set is one
		Frappe would refuse to filter on, and the transcription refuses it too.
		"""

		names = set(filter_syntax.DEFAULT_FIELDS) | set(FILTER_FIELDS.get(doctype, ()))
		meta = self.store.metadata.get(doctype)
		if meta:
			for field in meta.get("fields") or []:
				if field.get("fieldname"):
					names.add(field["fieldname"])
			if meta.get("field_order"):
				names.update(meta["field_order"])
		for row in self._rows(doctype).values():
			names.update(row.keys())
		return frozenset(names)

	def _matches(self, doctype, row, filters) -> bool:
		"""Evaluate a filter exactly as Frappe parses it, then as SQL compares it.

		The syntax comes from :mod:`frappe_filter_syntax`, a transcription of
		``frappe/database/query.py``: a nested group starts with a condition, so
		``["or", [...]]`` is refused here as it is there, and a clause naming a
		field the DocType does not declare is refused too. A double more
		permissive than the server would let a query it throws on pass green.

		The semantics are the database's, and one in particular: a comparison
		against a missing column is **never** true, exactly as ``NULL >= x`` is
		never true in SQL. A period filter that forgot its ``is not set`` branch
		therefore loses those rows here too, instead of being rescued by a Python
		fallback the database would never have reached.
		"""

		if not filters:
			return True
		tree = filter_syntax.parse(filters, fields=self._fields_of(doctype))
		return filter_syntax.evaluate(tree, row)

	def _rows(self, doctype):
		return self.store.tables.get(doctype, {})

	def _find(self, doctype, name):
		if isinstance(name, dict):
			for row in self._rows(doctype).values():
				if self._matches(doctype, row, name):
					return row
			return None
		return self._rows(doctype).get(name)

	def get_value(self, doctype, name, field, as_dict=False, for_update=False, **kwargs):
		row = self._find(doctype, name)
		if row is None:
			return None
		if for_update:
			# A locking read is what serializes two submissions on the row they
			# both want to read: the lock is taken before the row is handed back,
			# so a second session cannot read a state that is about to change.
			self.store.acquire_lock(doctype, row.get("name"))
		if isinstance(field, str):
			return row.get(field)
		if as_dict or as_dict is None:
			# Frappe returns a ``_dict`` here, so attribute access is legitimate.
			return _dict({key: row.get(key) for key in field})
		return [row.get(key) for key in field]

	def exists(self, doctype, filters=None):
		"""``frappe.db.exists`` accepts a name or a filter dict, as Frappe does."""

		if isinstance(filters, str):
			return filters if filters in self._rows(doctype) else None
		for name, row in self._rows(doctype).items():
			if self._matches(doctype, row, filters or {}):
				return name
		return None

	def get_all(self, doctype, filters=None, fields=None, **kwargs):
		"""``frappe.db.get_all``: a list query that cannot lock a row.

		``frappe.get_all`` ends in ``frappe/model/qb_query.py::DatabaseQuery
		.execute``, whose signature has no ``for_update`` parameter (read in the
		local ``frappe`` tree). A caller that passes one does not get a locking
		read, it gets a ``TypeError`` on the server — so the double raises the
		same error instead of honouring a keyword the real API never receives.
		"""

		if "for_update" in kwargs:
			raise TypeError("execute() got an unexpected keyword argument 'for_update'")

		#: What the controller asked for, kept so a test can prove the shape of
		#: the query — a ``NULL`` branch really sent, not a Python fallback.
		self.store.queries.append((doctype, filters))
		rows = [row for row in self._rows(doctype).values() if self._matches(doctype, row, filters or {})]
		limit = kwargs.get("limit_page_length")
		if limit:
			rows = rows[: int(limit)]
		if fields and fields != ["*"]:
			return [{key: row.get(key) for key in fields} for row in rows]
		return rows

	def get_values(
		self,
		doctype,
		filters=None,
		fieldname="name",
		ignore=False,
		as_dict=False,
		debug=False,
		order_by=None,
		update=None,
		cache=False,
		for_update=False,
		*,
		run=True,
		pluck=False,
		distinct=False,
		limit=None,
		skip_locked=False,
		wait=True,
	):
		"""``frappe.db.get_values``, signature and semantics.

		This is the lock-capable list read: ``frappe.db.get_values`` takes
		``for_update`` and forwards it to ``frappe.qb.get_query(...)``, which is
		what a caller that needs a locking read of several rows must use — the
		one ``get_all`` cannot provide. The parameter list mirrors the server's,
		so a suite can compare the two signatures instead of trusting a keyword
		the double happened to accept; ``for_update`` locks every row it returns,
		as ``SELECT … FOR UPDATE`` locks the rows of its result.
		"""

		if isinstance(filters, str):
			filters = {"name": filters}
		rows = [row for row in self._rows(doctype).values() if self._matches(doctype, row, filters or {})]

		if order_by:
			rows = self._ordered(rows, order_by)

		if for_update:
			self.store.locked_reads.append((doctype, filters))
			for row in rows:
				self.store.acquire_lock(doctype, row.get("name"))

		if limit:
			rows = rows[: int(limit)]

		columns = [fieldname] if isinstance(fieldname, str) else list(fieldname)
		if pluck:
			return [row.get(columns[0]) for row in rows]
		if as_dict or (isinstance(fieldname, str) and fieldname == "*"):
			return [_dict({key: row.get(key) for key in columns}) for row in rows]
		return [[row.get(key) for key in columns] for row in rows]

	def _ordered(self, rows, order_by):
		"""Apply a ``"field asc"``/``"field desc"`` ordering to the rows."""

		fieldname, _, direction = str(order_by).strip().partition(" ")
		reverse = direction.strip().lower() == "desc"
		return sorted(rows, key=lambda row: (row.get(fieldname) is None, row.get(fieldname)), reverse=reverse)

	def set_value(self, doctype, name, field, value=None, **kwargs):
		"""``frappe.db.set_value``: a direct column write, without validation."""

		row = self._rows(doctype).get(name)
		if row is None:
			return None
		if isinstance(field, dict):
			row.update(field)
		else:
			row[field] = value
		return row

	def savepoint(self, save_point):
		"""``frappe.db.savepoint``: remember the tables under ``save_point``.

		Frappe writes an SQL savepoint; the double keeps a copy of every table,
		which is enough to restore exactly what the rollback would undo.
		"""

		self.store.savepoints[save_point] = {
			doctype: {name: dict(row) for name, row in rows.items()}
			for doctype, rows in self.store.tables.items()
		}

	def rollback(self, *, save_point=None):
		"""``frappe.db.rollback(save_point=...)``: restore the tables of that savepoint.

		A name the store no longer holds restores nothing — which is what a
		savepoint a ``COMMIT`` already released leaves behind, and why a workflow
		that opens one on the wrong side of a commit is caught by its *effect*:
		the rollback runs, and the rows it was supposed to put back stay written.
		"""

		if save_point is None:
			# A whole-transaction rollback: the double keeps no journal, so it
			# only records the call and drops the locks the failed transaction
			# held, which is what the server does.
			self.store.full_rollbacks.append(self.store.session_id)
			self.store.release_locks()
			return
		self.store.rollbacks.append(save_point)
		snapshot = self.store.savepoints.pop(save_point, None)
		if snapshot is None:
			return
		self.store.tables = {
			doctype: {name: dict(row) for name, row in rows.items()}
			for doctype, rows in snapshot.items()
		}

	def commit(self):
		"""``frappe.db.commit``: what is stored stays, and the row locks go.

		The contract needs one here — ``SentUnknown`` is committed before the
		outgoing call, in its own transaction — so the double records the commit
		and releases every lock this session held, exactly as a server does when
		the transaction ends. A test reads :attr:`Store.commits` to prove the
		ordering: the row is stored *before* the transport is reached.

		The commit also **drops every savepoint**, as MariaDB does: ``COMMIT``
		releases them, so a workflow that opens one and then commits has nothing
		left to roll back to. That is why the confirmation savepoint is opened
		after the acceptance is recorded, and the double makes the mistake
		visible instead of forgiving it.
		"""

		self.store.commits.append(self.store.session_id)
		self.store.savepoints.clear()
		self.store.release_locks()

	def release_savepoint(self, save_point):
		"""``frappe.db.release_savepoint``: drop the snapshot without restoring it.

		Frappe releases the SQL savepoint when the transaction goes on; the double
		forgets the copy, so a later rollback on that name restores nothing. The
		call is also recorded, which lets a test prove the success path really
		released it instead of leaving a snapshot behind.
		"""

		self.store.released_savepoints.append(save_point)
		self.store.savepoints.pop(save_point, None)


class Document:
	"""Base class standing in for ``frappe.model.document.Document``."""

	def __init__(self, *args, **kwargs):
		values = args[0] if args and isinstance(args[0], dict) else {}
		for key, value in values.items():
			setattr(self, key, value)
		self.name = getattr(self, "name", None)
		#: ``doc.flags`` is not a column: Frappe keeps it in memory for one save
		#: and never stores it. The double strips it from the row as well, so a
		#: controller that hides a server-side guard there cannot persist it.
		self.flags = _dict()

	def get(self, fieldname, default=None):
		return getattr(self, fieldname, default)

	def is_new(self) -> bool:
		"""Whether the row is not stored yet, exactly as ``Document.is_new``."""

		doctype = getattr(self, "doctype", None)
		return not self.name or self.name not in _ACTIVE_STORE.tables.get(doctype, {})

	def get_doc_before_save(self):
		"""The stored row this save started from, or ``None`` for a new one.

		``Document.get_doc_before_save`` returns ``self._doc_before_save``, which
		``check_if_latest`` fills before ``run_before_save_methods`` — so a
		``validate`` may compare the new state with the stored one, and that is
		the only way a controller can tell a transition from a hand edit.
		"""

		return getattr(self, "_doc_before_save", None)

	def load_doc_before_save(self, *, raise_exception: bool = False):
		"""Fill ``_doc_before_save`` with the stored row, as Frappe does.

		Frappe reads it with ``frappe.get_doc(..., for_update=True)``. The double
		reads the stored row *without* taking the lock: the guard under test is
		what the controller compares, and the deposit's own locking reads are
		proven separately — modelling this one as a lock would make a plain save
		of a row another session had merely read fail, which is not what the
		server does to a read-modify-write of a row it owns.
		"""

		self._doc_before_save = None
		if self.is_new():
			return None

		doctype = getattr(self, "doctype", None)
		row = _ACTIVE_STORE.tables.get(doctype, {}).get(self.name)
		if row is None:
			if raise_exception:
				raise DoesNotExistError(f"{doctype} {self.name} does not exist")
			return None

		previous = Document({key: value for key, value in row.items() if key != "flags"})
		previous.doctype = doctype
		previous.name = self.name
		self._doc_before_save = previous
		return previous

	def has_permission(self, permtype="read"):
		"""``Document.has_permission``: ``ignore_permissions`` first, then roles."""

		if self.flags.ignore_permissions:
			return True
		return _ACTIVE_STORE.has_permission(getattr(self, "doctype", None), permtype, doc=self)

	def check_permission(self, permtype="read", permlevel=None):
		"""``Document.check_permission``: raise unless the operation is allowed."""

		if not self.has_permission(permtype):
			doctype = getattr(self, "doctype", None)
			raise PermissionError(f"no {permtype} permission on {doctype} {self.name or '(nouveau)'}")
		return True

	def insert(self, *args, **kwargs):
		return _ACTIVE_STORE.insert(self)

	def save(self, *args, **kwargs):
		return _ACTIVE_STORE.insert(self)

	def delete(self, *args, **kwargs):
		"""``Document.delete``: goes through ``frappe.delete_doc`` on the server."""

		return _ACTIVE_STORE.delete(self, *args, **kwargs)

	def db_insert(self, *args, **kwargs):
		raise NotImplementedError("the double stores through insert() only")

	def get_password(self, fieldname="password", raise_exception=True):
		"""``Document.get_password``: the value, else the ``__Auth`` side table.

		The row only ever carries the masked placeholder, exactly as Frappe
		stores a ``Password`` field, so this method is the single way a
		controller can reach the secret.
		"""

		value = getattr(self, fieldname, None)
		if value and not _is_masked(value):
			return value
		doctype = getattr(self, "doctype", None)
		stored = _ACTIVE_STORE.auth.get((doctype, self.name, fieldname))
		if stored is not None:
			return stored
		if raise_exception:
			raise DoesNotExistError(f"no {fieldname} stored for {doctype} {self.name}")
		return None


class FakeLogger:
	def __init__(self, lines, name=None):
		self.lines = lines
		self.name = name

	def _record(self, level, message, *args, **kwargs):
		self.lines.append(f"{level}:{message}")

	def debug(self, message, *args, **kwargs):
		self._record("debug", message)

	def info(self, message, *args, **kwargs):
		self._record("info", message)

	def warning(self, message, *args, **kwargs):
		self._record("warning", message)

	def error(self, message, *args, **kwargs):
		self._record("error", message)


class Store:
	"""In-memory tables plus the Frappe entry points the controllers call."""

	def __init__(self, metadata):
		self.metadata = metadata
		#: The ``DPAE`` metadata, kept under its historical name.
		self.meta = metadata[DPAE_DOCTYPE]
		self.tables = {}
		self.auth = {}
		self.log_lines = []
		#: ``Version`` payloads the double would write for this DocType. Only a
		#: metadata that enables ``track_changes`` produces one, exactly as Frappe does.
		self.versions = []
		#: ``Custom Field`` rows ``create_custom_fields`` created, keyed by
		#: ``(dt, fieldname)``: Frappe upserts on that pair, so a second
		#: installation updates the same row instead of adding a duplicate.
		self.custom_fields = {}
		#: Every ``create_custom_fields`` call, in order, for the idempotency tests.
		self.custom_field_calls = []
		self.session_roles = {"HR Manager"}
		self.session = types.SimpleNamespace(user="tester@example.com")
		self.doctype_classes = {}
		self._series = {}
		self._seed_tables = {}
		self._seed_auth = {}
		#: Table snapshots the ``frappe.db.savepoint`` double keeps, by name.
		self.savepoints = {}
		#: Savepoint names rolled back, in order: the atomicity tests read them.
		self.rollbacks = []
		#: Savepoint names released, in order: a success must release its own.
		self.released_savepoints = []
		#: ``(doctype, filters)`` of every ``get_all`` call, in order.
		self.queries = []
		#: ``(doctype, filters)`` of every locking ``get_all``, in order: a test
		#: reads it to prove the read really asked for ``for_update``.
		self.locked_reads = []
		#: ``(doctype, name)`` a ``for_update`` read locked, in order.
		self.lock_reads = []
		#: Who holds which row lock: ``(doctype, name) -> session id``.
		self.locks = {}
		#: The session a call is made from. A test switches it to play two
		#: concurrent callers against one double.
		self.session_id = "session-1"
		#: Sessions that committed, in order.
		self.commits = []
		#: Sessions that rolled a whole transaction back, in order.
		self.full_rollbacks = []
		self.db = FakeDB(self)

	def acquire_lock(self, doctype, name) -> None:
		"""Take the row lock of ``(doctype, name)``, or refuse it.

		Held by another session: the read cannot proceed, exactly as a locking
		read would wait — and here, refuse. Held by this session: re-entrant, as
		one transaction may lock the same row twice.
		"""

		self.lock_reads.append((doctype, name))
		key = (doctype, name)
		holder = self.locks.get(key)
		if holder is not None and holder != self.session_id:
			raise LockHeldError(f"{doctype} {name} is locked by {holder}")
		self.locks[key] = self.session_id

	def release_locks(self) -> None:
		"""Drop every lock the current session holds, as a commit or rollback does."""

		for key, holder in list(self.locks.items()):
			if holder == self.session_id:
				self.locks.pop(key, None)

	def act_as_session(self, session_id: str) -> None:
		"""Play the next calls from another session, keeping the same rows."""

		self.session_id = session_id

	def meta_for(self, doctype) -> dict:
		meta = self.metadata.get(doctype)
		if meta is None:
			raise DoesNotExistError(f"unknown DocType {doctype}")
		return meta

	# -- fixtures ------------------------------------------------------------
	def _etablissement_row(
		self, name, company, active, siret, nom="FICTIF", prenom="Jean"
	) -> dict:
		"""One seeded establishment. Each carries its own SIRET: it is unique."""

		return {
			"doctype": ETABLISSEMENT_DOCTYPE,
			"name": name,
			"company": company,
			"nom": nom,
			"prenom": prenom,
			"service": "25",
			"active": active,
			"motdepasse": MASKED_PASSWORD,
			**{**ETABLISSEMENT_DATA, "siret": siret},
		}

	def seed(self):
		self.tables["Employee"] = {
			EMPLOYEE: {
				"doctype": "Employee",
				"name": EMPLOYEE,
				"employee_name": EMPLOYEE_NAME,
				"first_name": "Jean",
				"last_name": "Dupont",
				"gender": "Male",
				"date_of_birth": "1970-01-01",
				"company": COMPANY,
			},
			OTHER_EMPLOYEE: {
				"doctype": "Employee",
				"name": OTHER_EMPLOYEE,
				"employee_name": "Marie Fictive",
				"first_name": "Marie",
				"last_name": "Fictive",
				"gender": "",
				"date_of_birth": None,
				"company": COMPANY,
			},
		}
		self.tables["Timesheet"] = {
			TIMESHEET: {
				"doctype": "Timesheet",
				"name": TIMESHEET,
				"employee": EMPLOYEE,
				"employee_name": EMPLOYEE_NAME,
				"company": COMPANY,
				"start_date": START_DATE,
				"status": "Draft",
				"docstatus": 1,
			},
			OTHER_TIMESHEET: {
				"doctype": "Timesheet",
				"name": OTHER_TIMESHEET,
				"employee": OTHER_EMPLOYEE,
				"employee_name": "Marie Fictive",
				"company": COMPANY,
				"start_date": START_DATE,
				"status": "Draft",
				"docstatus": 1,
			},
		}
		self.tables["Timesheet Detail"] = {
			DETAIL: {
				"doctype": "Timesheet Detail",
				"name": DETAIL,
				"parent": TIMESHEET,
				"parenttype": "Timesheet",
				"parentfield": "time_logs",
				"sales_order": SALES_ORDER,
				"from_time": f"{START_DATE} 09:00:00",
				"to_time": f"{START_DATE} 11:00:00",
				"hours": 2.0,
			},
			OTHER_DETAIL: {
				"doctype": "Timesheet Detail",
				"name": OTHER_DETAIL,
				"parent": OTHER_TIMESHEET,
				"parenttype": "Timesheet",
				"parentfield": "time_logs",
				"sales_order": None,
				"from_time": f"{START_DATE} 14:00:00",
				"to_time": f"{START_DATE} 16:00:00",
				"hours": 2.0,
			},
		}
		self.tables["Sales Order"] = {
			SALES_ORDER: {"doctype": "Sales Order", "name": SALES_ORDER},
			OTHER_SALES_ORDER: {"doctype": "Sales Order", "name": OTHER_SALES_ORDER},
		}
		#: One active establishment per company, plus an inactive one: exactly one
		#: active establishment matches ``COMPANY``, the case a DPAE prefills.
		self.tables[ETABLISSEMENT_DOCTYPE] = {
			ETABLISSEMENT: self._etablissement_row(
				ETABLISSEMENT, COMPANY, 1, ETABLISSEMENT_DATA["siret"]
			),
			OTHER_COMPANY_ETABLISSEMENT: self._etablissement_row(
				OTHER_COMPANY_ETABLISSEMENT, OTHER_COMPANY, 1, "55566677788899"
			),
			INACTIVE_ETABLISSEMENT: self._etablissement_row(
				INACTIVE_ETABLISSEMENT, COMPANY, 0, "11122233344455", nom="FICTIF-INACTIF"
			),
		}
		self.auth = {
			(ETABLISSEMENT_DOCTYPE, ETABLISSEMENT, "motdepasse"): FICTIVE_PASSWORD,
			(ETABLISSEMENT_DOCTYPE, OTHER_COMPANY_ETABLISSEMENT, "motdepasse"): FICTIVE_PASSWORD,
			(ETABLISSEMENT_DOCTYPE, INACTIVE_ETABLISSEMENT, "motdepasse"): FICTIVE_PASSWORD,
		}
		self.tables[DPAE_DOCTYPE] = {}
		self.tables[ATTEMPT_DOCTYPE] = {}
		self._seed_tables = {
			doctype: {name: dict(row) for name, row in rows.items()}
			for doctype, rows in self.tables.items()
			if doctype != DPAE_DOCTYPE
		}
		self._seed_auth = dict(self.auth)

	def restore(self):
		"""Reset the tables to the seeded fixtures, dropping what a test added."""

		for doctype, rows in self._seed_tables.items():
			self.tables[doctype] = {name: dict(row) for name, row in rows.items()}
		self.tables[DPAE_DOCTYPE] = {}
		self.tables[ATTEMPT_DOCTYPE] = {}
		self.auth = dict(self._seed_auth)
		self.log_lines.clear()
		self.versions.clear()
		self.custom_fields.clear()
		self.custom_field_calls.clear()
		self.session_roles = {"HR Manager"}
		self._series = {}
		self.savepoints.clear()
		self.rollbacks.clear()
		self.released_savepoints.clear()
		self.queries.clear()
		self.locked_reads.clear()
		self.lock_reads.clear()
		self.locks.clear()
		self.session_id = "session-1"
		self.commits.clear()
		self.full_rollbacks.clear()

	# -- frappe entry points -------------------------------------------------
	def create_custom_fields(self, fields, ignore_validate=False, **kwargs):
		"""``create_custom_fields``, upserting on ``(dt, fieldname)`` as Frappe does.

		Frappe creates a ``Custom Field`` record when the pair is unknown and
		updates it otherwise, which is what makes a second installation a no-op
		on the metadata. The double keeps the same key and only records the
		calls, so a test can prove both statements instead of trusting them.
		"""

		self.custom_field_calls.append(
			{"fields": fields, "ignore_validate": ignore_validate}
		)
		for doctype, definitions in fields.items():
			for definition in definitions:
				key = (doctype, definition["fieldname"])
				self.custom_fields.setdefault(key, {}).update(definition)
		return self.custom_fields

	def throw(self, message, exc=None, title=None, **kwargs):
		raise (exc or ValidationError)(message)

	def only_for(self, roles, perm_type=None, msg=None):
		allowed = {roles} if isinstance(roles, str) else set(roles)
		if not allowed & self.session_roles:
			raise PermissionError(msg or f"not permitted for roles {sorted(allowed)}")

	def has_permission(self, doctype, ptype="read", doc=None, throw=False, **kwargs):
		"""The permission the DocType's own ``permissions`` table grants.

		Read from the real JSON when the harness holds it — the attempt DocType
		grants an HR Manager ``create``/``write`` (the deposit writes a row in
		that session) and an HR User nothing but ``read`` — and from the roles of
		the fixtures otherwise, which is what the older suites assert.
		"""

		meta = self.metadata.get(doctype)
		if meta is None:
			granted = bool({"HR User", "HR Manager", "System Manager"} & self.session_roles)
		else:
			flag = {"submit": "submit", "cancel": "cancel"}.get(ptype, ptype)
			granted = any(
				permission.get("role") in self.session_roles and permission.get(flag)
				for permission in meta.get("permissions") or []
			)
		if not granted and throw:
			raise PermissionError(f"no {ptype} permission on {doctype}")
		return granted

	def whitelist(self, *args, **kwargs):
		if args and callable(args[0]) and not kwargs:
			function = args[0]
			function.whitelisted = True
			return function

		def decorator(function):
			function.whitelisted = True
			return function

		return decorator

	def logger(self, name=None, *args, **kwargs):
		return FakeLogger(self.log_lines, name)

	def new_doc(self, doctype, **values):
		controller = self.doctype_classes.get(doctype)
		if controller is None:
			raise DoesNotExistError(f"unknown DocType {doctype}")
		doc = controller()
		for field in self.meta_for(doctype)["fields"]:
			setattr(doc, field["fieldname"], None)
		doc.doctype = doctype
		doc.name = None
		for key, value in values.items():
			setattr(doc, key, value)
		return doc

	def get_doc(self, doctype, name=None, *args, **kwargs):
		if isinstance(doctype, dict):
			raise NotImplementedError("the double builds documents through new_doc()")
		row = self.tables.get(doctype, {}).get(name)
		if row is None:
			raise DoesNotExistError(f"{doctype} {name} not found")
		if kwargs.get("for_update"):
			# ``frappe.get_doc(doctype, name, for_update=True)``, the form ERPNext
			# itself uses before it commits against a row: the document is handed
			# back with the row locked for the rest of the transaction.
			self.acquire_lock(doctype, name)
		doc = self.new_doc(doctype)
		for key, value in row.items():
			setattr(doc, key, value)
		doc.name = name
		return doc

	# -- insert --------------------------------------------------------------
	def _default(self, value):
		if value == "Today":
			return _nowdate()
		return value

	def _autoname(self, doctype) -> str:
		"""The name Frappe builds from the metadata's own ``autoname`` pattern.

		Read from the real JSON, so a series the DocType does not declare cannot
		be invented here: ``DPAE-.YYYY.-.#####`` for a declaration, ``ETB-.#####``
		for an establishment and ``DPAE-ATT-.#####`` for a deposit attempt. The
		series counter is kept per rendered prefix, as ``tabSeries`` does.
		"""

		year = datetime.date.today().year
		pattern = (self.meta_for(doctype).get("autoname") or "").strip()
		if not pattern.endswith(".#####"):
			pattern = f"{doctype}-.#####".replace(" ", "-")
		prefix = (
			pattern[: -len(".#####")]
			.replace("-.YYYY.-", f"-{year}-")
			.replace(".YYYY.", f"-{year}")
			.strip("-")
		)
		self._series[prefix] = self._series.get(prefix, 0) + 1
		return f"{prefix}-{self._series[prefix]:05d}"

	def _save_passwords(self, doc, meta) -> None:
		"""Move every ``Password`` value to the ``__Auth`` table and mask the row."""

		doctype = getattr(doc, "doctype", DPAE_DOCTYPE)
		for field in meta["fields"]:
			if field.get("fieldtype") != "Password":
				continue
			fieldname = field["fieldname"]
			value = getattr(doc, fieldname, None)
			if not value or _is_masked(value):
				continue
			self.auth[(doctype, doc.name, fieldname)] = value
			setattr(doc, fieldname, MASKED_PASSWORD)

	def insert(self, doc):
		doctype = getattr(doc, "doctype", None) or DPAE_DOCTYPE
		meta = self.meta_for(doctype)
		is_new = not doc.name or doc.name not in self.tables.get(doctype, {})

		# Frappe's order, and it matters: the operation is permitted first
		# (``create`` for a new row, ``write`` for an existing one), then the
		# stored row is read into ``_doc_before_save`` — ``check_if_latest`` does
		# it before ``run_before_save_methods`` — and only then does ``validate``
		# run, so a controller can compare what it is about to write with what is
		# already stored.
		checker = getattr(doc, "check_permission", None)
		if checker is not None:
			checker("create" if is_new else "write")
		loader = getattr(doc, "load_doc_before_save", None)
		if loader is not None:
			loader()

		for field in meta["fields"]:
			name = field["fieldname"]
			if getattr(doc, name, None) in (None, "") and field.get("default"):
				setattr(doc, name, self._default(field["default"]))

		if hasattr(doc, "validate"):
			doc.validate()

		missing = [
			field["fieldname"]
			for field in meta["fields"]
			if field.get("reqd") and getattr(doc, field["fieldname"], None) in (None, "", [])
		]
		if missing:
			raise MandatoryError(f"mandatory fields missing: {', '.join(missing)}")

		if not doc.name:
			doc.name = self._autoname(doctype)

		self._save_passwords(doc, meta)

		row = {
			key: value
			for key, value in doc.__dict__.items()
			# ``flags`` is an in-memory attribute, never a column.
			if key != "flags" and not key.startswith("_")
		}
		row.update({"doctype": doctype, "docstatus": 0, "creation": f"{_nowdate()} 00:00:00"})
		self._check_unique(doctype, meta, row)
		self.tables.setdefault(doctype, {})[doc.name] = row
		self.record_version(row, meta)
		self.run_after_save_hooks(doc, is_new)
		return doc

	def _check_unique(self, doctype, meta, row) -> None:
		"""Raise when a ``unique`` column already holds the value being stored.

		The metadata's ``unique: 1`` is a unique index on the server: it refuses
		the *second* row, whatever the controller checked before. The double
		applies the same rule, so a suite can prove that the constraint — and not
		only a prior read — is what keeps one attempt per content.
		"""

		name = row.get("name")
		for field in meta["fields"]:
			if not field.get("unique"):
				continue
			value = row.get(field["fieldname"])
			if value in (None, ""):
				continue
			for stored_name, stored in self.tables.get(doctype, {}).items():
				if stored_name == name:
					continue
				if stored.get(field["fieldname"]) == value:
					raise DuplicateEntryError(
						f"{doctype}: {field['fieldname']} {value!r} already stored in {stored_name}"
					)

	def delete(self, doc, ignore_permissions=False, **kwargs):
		"""``frappe.delete_doc``: permission first, then ``on_trash``, then the row.

		``on_trash`` runs while the row still exists, which is what lets a
		controller refuse a deletion at all. Refusing it there is the second line:
		the first is the ``delete`` permission, which this DocType grants to no
		role, so a desk session is stopped before the hook is even reached.
		"""

		doctype = getattr(doc, "doctype", None) or DPAE_DOCTYPE
		name = doc.name
		permitted = ignore_permissions or getattr(doc.flags, "ignore_permissions", False)
		if not permitted and not self.has_permission(doctype, "delete", doc=doc):
			raise PermissionError(f"no delete permission on {doctype} {name}")

		hook = getattr(doc, "on_trash", None)
		if hook is not None and not getattr(doc.flags, "ignore_on_trash", False):
			hook()

		self.tables.get(doctype, {}).pop(name, None)

		after = getattr(doc, "after_delete", None)
		if after is not None:
			after()
		return True

	def run_after_save_hooks(self, doc, is_new: bool) -> None:
		"""The hooks Frappe runs once the row is stored, in its own order.

		``after_insert`` fires on a new row, then ``on_update`` on both an insert
		and an update — which is why a controller may project from ``on_update``
		and still cover the creation. They run *after* the store, so a save the
		double refuses (``validate`` or the mandatory check) reaches neither, and
		a projection hidden there stays unwritten.
		"""

		hooks = ("after_insert", "on_update") if is_new else ("on_update",)
		for hook in hooks:
			method = getattr(doc, hook, None)
			if method is not None:
				method()

	def record_version(self, row, meta) -> None:
		"""Mirror the ``Version`` payload Frappe writes when ``track_changes`` is on.

		The row is captured *after* :meth:`_save_passwords`, so the payload can
		only ever carry the masked placeholder — and this DocType disables
		``track_changes``, so no payload is written at all. The capture exists so
		the suite can prove both statements instead of trusting the metadata.
		"""

		if not meta.get("track_changes"):
			return
		self.versions.append(
			{
				"doctype": "Version",
				"ref_doctype": row.get("doctype"),
				"docname": row.get("name"),
				"data": json.dumps(row, default=str, sort_keys=True),
			}
		)


_ACTIVE_STORE = None


def load_metadata(doctype: str = DPAE_DOCTYPE) -> dict:
	with open(METADATA_PATHS[doctype], encoding="utf-8") as handle:
		return json.load(handle)


def load_socle():
	"""Import ``hrms.hr.dpae`` from this worktree without running ``hrms/__init__``."""

	for name, path in (
		("hrms", os.path.join(REPO_ROOT, "hrms")),
		("hrms.hr", os.path.join(REPO_ROOT, "hrms", "hr")),
	):
		if name not in sys.modules:
			module = types.ModuleType(name)
			module.__path__ = [path]
			sys.modules[name] = module
	return importlib.import_module("hrms.hr.dpae")


def _load_controller(doctype: str):
	"""Load one controller by file path, under the double's ``frappe`` module."""

	spec = importlib.util.spec_from_file_location(CONTROLLER_MODULES[doctype], CONTROLLER_PATHS[doctype])
	module = importlib.util.module_from_spec(spec)
	sys.modules[CONTROLLER_MODULES[doctype]] = module
	spec.loader.exec_module(module)
	return module


def _controller_class(module, doctype: str):
	"""The controller class a DocType module declares.

	Frappe names the class after the DocType with its spaces removed —
	``SalesOrder`` for ``Sales Order``, ``DPAEDepositAttempt`` for ``DPAE Deposit
	Attempt`` — so the double resolves it the same way instead of guessing.
	"""

	klass = getattr(module, doctype.replace(" ", ""), None)
	if klass is None:
		raise AttributeError(f"{module.__name__} declares no controller for {doctype}")
	return klass


def _load_socle_module(name: str, path: str):
	"""Load a socle module by file path, under its real dotted name.

	``attempts.py`` is imported by its dotted name by both the attempt controller
	and the bulk module, so it is registered in ``sys.modules`` under that name
	before it is executed: one module object, one ``frappe`` double.
	"""

	if not os.path.exists(path):
		raise ImportError(f"the socle module is missing: {path}")

	spec = importlib.util.spec_from_file_location(name, path)
	module = importlib.util.module_from_spec(spec)
	sys.modules[name] = module
	spec.loader.exec_module(module)
	# ``from hrms.hr.doctype.dpae import attempts`` reads the attribute of the
	# package, which a module registered by hand does not carry.
	parent, _, child = name.rpartition(".")
	if parent in sys.modules:
		setattr(sys.modules[parent], child, module)
	return module


def install():
	"""Install the Frappe double, load the controllers and return the store.

	Idempotent: several test modules share one process, and a second installation
	would bind the controllers of one store to the ``frappe`` module of another.
	"""

	global _ACTIVE_STORE

	if _ACTIVE_STORE is not None:
		return _ACTIVE_STORE

	metadata = {doctype: load_metadata(doctype) for doctype in METADATA_PATHS}
	store = Store(metadata)
	store.seed()
	_ACTIVE_STORE = store

	frappe = types.ModuleType("frappe")
	frappe._ = lambda text: text
	frappe._dict = _dict
	frappe.db = store.db
	frappe.session = store.session
	frappe.throw = store.throw
	frappe.only_for = store.only_for
	frappe.has_permission = store.has_permission
	frappe.whitelist = store.whitelist
	frappe.logger = store.logger
	frappe.new_doc = store.new_doc
	frappe.get_doc = store.get_doc
	frappe.ValidationError = ValidationError
	frappe.MandatoryError = MandatoryError
	frappe.PermissionError = PermissionError
	frappe.DoesNotExistError = DoesNotExistError
	frappe.DuplicateEntryError = DuplicateEntryError
	frappe.LockHeldError = LockHeldError

	utils = types.ModuleType("frappe.utils")
	utils.getdate = _getdate
	utils.get_datetime = _get_datetime
	utils.nowdate = _nowdate
	utils.today = _nowdate
	frappe.utils = utils

	model = types.ModuleType("frappe.model")
	document = types.ModuleType("frappe.model.document")
	document.Document = Document
	model.document = document
	frappe.model = model

	# ``frappe.custom.doctype.custom_field.custom_field`` is imported lazily by
	# the field installation, so the double carries it at the same path.
	custom = types.ModuleType("frappe.custom")
	custom_doctype = types.ModuleType("frappe.custom.doctype")
	custom_field_package = types.ModuleType("frappe.custom.doctype.custom_field")
	custom_field_module = types.ModuleType("frappe.custom.doctype.custom_field.custom_field")
	custom_field_module.create_custom_fields = store.create_custom_fields
	custom_field_package.custom_field = custom_field_module
	custom_doctype.custom_field = custom_field_package
	custom.doctype = custom_doctype
	frappe.custom = custom

	sys.modules.update(
		{
			"frappe": frappe,
			"frappe.utils": utils,
			"frappe.model": model,
			"frappe.model.document": document,
			"frappe.custom": custom,
			"frappe.custom.doctype": custom_doctype,
			"frappe.custom.doctype.custom_field": custom_field_package,
			"frappe.custom.doctype.custom_field.custom_field": custom_field_module,
		}
	)

	load_socle()

	# The attempt controller imports its state machine through the dotted name of
	# the declaration controller, so the module the harness loaded by file path is
	# bound to that name first: one ``frappe`` double, one set of tables.
	sys.modules.setdefault("hrms.hr.doctype.dpae", importlib.import_module("hrms.hr.doctype.dpae"))
	sys.modules[DPAE_MODULE] = _load_controller(DPAE_DOCTYPE)
	#: The attempt machinery of the socle, loaded after the controller it imports
	#: and before the attempt controller, so both share one module object.
	store.attempts = _load_socle_module(ATTEMPTS_MODULE, ATTEMPTS_PATH)

	store.controllers = {}
	for doctype in CONTROLLER_PATHS:
		if doctype == DPAE_DOCTYPE:
			store.controllers[doctype] = sys.modules[DPAE_MODULE]
			store.doctype_classes[doctype] = _controller_class(store.controllers[doctype], doctype)
			continue
		module = _load_controller(doctype)
		store.doctype_classes[doctype] = _controller_class(module, doctype)
		store.controllers[doctype] = module
	#: The ``DPAE`` controller module, kept under its historical name.
	store.controller = store.controllers[DPAE_DOCTYPE]
	#: The generic ``status`` projection of ``Timesheet Detail``: the module the
	#: controller imports, so it shares the same ``frappe`` double and the same
	#: metadata.
	store.line_status = importlib.import_module("hrms.hr.doctype.dpae.line_status")

	store.restore()
	return store


def reset():
	"""Drop what the tests added, keeping the fixtures."""

	_ACTIVE_STORE.restore()


def complete_declaration(store, detail=DETAIL, **overrides):
	"""Insert a complete draft on ``detail``, then apply ``overrides`` to it.

	``detail`` is read at insert time — the declaration is built for that line —
	while the overrides land on the document afterwards, as a desk edit would.
	"""

	doc = store.new_doc(
		DPAE_DOCTYPE,
		timesheet_detail=detail,
		timesheet=TIMESHEET,
		employee=EMPLOYEE,
		employee_name=EMPLOYEE_NAME,
		company=COMPANY,
		sales_order=SALES_ORDER,
		etablissement=ETABLISSEMENT,
		status="Brouillon",
		declared_on=DECLARED_ON,
		**COMPLETE_DECLARATION,
	)
	# The fixture, not the test: a suite that plays a session without the
	# ``create`` permission still needs a declaration to play against, exactly as
	# a bench fixture inserts with ``ignore_permissions``. The flag is dropped
	# again, so a later save of this document is checked like any other.
	doc.flags.ignore_permissions = True
	doc.insert()
	doc.flags.pop("ignore_permissions", None)
	for key, value in overrides.items():
		setattr(doc, key, value)
	return doc


def _direct_detail_doc(store, name, changes=None, row=None):
	"""The document Frappe hands to the ``Timesheet Detail`` hooks.

	A child row is saved as a document carrying every column of the stored row
	plus the edit, so the hook can compare the two states. ``row`` seeds a fresh
	row, which has no stored counterpart yet. ``flags`` is the in-memory mapping
	``validate`` leaves its answer in, exactly as Frappe's ``Document.flags``.
	"""

	values = dict(store.tables["Timesheet Detail"].get(name) or row or {})
	values.update({"doctype": "Timesheet Detail", "name": name})
	values.update(changes or {})
	doc = _dict(values)
	doc.flags = _dict()
	return doc


def save_direct_detail(store, name=DETAIL, event=None, module=None, **changes):
	"""Play a direct ``Timesheet Detail`` save the way Frappe orders it.

	No savepoint of its own. ``validate`` runs first and the controller is the
	one that opens the transaction, before the row is written — as it must, if a
	refusal is ever to undo that row. The row is then stored, and the event that
	follows the write runs: ``after_insert`` for a fresh row, ``on_update`` for an
	existing one, which is the only event a plain update of a stored line fires.

	An exception is handed back to the caller untouched, with no rollback here.
	A harness that cleaned up after the controller would hide the defect it is
	meant to expose: the probe for a refused settlement asserts that the edited
	row *and* the sheet came back, which is only readable if nothing else undid
	them. ``module`` replays the same cycle against another ``line_status``
	module — the red controls execute a former commit through this path.
	"""

	line_status = module or store.line_status
	existing = name in store.tables["Timesheet Detail"]
	doc = _direct_detail_doc(store, name, changes)
	line_status.settle_direct_detail_change(doc, "validate")
	store.tables["Timesheet Detail"][name] = {
		key: value for key, value in doc.items() if key != "flags"
	}
	line_status.settle_direct_detail_change(
		doc, event or ("on_update" if existing else "after_insert")
	)
	return doc


def delete_direct_detail(store, name=DETAIL, module=None):
	"""Play a direct ``Timesheet Detail`` deletion the way Frappe orders it.

	``on_trash`` runs while the row still exists — it refuses a declared row and
	opens the transaction the deletion needs — then the row is removed, then
	``after_delete`` settles the parent and closes that transaction. No external
	savepoint: a settlement the hook refuses has to restore the deleted row by
	itself, or the probe sees the row missing.
	"""

	line_status = module or store.line_status
	doc = _direct_detail_doc(store, name)
	line_status.settle_direct_detail_change(doc, "on_trash")
	store.tables["Timesheet Detail"].pop(name, None)
	line_status.settle_direct_detail_change(doc, "after_delete")
	return doc


def insert_etablissement(store, **values):
	"""Insert an establishment with the fictive employer data, minus the overrides."""

	payload = {
		"company": COMPANY,
		"nom": "FICTIF",
		"prenom": "Jean",
		"service": "25",
		"active": 1,
		"motdepasse": FICTIVE_PASSWORD,
		**ETABLISSEMENT_DATA,
	}
	payload.update(values)
	doc = store.new_doc(ETABLISSEMENT_DOCTYPE, **payload)
	# Only a System Manager may create an establishment; the fixture is built by
	# the suite whatever role it plays, so it inserts as a bench fixture would.
	doc.flags.ignore_permissions = True
	doc.insert()
	doc.flags.pop("ignore_permissions", None)
	return doc
