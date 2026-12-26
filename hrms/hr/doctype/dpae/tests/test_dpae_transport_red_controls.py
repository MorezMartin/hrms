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

import gzip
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
CLIENT_MODULE = "hrms/hr/dpae/client.py"
ERRORS_MODULE = "hrms/hr/dpae/errors.py"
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
			cls._files = {
				path: git_show(path)
				for path in (BULK_MODULE, CONTROLLER_MODULE, CLIENT_MODULE, ERRORS_MODULE)
			}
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

	def test_the_base_batch_resolves_no_adapter_per_establishment(self):
		"""The defect the amended contract names: one global adapter for all rows."""

		base = BaseSource.source(BULK_MODULE)
		for absent in ("transport_for", "for_etablissement", "etablissement_transport_required"):
			with self.subTest(absent=absent):
				self.assertNotIn(absent, base)
		# The registered adapter is taken as is by the sending path there.
		self.assertIn("transport = deposit_transport()", base)

		current = source_of(BULK_MODULE)
		for present in ("def transport_for", "for_etablissement"):
			with self.subTest(present=present):
				self.assertIn(present, current)

	def test_the_base_error_carries_no_headers_and_no_payload(self):
		"""A non-2xx answer loses its headers, and the deposit hands back raw bytes."""

		base_errors = BaseSource.source(ERRORS_MODULE)
		self.assertNotIn("headers", base_errors)
		base_client = BaseSource.source(CLIENT_MODULE)
		self.assertNotIn("error_headers", base_client)
		self.assertIn("DpaeHttpError(exc.code, error_body, url)", base_client)
		base_bulk = BaseSource.source(BULK_MODULE)
		self.assertNotIn("self.payload", base_bulk)
		self.assertNotIn("payload=answer.payload", base_bulk)

		current_errors = source_of(ERRORS_MODULE)
		for present in ("self.headers", "def payload"):
			with self.subTest(present=present):
				self.assertIn(present, current_errors)
		current_client = source_of(CLIENT_MODULE)
		self.assertIn("error_headers", current_client)
		self.assertIn("error_content", current_client)
		current_bulk = source_of(BULK_MODULE)
		self.assertIn("payload", current_bulk)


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


class PreviousDeliveryValidator:
	"""The loopback contract, read from whatever body field the answer carries.

	The rejected delivery's ``DepositResponse`` has no ``payload``: this
	validator falls back to ``body`` so the old code can run to its end, which
	is where its two defects are measured. It answers the old module's own
	``DepositVerdict``, because that module checks the class identity.
	"""

	def __init__(self, bulk):
		self.bulk = bulk
		self.seen = []

	def __call__(self, response, doc):
		self.seen.append(response)
		if response.status_code != 200:
			return self.bulk.DepositVerdict(accepted=False)
		body = getattr(response, "payload", None) or getattr(response, "body", b"")
		if f'reference="{transport_suite.REFERENCE}"'.encode() not in body:
			return self.bulk.DepositVerdict(accepted=False)
		return self.bulk.DepositVerdict(accepted=True, reference=transport_suite.REFERENCE)


