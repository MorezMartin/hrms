# License: GNU General Public License v3. See license.txt

"""Transport tests against a real HTTP server bound to 127.0.0.1."""

from __future__ import annotations

import gzip
import logging
import socket
import unittest
import xml.etree.ElementTree as ET

import dpae_test_support as support

dpae = support.load_package()

LOGGER_NAME = "hrms.hr.dpae"


def _client(server, **overrides):
	return dpae.DpaeClient(
		support.fictional_config(server.base_url, **overrides), logging.getLogger(LOGGER_NAME)
	)


class ClientTestCase(unittest.TestCase):
	def setUp(self):
		self.server = support.LoopbackServer().__enter__()
		self.addCleanup(self.server.__exit__, None, None, None)

	def queue_auth(self, body: bytes | None = None):
		self.server.queue(200, body or b"<reponse><jeton>%s</jeton></reponse>" % support.FAKE_TOKEN.encode())

	def authenticated_client(self, **overrides):
		self.queue_auth()
		client = _client(self.server, **overrides)
		client.authenticate()
		return client


class TestAuthentication(ClientTestCase):
	def test_posts_the_five_documented_fields_as_xml(self):
		self.queue_auth()
		client = _client(self.server)
		self.assertIsNone(client.authenticate())

		self.assertEqual(len(self.server.requests), 1)
		request = self.server.requests[0]
		self.assertEqual(request["method"], "POST")
		self.assertEqual(request["path"], support.AUTH_PATH)
		self.assertNotIn("authorization", request["headers"])
		self.assertEqual(request["headers"]["content-type"], "application/xml")
		self.assertNotEqual(request["headers"]["content-type"], "text/plain")

		body = request["body"].decode("ISO-8859-1")
		for name, value in (
			("siret", "99999999999999"),
			("nom", "FICTIF"),
			("prenom", "Camille"),
			("motdepasse", support.FAKE_PASSWORD),
			("service", "25"),
		):
			self.assertIn(f"<{name}>{value}</{name}>", body)
		self.assertTrue(body.startswith('<?xml version="1.0" encoding="ISO-8859-1" ?>'))
		self.assertTrue(client.has_token)

	def test_authentication_body_is_parsable_xml(self):
		self.queue_auth()
		client = _client(self.server)
		client.authenticate()
		root = ET.fromstring(self.server.requests[0]["body"])
		self.assertEqual(root.tag, dpae.DEFAULT_AUTH_ROOT_ELEMENT)
		self.assertEqual([child.tag for child in root], ["siret", "nom", "prenom", "motdepasse", "service"])

	def test_root_element_is_configurable_because_the_default_is_a_hypothesis(self):
		self.queue_auth()
		client = _client(self.server, auth_root_element="AuthentificationDpae")
		client.authenticate()
		root = ET.fromstring(self.server.requests[0]["body"])
		self.assertEqual(root.tag, "AuthentificationDpae")
		self.assertIn(b"<AuthentificationDpae>", self.server.requests[0]["body"])

	def test_the_default_root_element_is_documented_as_a_hypothesis(self):
		import inspect

		config = support.fictional_config(self.server.base_url)
		self.assertEqual(config.auth_root_element, dpae.DEFAULT_AUTH_ROOT_ELEMENT)
		source = inspect.getsource(dpae.config).lower()
		self.assertIn("à confirmer", source)
		self.assertIn("hypothesis", source)

	def test_an_invalid_root_element_name_is_refused(self):
		for value in ("", "1bad", "bad name", "bad<name>", None):
			with self.subTest(value=value), self.assertRaises(dpae.DpaeConfigError):
				support.fictional_config(self.server.base_url, auth_root_element=value)

	def test_concentrator_uses_service_98(self):
		self.queue_auth()
		client = _client(self.server, service=dpae.SERVICE_CONCENTRATOR)
		client.authenticate()
		self.assertIn(b"<service>98</service>", self.server.requests[0]["body"])

	def test_token_is_sent_back_as_dpaelogin(self):
		client = self.authenticated_client()
		self.server.queue(200, b"<accuse/>")
		client.deposit(support.build_flow())

		self.assertEqual(
			self.server.requests[1]["headers"]["authorization"],
			f"DPAELogin jeton={support.FAKE_TOKEN}",
		)

	def test_response_without_token_is_refused(self):
		self.server.queue(200, b"<reponse><erreur>ko</erreur></reponse>")
		with self.assertRaises(dpae.DpaeAuthError):
			_client(self.server).authenticate()

	def test_empty_response_is_refused(self):
		self.server.queue(200, b"")
		with self.assertRaises(dpae.DpaeAuthError):
			_client(self.server).authenticate()

	def test_token_extraction_variants(self):
		self.assertEqual(dpae.DpaeClient.extract_token(b"<r><jeton>abc</jeton></r>"), "abc")
		self.assertEqual(
			dpae.DpaeClient.extract_token(b'<r:rep xmlns:r="urn:x"><r:jeton>abc</r:jeton></r:rep>'), "abc"
		)
		self.assertEqual(dpae.DpaeClient.extract_token(b"abc123\n"), "abc123")
		with self.assertRaises(dpae.DpaeAuthError):
			dpae.DpaeClient.extract_token(b"<r><autre>abc</autre></r>")
		with self.assertRaises(dpae.DpaeAuthError):
			dpae.DpaeClient.extract_token(b"<r><jeton>")


