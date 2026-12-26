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
import types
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
	``token`` is the token *this* server issues, so two servers are two
	accounts; ``gzip_body`` answers the deposit compressed, with the
	``Content-Encoding`` that announces it; ``deposit_headers`` adds headers to
	that answer, because a refusal must be as readable as an acceptance.
	Every request is kept as ``{"method", "path", "headers", "body"}`` so the
	suite asserts on the bytes the real client sent, not on the client's source.
	"""

	def __init__(
		self,
		*,
		deposit_status=200,
		deposit_body=ACCEPTED_BODY,
		delay=0.0,
		token=TOKEN,
		gzip_body=False,
		deposit_headers=None,
	):
		self.deposit_status = deposit_status
		self.deposit_body = deposit_body
		self.delay = delay
		self.token = token
		self.auth_body = (
			f"<identifiants><jeton>{token}</jeton></identifiants>".encode(CONSTANTS.XML_ENCODING)
		)
		self.gzip_body = gzip_body
		self.deposit_headers = dict(deposit_headers or {})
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

	def _answer(self, handler, status, body, *, encoding=None, extra_headers=None):
		try:
			handler.send_response(status)
			handler.send_header("Content-Type", "application/xml")
			if encoding:
				handler.send_header("Content-Encoding", encoding)
			for key, value in (extra_headers or {}).items():
				handler.send_header(key, value)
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
					loopback._answer(self, 200, loopback.auth_body)
				elif entry["path"] == DEPOSIT_PATH:
					if loopback.delay:
						time.sleep(loopback.delay)
					body = loopback.deposit_body
					encoding = None
					if loopback.gzip_body:
						body = gzip.compress(loopback.deposit_body, mtime=0)
						encoding = "gzip"
					loopback._answer(
						self,
						loopback.deposit_status,
						body,
						encoding=encoding,
						extra_headers=loopback.deposit_headers,
					)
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
	writes anything itself. Like a real one it reads ``response.payload`` — the
	decompressed document — never ``response.body``, which may be a compressed
	stream, and it only ever reads the headers to say what arrived.
	"""

	def __init__(self):
		self.seen = []

	def __call__(self, response, doc):
		self.seen.append((response, doc))
		if response.status_code != 200:
			return BULK.DepositVerdict(accepted=False)
		if f'reference="{REFERENCE}"'.encode() not in response.payload:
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

	def other_etablissement(self, *, siret="99988877766655", password="autre-mot-de-passe-fictif"):
		"""A second active establishment of the same company, with its own account.

		Its SIRET and its password differ from the fixture's, so a flow that
		reached the wrong account would be visible in the request itself, not
		only in the routing table.
		"""

		return harness.insert_etablissement(
			self.store, siret=siret, motdepasse=password, nom="FICTIF-B"
		)

	def valid_for(self, establishment, detail=harness.DETAIL):
		"""A complete declaration of ``establishment``, carrying its employer block."""

		doc = self.controller.create_from_timesheet_detail(detail)
		for key, value in harness.COMPLETE_DECLARATION.items():
			setattr(doc, key, value)
		doc.etablissement = establishment.name
		doc.siret = establishment.siret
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


