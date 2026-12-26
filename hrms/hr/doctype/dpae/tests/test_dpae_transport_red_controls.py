# License: GNU General Public License v3. See license.txt

"""Red controls: the base commit cannot satisfy the transport tests.

Every static control reads ``4df79a69827171d21f489fedacca70a7e8bf62e3`` — the
``pkg/dpae-idempotence`` commit this package is built on — from the local object
store with ``git show``: no network call, no ``git ls-remote``, no clone. What is
absent there:

* no ``transport.py``: the batch can install an adapter
  (:func:`~hrms.hr.doctype.dpae.bulk.set_deposit_transport` exists) but no
  delivered module builds one for an establishment, so nothing sends;
* no reference to :class:`hrms.hr.dpae.client.DpaeClient`, to an
  ``Etablissement`` account or to a URSSAF host in the base diff — the
  advertising of an adapter is the whole of this package;
* the base has no HTTP proof either: the loopback suite this package delivers
  does not exist there, so the exchange it asserts has nothing to pass on.

The behavioural control replays the base ``bulk.py`` under the same ``frappe``
double as the suite, with the same loopback server running: it answers
``transport_required`` and the server records **zero** request, while the same
scenario with the delivered package produces the authentication and the deposit.
That is the gap the new tests close.

The last control copies the base ``hrms`` tree into a sandbox under the
repository (``git archive`` + ``tar``, both local) and replays
``test_dpae_transport`` against it: the suite fails where it loads the adapter,
which is exactly what "no adapter" means. The sandbox is removed on cleanup; it
is written inside the workspace the contract allows, never in the system
temporary directory.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import dpae_bulk_support as support
import dpae_doctype_harness as harness
import test_dpae_transport as transport_suite

STORE = support.STORE
BULK = support.BULK
TRANSPORT = transport_suite.TRANSPORT

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(
	os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(TESTS_DIR))))
)

BASE_COMMIT = "4df79a69827171d21f489fedacca70a7e8bf62e3"

TRANSPORT_MODULE = "hrms/hr/doctype/dpae/transport.py"
BULK_MODULE = "hrms/hr/doctype/dpae/bulk.py"
CONTROLLER_MODULE = "hrms/hr/doctype/dpae/dpae.py"
TRANSPORT_SUITE = "hrms/hr/doctype/dpae/tests/test_dpae_transport.py"

#: The sandbox of the replayed suite: inside the repository, which the contract
#: allows, and never the system temporary directory.
SANDBOX_NAME = ".transport-red-control"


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


def remove_sandbox(root):
	"""Remove the replay sandbox, proving that it is gone.

	``shutil.rmtree(..., ignore_errors=True)`` hides a refusal: on this
	workspace's FUSE layer a held handle makes the call answer nothing and
	leaves the copy in the tree, which is how the delivery ends up dirty. One
	writable retry, then the answer is the caller's — the suite must not report
	a clean tree it did not obtain.
	"""

	for _ in range(2):
		shutil.rmtree(root, ignore_errors=True)
		if not os.path.exists(root):
			return True
		for current, directories, filenames in os.walk(root):
			for name in directories + filenames:
				try:
					os.chmod(os.path.join(current, name), 0o700)
				except OSError:
					pass
	return not os.path.exists(root)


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
	"""Nothing of the adapter exists at the base commit."""

	def test_the_transport_module_does_not_exist_at_the_base_commit(self):
		result = git_show(TRANSPORT_MODULE)
		self.assertNotEqual(result.returncode, 0)
		self.assertIn("exists on disk", result.stderr)
		self.assertTrue(os.path.exists(os.path.join(REPO_ROOT, TRANSPORT_MODULE)))

	def test_the_loopback_suite_does_not_exist_at_the_base_commit(self):
		result = git_show(TRANSPORT_SUITE)
		self.assertNotEqual(result.returncode, 0)
		self.assertTrue(os.path.exists(os.path.join(REPO_ROOT, TRANSPORT_SUITE)))

	def test_the_base_carries_no_urssaf_adapter(self):
		for path in (BULK_MODULE, CONTROLLER_MODULE):
			base = BaseSource.source(path)
			for token in ("DpaeClient", "UrssafDepositTransport", "authentifier_dpae", "dpae_urssaf"):
				with self.subTest(path=path, token=token):
					self.assertNotIn(token, base)

		current = source_of(TRANSPORT_MODULE)
		for token in ("DpaeClient", "load_config_from_etablissement", "read_test_indicator"):
			with self.subTest(token=token):
				self.assertIn(token, current)

	def test_the_base_batch_has_no_way_to_send_by_itself(self):
		"""The registry exists there — and stays empty, with no module to fill it."""

		base = BaseSource.source(BULK_MODULE)
		self.assertIn("set_deposit_transport", base)
		self.assertIsNone(BULK.deposit_transport())


class BaseBehaviourTest(unittest.TestCase):
	"""Replayed at the base: no adapter, no exchange, ``transport_required``."""

	def setUp(self):
		harness.reset()
		self.store = STORE
		self.base = self.load_base_bulk()
		self.server = None

	def tearDown(self):
		if self.server is not None:
			self.server.stop()
		BULK.clear_deposit_transport()
		BULK.clear_deposit_validator()
		TRANSPORT.deactivate()
		harness.reset()

	def load_base_bulk(self):
		"""Execute the base ``bulk.py`` under the same ``frappe`` double."""

		module = types.ModuleType("dpae_bulk_transport_base")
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

	def start(self):
		self.server = transport_suite.Loopback()
		return self.server

	def test_the_base_sends_nothing_and_answers_transport_required(self):
		doc = self.declaration()
		server = self.start()
		result = self.base.deposit_dpae_batch([doc.name])["results"][0]
		self.assertEqual(result["outcome"], "transport_required")
		self.assertEqual(server.requests, [])
		self.assertEqual(self.store.tables.get(harness.ATTEMPT_DOCTYPE, {}), {})
		self.assertEqual(self.store.tables[harness.DPAE_DOCTYPE][doc.name]["status"], "Validé")

	def test_the_same_scenario_reaches_the_loopback_with_this_package(self):
		"""The control of the control: the delivered package does send."""

		doc = self.declaration()
		server = self.start()

		def loader(etablissement):
			# The production loader, unchanged: roles and ``get_password``
			# included. Only the two bases and the timeout point at the
			# loopback server, because no test may reach an external host.
			config = STORE.controller.load_config_from_etablissement(etablissement)
			config.auth_url = server.base + transport_suite.AUTH_PATH
			config.deposit_url = server.base
			config.timeout = transport_suite.TIMEOUT
			return config

		TRANSPORT.activate(harness.ETABLISSEMENT, config_loader=loader)
		BULK.set_deposit_validator(transport_suite.LoopbackValidator())
		result = BULK.deposit_dpae_batch([doc.name])["results"][0]
		self.assertEqual(result["outcome"], "deposited")
		self.assertEqual(len(server.deposits), 1)
		self.assertEqual(
			[entry["path"] for entry in server.requests],
			[transport_suite.AUTH_PATH, transport_suite.DEPOSIT_PATH],
		)


class RedRunTest(unittest.TestCase):
	"""The new suite, replayed against the base tree, must fail there."""

	def sandbox_removed(self, root):
		"""The replay leaves no copy behind: a dirty delivery is not a delivery."""

		if not remove_sandbox(root):
			self.fail(f"the replay sandbox survived its cleanup: {root}")

	def sandbox(self):
		root = os.path.join(REPO_ROOT, SANDBOX_NAME)
		remove_sandbox(root)
		os.makedirs(root, exist_ok=True)
		self.addCleanup(self.sandbox_removed, root)

		archive = subprocess.run(
			["git", "-C", REPO_ROOT, "archive", BASE_COMMIT, "hrms"],
			capture_output=True,
			check=False,
			timeout=180,
		)
		self.assertEqual(archive.returncode, 0, archive.stderr[:400])

		extract = subprocess.run(
			["tar", "-x", "-C", root],
			input=archive.stdout,
			capture_output=True,
			check=False,
			timeout=180,
		)
		self.assertEqual(extract.returncode, 0, extract.stderr[:400])

		base_tests = os.path.join(root, "hrms", "hr", "doctype", "dpae", "tests")
		self.assertTrue(os.path.isdir(base_tests), base_tests)
		for filename in (
			"dpae_doctype_harness.py",
			"dpae_bulk_support.py",
			"frappe_filter_syntax.py",
			"frappe_source.py",
			"test_dpae_transport.py",
		):
			shutil.copy(os.path.join(TESTS_DIR, filename), os.path.join(base_tests, filename))
		return base_tests, root

	def test_the_transport_suite_fails_on_the_base_commit(self):
		base_tests, root = self.sandbox()
		# The base tree is the ``hrms`` the suite must import: the replay has to
		# read the base socle, not the delivered one, or it would prove nothing.
		environment = dict(os.environ)
		environment["PYTHONPATH"] = root
		run = subprocess.run(
			[sys.executable, "-m", "unittest", "test_dpae_transport"],
			cwd=base_tests,
			capture_output=True,
			text=True,
			check=False,
			timeout=300,
			env=environment,
		)
		output = (run.stdout or "") + (run.stderr or "")
		self.assertNotEqual(run.returncode, 0, "the transport suite passes on the base commit:\n" + output[-1500:])
		# The failure is the missing adapter, not a broken sandbox.
		self.assertIn("the transport module is missing", output, output[-1500:])


if __name__ == "__main__":
	unittest.main()