class TestDeposit(ClientTestCase):
	def setUp(self):
		super().setUp()
		self.payload = support.build_flow()

	def test_gzip_body_headers_and_path(self):
		client = self.authenticated_client()
		self.server.queue(200, b"<accuse>ok</accuse>")
		response = client.deposit(self.payload)

		self.assertEqual(response.status, 200)
		request = self.server.requests[1]
		self.assertEqual(request["method"], "POST")
		self.assertEqual(request["path"], "/deposer-dsn/1.0/")
		self.assertEqual(request["headers"]["content-type"], "text/plain")
		self.assertEqual(request["headers"]["content-encoding"], "gzip")
		self.assertEqual(request["body"][:2], b"\x1f\x8b")
		self.assertEqual(gzip.decompress(request["body"]), self.payload)

	def test_deposit_accepts_str_payload(self):
		client = self.authenticated_client()
		self.server.queue(200, b"<accuse/>")
		client.deposit(self.payload.decode("ISO-8859-1"))
		self.assertEqual(gzip.decompress(self.server.requests[1]["body"]), self.payload)

	def test_deposit_without_token_does_not_reach_the_network(self):
		client = _client(self.server)
		with self.assertRaises(dpae.DpaeAuthError):
			client.deposit(self.payload)
		self.assertEqual(self.server.requests, [])

	def test_real_flow_is_refused_by_default(self):
		client = self.authenticated_client()
		real_payload = support.build_flow(mode="real")
		before = len(self.server.requests)
		with self.assertRaises(dpae.DpaeConfigError):
			client.deposit(real_payload)
		self.assertEqual(len(self.server.requests), before, "a refused deposit must not be sent")

	def test_real_flow_requires_an_explicit_flag(self):
		client = self.authenticated_client(allow_real_deposit=True)
		self.server.queue(200, b"<accuse/>")
		client.deposit(support.build_flow(mode="real"))
		self.assertIn(b">120<", gzip.decompress(self.server.requests[1]["body"]))

	def test_malformed_payload_is_refused_before_the_network(self):
		client = self.authenticated_client(allow_real_deposit=True)
		before = len(self.server.requests)
		for payload in (b"<FR_DUE_Upload><oops>", b"", b"pas du tout du xml"):
			with self.subTest(payload=payload[:20]), self.assertRaises(dpae.DpaePayloadError):
				client.deposit(payload)
		self.assertEqual(len(self.server.requests), before, "a refused payload must not be sent")

	def test_ambiguous_payload_is_refused_before_the_network(self):
		client = self.authenticated_client(allow_real_deposit=True)
		before = len(self.server.requests)
		marker = b"FR_DUE_Upload.Test.Indicator"
		for payload in (
			b"<F><" + marker + b">1</" + marker + b"><" + marker + b">120</" + marker + b"></F>",
			b"<F><" + marker + b">0</" + marker + b"></F>",
			b"<FR_DUE_Upload><FR_DuesGroup/></FR_DUE_Upload>",
		):
			with self.subTest(payload=payload[:60]), self.assertRaises(dpae.DpaePayloadError):
				client.deposit(payload)
		self.assertEqual(len(self.server.requests), before)

	def test_a_namespaced_real_indicator_is_still_caught(self):
		# The previous substring check let a prefixed element through.
		client = self.authenticated_client()
		before = len(self.server.requests)
		payload = (
			b'<d:FR_DUE_Upload xmlns:d="urn:x"><d:FR_DUE_Upload.Test.Indicator>'
			b" 120 </d:FR_DUE_Upload.Test.Indicator></d:FR_DUE_Upload>"
		)
		with self.assertRaises(dpae.DpaeConfigError):
			client.deposit(payload)
		self.assertEqual(len(self.server.requests), before)

	def test_http_error_keeps_status_and_body(self):
		client = self.authenticated_client()
		self.server.queue(500, b"<erreur>service indisponible</erreur>")
		with self.assertRaises(dpae.DpaeHttpError) as raised:
			client.deposit(self.payload)
		self.assertEqual(raised.exception.status, 500)
		self.assertEqual(raised.exception.body, b"<erreur>service indisponible</erreur>")

	def test_transport_error_is_reported(self):
		probe = socket.socket()
		probe.bind(("127.0.0.1", 0))
		closed_port = probe.getsockname()[1]
		probe.close()

		config = support.fictional_config(f"http://127.0.0.1:{closed_port}", timeout=2.0)
		client = dpae.DpaeClient(config, logging.getLogger(LOGGER_NAME))
		with self.assertRaises(dpae.DpaeTransportError):
			client.authenticate()