class CompressedAnswerTest(TransportTestCase):
	"""A gzip answer is handed back whole: status, headers, raw body and payload.

	The contract asks for both directions: a success and a non-2xx answer must
	reach the validator with their headers and their *decompressed* document.
	The client is the real one; only the local server compresses.
	"""

	def test_a_gzip_success_keeps_the_wire_bytes_and_the_document(self):
		doc = self.valid()
		_, transport = self.arm(gzip_body=True)
		answer = transport.deposit(doc.build_test_xml())

		self.assertEqual(answer.status_code, 200)
		self.assertEqual(answer.headers.get("content-encoding"), "gzip")
		# The body is what the socket answered; the payload is the document.
		self.assertNotEqual(answer.body, ACCEPTED_BODY)
		self.assertEqual(gzip.decompress(answer.body), ACCEPTED_BODY)
		self.assertEqual(answer.payload, ACCEPTED_BODY)

	def test_a_gzip_success_declares_the_hire(self):
		doc = self.valid()
		server, _ = self.arm(gzip_body=True)
		result = self.deposit(doc.name)

		self.assertEqual(result["outcome"], "deposited")
		self.assertEqual(self.state(), "Confirmed")
		self.assertEqual(len(server.deposits), 1)
		# The validator read the decompressed document, not the compressed one.
		received, _ = self.validator.seen[0]
		self.assertEqual(received.payload, ACCEPTED_BODY)
		self.assertEqual(received.headers.get("content-encoding"), "gzip")

	def test_a_gzip_refusal_keeps_its_headers_status_and_payload(self):
		doc = self.valid()
		_, transport = self.arm(
			deposit_status=422,
			deposit_body=REFUSED_BODY,
			gzip_body=True,
			deposit_headers={"X-Fictif-Motif": "refus"},
		)
		answer = transport.deposit(doc.build_test_xml())

		self.assertEqual(answer.status_code, 422)
		self.assertIsInstance(answer, self.bulk.DepositResponse)
		# The headers of an error answer are part of the answer: without them a
		# validator cannot even tell how to read the body.
		self.assertEqual(answer.headers.get("content-encoding"), "gzip")
		self.assertEqual(answer.headers.get("x-fictif-motif"), "refus")
		self.assertNotEqual(answer.body, REFUSED_BODY)
		self.assertEqual(gzip.decompress(answer.body), REFUSED_BODY)
		self.assertEqual(answer.payload, REFUSED_BODY)

	def test_a_gzip_refusal_reaches_the_validator_complete(self):
		doc = self.valid()
		server, _ = self.arm(
			deposit_status=422,
			deposit_body=REFUSED_BODY,
			gzip_body=True,
			deposit_headers={"X-Fictif-Motif": "refus"},
		)
		result = self.deposit(doc.name)

		self.assertEqual(result["outcome"], "refused")
		self.assertEqual(self.state(), "Rejected")
		self.assertEqual(len(server.deposits), 1)
		received, _ = self.validator.seen[0]
		self.assertEqual(received.status_code, 422)
		self.assertEqual(received.headers.get("x-fictif-motif"), "refus")
		self.assertEqual(received.payload, REFUSED_BODY)

	def test_a_plain_answer_carries_its_payload_as_its_body(self):
		doc = self.valid()
		_, transport = self.arm()
		answer = transport.deposit(doc.build_test_xml())

		self.assertNotIn("content-encoding", answer.headers)
		self.assertEqual(answer.body, ACCEPTED_BODY)
		self.assertEqual(answer.payload, ACCEPTED_BODY)
		self.assertGreaterEqual(len(answer.headers), 1)


