# License: GNU General Public License v3. See license.txt

"""Offline harness for the ``Sales Order HR`` report.

``bench`` and ``frappe`` are not installed on this forge, so the report is
replayed with a Python double: ``frappe`` and the ``item_group`` helper the
report imports are replaced by in-memory stand-ins, and the report is loaded by
file path.

The double answers the calls the report makes — ``frappe.db.get_all``, ``count``,
``get_value`` and ``get_single_value`` over seeded tables, with the operators the
report uses (``=``, ``<``, ``<=``, ``>=``, ``!=``, ``in``, ``between``) — and it
exposes the roles of the session through ``frappe.get_roles``, which the DPAE
projection reads before attaching a declaration to a row. It stores nothing and
reaches no network.

Every value is fictive. The seeded declaration carries a fictive NIR and key on
purpose: the report must never show them, so the fixture proves it.

Run it from the repository root:

    python3 -m unittest discover -s hrms/hr/report/sales_order_hr/tests -p 'test_*.py'
"""

from __future__ import annotations

import datetime
import importlib.util
import os
import sys
import types

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
REPORT_DIR = os.path.dirname(TESTS_DIR)
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(REPORT_DIR))))

REPORT_PATH = os.path.join(REPORT_DIR, "sales_order_hr.py")
DECLARATIONS_PATH = os.path.join(REPO_ROOT, "hrms", "hr", "doctype", "dpae", "declarations.py")
REPORT_MODULE = "sales_order_hr_under_test"

# --- Fictive fixtures --------------------------------------------------------
COMPANY = "_Test Company SOHR"
WORKFORCE_GROUP = "_Test Workforce SOHR"
WORK_ITEM = "SOHR-WORK-01"

SO_ONE = "SO-SOHR-0001"
SO_TWO = "SO-SOHR-0002"

EMPLOYEE_ONE = "HR-EMP-SOHR-0001"
EMPLOYEE_TWO = "HR-EMP-SOHR-0002"

TIMESHEET_ONE = "TS-SOHR-0001"
TIMESHEET_TWO = "TS-SOHR-0002"
GONE_TIMESHEET = "TS-SOHR-9999"

DETAIL_ONE = "sohr-line-0001"
DETAIL_TWO = "sohr-line-0002"
DETAIL_ORPHAN = "sohr-line-0003"
DETAIL_NO_DATE = "sohr-line-0004"

DPAE_NAME = "DPAE-2026-00001"
FICTIVE_NIR = "1700175000000"
FICTIVE_NIR_KEY = "40"

START = "2026-12-01"
END = "2026-12-31"


class FrappeException(Exception):
	pass


class PermissionError(FrappeException):
	pass


class ValidationError(FrappeException):
	pass


class _dict(dict):
	"""``frappe._dict``: a dict whose keys are also attributes."""

	__getattr__ = dict.get
	__setattr__ = dict.__setitem__


def _get_datetime(value):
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


def _as_number(value):
	try:
		return float(value)
	except (TypeError, ValueError):
		return None


def _matches(row, filters) -> bool:
	for field, expected in (filters or {}).items():
		actual = row.get(field)
		if isinstance(expected, (tuple, list)):
			operator, wanted = expected[0], expected[1]
			if operator == "=" and actual != wanted:
				return False
			if operator == "!=" and actual == wanted:
				return False
			if operator == "in" and actual not in wanted:
				return False
			if operator == "not in" and actual in wanted:
				return False
			if operator == "between":
				if actual is None or not (wanted[0] <= actual <= wanted[1]):
					return False
			if operator in ("<", "<=", ">", ">="):
				left, right = _as_number(actual), _as_number(wanted)
				if left is None or right is None:
					return False
				if operator == "<" and not left < right:
					return False
				if operator == "<=" and not left <= right:
					return False
				if operator == ">" and not left > right:
					return False
				if operator == ">=" and not left >= right:
					return False
		elif actual != expected:
			return False
	return True


class FakeDB:
	def __init__(self, store):
		self.store = store

	def _rows(self, doctype):
		return self.store.tables.get(doctype, {}).values()

	def _select(self, doctype, filters, fields):
		rows = [row for row in self._rows(doctype) if _matches(row, filters)]
		if fields and fields != ["*"]:
			return [_dict({field: row.get(field) for field in fields}) for row in rows]
		return [_dict(row) for row in rows]

	def get_all(self, doctype, filters=None, fields=None, **kwargs):
		return self._select(doctype, filters, fields)

	#: ``frappe.get_all`` has the same shape as ``frappe.db.get_all``.
	get_list = get_all

	def count(self, doctype, filters=None, **kwargs):
		return len([row for row in self._rows(doctype) if _matches(row, filters)])

	def get_value(self, doctype, name, field, as_dict=None, **kwargs):
		if isinstance(name, dict):
			row = next((row for row in self._rows(doctype) if _matches(row, name)), None)
		else:
			row = self.store.tables.get(doctype, {}).get(name)
		if row is None:
			return None
		if isinstance(field, str):
			return row.get(field)
		if as_dict or as_dict is None:
			return _dict({key: row.get(key) for key in field})
		return [row.get(key) for key in field]

	def get_single_value(self, doctype, field, **kwargs):
		single = self.store.tables.get(doctype) or {}
		row = single.get(doctype) or single
		return row.get(field) if isinstance(row, dict) else None

	def exists(self, doctype, filters=None):
		for name, row in self.store.tables.get(doctype, {}).items():
			if _matches(row, filters or {}):
				return name
		return None