class PreviousDeliveryRedTest(unittest.TestCase):
	"""The rejected delivery, replayed: a mixed batch crossed the accounts.

	``ec0e425`` — the commit the amended contract rejects — is read from the same
	local object store, loaded under the same ``frappe`` double and given the
	same two loopback servers as the delivered suite. It resolves the adapter
	once, for the whole batch, so establishment B's flow leaves on
	establishment A's account and A's endpoint: two deposits on A, none on B.
	The delivered package answers one deposit per server (see
	:class:`~test_dpae_transport.EtablissementRoutingTest`); that difference is
	what the fix is.

	A history without that commit skips the control instead of pretending.
	"""

	DELIVERY = "ec0e425a275188f8a4417a786c630f113468147c"

	def setUp(self):
		harness.reset()
		self.store = STORE
		self.servers = []
		self.old = self.load_previous()

	def tearDown(self):
		for server in self.servers:
			server.stop()
		BULK.clear_deposit_transport()
		BULK.clear_deposit_validator()
		TRANSPORT.deactivate()
		harness.reset()

	def source(self, path):
		result = git_show(path, self.DELIVERY)
		if result.returncode != 0:
			raise unittest.SkipTest(f"cannot read {path} at {self.DELIVERY}: {result.stderr.strip()}")
		return result.stdout

	def load_previous(self):
		"""Both modules of the rejected delivery, executed like the current ones."""

		import importlib.util

		bulk = types.ModuleType("dpae_bulk_previous_delivery")
		bulk.__file__ = os.path.join(REPO_ROOT, BULK_MODULE)
		exec(compile(self.source(BULK_MODULE), bulk.__file__, "exec"), bulk.__dict__)

		previous = sys.modules.get("hrms.hr.doctype.dpae.bulk")
		sys.modules["hrms.hr.doctype.dpae.bulk"] = bulk
		self.addCleanup(sys.modules.__setitem__, "hrms.hr.doctype.dpae.bulk", previous)

		transport = types.ModuleType("dpae_transport_previous_delivery")
		transport.__file__ = os.path.join(REPO_ROOT, TRANSPORT_MODULE)
		exec(compile(self.source(TRANSPORT_MODULE), transport.__file__, "exec"), transport.__dict__)
		return types.SimpleNamespace(bulk=bulk, transport=transport)

	def start(self, *, token):
		server = transport_suite.Loopback(token=token)
		self.servers.append(server)
		return server

	def loader(self, server):
		def load(etablissement):
			config = STORE.controller.load_config_from_etablissement(etablissement)
			config.auth_url = server.base + transport_suite.AUTH_PATH
			config.deposit_url = server.base
			config.timeout = transport_suite.TIMEOUT
			return config

		return load

	def declaration(self, establishment, detail):
		doc = STORE.controller.create_from_timesheet_detail(detail)
		for key, value in harness.COMPLETE_DECLARATION.items():
			setattr(doc, key, value)
		doc.etablissement = establishment.name
		doc.siret = establishment.siret
		doc.status = "Validé"
		doc.save()
		return doc

	def other_etablissement(self):
		return harness.insert_etablissement(
			self.store, siret="99988877766655", motdepasse="autre-mot-de-passe-fictif", nom="FICTIF-B"
		)

	def test_the_rejected_delivery_sent_one_establishment_with_another_account(self):
		other = self.other_etablissement()
		server_a = self.start(token="JETON-FICTIF-A")
		server_b = self.start(token="JETON-FICTIF-B")
		self.old.transport.activate(harness.ETABLISSEMENT, config_loader=self.loader(server_a))
		validator = PreviousDeliveryValidator(self.old.bulk)
		self.old.bulk.set_deposit_validator(validator)

		doc_a = self.declaration(self.store.get_doc(harness.ETABLISSEMENT_DOCTYPE, harness.ETABLISSEMENT), harness.DETAIL)
		doc_b = self.declaration(other, harness.OTHER_DETAIL)
		results = self.old.bulk.deposit_dpae_batch([doc_a.name, doc_b.name])["results"]

		# Defect 1, measured: B's flow was accepted on A's account.
		self.assertEqual([row["outcome"] for row in results], ["deposited", "deposited"])
		self.assertEqual(len(server_a.deposits), 2)
		self.assertEqual(server_b.requests, [])
		self.assertEqual(
			server_a.deposits[1]["headers"].get("authorization"),
			f"{transport_suite.CONSTANTS.AUTH_HEADER_PREFIX} jeton=JETON-FICTIF-A",
		)
		self.assertEqual(
			gzip.decompress(server_a.deposits[1]["body"]),
			doc_b.build_test_xml().encode(transport_suite.CONSTANTS.XML_ENCODING),
		)

		# Defect 2, measured: the answer object there carries no payload, so a
		# validator is handed the raw bytes whatever the encoding was, and the
		# headers of a non-2xx answer were dropped by the transport itself.
		self.assertEqual(len(validator.seen), 2)
		self.assertFalse(hasattr(validator.seen[0], "payload"))
		self.assertTrue(hasattr(validator.seen[0], "body"))
		self.assertNotIn("payload", self.old.transport.DepositResponse.__slots__)