class TestReturnsByDeclarant(ClientTestCase):
	def test_get_path_with_one_date(self):
		client = self.authenticated_client()
		self.server.queue(200, b'<retours><retour code="AR"/></retours>')
		response = client.list_returns_by_declarant("20260105123000")

		request = self.server.requests[1]
		self.assertEqual(request["method"], "GET")
		self.assertEqual(request["path"], "/lister-retours-declarant/1.0/20260105123000")
		self.assertEqual(request["headers"]["authorization"], f"DPAELogin jeton={support.FAKE_TOKEN}")
		self.assertEqual(request["body"], b"")
		self.assertNotIn("content-type", request["headers"])
		self.assertEqual(response.status, 200)
		self.assertIn("<retours>", response.text)

	def test_get_path_with_the_optional_end_date(self):
		client = self.authenticated_client()
		self.server.queue(200, b"<retours/>")
		client.list_returns_by_declarant("20260105123000", "20260205123000")
		request = self.server.requests[1]
		self.assertEqual(request["method"], "GET")
		self.assertEqual(request["path"], "/lister-retours-declarant/1.0/20260105123000/20260205123000")
		self.assertEqual(request["body"], b"")

	def test_no_post_and_no_body_for_consultation(self):
		client = self.authenticated_client()
		self.server.queue(200, b"<retours/>")
		client.list_returns_by_declarant("20260105123000")
		for request in self.server.requests[1:]:
			self.assertNotEqual(request["method"], "POST")
			self.assertEqual(request["body"], b"")

	def test_http_error_keeps_status_and_body(self):
		client = self.authenticated_client()
		self.server.queue(400, b"<erreur>date invalide</erreur>")
		with self.assertRaises(dpae.DpaeHttpError) as raised:
			client.list_returns_by_declarant("20260105123000")
		self.assertEqual(raised.exception.status, 400)
		self.assertIn(b"date invalide", raised.exception.body)


class TestReturnsByFlux(ClientTestCase):
	def test_get_path_with_the_flow_id(self):
		client = self.authenticated_client()
		self.server.queue(200, b"<retours/>")
		client.list_returns_by_flux("FLUX-2026-0001")

		request = self.server.requests[1]
		self.assertEqual(request["method"], "GET")
		self.assertEqual(request["path"], "/lister-retours-flux/1.0/FLUX-2026-0001")
		self.assertEqual(request["headers"]["authorization"], f"DPAELogin jeton={support.FAKE_TOKEN}")
		self.assertEqual(request["body"], b"")
		self.assertNotIn("content-type", request["headers"])


