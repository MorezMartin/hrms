# License: GNU General Public License v3. See license.txt

"""Red controls: the base commit cannot satisfy the idempotence tests.

Every control is read from ``0f43d63b6bf899f49bd4f06ed8b46095db846bcc`` — the
``pkg/dpae-bulk`` commit this package is built on — with a local ``git show``: no
network call, no ``git ls-remote``, no clone. Read as a list, they say what is
absent there:

* no ``attempts.py`` and no ``DPAE Deposit Attempt``: there is neither a stable
  key, nor a state machine, nor a row to re-read before a second send;
* the base ``bulk.py`` carries no attempt consultation at all — no
  ``SentUnknown``, no ``reconciliation_required``, no confirmation to resume;
* its deposit therefore sends again after a lost answer: the declaration is
  still ``Validé`` and nothing records that a flow may already be at the
  service. That behaviour is replayed here through the base module itself, under
  the same ``frappe`` double, and it is what the new suite refuses;
* the attempt is not protected there at all: the base has no attempt DocType to
  make read-only, no token, no ``get_doc_before_save`` comparison, no ``on_trash``
  and no confirmation savepoint — so the probes of
  :mod:`test_dpae_attempt_protection` have nothing to hold them;
* run against a copy of the base tree, both new suites fail: the module they
  exercise and the DocType they read do not exist there.

A last control reads the commit the gate rejected, ``dd8112d``, still from the
local object store: it had ``record_confirmed`` and no
``dpae_deposit_confirmation`` savepoint, and it locked with ``get_all`` — the
window the probes of :mod:`test_dpae_attempt_protection` now close.

The copy is written under ``TMPDIR`` (never the system temporary directory,
which the contract forbids); when no such directory is configured the executed
control is skipped and the static and behavioural ones still stand.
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

#: The system temporary directory, built rather than written down: this module
#: only ever needs its name to *refuse* it.
SYSTEM_TEMP = os.sep + "tmp"

import dpae_bulk_support as support
import dpae_doctype_harness as harness

STORE = support.STORE
BULK = support.BULK

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(TESTS_DIR)))))

BASE_COMMIT = "0f43d63b6bf899f49bd4f06ed8b46095db846bcc"

#: The commit the review rejected, read the same way — from the local object store.
REJECTED_COMMIT = "dd8112ddfee70c8c557c4503078fc5827ee8260b"

BULK_MODULE = "hrms/hr/doctype/dpae/bulk.py"
CONTROLLER_MODULE = "hrms/hr/doctype/dpae/dpae.py"
ATTEMPTS_MODULE = "hrms/hr/doctype/dpae/attempts.py"
ATTEMPT_DOCTYPE_MODULE = "hrms/hr/doctype/dpae_deposit_attempt/dpae_deposit_attempt.json"

#: A raw answer of the service, as the socket would deliver it.
RAW_BODY = b"<Retour><idFlux>FLUX-FICTIF-0001</idFlux><statut>accepte</statut></Retour>"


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
			cls._files = {path: git_show(path) for path in (BULK_MODULE, CONTROLLER_MODULE)}
		return cls._files

	@classmethod
	def source(cls, path):
		result = cls.files()[path]
		if result.returncode != 0:
			raise unittest.SkipTest(f"cannot read {path} at {BASE_COMMIT}: {result.stderr.strip()}")
		return result.stdout


class BaseAbsenceTest(unittest.TestCase):
	"""Nothing of the attempt machinery exists at the base commit."""

	def setUp(self):
		harness.reset()

	def tearDown(self):
		harness.reset()

	def test_the_attempt_module_does_not_exist_at_the_base_commit(self):
		result = git_show(ATTEMPTS_MODULE)
		self.assertNotEqual(result.returncode, 0)
		self.assertIn("exists on disk", result.stderr)
		self.assertTrue(os.path.exists(os.path.join(REPO_ROOT, ATTEMPTS_MODULE)))

	def test_the_attempt_doctype_does_not_exist_at_the_base_commit(self):
		result = git_show(ATTEMPT_DOCTYPE_MODULE)
		self.assertNotEqual(result.returncode, 0)
		self.assertTrue(os.path.exists(os.path.join(REPO_ROOT, ATTEMPT_DOCTYPE_MODULE)))

	def test_the_base_bulk_carries_no_attempt_consultation(self):
		base = BaseSource.source(BULK_MODULE)
		for token in (
			"attempt_key",
			"SentUnknown",
			"AcceptedPendingConfirmation",
			"reconciliation_required",
			"find_attempt",
			"DPAE Deposit Attempt",
		):
			with self.subTest(token=token):
				self.assertNotIn(token, base)
		current = source_of(BULK_MODULE)
		for token in ("attempt_key", "SentUnknown", "reconciliation_required", "find_attempt"):
			with self.subTest(token=token):
				self.assertIn(token, current)

	def test_the_base_controller_knows_no_attempt(self):
		base = BaseSource.source(CONTROLLER_MODULE)
		for token in ("attempt_key", "SentUnknown", "DPAE Deposit Attempt", "reconciliation"):
			with self.subTest(token=token):
				self.assertNotIn(token, base)

	def test_the_base_cannot_protect_the_attempt_it_does_not_have(self):
		"""No token, no transition check, no ``on_trash``, no attempt DocType."""

		self.assertNotEqual(git_show(ATTEMPT_DOCTYPE_MODULE).returncode, 0)

		base_controller = source_of(CONTROLLER_MODULE)
		attempt_controller = source_of(
			"hrms/hr/doctype/dpae_deposit_attempt/dpae_deposit_attempt.py"
		)
		for token in ("_ATTEMPT_WRITE", "get_doc_before_save", "TRANSITIONS", "on_trash"):
			with self.subTest(token=token):
				self.assertIn(token, attempt_controller)
		# The declaration controller never grew any of it either: the protection
		# lives in the attempt controller, which the base does not have. Its own
		# ``on_trash`` belongs to the timesheet projection, not to an attempt.
		for token in ("_ATTEMPT_WRITE", "get_doc_before_save", "TRANSITIONS"):
			with self.subTest(token=token):
				self.assertNotIn(token, base_controller)

		self.assertIn("DEPOSIT_CONFIRMATION_SAVEPOINT", source_of(BULK_MODULE))
		self.assertNotIn("DEPOSIT_CONFIRMATION_SAVEPOINT", BaseSource.source(BULK_MODULE))

	def test_the_base_exposes_no_state_machine(self):
		base = BaseSource.source(BULK_MODULE)
		self.assertNotIn("TRANSITIONS", base)
		self.assertNotIn("STATES", base)
		self.assertTrue(hasattr(STORE.attempts, "TRANSITIONS"))
		self.assertEqual(len(STORE.attempts.STATES), 6)


class BaseBehaviourTest(unittest.TestCase):
	"""The base deposit sends a second flow after a lost answer."""

	def setUp(self):
		harness.reset()
		self.store = STORE
		self.base = self.load_base_bulk()

	def tearDown(self):
		BULK.clear_deposit_transport()
		BULK.clear_deposit_validator()
		harness.reset()

	def load_base_bulk(self):
		"""Execute the base ``bulk.py`` under the same ``frappe`` double."""

		module = types.ModuleType("dpae_bulk_base_under_test")
		module.__file__ = os.path.join(REPO_ROOT, BULK_MODULE)
		exec(compile(BaseSource.source(BULK_MODULE), module.__file__, "exec"), module.__dict__)
		return module

	def declaration(self):
		doc = STORE.controller.create_from_timesheet_detail(harness.DETAIL)
		for key, value in harness.COMPLETE_DECLARATION.items():
			setattr(doc, key, value)
		doc.status = "Validé"
		doc.save()
		return doc

	def arm(self, module, error=None):
		class Transport:
			#: The delivered batch resolves the adapter from the declaration's
			#: stored establishment and refuses one that names none; the base
			#: module does not read this attribute, so one double serves both.
			etablissement = harness.ETABLISSEMENT

			def __init__(self):
				self.flows = []

			def deposit(self, flow):
				self.flows.append(flow)
				if error:
					raise error
				return module.DepositResponse(200, {}, RAW_BODY)

		class Validator:
			def __call__(self, response, doc):
				return module.DepositVerdict(accepted=True, reference="RETOUR-FICTIF-0001")

		transport = Transport()
		module.set_deposit_transport(transport)
		module.set_deposit_validator(Validator())
		return transport

	def test_the_base_sends_again_after_a_lost_answer(self):
		"""No attempt, so a timeout leaves nothing that forbids the second flow."""

		doc = self.declaration()
		transport = self.arm(self.base, error=TimeoutError("pas de réponse"))
		first = self.base.deposit_dpae_batch([doc.name])["results"][0]
		second = self.base.deposit_dpae_batch([doc.name])["results"][0]
		self.assertEqual(first["outcome"], "error")
		self.assertEqual(second["outcome"], "error")
		self.assertEqual(len(transport.flows), 2)
		self.assertEqual(self.store.tables.get(harness.ATTEMPT_DOCTYPE, {}), {})

	def test_the_same_scenario_sends_once_with_this_package(self):
		"""The control of the control: one flow, and a ``SentUnknown`` to reconcile."""

		doc = self.declaration()
		transport = self.arm(BULK, error=TimeoutError("pas de réponse"))
		BULK.deposit_dpae_batch([doc.name])
		second = BULK.deposit_dpae_batch([doc.name])["results"][0]
		self.assertEqual(second["outcome"], "reconciliation_required")
		self.assertEqual(len(transport.flows), 1)
		self.assertEqual(len(self.store.tables[harness.ATTEMPT_DOCTYPE]), 1)


class RejectedCommitTest(unittest.TestCase):
	"""``dd8112d`` confirmed the declaration, then moved the attempt."""

	def rejected(self, path):
		result = git_show(path, REJECTED_COMMIT)
		if result.returncode != 0:
			raise unittest.SkipTest(f"cannot read {path} at {REJECTED_COMMIT}")
		return result.stdout

	def test_the_rejected_commit_had_no_confirmation_savepoint(self):
		bulk = self.rejected(BULK_MODULE)
		self.assertIn("record_confirmed", bulk)
		self.assertNotIn("DEPOSIT_CONFIRMATION_SAVEPOINT", bulk)
		self.assertIn("DEPOSIT_CONFIRMATION_SAVEPOINT", source_of(BULK_MODULE))

	def test_the_rejected_commit_locked_with_an_api_that_cannot(self):
		attempts = self.rejected(ATTEMPTS_MODULE)
		self.assertIn("get_all(", attempts)
		self.assertIn("for_update=True", attempts)
		current = source_of(ATTEMPTS_MODULE)
		self.assertIn("get_values(", current)
		self.assertNotIn("get_all(", current)

	def test_the_rejected_commit_had_no_write_gate(self):
		controller = self.rejected(
			"hrms/hr/doctype/dpae_deposit_attempt/dpae_deposit_attempt.py"
		)
		self.assertNotIn("_ATTEMPT_WRITE", controller)
		self.assertNotIn("get_doc_before_save", controller)


class RedRunTest(unittest.TestCase):
	"""The new suite, replayed against the base tree, must fail there."""

	def scratch_root(self):
		root = os.environ.get("TMPDIR") or ""
		if not root or not os.path.isdir(root):
			return None
		real = os.path.realpath(root)
		if real == SYSTEM_TEMP or real.startswith(SYSTEM_TEMP + os.sep):
			return None
		return real

	def base_tree(self):
		"""A copy of the base commit's ``hrms`` tree, under ``TMPDIR``."""

		root = self.scratch_root()
		if root is None:
			raise unittest.SkipTest(
				"TMPDIR is unset or is the system temporary directory, where this control must not write"
			)

		sandbox = tempfile.mkdtemp(prefix="dpae-idempotence-red-", dir=root)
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
			"dpae_doctype_harness.py",
			"dpae_bulk_support.py",
			"test_dpae_idempotence.py",
			"test_dpae_attempt_protection.py",
		):
			shutil.copy(os.path.join(TESTS_DIR, filename), os.path.join(base_tests, filename))
		return base_tests, root

	def test_the_new_suites_fail_on_the_base_commit(self):
		base_tests, root = self.base_tree()
		environment = dict(os.environ)
		environment["TMPDIR"] = root
		environment.pop("PYTHONPATH", None)
		for suite in ("test_dpae_idempotence", "test_dpae_attempt_protection"):
			with self.subTest(suite=suite):
				run = subprocess.run(
					[sys.executable, "-m", "unittest", suite],
					cwd=base_tests,
					capture_output=True,
					text=True,
					check=False,
					timeout=300,
					env=environment,
				)
				output = (run.stdout or "") + (run.stderr or "")
				self.assertNotEqual(
					run.returncode, 0, f"{suite} passes on the base commit:\n" + output[-1500:]
				)
				# The failure is the missing DocType, not a broken sandbox: the
				# suite stops where it asks for the metadata this package adds.
				self.assertTrue(
					"dpae_deposit_attempt.json" in output
					or "attempts.py is missing" in output
					or "the socle module is missing" in output,
					output[-1500:],
				)


if __name__ == "__main__":
	unittest.main()