class EtablissementRoutingTest(TransportTestCase):
	"""A batch mixing establishments sends each flow with its own account.

	Two active establishments of the same company, two local servers, two
	tokens: every request is read back from the server that received it, so a
	borrowed account or endpoint would be visible in the bytes.
	"""

	def registry(self, loaders):
		registry = TRANSPORT.activate_registry(list(loaders), config_loader=loaders)
		self.bulk.set_deposit_validator(self.validator)
		return registry

	def test_each_establishment_uses_its_own_account_and_endpoint(self):
		other = self.other_etablissement()
		server_a = self.start(token="JETON-FICTIF-A")
		server_b = self.start(token="JETON-FICTIF-B")
		registry = self.registry(
			{
				harness.ETABLISSEMENT: self.loader(server_a),
				other.name: self.loader(server_b),
			}
		)
		self.assertEqual(set(registry.etablissements), {harness.ETABLISSEMENT, other.name})

		doc_a = self.valid_for(
			self.store.get_doc(harness.ETABLISSEMENT_DOCTYPE, harness.ETABLISSEMENT), harness.DETAIL
		)
		doc_b = self.valid_for(other, harness.OTHER_DETAIL)
		results = self.bulk.deposit_dpae_batch([doc_a.name, doc_b.name])["results"]

		self.assertEqual([row["outcome"] for row in results], ["deposited", "deposited"])
		# One authentication then one deposit on each server, and nothing else.
		self.assertEqual([entry["path"] for entry in server_a.requests], [AUTH_PATH, DEPOSIT_PATH])
		self.assertEqual([entry["path"] for entry in server_b.requests], [AUTH_PATH, DEPOSIT_PATH])

		# Each server authenticated with its own establishment's SIRET and
		# password, and answered the deposit with the token *it* issued.
		self.assertIn(b"<siret>12345678901234</siret>", server_a.auths[0]["body"])
		self.assertIn(harness.FICTIVE_PASSWORD.encode(), server_a.auths[0]["body"])
		self.assertIn(f"<siret>{other.siret}</siret>".encode(), server_b.auths[0]["body"])
		self.assertIn(b"autre-mot-de-passe-fictif", server_b.auths[0]["body"])
		self.assertEqual(
			server_a.deposits[0]["headers"].get("authorization"),
			f"{CONSTANTS.AUTH_HEADER_PREFIX} jeton=JETON-FICTIF-A",
		)
		self.assertEqual(
			server_b.deposits[0]["headers"].get("authorization"),
			f"{CONSTANTS.AUTH_HEADER_PREFIX} jeton=JETON-FICTIF-B",
		)

		# No account, no endpoint, no token crossed over.
		self.assertNotIn(f"<siret>{other.siret}</siret>".encode(), server_a.auths[0]["body"])
		self.assertNotIn(b"autre-mot-de-passe-fictif", server_a.auths[0]["body"])
		self.assertNotIn(b"JETON-FICTIF-B", str(server_a.deposits[0]["headers"]).encode())
		self.assertNotIn(b"<siret>12345678901234</siret>", server_b.auths[0]["body"])
		self.assertNotIn(harness.FICTIVE_PASSWORD.encode(), server_b.auths[0]["body"])
		self.assertNotIn(b"JETON-FICTIF-A", str(server_b.deposits[0]["headers"]).encode())

		# The flows are the right ones: each server received the document of its
		# own declaration.
		self.assertEqual(gzip.decompress(server_a.deposits[0]["body"]), doc_a.build_test_xml().encode(CONSTANTS.XML_ENCODING))
		self.assertEqual(gzip.decompress(server_b.deposits[0]["body"]), doc_b.build_test_xml().encode(CONSTANTS.XML_ENCODING))

	def test_an_establishment_without_an_account_sends_nothing(self):
		other = self.other_etablissement()
		server = self.start()
		self.registry({harness.ETABLISSEMENT: self.loader(server)})
		doc_b = self.valid_for(other, harness.OTHER_DETAIL)

		result = self.deposit(doc_b.name)

		self.assertEqual(result["outcome"], "transport_required")
		self.assertIn(other.name, result["reason"])
		self.assertEqual(server.requests, [])
		self.assertEqual(self.rows(), {})
		self.assertEqual(self.validator.seen, [])
		self.assertEqual(self.declaration_status(doc_b.name), "Validé")

	def test_a_mono_establishment_adapter_refuses_another_establishment(self):
		other = self.other_etablissement()
		server = self.start()
		transport = TRANSPORT.activate(harness.ETABLISSEMENT, config_loader=self.loader(server))
		self.bulk.set_deposit_validator(self.validator)
		doc_b = self.valid_for(other, harness.OTHER_DETAIL)

		# The adapter knows exactly one account and says so.
		self.assertIs(transport.for_etablissement(harness.ETABLISSEMENT), transport)
		self.assertIsNone(transport.for_etablissement(other.name))
		self.assertIsNone(transport.for_etablissement(None))

		result = self.deposit(doc_b.name)
		self.assertEqual(result["outcome"], "transport_required")
		self.assertIn(other.name, result["reason"])
		self.assertEqual(server.requests, [])
		self.assertEqual(self.rows(), {})
		self.assertEqual(self.declaration_status(doc_b.name), "Validé")

	def test_the_registry_is_not_a_transport_of_its_own(self):
		other = self.other_etablissement()
		server = self.start()
		registry = self.registry({harness.ETABLISSEMENT: self.loader(server)})

		# No ``deposit`` and no ``config``: nothing can send through it as if it
		# were one establishment's adapter, and it can never fall back to an
		# account that is not the declaration's.
		for forbidden in ("deposit", "config"):
			with self.subTest(forbidden=forbidden):
				self.assertFalse(hasattr(registry, forbidden))
		self.assertIsNone(registry.for_etablissement(other.name))
		self.assertIs(registry.for_etablissement(harness.ETABLISSEMENT), self.bulk.deposit_transport().for_etablissement(harness.ETABLISSEMENT))

	def test_an_establishment_is_registered_once(self):
		registry = TRANSPORT.UrssafDepositRegistry()
		registry.add(harness.ETABLISSEMENT)
		with self.assertRaises(Exception):
			registry.add(harness.ETABLISSEMENT)
		with self.assertRaises(Exception):
			TRANSPORT.activate_registry(harness.ETABLISSEMENT)
		self.assertEqual(len(registry), 1)

	def test_a_registry_refuses_an_account_under_another_name(self):
		"""An account is registered under its own establishment, or not at all.

		Registering A's adapter under B's name would let the resolver of B
		answer with A's account — the very cross-account deposit the batch
		must never perform — so the registry refuses the mismatch instead of
		storing it and leaving it to the socket.
		"""

		other = self.other_etablissement()
		server_a = self.start()
		server_b = self.start()
		registry = TRANSPORT.UrssafDepositRegistry()
		transport_a = TRANSPORT.UrssafDepositTransport(
			harness.ETABLISSEMENT, config_loader=self.loader(server_a)
		)
		transport_b = TRANSPORT.UrssafDepositTransport(other.name, config_loader=self.loader(server_b))
		registry.add(harness.ETABLISSEMENT, transport=transport_a)

		with self.assertRaises(TRANSPORT.DpaeConfigError) as refusal:
			registry.add(other.name, transport=transport_a)
		self.assertIn(other.name, str(refusal.exception))
		self.assertIn(harness.ETABLISSEMENT, str(refusal.exception))
		self.assertIsNone(registry.for_etablissement(other.name))
		self.assertEqual(list(registry.etablissements), [harness.ETABLISSEMENT])

		# The same account under its own name is the only accepted form.
		registry.add(other.name, transport=transport_b)
		self.assertIs(registry.for_etablissement(other.name), transport_b)
		self.assertEqual(server_a.requests, [])
		self.assertEqual(server_b.requests, [])


