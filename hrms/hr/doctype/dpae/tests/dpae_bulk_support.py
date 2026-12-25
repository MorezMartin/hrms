# License: GNU General Public License v3. See license.txt

"""Load the bulk module under the same ``frappe`` double as the controllers.

``bulk.py`` imports the ``DPAE`` controller by its dotted name, so the module the
harness already loaded under ``dpae_doctype_under_test`` is bound to that name
first: one ``frappe`` double, one set of tables and — for a deposit — one
confirmation proof object shared with the controller under test.
"""

from __future__ import annotations

import importlib
import importlib.util
import os
import sys

import dpae_doctype_harness as harness

STORE = harness.install()

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
BULK_PATH = os.path.join(os.path.dirname(TESTS_DIR), "bulk.py")
BULK_MODULE = "dpae_bulk_under_test"

sys.modules.setdefault("hrms.hr.doctype.dpae", importlib.import_module("hrms.hr.doctype.dpae"))
sys.modules["hrms.hr.doctype.dpae.dpae"] = STORE.controller


def _load_bulk():
	if not os.path.exists(BULK_PATH):
		raise ImportError(f"the bulk module is missing: {BULK_PATH}")

	spec = importlib.util.spec_from_file_location(BULK_MODULE, BULK_PATH)
	module = importlib.util.module_from_spec(spec)
	sys.modules[BULK_MODULE] = module
	spec.loader.exec_module(module)
	return module


BULK = _load_bulk()