class TestDownload(ClientTestCase):
	def test_get_path_with_flow_and_return_ids(self):
		client = self.authenticated_client()
		raw = gzip.compress(b'<retour code="AR"/>', mtime=0)
		self.server.queue(200, raw, {"Content-Type": "application/gzip"})
		response = client.download_return("FLUX-2026-0001", "RET-42")

		request = self.server.requests[1]
		self.assertEqual(request["method"], "GET")
		self.assertEqual(request["path"], "/telecharger-retour/1.0/FLUX-2026-0001/RET-42")
		self.assertEqual(request["headers"]["authorization"], f"DPAELogin jeton={support.FAKE_TOKEN}")
		self.assertEqual(request["body"], b"")
		self.assertEqual(response.body, raw)
		self.assertEqual(response.header("content-type"), "application/gzip")

	def test_http_error_keeps_body(self):
		client = self.authenticated_client()
		self.server.queue(404, b"<erreur>retour purge</erreur>")
		with self.assertRaises(dpae.DpaeHttpError) as raised:
			client.download_return("FLUX-1", "RET-1")
		self.assertEqual(raised.exception.status, 404)
		self.assertIn(b"retour purge", raised.exception.body)


class TestServiceParameters(ClientTestCase):
	"""Parameters are validated and encoded before any URL is built."""

	def test_iso_dates_are_refused_without_network(self):
		client = self.authenticated_client()
		before = len(self.server.requests)
		for value in (
			"2026-01-05",
			"2026-1-5",
			"05/01/2026",
			"2026010512300",
			"20261305123000",
			"",
			None,
			"20260105123000/../x",
		):
			with self.subTest(value=value), self.assertRaises(dpae.DpaeRequestError):
				client.list_returns_by_declarant(value)
		self.assertEqual(len(self.server.requests), before)

	def test_invalid_end_date_is_refused(self):
		client = self.authenticated_client()
		with self.assertRaises(dpae.DpaeRequestError):
			client.list_returns_by_declarant("20260105123000", "20260205126000")

	def test_over_long_identifiers_are_refused(self):
		client = self.authenticated_client()
		before = len(self.server.requests)
		with self.assertRaises(dpae.DpaeRequestError):
			client.list_returns_by_flux("F" * 51)
		with self.assertRaises(dpae.DpaeRequestError):
			client.download_return("F", "R" * 11)
		for value in ("", None):
			with self.subTest(value=value), self.assertRaises(dpae.DpaeRequestError):
				client.list_returns_by_flux(value)
		self.assertEqual(len(self.server.requests), before)

	def test_traversal_tokens_are_refused(self):
		client = self.authenticated_client()
		before = len(self.server.requests)
		for value in (".", ".."):
			with self.subTest(value=value), self.assertRaises(dpae.DpaeRequestError):
				client.list_returns_by_flux(value)
		self.assertEqual(len(self.server.requests), before)

	def test_spaces_and_slashes_travel_percent_encoded(self):
		# The identifiers are opaque: a space or a slash is encoded, not refused.
		client = self.authenticated_client()
		self.server.queue(200, b"<retours/>")
		client.list_returns_by_flux("FLUX 2026/01")
		self.assertEqual(self.server.requests[1]["path"], "/lister-retours-flux/1.0/FLUX%202026%2F01")

	def test_accepted_identifiers_stay_in_one_path_segment(self):
		client = self.authenticated_client()
		self.server.queue(200, b"<retours/>")
		client.list_returns_by_flux("FLUX_2026.01-01")
		self.assertEqual(self.server.requests[1]["path"], "/lister-retours-flux/1.0/FLUX_2026.01-01")

	def test_returns_require_a_token(self):
		client = _client(self.server)
		with self.assertRaises(dpae.DpaeAuthError):
			client.list_returns_by_declarant("20260105123000")
		with self.assertRaises(dpae.DpaeAuthError):
			client.list_returns_by_flux("FLUX-1")
		with self.assertRaises(dpae.DpaeAuthError):
			client.download_return("FLUX-1", "RET-1")
		self.assertEqual(self.server.requests, [])


