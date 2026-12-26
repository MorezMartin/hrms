# License: GNU General Public License v3. See license.txt

"""The URSSAF transport, proven against a loopback HTTP server and the real client.

``bench`` is not installed on this forge, so this suite replays the offline
DocType harness (:mod:`dpae_doctype_harness`) and aims the **real**
:class:`hrms.hr.dpae.client.DpaeClient` at a local HTTP server: no mock of the
client, no patched HTTP layer, no external host. From the repository root:

    python3 -m unittest discover -s hrms/hr/doctype/dpae/tests -p 'test_*.py'

What the server is, and what it is not: it records what actually arrived — the
method, the path, every header and the body — and answers with the suite's own
fictive markers. Those bodies are **not** a URSSAF acknowledgement schema; the
contract forbids inventing one. The response validator injected here
(:class:`LoopbackValidator`) therefore reads the marker of *this* server and
nothing else, and it lives in the test suite: the production validator stays
absent by default, so ``deposit_dpae_batch`` still answers
``validation_required`` on a bench where only the transport is installed.

``socket.getaddrinfo`` is wrapped for the whole suite and refuses any host but
the loopback addresses: a regression that aimed the client at an external name
would fail here instead of dialling out. The fixtures are the harness ones —
fictive SIRET, fictive identity, fictive password, fictive NIR — and the token
is the local server's own.

Covered, criterion by criterion: the authentication and deposit requests (method,
path, content types, ``Authorization``, ``Content-Encoding: gzip``,
``Accept-Encoding: gzip``, gzipped body, ``Test.Indicator=1``), an accepted
answer, a refused answer, a timeout, a SQL failure after the acceptance, a
second run, a held lock, the real mode refused before the socket, the explicit
server-side activation, and the absence of any secret in the answer, in the
request headers and in the attempt row.
"""

from __future__ import annotations

import gzip
import http.server
import importlib
import importlib.util
import json
import logging
import os
import socket
import sys
import threading
import time
import unittest
import xml.etree.ElementTree as ET
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import dpae_bulk_support as support
import dpae_doctype_harness as harness

STORE = support.STORE
BULK = support.BULK
CONTROLLER = STORE.controller
ATTEMPTS = STORE.attempts

XML_BUILDER = importlib.import_module("hrms.hr.dpae.xml_builder")
CONSTANTS = importlib.import_module("hrms.hr.dpae.constants")

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
TRANSPORT_PATH = os.path.join(os.path.dirname(TESTS_DIR), "transport.py")
TRANSPORT_MODULE = "dpae_transport_under_test"

#: The transport module imports ``bulk`` by its dotted name: bind it to the
#: module the harness already loaded, so the adapter and the batch share one
#: ``DepositResponse`` class, one ``frappe`` double and one set of tables.
sys.modules["hrms.hr.doctype.dpae.bulk"] = BULK


def _load_transport():
	if not os.path.exists(TRANSPORT_PATH):
		raise ImportError(f"the transport module is missing: {TRANSPORT_PATH}")

	spec = importlib.util.spec_from_file_location(TRANSPORT_MODULE, TRANSPORT_PATH)
	module = importlib.util.module_from_spec(spec)
	sys.modules[TRANSPORT_MODULE] = module
	spec.loader.exec_module(module)
	return module


TRANSPORT = _load_transport()

#: Paths of the two services, as the guide NAT/5492 / the Swagger name them. The
#: host is the local server; nothing else about them is fictive.
AUTH_PATH = "/authentifier_dpae"
DEPOSIT_PATH = CONSTANTS.DEPOSIT_PATH

#: The token the local authentication service hands back, and the fictive
#: acknowledgement markers the local deposit service answers.
TOKEN = "JETON-FICTIF-0001"
AUTH_BODY = f"<identifiants><jeton>{TOKEN}</jeton></identifiants>".encode(CONSTANTS.XML_ENCODING)
REFERENCE = "RETOUR-FICTIF-0001"
ACCEPTED_BODY = f'<retour-de-test statut="accepte" reference="{REFERENCE}"/>'.encode()
REFUSED_BODY = b'<retour-de-test statut="refuse" motif="fictif"/>'

#: The default request timeout of the suite. The timeout test lowers it; every
#: other scenario answers immediately.
TIMEOUT = 5.0

LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def loopback_only(real):
	"""``getaddrinfo`` that refuses every host but the loopback addresses."""

	def resolve(host, *args, **kwargs):
		if host not in LOOPBACK_HOSTS:
			raise AssertionError(f"the suite tried to reach an external host: {host!r}")
		return real(host, *args, **kwargs)

	return resolve


class Loopback:
	"""A local HTTP server standing in for both DPAE services, and recording them.

	One handler, two routes: the authentication path answers the fictive token,
	the deposit path answers ``deposit_status`` with ``deposit_body`` after
	``delay`` seconds (a timeout is a service that does not answer in time).
	Every request is kept as ``{"method", "path", "headers", "body"}`` so the
	suite asserts on the bytes the real client sent, not on the client's source.
	"""

	def __init__(self, *, deposit_status=200, deposit_body=ACCEPTED_BODY, delay=0.0):
		self.deposit_status = deposit_status
		self.deposit_body = deposit_body
		self.delay = delay
		self.requests = []
		self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
		self._server.daemon_threads = True
		# A peer that gave up waiting is the point of the timeout scenario, not a
		# server error worth a traceback on the suite's output.
		self._server.handle_error = lambda request, address: None
		self.base = f"http://127.0.0.1:{self._server.server_address[1]}"
		self._thread = threading.Thread(
			target=lambda: self._server.serve_forever(poll_interval=0.01), daemon=True
		)
		self._thread.start()

	def _record(self, handler, body):
		entry = {
			"method": handler.command,
			"path": handler.path,
			"headers": {key.lower(): value for key, value in handler.headers.items()},
			"body": body,
		}
		self.requests.append(entry)
		return entry

	def _answer(self, handler, status, body):
		try:
			handler.send_response(status)
			handler.send_header("Content-Type", "application/xml")
			handler.send_header("Content-Length", str(len(body)))
			handler.end_headers()
			if body:
				handler.wfile.write(body)
		except (BrokenPipeError, ConnectionResetError):
			pass

	def _handler(self):
		loopback = self

		class Handler(http.server.BaseHTTPRequestHandler):
			protocol_version = "HTTP/1.1"

			def log_message(self, *args):
				pass

			def do_GET(self):
				loopback._record(self, b"")
				loopback._answer(self, 404, b"chemin inconnu")

			def do_POST(self):
				length = int(self.headers.get("Content-Length") or 0)
				body = self.rfile.read(length) if length else b""
				entry = loopback._record(self, body)
				if entry["path"] == AUTH_PATH:
					loopback._answer(self, 200, AUTH_BODY)
				elif entry["path"] == DEPOSIT_PATH:
					if loopback.delay:
						time.sleep(loopback.delay)
					loopback._answer(self, loopback.deposit_status, loopback.deposit_body)
				else:
					loopback._answer(self, 404, b"chemin inconnu")

		return Handler

	# -- what arrived ---------------------------------------------------------
	@property
	def auths(self):
		return [entry for entry in self.requests if entry["path"] == AUTH_PATH]

	@property
	def deposits(self):
		return [entry for entry in self.requests if entry["path"] == DEPOSIT_PATH]

	def stop(self):
		try:
			self._server.shutdown()
		finally:
			self._server.server_close()


class LoopbackValidator:
	"""The suite's own response contract for :class:`Loopback`.

	Test-only, on purpose: it reads the marker of the local server, so it is not
	the URSSAF acknowledgement schema — the contract forbids inventing one, and
	the production validator therefore stays absent from the delivered modules.
	It answers a :class:`~hrms.hr.doctype.dpae.bulk.DepositVerdict` and never
	writes anything itself.
	"""

	def __init__(self):
		self.seen = []

	def __call__(self, response, doc):
		self.seen.append((response, doc))
		if response.status_code != 200:
			return BULK.DepositVerdict(accepted=False)
		if f'reference="{REFERENCE}"'.encode() not in response.body:
			return BULK.DepositVerdict(accepted=False)
		return BULK.DepositVerdict(accepted=True, reference=REFERENCE)