class UnscopedAdapterTest(TransportTestCase):
	"""An adapter that names no establishment is refused, never used as a fallback.

	The amended contract removes the last global path. An adapter with neither
	``for_etablissement`` nor a non-empty ``etablissement`` says nothing about
	whose account it holds, so it must answer ``None``: no flow, no validator,
	no byte. The probe wraps the **real** transport aimed at a local server, so
	a fallback would be visible in the bytes rather than only in a return value.
	"""

	def unscoped(self, server):
		"""The real adapter of the fixture establishment, wrapped anonymously."""

		real = TRANSPORT.UrssafDepositTransport(
			harness.ETABLISSEMENT, config_loader=self.loader(server)
		)

		class Unscoped:
			def __init__(self):
				self.calls = 0

			def deposit(self, flow):
				self.calls += 1
				return real.deposit(flow)

		probe = Unscoped()
		self.bulk.set_deposit_transport(probe)
		self.bulk.set_deposit_validator(self.validator)
		return probe

	def test_an_unscoped_adapter_receives_no_foreign_flow(self):
		other = self.other_etablissement()
		server = self.start()
		probe = self.unscoped(server)
		doc_b = self.valid_for(other, harness.OTHER_DETAIL)

		result = self.deposit(doc_b.name)

		self.assertEqual(result["outcome"], "transport_required")
		self.assertIn(other.name, result["reason"])
		# The wrapper would have sent B's flow on A's account: it is never asked.
		self.assertEqual(probe.calls, 0)
		self.assertEqual(server.requests, [])
		self.assertEqual(self.validator.seen, [])
		self.assertEqual(self.rows(), {})
		self.assertEqual(self.declaration_status(doc_b.name), "Validé")
		self.assertEqual(self.line(harness.OTHER_DETAIL)["status"], "Draft")

	def test_an_unscoped_adapter_receives_nothing_even_for_its_own(self):
		"""No metadata means no claim on any establishment, not even the right one."""

		server = self.start()
		probe = self.unscoped(server)
		doc = self.valid()

		result = self.deposit(doc.name)

		self.assertEqual(result["outcome"], "transport_required")
		self.assertEqual(probe.calls, 0)
		self.assertEqual(server.requests, [])
		self.assertEqual(self.validator.seen, [])
		self.assertEqual(self.rows(), {})

	def test_transport_for_answers_none_without_metadata(self):
		server = self.start()
		probe = self.unscoped(server)
		doc = self.valid()
		other = self.other_etablissement()

		for declared in (doc.etablissement, other.name, None, "", "   "):
			with self.subTest(declared=declared):
				self.assertIsNone(
					self.bulk.transport_for(types.SimpleNamespace(etablissement=declared))
				)
		self.assertIs(self.bulk.deposit_transport(), probe)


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