class TestSecretHygiene(ClientTestCase):
	def test_password_and_token_never_reach_logs_or_repr(self):
		client = self.authenticated_client()
		self.server.queue(200, b"<accuse/>")
		self.server.queue(200, b"<retours/>")
		self.server.queue(200, b"<retours/>")
		self.server.queue(200, b"<retour/>")

		with support.capture_logs(LOGGER_NAME) as records:
			client.deposit(support.build_flow())
			client.list_returns_by_declarant("20260105123000")
			client.list_returns_by_flux("FLUX-1")
			client.download_return("FLUX-1", "RET-1")

		self.assertTrue(records, "the client is expected to log something")
		joined = "\n".join(records)
		self.assertNotIn(support.FAKE_PASSWORD, joined)
		self.assertNotIn(support.FAKE_TOKEN, joined)
		self.assertNotIn(support.FAKE_PASSWORD, repr(client.config))
		self.assertNotIn(support.FAKE_TOKEN, repr(client))

	def test_auth_body_is_never_logged(self):
		self.queue_auth()
		client = _client(self.server)
		with support.capture_logs(LOGGER_NAME) as records:
			client.authenticate()
		joined = "\n".join(records)
		self.assertNotIn("motdepasse", joined)
		self.assertNotIn("siret>", joined)

	def test_token_state_is_exposed_without_the_value(self):
		self.queue_auth()
		client = _client(self.server)
		self.assertIn("token=unset", repr(client))
		client.authenticate()
		self.assertIn("token=set", repr(client))
		client.clear_token()
		self.assertIn("token=unset", repr(client))


class TestNoRedirect(ClientTestCase):
	"""A 3xx answer stays an error: the flow is never replayed elsewhere."""

	def test_a_307_on_deposit_is_kept_as_an_error(self):
		client = self.authenticated_client()
		self.server.queue(307, b"", {"Location": "/deposer-dsn/1.0/"})
		before = len(self.server.requests)
		with self.assertRaises(dpae.DpaeHttpError) as raised:
			client.deposit(support.build_flow())
		self.assertEqual(raised.exception.status, 307)
		# The refused deposit was sent once; nothing was replayed on the target.
		self.assertEqual(len(self.server.requests), before + 1)
		self.assertEqual(self.server.requests[-1]["path"], "/deposer-dsn/1.0/")

	def test_every_documented_redirect_code_is_refused(self):
		for code in (301, 302, 303, 307, 308):
			with self.subTest(code=code):
				server = support.LoopbackServer().__enter__()
				self.addCleanup(server.__exit__, None, None, None)
				server.queue(200, b"<reponse><jeton>%s</jeton></reponse>" % support.FAKE_TOKEN.encode())
				client = dpae.DpaeClient(support.fictional_config(server.base_url))
				client.authenticate()
				server.queue(code, b"", {"Location": f"{server.base_url}/deposer-dsn/1.0/"})
				before = len(server.requests)
				with self.assertRaises(dpae.DpaeHttpError) as raised:
					client.deposit(support.build_flow())
				self.assertEqual(raised.exception.status, code)
				self.assertEqual(len(server.requests), before + 1)
				self.assertEqual(len(server.requests), 2, "no second hop to the Location")

	def test_a_redirect_on_a_get_is_also_kept_as_an_error(self):
		client = self.authenticated_client()
		self.server.queue(302, b"", {"Location": "/ailleurs"})
		before = len(self.server.requests)
		with self.assertRaises(dpae.DpaeHttpError) as raised:
			client.list_returns_by_declarant("20260105123000")
		self.assertEqual(raised.exception.status, 302)
		self.assertEqual(len(self.server.requests), before + 1)
		self.assertNotIn("/ailleurs", [r["path"] for r in self.server.requests])

	def test_authentication_is_not_redirected_either(self):
		self.server.queue(307, b"", {"Location": "/authentifier_dpae"})
		client = _client(self.server)
		with self.assertRaises(dpae.DpaeHttpError) as raised:
			client.authenticate()
		self.assertEqual(raised.exception.status, 307)
		self.assertFalse(client.has_token)
		self.assertEqual(len(self.server.requests), 1)


