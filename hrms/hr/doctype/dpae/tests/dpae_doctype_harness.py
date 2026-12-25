# License: GNU General Public License v3. See license.txt

"""Offline harness for the ``DPAE`` DocType.

``bench`` is not installed on this forge, so the suite is replayed with a Python
harness (contract criterion 8): Frappe is replaced by an in-memory double and the
controller is loaded by file path, exactly as ``hrms/hr/dpae/tests`` already does
for the socle.

What the double does and does not do:

* it reads the real ``dpae.json`` for the field list, the ``default`` values and
  the ``reqd`` flags, so a test cannot pass against a metadata the DocType does
  not declare;
* it applies defaults, then ``validate``, then the mandatory check, then the
  autoname — the order Frappe uses on ``insert``;
* it stores rows in memory only, with no database, no permission cache and no
  network. ``frappe.db``, ``frappe.throw``, ``frappe.only_for``,
  ``frappe.has_permission``, ``frappe.new_doc``, ``frappe.get_doc`` and
  ``frappe.logger`` are the only Frappe surfaces the controller may use; an
  attribute outside that set fails loudly instead of being tolerated.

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

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
DOCTYPE_DIR = os.path.dirname(TESTS_DIR)
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(DOCTYPE_DIR))))

DPAE_DOCTYPE = "DPAE"
METADATA_PATH = os.path.join(DOCTYPE_DIR, "dpae.json")
CONTROLLER_PATH = os.path.join(DOCTYPE_DIR, "dpae.py")
CONTROLLER_MODULE = "dpae_doctype_under_test"

# --- Fictive fixtures --------------------------------------------------------
COMPANY = "_Test Company DPAE"
EMPLOYEE = "HR-EMP-DPAE-0001"
EMPLOYEE_NAME = "Jean Dupont"
OTHER_EMPLOYEE = "HR-EMP-DPAE-0002"
TIMESHEET = "TS-DPAE-0001"
OTHER_TIMESHEET = "TS-DPAE-0002"
DETAIL = "dpae-line-0001"
OTHER_DETAIL = "dpae-line-0002"
SALES_ORDER = "SO-DPAE-0001"
OTHER_SALES_ORDER = "SO-DPAE-0002"

#: Male, born 1970-01 in Paris (department ``75``), INSEE key ``40``.
FICTIVE_NIR = "1700175000000"
FICTIVE_NIR_KEY = "40"
DECLARED_ON = "2026-12-25"
START_DATE = "2026-12-01"
START_TIME = "09:00"

#: Every DPAE field HR must fill in for the declaration to be renderable.
COMPLETE_DECLARATION = {
	"siret": "12345678901234",
	"ape_code": "6201Z",
	"urssaf_code": "751",
	"employer_street_designation": "1 RUE FICTIVE",
	"employer_postal_code": "75001",
	"employer_town": "PARIS",
	"employer_phone_number": "0102030405",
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


class FakeDB:
	"""The ``frappe.db`` surface the controller is allowed to use."""

	def __init__(self, store):
		self.store = store

	def _matches(self, row, filters) -> bool:
		for field, expected in (filters or {}).items():
			actual = row.get(field)
			if isinstance(expected, (tuple, list)):
				operator, wanted = expected
				if operator == "!=" and actual == wanted:
					return False
				if operator == "=" and actual != wanted:
					return False
				if operator == "in" and actual not in wanted:
					return False
				if operator == "not in" and actual in wanted:
					return False
			elif actual != expected:
				return False
		return True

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
		for name, row in self._rows(doctype).items():
			if self._matches(row, filters or {}):
				return name
		return None

	def get_all(self, doctype, filters=None, fields=None, **kwargs):
		rows = [row for row in self._rows(doctype).values() if self._matches(row, filters or {})]
		if fields and fields != ["*"]:
			return [{key: row.get(key) for key in fields} for row in rows]
		return rows


class Document:
	"""Base class standing in for ``frappe.model.document.Document``."""

	def __init__(self, *args, **kwargs):
		values = args[0] if args and isinstance(args[0], dict) else {}
		for key, value in values.items():
			setattr(self, key, value)
		self.name = getattr(self, "name", None)

	def insert(self, *args, **kwargs):
		return _ACTIVE_STORE.insert(self)

	def db_insert(self, *args, **kwargs):
		raise NotImplementedError("the double stores through insert() only")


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
	"""In-memory tables plus the Frappe entry points the controller calls."""

	def __init__(self, metadata):
		self.meta = metadata
		self.tables = {}
		self.log_lines = []
		self.session_roles = {"HR Manager"}
		self.session = types.SimpleNamespace(user="tester@example.com")
		self.doctype_classes = {}
		self._series = {}
		self.db = FakeDB(self)

	# -- fixtures ------------------------------------------------------------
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
				"docstatus": 1,
			},
			OTHER_TIMESHEET: {
				"doctype": "Timesheet",
				"name": OTHER_TIMESHEET,
				"employee": OTHER_EMPLOYEE,
				"employee_name": "Marie Fictive",
				"company": COMPANY,
				"start_date": START_DATE,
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
		self.tables[DPAE_DOCTYPE] = {}

	# -- frappe entry points -------------------------------------------------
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
		for field in self.meta["fields"]:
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

	def _autoname(self) -> str:
		year = datetime.date.today().year
		key = f"DPAE-{year}"
		self._series[key] = self._series.get(key, 0) + 1
		return f"{key}-{self._series[key]:05d}"

	def insert(self, doc):
		for field in self.meta["fields"]:
			name = field["fieldname"]
			if getattr(doc, name, None) in (None, "") and field.get("default"):
				setattr(doc, name, self._default(field["default"]))

		if hasattr(doc, "validate"):
			doc.validate()

		missing = [
			field["fieldname"]
			for field in self.meta["fields"]
			if field.get("reqd") and getattr(doc, field["fieldname"], None) in (None, "", [])
		]
		if missing:
			raise MandatoryError(f"mandatory fields missing: {', '.join(missing)}")

		if not doc.name:
			doc.name = self._autoname()

		row = {key: value for key, value in doc.__dict__.items() if not key.startswith("_")}
		row.update({"doctype": DPAE_DOCTYPE, "docstatus": 0, "creation": f"{_nowdate()} 00:00:00"})
		self.tables[DPAE_DOCTYPE][doc.name] = row
		return doc


_ACTIVE_STORE = None


def load_metadata() -> dict:
	with open(METADATA_PATH, encoding="utf-8") as handle:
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


def install():
	"""Install the Frappe double, load the controller and return the store.

	Idempotent: several test modules share one process, and a second installation
	would bind the controller of one store to the ``frappe`` module of another.
	"""

	global _ACTIVE_STORE

	if _ACTIVE_STORE is not None:
		return _ACTIVE_STORE

	metadata = load_metadata()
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

	sys.modules.update(
		{
			"frappe": frappe,
			"frappe.utils": utils,
			"frappe.model": model,
			"frappe.model.document": document,
		}
	)

	load_socle()

	spec = importlib.util.spec_from_file_location(CONTROLLER_MODULE, CONTROLLER_PATH)
	module = importlib.util.module_from_spec(spec)
	sys.modules[CONTROLLER_MODULE] = module
	spec.loader.exec_module(module)

	store.doctype_classes[DPAE_DOCTYPE] = module.DPAE
	store.controller = module

	reset()
	return store


def reset():
	"""Drop the declarations between tests, keeping the fixtures."""

	_ACTIVE_STORE.tables[DPAE_DOCTYPE] = {}
	_ACTIVE_STORE.log_lines.clear()
	_ACTIVE_STORE.session_roles = {"HR Manager"}
	_ACTIVE_STORE._series = {}


def complete_declaration(store, **overrides):
	"""Insert a complete draft, then apply ``overrides`` and save it again."""

	doc = store.new_doc(
		DPAE_DOCTYPE,
		timesheet_detail=DETAIL,
		timesheet=TIMESHEET,
		employee=EMPLOYEE,
		employee_name=EMPLOYEE_NAME,
		company=COMPANY,
		sales_order=SALES_ORDER,
		status="Brouillon",
		declared_on=DECLARED_ON,
		**COMPLETE_DECLARATION,
	)
	doc.insert()
	for key, value in overrides.items():
		setattr(doc, key, value)
	return doc