class TransportTestCase(unittest.TestCase):
	"""Fictive fixtures, one frappe double, a loopback server per scenario."""

	def setUp(self):
		harness.reset()
		self.store = STORE
		self.bulk = BULK
		self.controller = CONTROLLER
		self.attempts = ATTEMPTS
		self.validator = LoopbackValidator()
		self._getaddrinfo = socket.getaddrinfo
		socket.getaddrinfo = loopback_only(self._getaddrinfo)
		self.servers = []

	def tearDown(self):
		socket.getaddrinfo = self._getaddrinfo
		for server in self.servers:
			server.stop()
		TRANSPORT.deactivate()
		self.bulk.clear_deposit_validator()
		harness.reset()

	# -- plumbing -------------------------------------------------------------
	def start(self, **options) -> Loopback:
		server = Loopback(**options)
		self.servers.append(server)
		return server

	def loader(self, server, timeout=TIMEOUT):
		"""The establishment's own configuration, aimed at the local server.

		The production loader runs unchanged — roles, ``get_password``, the five
		validated fields — and only the two bases and the timeout of the returned
		``DpaeConfig`` are pointed at ``127.0.0.1``. The client below it is the
		real one.
		"""

		def load(etablissement):
			config = self.controller.load_config_from_etablissement(etablissement)
			config.auth_url = server.base + AUTH_PATH
			config.deposit_url = server.base
			config.timeout = timeout
			return config

		return load

	def arm(self, *, establishment=harness.ETABLISSEMENT, timeout=TIMEOUT, **options):
		"""Install the real transport for ``establishment`` and the test validator."""

		server = self.start(**options)
		transport = TRANSPORT.activate(establishment, config_loader=self.loader(server, timeout))
		self.bulk.set_deposit_validator(self.validator)
		return server, transport

	def valid(self, detail=harness.DETAIL):
		"""A complete declaration HR validated: the only status a deposit takes."""

		doc = self.controller.create_from_timesheet_detail(detail)
		for key, value in harness.COMPLETE_DECLARATION.items():
			setattr(doc, key, value)
		doc.status = "Validé"
		doc.save()
		return doc

	def deposit(self, name):
		return self.bulk.deposit_dpae_batch([name])["results"][0]

	def declaration_status(self, name):
		return self.store.tables[harness.DPAE_DOCTYPE][name]["status"]

	def line(self, name=harness.DETAIL):
		return self.store.tables["Timesheet Detail"][name]

	def rows(self):
		return self.store.tables.get(harness.ATTEMPT_DOCTYPE, {})

	def state(self):
		rows = self.rows()
		self.assertEqual(len(rows), 1, rows)
		return next(iter(rows.values()))["state"]

	def reference(self):
		rows = self.rows()
		self.assertEqual(len(rows), 1, rows)
		return next(iter(rows.values()))["transport_reference"]


class ActivationTest(TransportTestCase):
	"""The registry is empty until server-side code installs the adapter."""

	def test_import_installs_nothing(self):
		self.assertIsNone(self.bulk.deposit_transport())
		self.assertIsNone(self.bulk.deposit_validator())

	def test_an_imported_transport_sends_nothing_without_activation(self):
		server = self.start()
		doc = self.valid()
		result = self.deposit(doc.name)
		self.assertEqual(result["outcome"], "transport_required")
		self.assertEqual(result["reason"], self.bulk.REASONS["transport_required"])
		self.assertEqual(server.requests, [])
		self.assertEqual(self.rows(), {})
		self.assertEqual(self.declaration_status(doc.name), "Validé")

	def test_activation_and_deactivation_are_explicit_server_calls(self):
		server, transport = self.arm()
		self.assertIs(self.bulk.deposit_transport(), transport)
		self.assertEqual(transport.etablissement, harness.ETABLISSEMENT)
		TRANSPORT.deactivate()
		self.assertIsNone(self.bulk.deposit_transport())
		self.assertEqual(server.requests, [])

	def test_an_establishment_is_required(self):
		for value in ("", "   ", None, 42):
			with self.subTest(value=value):
				with self.assertRaises(Exception):
					TRANSPORT.UrssafDepositTransport(value)

	def test_no_endpoint_of_this_module_is_whitelisted(self):
		"""Nothing here can be reached from a request: no ``@frappe.whitelist``."""

		with open(TRANSPORT_PATH, encoding="utf-8") as handle:
			source = handle.read()
		self.assertNotIn("@frappe.whitelist", source)
		for name in ("activate", "deactivate", "deposit"):
			with self.subTest(name=name):
				self.assertFalse(getattr(getattr(TRANSPORT, name, None), "whitelisted", False))

	def test_the_browser_facing_endpoint_still_takes_names_only(self):
		import inspect

		parameters = list(inspect.signature(self.bulk.deposit_dpae_batch).parameters)
		self.assertEqual(parameters, ["names"])