class UnscopedFallbackRedTest(unittest.TestCase):
	"""The rejected fallback, replayed: an unscoped adapter took the whole batch.

	``f9cfe20`` — the commit the amended contract rejects — ended
	``transport_for`` with ``return installed``: an adapter that names no
	establishment was handed every flow, whatever establishment the declaration
	belonged to. The probe holds a declaration of a **second** establishment and
	an adapter that declares nothing, on both modules: the old one hands it B's
	flow, the delivered one answers ``transport_required`` without a flow.

	No socket is opened here either: the adapter is a recorder, which is enough
	to prove whose flow it was *given*.
	"""

	DELIVERY = "f9cfe2055ebe26464b7f002bc230b543ae34cc2f"
	RAW_BODY = b"<Retour><idFlux>FLUX-FICTIF-0001</idFlux><statut>accepte</statut></Retour>"

	class Unscoped:
		"""An adapter with neither ``etablissement`` nor ``for_etablissement``."""

		def __init__(self, module):
			self.module = module
			self.flows = []

		def deposit(self, flow):
			self.flows.append(flow)
			return self.module.DepositResponse(200, {}, UnscopedFallbackRedTest.RAW_BODY)

	class Validator:
		def __init__(self, module):
			self.module = module
			self.seen = []

		def __call__(self, response, doc):
			self.seen.append((response, doc))
			return self.module.DepositVerdict(accepted=True, reference="RETOUR-FICTIF-0001")

	def setUp(self):
		harness.reset()
		self.store = STORE
		self.old = self.load_previous()

	def tearDown(self):
		BULK.clear_deposit_transport()
		BULK.clear_deposit_validator()
		harness.reset()

	def previous_source(self):
		result = git_show(BULK_MODULE, self.DELIVERY)
		if result.returncode != 0:
			raise unittest.SkipTest(f"cannot read {BULK_MODULE} at {self.DELIVERY}: {result.stderr.strip()}")
		return result.stdout

	def load_previous(self):
		"""The rejected delivery's ``bulk``, executed like the current one."""

		bulk = types.ModuleType("dpae_bulk_previous_fallback")
		bulk.__file__ = os.path.join(REPO_ROOT, BULK_MODULE)
		exec(compile(self.previous_source(), bulk.__file__, "exec"), bulk.__dict__)
		return bulk

	def other_etablissement(self):
		return harness.insert_etablissement(
			self.store, siret="99988877766655", motdepasse="autre-mot-de-passe-fictif", nom="FICTIF-B"
		)

	def declaration(self, establishment):
		"""A complete declaration of ``establishment``: the one whose flow matters."""

		doc = STORE.controller.create_from_timesheet_detail(harness.OTHER_DETAIL)
		for key, value in harness.COMPLETE_DECLARATION.items():
			setattr(doc, key, value)
		doc.etablissement = establishment.name
		doc.siret = establishment.siret
		doc.status = "Validé"
		doc.save()
		return doc

	def test_the_rejected_transport_for_hands_a_foreign_flow_to_an_unscoped_adapter(self):
		# The defect itself, in the source that shipped it: the fallback line.
		self.assertIn("\n\treturn installed\n", self.previous_source())
		self.assertNotIn("\n\treturn installed\n", source_of(BULK_MODULE))

		other = self.other_etablissement()
		doc_b = self.declaration(other)
		unscoped = self.Unscoped(self.old)
		validator = self.Validator(self.old)
		self.old.set_deposit_transport(unscoped)
		self.old.set_deposit_validator(validator)

		# Replayed: no metadata on the adapter, and B's flow is still handed to it.
		self.assertIs(
			self.old.transport_for(types.SimpleNamespace(etablissement=other.name)), unscoped
		)
		old_result = self.old.deposit_dpae_batch([doc_b.name])["results"][0]
		self.assertEqual(old_result["outcome"], "deposited")
		self.assertEqual(len(unscoped.flows), 1)
		handed = unscoped.flows[0]
		handed = handed.encode() if isinstance(handed, str) else handed
		# It is B's document that was handed to an adapter naming no account.
		self.assertIn(b"99988877766655", handed)
		self.assertNotIn(b"12345678901234", handed)

		# Delivered: the same adapter names nothing, so it is never asked.
		harness.reset()
		other = self.other_etablissement()
		doc_b = self.declaration(other)
		unscoped = self.Unscoped(BULK)
		validator = self.Validator(BULK)
		BULK.set_deposit_transport(unscoped)
		BULK.set_deposit_validator(validator)

		self.assertIsNone(BULK.transport_for(types.SimpleNamespace(etablissement=other.name)))
		result = BULK.deposit_dpae_batch([doc_b.name])["results"][0]
		self.assertEqual(result["outcome"], "transport_required")
		self.assertEqual(unscoped.flows, [])
		self.assertEqual(validator.seen, [])


if __name__ == "__main__":
	unittest.main()