class Store:
	def __init__(self):
		self.tables = {}
		self.log_lines = []
		self.session_roles = {"HR Manager"}
		self.db = FakeDB(self)
		self.seed()

	def seed(self):
		self.tables["Employee"] = {
			EMPLOYEE_ONE: {"name": EMPLOYEE_ONE, "employee_name": "Jean Fictif"},
			EMPLOYEE_TWO: {"name": EMPLOYEE_TWO, "employee_name": "Marie Fictive"},
		}
		self.tables["Timesheet"] = {
			TIMESHEET_ONE: {
				"name": TIMESHEET_ONE,
				"employee": EMPLOYEE_ONE,
				"company": COMPANY,
				"start_date": START,
				"end_date": END,
				"docstatus": 1,
			},
			TIMESHEET_TWO: {
				"name": TIMESHEET_TWO,
				"employee": EMPLOYEE_TWO,
				"company": COMPANY,
				"start_date": START,
				"end_date": END,
				"docstatus": 1,
			},
		}
		self.tables["Timesheet Detail"] = {
			DETAIL_ONE: {
				"name": DETAIL_ONE,
				"parent": TIMESHEET_ONE,
				"parenttype": "Timesheet",
				"status": "Submitted",
				"sales_order": SO_ONE,
				"activity_type": "Consulting",
				"from_time": f"{START} 09:00:00",
				"to_time": f"{START} 11:00:00",
				"docstatus": 1,
			},
			DETAIL_NO_DATE: {
				"name": DETAIL_NO_DATE,
				"parent": TIMESHEET_ONE,
				"parenttype": "Timesheet",
				"status": "Draft",
				"sales_order": SO_ONE,
				"activity_type": "Formation",
				"from_time": None,
				"to_time": None,
				"docstatus": 1,
			},
			DETAIL_ORPHAN: {
				"name": DETAIL_ORPHAN,
				"parent": GONE_TIMESHEET,
				"parenttype": "Timesheet",
				"status": "Draft",
				"sales_order": SO_ONE,
				"activity_type": "Maintenance",
				"from_time": f"{START} 10:00:00",
				"to_time": f"{START} 12:00:00",
				"docstatus": 1,
			},
			DETAIL_TWO: {
				"name": DETAIL_TWO,
				"parent": TIMESHEET_TWO,
				"parenttype": "Timesheet",
				"status": "Declared",
				"sales_order": SO_TWO,
				"activity_type": "Développement",
				"from_time": f"{START} 14:00:00",
				"to_time": f"{START} 16:00:00",
				"docstatus": 1,
			},
		}
		self.tables["Sales Order"] = {
			SO_ONE: {
				"name": SO_ONE,
				"delivery_date": "2026-12-15",
				"customer": "Client Fictif",
				"shipping_address_name": None,
				"docstatus": 1,
			},
			SO_TWO: {
				"name": SO_TWO,
				"delivery_date": "2026-12-20",
				"customer": "Client Fictif Deux",
				"shipping_address_name": None,
				"docstatus": 1,
			},
		}
		self.tables["Sales Order Item"] = {
			f"{SO_ONE}-1": {
				"name": f"{SO_ONE}-1",
				"parent": SO_ONE,
				"item_code": WORK_ITEM,
				"qty": 2,
				"uom": "Nos",
				"description": "Prestation fictive",
				"idx": 1,
			},
		}
		self.tables["Item"] = {
			WORK_ITEM: {"name": WORK_ITEM, "item_group": WORKFORCE_GROUP},
		}
		self.tables["Selling Settings"] = {
			"Selling Settings": {"workforce_item_group": WORKFORCE_GROUP},
		}
		self.tables["Shift Request"] = {}
		self.tables["Shift Assignment"] = {}
		self.tables["DPAE"] = {
			DPAE_NAME: {
				"name": DPAE_NAME,
				"timesheet_detail": DETAIL_ONE,
				"status": "Brouillon",
				# Seeded so a report reading them would show them: it must not.
				"nir": FICTIVE_NIR,
				"nir_key": FICTIVE_NIR_KEY,
			}
		}
		#: The rows a test may edit (a line status, a declaration status) are kept
		#: aside so ``reset`` restores them, not only the tables it rebuilds.
		self._seed_rows = {
			doctype: {name: dict(row) for name, row in rows.items()}
			for doctype, rows in self.tables.items()
		}

	def set_roles(self, *roles):
		self.session_roles = set(roles)

	def seed_shift_request(self, name="SR-SOHR-0001", employee=EMPLOYEE_ONE, sales_order=SO_ONE):
		self.tables["Shift Request"][name] = {
			"name": name,
			"employee": employee,
			"sales_order": sales_order,
			"shift_type": "Fictif",
			"activity_type": "Consulting",
			"from_date": START,
			"to_date": END,
			"docstatus": 1,
		}
		return name