class WireTest(TransportTestCase):
	"""What the real client actually put on the wire, read from the server."""

	def test_the_authentication_is_one_xml_post_to_its_documented_path(self):
		server, _ = self.arm()
		self.assertEqual(self.deposit(self.valid().name)["outcome"], "deposited")
		self.assertEqual(len(server.auths), 1)
		auth = server.auths[0]
		self.assertEqual(auth["method"], "POST")
		self.assertEqual(auth["path"], AUTH_PATH)
		self.assertEqual(auth["headers"].get("content-type"), CONSTANTS.AUTH_CONTENT_TYPE)
		self.assertNotIn("content-encoding", auth["headers"])
		self.assertNotIn("authorization", auth["headers"])
		# The five documented fields, validated by the configuration, and no flow:
		# the authentication body is not a deposit.
		self.assertIn(b"<siret>12345678901234</siret>", auth["body"])
		self.assertIn(harness.FICTIVE_PASSWORD.encode(), auth["body"])
		self.assertNotIn(b"FR_DUE_Upload", auth["body"])

	def test_the_deposit_is_one_post_on_the_deposer_dsn_path(self):
		server, _ = self.arm()
		self.deposit(self.valid().name)
		self.assertEqual(len(server.deposits), 1)
		deposit = server.deposits[0]
		self.assertEqual(deposit["method"], "POST")
		self.assertEqual(deposit["path"], "/deposer-dsn/1.0/")

	def test_the_deposit_carries_the_token_of_the_authentication(self):
		server, _ = self.arm()
		self.deposit(self.valid().name)
		authorization = server.deposits[0]["headers"].get("authorization")
		self.assertEqual(authorization, f"{CONSTANTS.AUTH_HEADER_PREFIX} jeton={TOKEN}")

	def test_the_deposit_states_gzip_on_the_body_and_on_the_answer(self):
		server, _ = self.arm()
		self.deposit(self.valid().name)
		headers = server.deposits[0]["headers"]
		self.assertEqual(headers.get("content-type"), CONSTANTS.DEPOSIT_CONTENT_TYPE)
		self.assertEqual(headers.get("content-encoding"), "gzip")
		self.assertEqual(headers.get("accept-encoding"), CONSTANTS.ACCEPT_ENCODING)
		self.assertEqual(server.auths[0]["headers"].get("accept-encoding"), CONSTANTS.ACCEPT_ENCODING)

	def test_the_deposit_body_is_the_gzipped_test_flow(self):
		doc = self.valid()
		server, _ = self.arm()
		self.deposit(doc.name)

		raw = gzip.decompress(server.deposits[0]["body"])
		self.assertEqual(raw, doc.build_test_xml().encode(CONSTANTS.XML_ENCODING))

		root = ET.fromstring(raw)
		self.assertEqual(root.tag.rsplit("}", 1)[-1], CONSTANTS.ROOT_ELEMENT)
		indicators = [
			element.text
			for element in root
			if element.tag.rsplit("}", 1)[-1] == CONSTANTS.TEST_INDICATOR_TAG
		]
		self.assertEqual(indicators, [CONSTANTS.TEST_INDICATOR])

	def test_no_other_request_was_made(self):
		"""Two calls, two requests: no consultation, no retry, no probe."""

		server, _ = self.arm()
		self.deposit(self.valid().name)
		self.assertEqual([entry["path"] for entry in server.requests], [AUTH_PATH, DEPOSIT_PATH])
		for entry in server.requests:
			with self.subTest(path=entry["path"]):
				self.assertEqual(entry["headers"].get("host"), server.base.split("//", 1)[1])


