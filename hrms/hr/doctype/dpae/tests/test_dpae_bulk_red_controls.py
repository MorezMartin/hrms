# License: GNU General Public License v3. See license.txt

"""Red controls: the base commit cannot satisfy the tests of this package.

Every control is read from ``fdf179e5bed866bca6e64dec7afc639d5d6ba93b`` — the
commit this package is built on — with a local ``git show``: no network call, no
``git ls-remote``, no clone. Read as a list, they say what is absent there:

* no ``bulk.py``: neither the batch creation nor the deposit exists, so the
  endpoints the new suites call cannot even be imported;
* the base controller exposes no ``create_dpae_batch``/``deposit_dpae_batch``
  and no transport boundary (no ``DepositAnswer``, no injection);
* its single-line creation *refuses* a covered line instead of skipping it, so a
  batch built on that entry point cannot satisfy the duplicate rule;
* the Timesheet asset has no sheet-wide button, the ``Sales Order HR`` report
  has no period button, and the DPAE DocType has no ``dpae_list.js`` at all.

The last control runs the two new suites against a copy of the base tree, in a
subprocess: they must fail there, and they do — the module they exercise is
missing. The copy is written under ``TMPDIR`` (never ``/tmp``, which the contract
forbids); when no such directory is configured the control is skipped and the
static controls above still stand.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import dpae_bulk_support as support
import dpae_doctype_harness as harness

STORE = support.STORE
BULK = support.BULK
CONTROLLER = STORE.controller

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(TESTS_DIR)))))

BASE_COMMIT = "fdf179e5bed866bca6e64dec7afc639d5d6ba93b"

BULK_MODULE = "hrms/hr/doctype/dpae/bulk.py"
CONTROLLER_MODULE = "hrms/hr/doctype/dpae/dpae.py"
LIST_ASSET = "hrms/hr/doctype/dpae/dpae_list.js"
SHEET_ASSET = "hrms/public/js/erpnext/timesheet.js"
REPORT_ASSET = "hrms/hr/report/sales_order_hr/sales_order_hr.js"


def git_show(path, revision=BASE_COMMIT):
	"""One file of the base commit, read from the local object store."""

	return subprocess.run(
		["git", "-C", REPO_ROOT, "show", f"{revision}:{path}"],
		capture_output=True,
		text=True,
		check=False,
		timeout=120,
	)


def source_of(path):
	with open(os.path.join(REPO_ROOT, path), encoding="utf-8") as handle:
		return handle.read()


class BaseSource:
	"""The base sources the controls compare against, read once."""

	_files = None

	@classmethod
	def files(cls):
		if cls._files is None:
			cls._files = {}
			for path in (
				CONTROLLER_MODULE,
				SHEET_ASSET,
				REPORT_ASSET,
				LIST_ASSET,
				BULK_MODULE,
			):
				cls._files[path] = git_show(path)
		return cls._files

	@classmethod
	def source(cls, path):
		result = cls.files()[path]
		if result.returncode != 0:
			raise unittest.SkipTest(f"cannot read {path} at {BASE_COMMIT}: {result.stderr.strip()}")
		return result.stdout


class BaseAbsenceTest(unittest.TestCase):
	"""Nothing of this package exists at the base commit."""

	def setUp(self):
		harness.reset()

	def tearDown(self):
		harness.reset()

	def test_the_bulk_module_does_not_exist_at_the_base_commit(self):
		self.assertNotEqual(BaseSource.files()[BULK_MODULE].returncode, 0)
		self.assertIn("bulk.py", BaseSource.files()[BULK_MODULE].stderr)
		self.assertTrue(os.path.exists(os.path.join(REPO_ROOT, BULK_MODULE)))

	def test_the_base_controller_carries_no_batch_endpoint(self):
		base = BaseSource.source(CONTROLLER_MODULE)
		for endpoint in ("create_dpae_batch", "deposit_dpae_batch"):
			with self.subTest(endpoint=endpoint):
				self.assertNotIn(endpoint, base)
				self.assertTrue(hasattr(BULK, endpoint))

	def test_the_base_controller_carries_no_transport_boundary(self):
		base = BaseSource.source(CONTROLLER_MODULE)
		for name in (
			"DepositResponse",
			"DepositVerdict",
			"DepositProof",
			"set_deposit_transport",
			"set_deposit_validator",
			"validate_deposit_answer",
			"deposit_dpae_batch",
		):
			with self.subTest(name=name):
				self.assertNotIn(name, base)
		for name in (
			"set_deposit_transport",
			"set_deposit_validator",
			"validate_deposit_answer",
			"DepositResponse",
			"DepositVerdict",
		):
			with self.subTest(member=name):
				self.assertTrue(hasattr(BULK, name))

	def test_the_base_reports_no_raw_response_and_no_proof(self):
		"""The base has no transport at all, so neither shape exists there."""

		base = BaseSource.source(CONTROLLER_MODULE)
		self.assertNotIn("status_code", base)
		self.assertNotIn("DepositProof", base)

	def test_the_base_sheet_form_has_no_sheet_wide_button(self):
		base = BaseSource.source(SHEET_ASSET)
		self.assertNotIn("Créer les DPAE de la feuille", base)
		self.assertNotIn("create_dpae_batch", base)
		self.assertIn("Créer les DPAE de la feuille", source_of(SHEET_ASSET))

	def test_the_base_report_has_no_period_button(self):
		base = BaseSource.source(REPORT_ASSET)
		self.assertNotIn("create_dpae_batch", base)
		self.assertNotIn("Créer les DPAE de la période", base)
		self.assertIn("Créer les DPAE de la période", source_of(REPORT_ASSET))

	def test_the_base_list_view_has_no_settings(self):
		self.assertNotEqual(BaseSource.files()[LIST_ASSET].returncode, 0)
		self.assertTrue(os.path.exists(os.path.join(REPO_ROOT, LIST_ASSET)))
		self.assertIn('frappe.listview_settings["DPAE"]', source_of(LIST_ASSET))


class BaseBehaviourTest(unittest.TestCase):
	"""The base creation cannot skip a duplicate, which is the whole point."""

	def setUp(self):
		harness.reset()
		self.base = self.load_base_controller()

	def tearDown(self):
		harness.reset()

	def load_base_controller(self):
		"""Execute the base controller under the same ``frappe`` double."""

		module = types.ModuleType("dpae_base_under_test")
		module.__file__ = os.path.join(REPO_ROOT, CONTROLLER_MODULE)
		exec(compile(BaseSource.source(CONTROLLER_MODULE), module.__file__, "exec"), module.__dict__)
		return module

	def test_the_base_creation_refuses_a_covered_line(self):
		first = self.base.create_from_timesheet_detail(harness.DETAIL)
		self.assertEqual(STORE.tables[harness.DPAE_DOCTYPE][first.name]["status"], "Brouillon")
		with self.assertRaises(harness.ValidationError) as raised:
			self.base.create_from_timesheet_detail(harness.DETAIL)
		self.assertIn("déjà déclarée", str(raised.exception))

	def test_the_batch_skips_what_the_base_entry_point_refuses(self):
		self.base.create_from_timesheet_detail(harness.DETAIL)
		result = BULK.create_dpae_batch(timesheet=harness.TIMESHEET)
		self.assertEqual(result["created"], [])
		self.assertEqual(len(result["skipped"]), 1)
		self.assertEqual(result["errors"], [])

	def test_the_base_controller_has_no_caller_of_the_confirmation(self):
		"""The proof exists at the base commit; nothing routes a flow to it."""

		base = BaseSource.source(CONTROLLER_MODULE)
		self.assertIn("def confirm_declaration", base)
		self.assertNotIn("confirm_declaration(doc, DECLARATION_CONFIRMATION)", base)
		self.assertEqual(
			source_of(BULK_MODULE).count("confirm_declaration(doc, DECLARATION_CONFIRMATION)"), 1
		)

	def test_the_confirmation_is_reached_from_one_validation_function_only(self):
		"""The whitelisted endpoint never confirms: the nesting is the separation."""

		import inspect

		for source in (
			inspect.getsource(BULK.deposit_dpae_batch),
			inspect.getsource(BULK._deposit_one),
			inspect.getsource(BULK.validate_deposit_answer),
		):
			self.assertNotIn("confirm_declaration(", source)
		self.assertIn("confirm_deposit(doc, proof)", inspect.getsource(BULK.validate_deposit_answer))
		step = inspect.getsource(BULK.confirm_deposit)
		self.assertIn("_is_deposit_proof(proof)", step)
		self.assertIn("confirm_declaration(doc, DECLARATION_CONFIRMATION)", step)


class RedRunTest(unittest.TestCase):
	"""The new suites, replayed against the base tree, must fail there."""

	def scratch_root(self):
		root = os.environ.get("TMPDIR") or ""
		if not root or not os.path.isdir(root):
			return None
		real = os.path.realpath(root)
		if real == "/tmp" or real.startswith("/tmp/"):
			return None
		return real

	def base_tree(self):
		"""A copy of the base commit's ``hrms`` tree, under ``TMPDIR``."""

		root = self.scratch_root()
		if root is None:
			raise unittest.SkipTest("TMPDIR is unset or under /tmp, where this control must not write")

		sandbox = tempfile.mkdtemp(prefix="dpae-bulk-red-", dir=root)
		self.addCleanup(shutil.rmtree, sandbox, True)

		archive = subprocess.run(
			["git", "-C", REPO_ROOT, "archive", BASE_COMMIT, "hrms"],
			capture_output=True,
			check=False,
			timeout=180,
		)
		self.assertEqual(archive.returncode, 0, archive.stderr[:400])

		extract = subprocess.run(
			["tar", "-x", "-C", sandbox],
			input=archive.stdout,
			capture_output=True,
			check=False,
			timeout=180,
		)
		self.assertEqual(extract.returncode, 0, extract.stderr[:400])

		base_tests = os.path.join(sandbox, "hrms", "hr", "doctype", "dpae", "tests")
		self.assertTrue(os.path.isdir(base_tests), base_tests)
		for filename in (
			"dpae_bulk_support.py",
			"test_dpae_bulk.py",
			"test_dpae_deposit.py",
			"test_dpae_bulk_js.py",
		):
			shutil.copy(os.path.join(TESTS_DIR, filename), os.path.join(base_tests, filename))
		# The Node harness travels with the suite: it reads the assets of the tree
		# it is copied into, so it replays the base commit's own scripts.
		shutil.copytree(os.path.join(TESTS_DIR, "js"), os.path.join(base_tests, "js"))
		return base_tests, root

	def run_suite(self, base_tests, root, *modules):
		environment = dict(os.environ)
		environment["TMPDIR"] = root
		environment.pop("PYTHONPATH", None)
		run = subprocess.run(
			[sys.executable, "-m", "unittest", *modules],
			cwd=base_tests,
			capture_output=True,
			text=True,
			check=False,
			timeout=300,
			env=environment,
		)
		return run, (run.stdout or "") + (run.stderr or "")

	def test_the_new_suites_fail_on_the_base_commit(self):
		base_tests, root = self.base_tree()
		run, output = self.run_suite(base_tests, root, "test_dpae_bulk", "test_dpae_deposit")
		self.assertNotEqual(run.returncode, 0, "the new suites pass on the base commit:\n" + output[-1500:])
		# The failure is the missing module, not a broken sandbox: the suites fail
		# exactly where they ask for the code this package adds.
		self.assertIn("the bulk module is missing", output)

	def test_the_assets_of_the_base_commit_fail_the_executed_controls(self):
		"""The JS suite runs the base scripts: no bulk button there, so it fails."""

		if shutil.which("node") is None:
			raise unittest.SkipTest("node is not installed: the executed controls cannot run here")

		base_tests, root = self.base_tree()
		run, output = self.run_suite(base_tests, root, "test_dpae_bulk_js")
		self.assertNotEqual(
			run.returncode, 0, "the executed controls pass on the base commit:\n" + output[-1500:]
		)
		# What the base commit cannot do: offer the button the runner triggers.
		self.assertTrue(
			(
				"no sheet button" in output
				or "the Timesheet form was not registered" in output
				or "AssertionError" in output
			),
			output[-1500:],
		)


if __name__ == "__main__":
	unittest.main()
