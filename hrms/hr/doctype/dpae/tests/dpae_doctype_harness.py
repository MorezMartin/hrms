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
* it applies defaults, then ``validate``, then the mandatory check, then the
  autoname — the order Frappe uses on ``insert``;
* it stores the row, then runs the hooks Frappe runs *after* the store —
  ``after_insert`` on a new row, ``on_update`` on both an insert and an update.
  A save the double refuses reaches neither, so a projection written from
  ``on_update`` is proven to be gated on the persistence, and a test can show
  what a projection hidden in ``validate`` would have written instead;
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
  record and never adds a duplicate.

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
import re
import sys
import types

DPAE_DOCTYPE = "DPAE"
ETABLISSEMENT_DOCTYPE = "Etablissement"

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
DOCTYPE_DIR = os.path.dirname(TESTS_DIR)
ETABLISSEMENT_DIR = os.path.join(os.path.dirname(DOCTYPE_DIR), "etablissement")
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(DOCTYPE_DIR))))

METADATA_PATHS = {
	DPAE_DOCTYPE: os.path.join(DOCTYPE_DIR, "dpae.json"),
	ETABLISSEMENT_DOCTYPE: os.path.join(ETABLISSEMENT_DIR, "etablissement.json"),
}
CONTROLLER_PATHS = {
	DPAE_DOCTYPE: os.path.join(DOCTYPE_DIR, "dpae.py"),
	ETABLISSEMENT_DOCTYPE: os.path.join(ETABLISSEMENT_DIR, "etablissement.py"),
}
CONTROLLER_MODULES = {
	DPAE_DOCTYPE: "dpae_doctype_under_test",
	ETABLISSEMENT_DOCTYPE: "etablissement_doctype_under_test",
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

	#: The operators :meth:`_match_field` evaluates. A filter carrying any other
	#: operator raises instead of matching: a double more permissive than the
	#: database would let a query the server would refuse pass here.
	OPERATORS = frozenset(
		{
			"=",
			"==",
			"!=",
			"<>",
			"<",
			"<=",
			">",
			">=",
			"in",
			"not in",
			"is",
			"is not",
			"like",
			"not like",
			"between",
		}
	)

	def __init__(self, store):
		self.store = store

	def _matches(self, row, filters) -> bool:
		"""Evaluate the filter shapes Frappe accepts against one stored row.

		``frappe.get_all`` accepts a mapping of field → value, a list of clauses
		``[field, operator, value]`` or ``[doctype, field, operator, value]`` and
		the groups ``["or", [...]]`` / ``["and", [...]]``. The double evaluates
		them with the semantics of the database, and one in particular: a
		comparison against a missing column is **never** true, exactly as
		``NULL >= x`` is never true in SQL. A period filter that forgot its
		``is not set`` branch therefore loses those rows here too, instead of
		being rescued by a Python fallback the database would never have reached.
		"""

		if not filters:
			return True
		if isinstance(filters, dict):
			return self._match_mapping(row, filters)
		if isinstance(filters, str):
			return str(row.get("name")) == filters.strip()
		for clause in filters:
			if not self._match_clause(row, clause):
				return False
		return True

	def _match_mapping(self, row, filters) -> bool:
		for field, expected in filters.items():
			if (
				isinstance(expected, (tuple, list))
				and expected
				and isinstance(expected[0], str)
				and expected[0].strip().lower() in self.OPERATORS
			):
				if not self._match_field(row, field, expected[0].strip().lower(), expected[1]):
					return False
			elif not self._match_field(row, field, "=", expected):
				return False
		return True

	def _match_clause(self, row, clause) -> bool:
		if isinstance(clause, dict):
			return self._match_mapping(row, clause)
		if not isinstance(clause, (list, tuple)) or not clause:
			raise TypeError(f"unsupported filter clause: {clause!r}")

		head = str(clause[0]).strip().lower()
		if head in ("or", "and"):
			if len(clause) < 2 or not isinstance(clause[1], (list, tuple)):
				raise TypeError(f"empty {head} group: {clause!r}")
			results = [self._match_clause(row, sub) for sub in clause[1]]
			return any(results) if head == "or" else all(results)

		if len(clause) >= 4:
			operator, value = clause[2], clause[3]
			field = clause[1]
		elif len(clause) == 3:
			field, operator, value = clause
		elif len(clause) == 2:
			field, operator, value = clause[0], "=", clause[1]
		else:
			raise TypeError(f"unsupported filter clause: {clause!r}")
		return self._match_field(row, str(field), str(operator).strip().lower(), value)

	def _match_field(self, row, field, operator, value) -> bool:
		actual = row.get(field)

		if operator in ("is", "is not"):
			wanted = str(value).strip().lower()
			if wanted == "set":
				answer = actual not in (None, "")
			elif wanted == "not set":
				answer = actual in (None, "")
			else:
				raise ValueError(f"unsupported is filter: {value!r}")
			return answer if operator == "is" else not answer

		if operator == "in":
			return actual in (value or [])
		if operator == "not in":
			return actual not in (value or [])
		if operator in ("like", "not like"):
			answer = self._like(actual, value)
			return answer if operator == "like" else not answer
		if operator == "between":
			low, high = value
			return (
				actual is not None
				and self._compare(actual, low) >= 0
				and self._compare(actual, high) <= 0
			)
		if operator in ("<", "<=", ">", ">="):
			if actual in (None, ""):
				# SQL NULL: a comparison against a missing value is never true.
				return False
			order = self._compare(actual, value)
			return {
				"<": order < 0,
				"<=": order <= 0,
				">": order > 0,
				">=": order >= 0,
			}[operator]

		if operator in ("=", "=="):
			return actual == value
		if operator in ("!=", "<>"):
			return actual != value
		raise ValueError(f"unsupported filter operator: {operator!r}")

	@staticmethod
	def _coerce(value):
		"""Read an ISO date text as a date, so bounds order like a date column."""

		if isinstance(value, (datetime.date, datetime.datetime)):
			return value
		if isinstance(value, str):
			text = value.strip()
			if len(text) >= 10 and text[4] == "-" and text[7] == "-":
				try:
					return datetime.date.fromisoformat(text[:10])
				except ValueError:
					return text
		return value

	@classmethod
	def _compare(cls, left, right) -> int:
		a, b = cls._coerce(left), cls._coerce(right)
		if isinstance(a, datetime.date) != isinstance(b, datetime.date):
			# One side is a date, the other is not: compare their ISO text.
			a, b = str(a), str(b)
		if a == b:
			return 0
		return 1 if a > b else -1

	def _like(self, actual, pattern) -> bool:
		"""``LIKE`` with ``%`` and ``_`` wildcards, case-insensitive as in MySQL."""

		if actual in (None, ""):
			return False
		regex = []
		for char in str(pattern):
			if char == "%":
				regex.append(".*")
			elif char == "_":
				regex.append(".")
			else:
				regex.append(re.escape(char))
		return re.fullmatch("".join(regex), str(actual), re.IGNORECASE | re.DOTALL) is not None

	def _rows(self, doctype):
		return self.store.tables.get(doctype, {})

	def _find(self, doctype, name):
		if isinstance(name, dict):
			for row in self._rows(doctype).values():
				if self._matches(row, name):
					return row
			return None
		return self._rows(doctype).get(name)

	def get_value(self, doctype, name, field, as_dict=False):
		row = self._find(doctype, name)
		if row is None:
			return None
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
			if self._matches(row, filters or {}):
				return name
		return None

	def get_all(self, doctype, filters=None, fields=None, **kwargs):
		#: What the controller asked for, kept so a test can prove the shape of
		#: the query — a ``NULL`` branch really sent, not a Python fallback.
		self.store.queries.append((doctype, filters))
		rows = [row for row in self._rows(doctype).values() if self._matches(row, filters or {})]
		limit = kwargs.get("limit_page_length")
		if limit:
			rows = rows[: int(limit)]
		if fields and fields != ["*"]:
			return [{key: row.get(key) for key in fields} for row in rows]
		return rows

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
		"""``frappe.db.rollback(save_point=...)``: restore the tables of that savepoint."""

		if save_point is None:
			return
		self.store.rollbacks.append(save_point)
		snapshot = self.store.savepoints.pop(save_point, None)
		if snapshot is None:
			return
		self.store.tables = {
			doctype: {name: dict(row) for name, row in rows.items()}
			for doctype, rows in snapshot.items()
		}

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

	def insert(self, *args, **kwargs):
		return _ACTIVE_STORE.insert(self)

	def save(self, *args, **kwargs):
		return _ACTIVE_STORE.insert(self)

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
		self.db = FakeDB(self)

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
		granted = bool({"HR User", "HR Manager", "System Manager"} & self.session_roles)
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
		"""The two series the double seeds: ``DPAE-<year>-`` and ``ETB-``."""

		year = datetime.date.today().year
		prefix = {DPAE_DOCTYPE: f"DPAE-{year}", ETABLISSEMENT_DOCTYPE: "ETB"}.get(doctype, doctype)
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
		is_new = not doc.name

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
		self.tables.setdefault(doctype, {})[doc.name] = row
		self.record_version(row, meta)
		self.run_after_save_hooks(doc, is_new)
		return doc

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
	frappe.DuplicateEntryError = ValidationError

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

	store.controllers = {}
	for doctype in CONTROLLER_PATHS:
		module = _load_controller(doctype)
		store.doctype_classes[doctype] = getattr(module, doctype)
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
	doc.insert()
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
	doc.insert()
	return doc