class ModeTest(TransportTestCase):
	"""Real mode, unreadable mode and real-deposit configuration: refused locally."""

	def real_flow(self, doc):
		return XML_BUILDER.build_dpae_xml(
			doc.dpae_dues(), CONSTANTS.MODE_REAL, declared_on=doc.declared_date()
		)

	def test_a_real_flow_is_refused_before_the_socket(self):
		doc = self.valid()
		server, transport = self.arm()
		with self.assertRaises(self.bulk.TransportRefusedBeforeSend):
			transport.deposit(self.real_flow(doc))
		self.assertEqual(server.requests, [])

	def test_a_flow_whose_mode_cannot_be_proven_is_refused(self):
		_, transport = self.arm()
		server = self.servers[0]
		for payload in (
			b"<FR_DUE_Upload></FR_DUE_Upload>",
			b"<autre><FR_DUE_Upload.Test.Indicator>1</FR_DUE_Upload.Test.Indicator></autre>",
			b"pas un document",
			b"",
			None,
		):
			with self.subTest(payload=payload):
				with self.assertRaises(self.bulk.TransportRefusedBeforeSend):
					transport.deposit(payload)
		self.assertEqual(server.requests, [])

	def test_a_configuration_that_allows_a_real_deposit_is_refused(self):
		doc = self.valid()
		server, transport = self.arm()

		def real_loader(etablissement):
			config = self.loader(server)(etablissement)
			config.allow_real_deposit = True
			return config

		transport._config_loader = real_loader
		with self.assertRaises(self.bulk.TransportRefusedBeforeSend):
			transport.deposit(doc.build_test_xml())
		self.assertEqual(server.requests, [])

	def test_the_package_never_enables_the_real_deposit(self):
		with open(TRANSPORT_PATH, encoding="utf-8") as handle:
			source = handle.read()
		self.assertNotIn("allow_real_deposit = True", source)
		self.assertNotIn("allow_real_deposit=True", source)
		# The only mention is the refusal.
		self.assertIn("config.allow_real_deposit", source)

	def test_a_failed_authentication_is_a_refusal_before_send(self):
		"""The deposit is a separate request: no token, no flow was submitted."""

		doc = self.valid()
		server, transport = self.arm()
		with mock.patch.object(
			TRANSPORT.DpaeClient, "authenticate", side_effect=RuntimeError("jeton absent")
		):
			with self.assertRaises(self.bulk.TransportRefusedBeforeSend):
				transport.deposit(doc.build_test_xml())
		self.assertEqual(server.requests, [])


class AcceptedTest(TransportTestCase):
	"""A raw accepted answer, validated by the test contract, declares the hire."""

	def test_an_accepted_answer_declares_the_hire(self):
		doc = self.valid()
		server, _ = self.arm()
		result = self.deposit(doc.name)
		self.assertEqual(result["outcome"], "deposited")
		self.assertEqual(result["status"], "Déclaré")
		self.assertEqual(self.state(), "Confirmed")
		self.assertEqual(self.reference(), REFERENCE)
		self.assertEqual([entry["path"] for entry in server.requests], [AUTH_PATH, DEPOSIT_PATH])

	def test_the_transport_returns_the_raw_answer_and_nothing_else(self):
		doc = self.valid()
		_, transport = self.arm()
		answer = transport.deposit(doc.build_test_xml())
		self.assertIsInstance(answer, self.bulk.DepositResponse)
		self.assertEqual(answer.status_code, 200)
		self.assertEqual(answer.body, ACCEPTED_BODY)
		for absent in ("accepted", "reference", "proof", "confirmed"):
			with self.subTest(absent=absent):
				self.assertFalse(hasattr(answer, absent))

	def test_the_establishment_of_the_declaration_is_the_one_used(self):
		doc = self.valid()
		server, _ = self.arm()
		self.deposit(doc.name)
		# The account is the declaration's: the password of that establishment,
		# and only it, reached the local authentication service.
		self.assertIn(harness.FICTIVE_PASSWORD.encode(), server.auths[0]["body"])