class TestCompressedResponses(ClientTestCase):
	"""A gzip answer is inflated within a configurable bound."""

	DOCUMENT = b"<retours><retour code='AR'/></retours>"

	def test_a_gzip_answer_is_decoded(self):
		client = self.authenticated_client()
		self.server.queue(200, gzip.compress(self.DOCUMENT, mtime=0), {"Content-Encoding": "gzip"})
		response = client.list_returns_by_declarant("20260105123000")

		self.assertTrue(response.is_compressed)
		self.assertEqual(response.body, gzip.compress(self.DOCUMENT, mtime=0))
		self.assertEqual(response.payload, self.DOCUMENT)
		self.assertEqual(response.text, self.DOCUMENT.decode())
		self.assertIn("<retour", response.text)

	def test_a_plain_answer_is_not_touched(self):
		client = self.authenticated_client()
		self.server.queue(200, self.DOCUMENT, {"Content-Type": "application/xml"})
		response = client.list_returns_by_declarant("20260105123000")
		self.assertFalse(response.is_compressed)
		self.assertIsNone(response.content)
		self.assertEqual(response.payload, self.DOCUMENT)

	def test_a_gzip_deposit_answer_is_decoded_too(self):
		client = self.authenticated_client()
		self.server.queue(200, gzip.compress(b"<accuse>ok</accuse>", mtime=0), {"Content-Encoding": "gzip"})
		response = client.deposit(support.build_flow())
		self.assertEqual(response.text, "<accuse>ok</accuse>")

	def _client_with_bound(self, limit):
		"""A client whose bound is small enough to be reached by the fixtures.

		The token document is kept tiny on purpose: the bound applies to every
		answer, authentication included, so a 51-byte token document would mask the
		payload under test.
		"""

		self.server.queue(200, b"<jeton>t</jeton>")
		return _client(self.server, max_response_bytes=limit)

	def test_an_inflated_body_beyond_the_bound_is_refused(self):
		client = self._client_with_bound(4096)
		# 1 MiB of zeros compresses to about 1 KiB: a classic zip bomb shape.
		inflated = b"0" * (1024 * 1024)
		bomb = gzip.compress(inflated, mtime=0)
		self.assertLess(len(bomb), len(inflated))
		self.assertLess(len(bomb), 4096, "the compressed body itself must fit the bound")
		client.authenticate()
		self.server.queue(200, bomb, {"Content-Encoding": "gzip"})
		with self.assertRaises(dpae.DpaeResponseError) as raised:
			client.list_returns_by_declarant("20260105123000")
		self.assertIn("bound", str(raised.exception))

	def test_the_bound_is_configurable(self):
		payload = gzip.compress(self.DOCUMENT, mtime=0)
		with self.subTest(bound="wide enough"):
			client = self._client_with_bound(len(payload) + 1)
			client.authenticate()
			self.server.queue(200, payload, {"Content-Encoding": "gzip"})
			self.assertEqual(
				client.list_returns_by_declarant("20260105123000").payload, self.DOCUMENT
			)
		with self.subTest(bound="one byte short"):
			client = self._client_with_bound(len(self.DOCUMENT) - 1)
			client.authenticate()
			self.server.queue(200, payload, {"Content-Encoding": "gzip"})
			with self.assertRaises(dpae.DpaeResponseError):
				client.list_returns_by_declarant("20260105123000")

	def test_an_uncompressed_body_beyond_the_bound_is_refused(self):
		client = self._client_with_bound(32)
		client.authenticate()
		self.server.queue(200, b"x" * 64)
		with self.assertRaises(dpae.DpaeResponseError):
			client.list_returns_by_declarant("20260105123000")

	def test_a_payload_announced_as_gzip_but_broken_is_refused(self):
		client = self.authenticated_client()
		self.server.queue(200, b"not gzip at all", {"Content-Encoding": "gzip"})
		with self.assertRaises(dpae.DpaeResponseError):
			client.list_returns_by_declarant("20260105123000")

	def test_a_truncated_gzip_answer_is_refused_at_every_cut(self):
		"""A stream cut before its final block yields bytes without raising.

		``zlib`` reports the cut through ``decompressor.eof``, so the guard has to
		assert that flag: without it the caller receives a partial document. A cut
		of one or five bytes can still inflate the whole payload here, which is
		exactly why the flag — not the output length — is the criterion.
		"""

		payload = gzip.compress(self.DOCUMENT, mtime=0)
		self.assertGreater(len(payload), 10)
		for cut in (1, 5, 10):
			with self.subTest(cut=cut):
				client = self.authenticated_client()
				self.server.queue(200, payload[:-cut], {"Content-Encoding": "gzip"})
				with self.assertRaises(dpae.DpaeResponseError) as raised:
					client.list_returns_by_declarant("20260105123000")
				self.assertIn("truncated", str(raised.exception))

	def test_a_truncated_gzip_deposit_answer_is_refused_too(self):
		payload = gzip.compress(b"<accuse>ok</accuse>", mtime=0)
		client = self.authenticated_client()
		self.server.queue(200, payload[:-5], {"Content-Encoding": "gzip"})
		with self.assertRaises(dpae.DpaeResponseError):
			client.deposit(support.build_flow())

	def test_an_empty_gzip_answer_is_refused_as_truncated(self):
		# A body announced as gzip but carrying no complete member is not a
		# document either: it is refused rather than returned empty.
		client = self.authenticated_client()
		self.server.queue(200, b"", {"Content-Encoding": "gzip"})
		with self.assertRaises(dpae.DpaeResponseError):
			client.list_returns_by_declarant("20260105123000")

	def test_an_unknown_content_encoding_is_refused(self):
		client = self.authenticated_client()
		self.server.queue(200, b"<retours/>", {"Content-Encoding": "deflate"})
		with self.assertRaises(dpae.DpaeResponseError):
			client.list_returns_by_declarant("20260105123000")