_STORE = None


def load_declarations():
	"""Load the real DPAE projection as ``hrms.hr.doctype.dpae.declarations``.

	The report imports that dotted name, so the module is registered under it and
	the parent packages are stubbed: the projection under test is the real file,
	not a re-implementation.
	"""

	for name, path in (
		("hrms", os.path.join(REPO_ROOT, "hrms")),
		("hrms.hr", os.path.join(REPO_ROOT, "hrms", "hr")),
		("hrms.hr.doctype", os.path.join(REPO_ROOT, "hrms", "hr", "doctype")),
		("hrms.hr.doctype.dpae", os.path.dirname(DECLARATIONS_PATH)),
	):
		if name not in sys.modules:
			module = types.ModuleType(name)
			module.__path__ = [path]
			sys.modules[name] = module

	dotted = "hrms.hr.doctype.dpae.declarations"
	if dotted in sys.modules:
		return sys.modules[dotted]

	spec = importlib.util.spec_from_file_location(dotted, DECLARATIONS_PATH)
	module = importlib.util.module_from_spec(spec)
	sys.modules[dotted] = module
	spec.loader.exec_module(module)
	return module


def install():
	global _STORE

	if _STORE is not None:
		return _STORE

	store = Store()
	_STORE = store

	frappe = types.ModuleType("frappe")
	frappe._ = lambda text: text
	frappe._dict = _dict
	frappe.db = store.db
	frappe.get_all = store.db.get_all
	frappe.get_roles = lambda *args, **kwargs: sorted(store.session_roles)
	frappe.logger = lambda name=None, *args, **kwargs: types.SimpleNamespace(
		info=lambda *a, **k: None, warning=lambda *a, **k: None, error=lambda *a, **k: None
	)
	frappe.PermissionError = PermissionError
	frappe.ValidationError = ValidationError

	def whitelist(*args, **kwargs):
		if args and callable(args[0]) and not kwargs:
			function = args[0]
			function.whitelisted = True
			return function

		def decorator(function):
			function.whitelisted = True
			return function

		return decorator

	frappe.whitelist = whitelist

	utils = types.ModuleType("frappe.utils")
	utils.datetime = datetime
	utils.get_datetime = _get_datetime
	utils.nowdate = lambda: datetime.date.today().isoformat()
	frappe.utils = utils

	model = types.ModuleType("frappe.model")
	document = types.ModuleType("frappe.model.document")
	model.document = document
	frappe.model = model

	erpnext = types.ModuleType("erpnext")
	erpnext_setup = types.ModuleType("erpnext.setup")
	erpnext_doctype = types.ModuleType("erpnext.setup.doctype")
	item_group_module = types.ModuleType("erpnext.setup.doctype.item_group")
	item_group = types.SimpleNamespace(
		get_child_item_groups=lambda group: [group] if group else [],
	)
	item_group_module.item_group = item_group
	sys.modules.update(
		{
			"frappe": frappe,
			"frappe.utils": utils,
			"frappe.model": model,
			"frappe.model.document": document,
			"erpnext": erpnext,
			"erpnext.setup": erpnext_setup,
			"erpnext.setup.doctype": erpnext_doctype,
			"erpnext.setup.doctype.item_group": item_group_module,
		}
	)

	load_declarations()

	spec = importlib.util.spec_from_file_location(REPORT_MODULE, REPORT_PATH)
	module = importlib.util.module_from_spec(spec)
	sys.modules[REPORT_MODULE] = module
	spec.loader.exec_module(module)

	store.report = module
	return store


def reset():
	store = _STORE
	for doctype, rows in store._seed_rows.items():
		store.tables[doctype] = {name: dict(row) for name, row in rows.items()}
	store.tables["DPAE"] = {
		DPAE_NAME: {
			"name": DPAE_NAME,
			"timesheet_detail": DETAIL_ONE,
			"status": "Brouillon",
			"nir": FICTIVE_NIR,
			"nir_key": FICTIVE_NIR_KEY,
		}
	}
	store.tables["Shift Request"] = {}
	store.tables["Shift Assignment"] = {}
	store.session_roles = {"HR Manager"}


def filters(**overrides):
	values = {"start": START, "end": END}
	values.update(overrides)
	return _dict(values)