class RefusedTest(TransportTestCase):
	"""A definitive refusal is recorded, and never retried automatically."""

	def test_a_refused_answer_is_recorded_and_not_resent(self):
		doc = self.valid()
		server, _ = self.arm(deposit_status=400, deposit_body=REFUSED_BODY)
		first = self.deposit(doc.name)
		self.assertEqual(first["outcome"], "refused")
		self.assertEqual(self.state(), "Rejected")
		self.assertEqual(self.declaration_status(doc.name), "Validé")
		self.assertEqual(len(server.deposits), 1)

		second = self.deposit(doc.name)
		self.assertEqual(second["outcome"], "previously_rejected")
		self.assertEqual(second["reason"], self.bulk.REASONS["previously_rejected"])
		self.assertEqual(len(server.deposits), 1)

	def test_a_refused_answer_is_handed_back_raw(self):
		doc = self.valid()
		_, transport = self.arm(deposit_status=400, deposit_body=REFUSED_BODY)
		answer = transport.deposit(doc.build_test_xml())
		self.assertEqual(answer.status_code, 400)
		self.assertEqual(answer.body, REFUSED_BODY)

	def test_a_refused_answer_writes_no_declaration(self):
		doc = self.valid()
		self.arm(deposit_status=400, deposit_body=REFUSED_BODY)
		self.deposit(doc.name)
		self.assertEqual(self.declaration_status(doc.name), "Validé")
		self.assertEqual(self.line()["status"], "Draft")
		self.assertEqual(self.store.tables["Timesheet"][harness.TIMESHEET]["status"], "Draft")


class LostAnswerTest(TransportTestCase):
	"""A timeout leaves the attempt unknown, and no retry is attempted."""

	def test_a_timeout_leaves_the_attempt_unknown(self):
		doc = self.valid()
		server, _ = self.arm(timeout=0.25, delay=0.6)
		result = self.deposit(doc.name)
		self.assertEqual(result["outcome"], "error")
		self.assertEqual(result["reason"], self.bulk.REASONS["operation_refused"])
		self.assertEqual(self.state(), "SentUnknown")
		self.assertEqual(self.declaration_status(doc.name), "Validé")
		self.assertEqual(len(server.deposits), 1)

	def test_a_timeout_forbids_a_second_send(self):
		doc = self.valid()
		server, _ = self.arm(timeout=0.25, delay=0.6)
		self.deposit(doc.name)
		second = self.deposit(doc.name)
		self.assertEqual(second["outcome"], "reconciliation_required")
		self.assertEqual(second["reason"], self.bulk.REASONS["reconciliation_required"])
		self.assertEqual(len(server.deposits), 1)
		self.assertEqual(self.state(), "SentUnknown")


class LocalFailureTest(TransportTestCase):
	"""An accepted answer survives a local failure: the retry confirms, not sends."""

	def test_a_failed_confirmation_after_an_accepted_answer_resumes(self):
		doc = self.valid()
		server, _ = self.arm()

		with mock.patch.object(
			ATTEMPTS, "record_confirmed", side_effect=RuntimeError("écriture perdue")
		):
			first = self.deposit(doc.name)

		self.assertEqual(first["outcome"], "error")
		self.assertEqual(self.state(), "AcceptedPendingConfirmation")
		self.assertEqual(self.reference(), REFERENCE)
		self.assertEqual(self.declaration_status(doc.name), "Validé")
		self.assertEqual(len(server.deposits), 1)

		second = self.deposit(doc.name)
		self.assertEqual(second["outcome"], "confirmation_resumed")
		self.assertEqual(second["status"], "Déclaré")
		self.assertEqual(self.state(), "Confirmed")
		# The proof of the second run is the stored reference: no second flow.
		self.assertEqual(len(server.deposits), 1)

	def test_an_acceptance_that_cannot_be_stored_is_reconciled(self):
		doc = self.valid()
		server, _ = self.arm()
		with mock.patch.object(ATTEMPTS, "record_accepted", side_effect=RuntimeError("écriture perdue")):
			result = self.deposit(doc.name)

		self.assertEqual(result["outcome"], "reconciliation_required")
		self.assertEqual(result["reason"], self.bulk.REASONS["answer_not_recorded"])
		self.assertEqual(self.state(), "SentUnknown")
		self.assertEqual(self.declaration_status(doc.name), "Validé")

		second = self.deposit(doc.name)
		self.assertEqual(second["outcome"], "reconciliation_required")
		self.assertEqual(len(server.deposits), 1)


class RoleTest(TransportTestCase):
	"""The adapter re-checks the roles itself, on top of the endpoint's gate."""

	def test_a_role_that_may_not_deposit_sends_nothing(self):
		doc = self.valid()
		server, transport = self.arm()
		self.store.session_roles = {"HR User"}
		with self.assertRaises(self.bulk.TransportRefusedBeforeSend):
			transport.deposit(doc.build_test_xml())
		self.assertEqual(server.requests, [])

	def test_a_system_manager_may_deposit(self):
		doc = self.valid()
		server, _ = self.arm()
		self.store.session_roles = {"System Manager"}
		self.assertEqual(self.deposit(doc.name)["outcome"], "deposited")
		self.assertEqual(len(server.deposits), 1)