class TestAcceptEncoding(ClientTestCase):
	"""Every call states ``Accept-Encoding: gzip``, never urllib's ``identity``.

	The guide NAT/5492 documents gzip answers; urllib adds
	``Accept-Encoding: identity`` to a request that sets no such header, so the
	annotation is checked on the wire for each service.
	"""

	def test_authentication_states_gzip(self):
		self.authenticated_client()
		self.assertEqual(self.server.requests[0]["headers"].get("accept-encoding"), "gzip")

	def test_deposit_states_gzip(self):
		client = self.authenticated_client()
		self.server.queue(200, b"<accuse/>")
		client.deposit(support.build_flow())
		self.assertEqual(self.server.requests[1]["headers"].get("accept-encoding"), "gzip")

	def test_every_get_states_gzip(self):
		client = self.authenticated_client()
		self.server.queue(200, b"<retours/>")
		client.list_returns_by_declarant("20260105123000")
		self.server.queue(200, b"<retours/>")
		client.list_returns_by_flux("FLUX1")
		self.server.queue(200, b"<retour/>")
		client.download_return("FLUX1", "1")

		get_requests = [r for r in self.server.requests if r["method"] == "GET"]
		self.assertEqual(len(get_requests), 3)
		for request in get_requests:
			with self.subTest(path=request["path"]):
				self.assertEqual(request["headers"].get("accept-encoding"), "gzip")

	def test_no_request_falls_back_to_identity(self):
		client = self.authenticated_client()
		self.server.queue(200, b"<accuse/>")
		client.deposit(support.build_flow())
		self.server.queue(200, b"<retours/>")
		client.list_returns_by_declarant("20260105123000")

		for request in self.server.requests:
			value = request["headers"].get("accept-encoding", "")
			with self.subTest(path=request["path"]):
				self.assertNotEqual(value.strip().lower(), "identity")


class TestDepositStructuralRefusals(ClientTestCase):
	"""Root, nesting and multiplicity are checked before any network call."""

	MARKER = b"FR_DUE_Upload.Test.Indicator"

	def _payloads(self):
		marker = self.MARKER
		return {
			"root": b"<F><" + marker + b">1</" + marker + b"></F>",
			"root-wrapped": b"<Flux><FR_DUE_Upload><" + marker + b">1</" + marker
			+ b"></FR_DUE_Upload></Flux>",
			"nested": b"<FR_DUE_Upload><FR_DuesGroup><" + marker + b">1</" + marker
			+ b"></FR_DuesGroup></FR_DUE_Upload>",
			"multiple": b"<FR_DUE_Upload><" + marker + b">1</" + marker + b"><" + marker
			+ b">1</" + marker + b"></FR_DUE_Upload>",
		}

	def test_each_structural_defect_is_refused_before_the_network(self):
		client = self.authenticated_client(allow_real_deposit=True)
		before = len(self.server.requests)
		for label, payload in self._payloads().items():
			with self.subTest(case=label), self.assertRaises(dpae.DpaePayloadError):
				client.deposit(payload)
		self.assertEqual(len(self.server.requests), before)

	def test_a_nested_real_indicator_cannot_smuggle_a_real_flow(self):
		# The nested copy is refused even when the direct one says "test".
		client = self.authenticated_client(allow_real_deposit=True)
		marker = self.MARKER
		payload = (
			b"<FR_DUE_Upload><" + marker + b">1</" + marker + b"><FR_DuesGroup><" + marker
			+ b">120</" + marker + b"></FR_DuesGroup></FR_DUE_Upload>"
		)
		before = len(self.server.requests)
		with self.assertRaises(dpae.DpaePayloadError):
			client.deposit(payload)
		self.assertEqual(len(self.server.requests), before)


if __name__ == "__main__":
	unittest.main()