class ConcurrencyTest(TransportTestCase):
	"""A caller that cannot take the lock sends nothing at all."""

	def test_a_held_declaration_lock_sends_nothing(self):
		doc = self.valid()
		server, _ = self.arm()
		self.store.acquire_lock(harness.DPAE_DOCTYPE, doc.name)
		self.store.act_as_session("session-2")

		result = self.deposit(doc.name)
		self.assertEqual(result["outcome"], "error")
		self.assertEqual(server.requests, [])
		self.assertEqual(self.rows(), {})
		self.assertEqual(self.validator.seen, [])


class SecretTest(TransportTestCase):
	"""No password, no NIR, no token in the answer, the headers or the attempt."""

	def test_the_answer_of_the_batch_names_no_secret(self):
		doc = self.valid()
		self.arm()
		answer = json.dumps(self.bulk.deposit_dpae_batch([doc.name]), ensure_ascii=False)
		for secret in (harness.FICTIVE_PASSWORD, harness.FICTIVE_NIR, TOKEN):
			with self.subTest(secret=secret):
				self.assertNotIn(secret, answer)

	def test_the_token_is_cleared_after_the_exchange(self):
		doc = self.valid()
		self.arm()
		held = []
		real = TRANSPORT.DpaeClient.clear_token

		def spy(client):
			held.append(client.has_token)
			return real(client)

		with mock.patch.object(TRANSPORT.DpaeClient, "clear_token", spy):
			self.deposit(doc.name)

		self.assertEqual(held, [True])

	def test_the_transport_holds_no_client_and_no_token_after_the_call(self):
		doc = self.valid()
		_, transport = self.arm()
		transport.deposit(doc.build_test_xml())
		for attribute in ("client", "_client", "token", "_token"):
			with self.subTest(attribute=attribute):
				self.assertFalse(hasattr(transport, attribute))
		# The only state the adapter keeps is the establishment name and the
		# loader: no ``DpaeConfig``, so no password, survives the call.
		self.assertEqual(
			TRANSPORT.UrssafDepositTransport.__slots__,
			("_config_loader", "etablissement"),
		)
		for slot in transport.__slots__:
			with self.subTest(slot=slot):
				self.assertNotIsInstance(getattr(transport, slot), TRANSPORT.DpaeConfig)

	def test_the_deposit_request_carries_no_password_in_its_headers(self):
		doc = self.valid()
		server, _ = self.arm()
		self.deposit(doc.name)
		headers = json.dumps(server.deposits[0]["headers"], ensure_ascii=False)
		self.assertNotIn(harness.FICTIVE_PASSWORD, headers)
		self.assertNotIn(harness.FICTIVE_NIR, headers)

	def test_the_attempt_row_carries_no_flow_and_no_nir(self):
		doc = self.valid()
		self.arm()
		self.deposit(doc.name)
		row = json.dumps({key: str(value) for key, value in self.rows().popitem()[1].items()})
		for secret in (harness.FICTIVE_PASSWORD, harness.FICTIVE_NIR, TOKEN, "FR_DUE_Upload"):
			with self.subTest(secret=secret):
				self.assertNotIn(secret, row)

	def test_the_exchange_is_traced_without_a_secret_or_a_body(self):
		"""The client logs the operation, the URL, the status and the size only."""

		doc = self.valid()
		self.arm()
		lines = []

		class Capture(logging.Handler):
			def emit(self, record):
				lines.append(record.getMessage())

		logger = logging.getLogger("hrms.hr.dpae.client")
		handler = Capture()
		logger.addHandler(handler)
		self.addCleanup(logger.removeHandler, handler)
		level = logger.level
		logger.setLevel(logging.DEBUG)
		self.addCleanup(logger.setLevel, level)

		self.deposit(doc.name)
		self.assertTrue(lines, "the exchange should be traced")
		for line in lines:
			for secret in (harness.FICTIVE_PASSWORD, harness.FICTIVE_NIR, TOKEN, "FR_DUE_Upload"):
				with self.subTest(line=line, secret=secret):
					self.assertNotIn(secret, line)


if __name__ == "__main__":
	unittest.main()
