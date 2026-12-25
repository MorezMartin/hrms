# License: GNU General Public License v3. See license.txt

"""Transport tests against a real HTTP server bound to 127.0.0.1."""

from __future__ import annotations

import gzip
import logging
import socket
import unittest

import dpae_test_support as support

dpae = support.load_package()

LOGGER_NAME = "hrms.hr.dpae"


def _client(server, **overrides):
	client = dpae.DpaeClient(
		support.fictional_config(server.base_url, **overrides), logging.getLogger(LOGGER_NAME)
	)
	return client


class ClientTestCase(unittest.TestCase):
	def setUp(self):
		self.server = support.LoopbackServer().__enter__()
		self.addCleanup(self.server.__exit__, None, None, None)

	def queue_auth(self, body: bytes | None = None):
		self.server.queue(200, body or b"<reponse><jeton>%s</jeton></reponse>" % support.FAKE_TOKEN.encode())


class TestAuthentication(ClientTestCase):
	def test_posts_the_five_documented_fields(self):
		self.queue_auth()
		client = _client(self.server)
		self.assertIsNone(client.authenticate())

		self.assertEqual(len(self.server.requests), 1)
		request = self.server.requests[0]
		self.assertEqual(request["method"], "POST")
		self.assertEqual(request["path"], "/authentifier_dpae")
		self.assertNotIn("authorization", request["headers"])
		self.assertEqual(request["headers"]["content-type"], "text/plain")

		body = request["body"].decode("ISO-8859-1")
		for name, value in (
			("siret", "99999999999999"),
			("nom", "FICTIF"),
			("prenom", "Camille"),
			("motdepasse", support.FAKE_PASSWORD),
			("service", "25"),
		):
			self.assertIn(f"<{name}>{value}</{name}>", body)
		self.assertTrue(client.has_token)

	def test_concentrator_uses_service_98(self):
		self.queue_auth()
		client = _client(self.server, service=dpae.SERVICE_CONCENTRATOR)
		client.authenticate()
		self.assertIn(b"<service>98</service>", self.server.requests[0]["body"])

	def test_token_is_sent_back_as_dpaelogin(self):
		self.queue_auth()
		self.server.queue(200, b"<accuse/>")
		client = _client(self.server)
		client.authenticate()
		client.deposit(dpae.build_dpae_xml(support.fictional_dues()))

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
		self.payload = dpae.build_dpae_xml(support.fictional_dues())

	def test_gzip_body_headers_and_path(self):
		self.queue_auth()
		self.server.queue(200, b"<accuse>ok</accuse>")
		client = _client(self.server)
		client.authenticate()
		response = client.deposit(self.payload)

		self.assertEqual(response.status, 200)
		request = self.server.requests[1]
		self.assertEqual(request["path"], "/deposer-dsn/1.0/")
		self.assertEqual(request["headers"]["content-type"], "text/plain")
		self.assertEqual(request["headers"]["content-encoding"], "gzip")
		self.assertEqual(request["body"][:2], b"\x1f\x8b")
		self.assertEqual(gzip.decompress(request["body"]), self.payload)

	def test_deposit_accepts_str_payload(self):
		self.queue_auth()
		self.server.queue(200, b"<accuse/>")
		client = _client(self.server)
		client.authenticate()
		client.deposit(self.payload.decode("ISO-8859-1"))
		self.assertEqual(gzip.decompress(self.server.requests[1]["body"]), self.payload)

	def test_deposit_without_token_does_not_reach_the_network(self):
		client = _client(self.server)
		with self.assertRaises(dpae.DpaeAuthError):
			client.deposit(self.payload)
		self.assertEqual(self.server.requests, [])

	def test_real_flow_is_refused_by_default(self):
		self.queue_auth()
		client = _client(self.server)
		client.authenticate()
		real_payload = dpae.build_dpae_xml(support.fictional_dues(), mode="real")
		before = len(self.server.requests)
		with self.assertRaises(dpae.DpaeConfigError):
			client.deposit(real_payload)
		self.assertEqual(len(self.server.requests), before, "a refused deposit must not be sent")

	def test_real_flow_requires_an_explicit_flag(self):
		self.queue_auth()
		self.server.queue(200, b"<accuse/>")
		client = _client(self.server, allow_real_deposit=True)
		client.authenticate()
		client.deposit(dpae.build_dpae_xml(support.fictional_dues(), mode="real"))
		self.assertIn(b">120<", gzip.decompress(self.server.requests[1]["body"]))

	def test_http_error_keeps_status_and_body(self):
		self.queue_auth()
		self.server.queue(500, b"<erreur>service indisponible</erreur>")
		client = _client(self.server)
		client.authenticate()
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


class TestReturns(ClientTestCase):
	def test_consultation_path_and_authorization(self):
		self.queue_auth()
		self.server.queue(200, b'<retours><retour code="AR"/></retours>')
		client = _client(self.server)
		client.authenticate()
		response = client.consult_returns("<demande/>")

		request = self.server.requests[1]
		self.assertEqual(request["path"], "/consulter-retours-dsn/1.0/")
		self.assertEqual(request["headers"]["authorization"], f"DPAELogin jeton={support.FAKE_TOKEN}")
		self.assertEqual(request["body"], b"<demande/>")
		self.assertEqual(response.status, 200)
		self.assertIn("<retours>", response.text)

	def test_consultation_without_body(self):
		self.queue_auth()
		self.server.queue(200, b"<retours/>")
		client = _client(self.server)
		client.authenticate()
		client.consult_returns()
		self.assertEqual(self.server.requests[1]["body"], b"")

	def test_download_path_and_raw_body(self):
		self.queue_auth()
		raw = gzip.compress(b'<retour code="AR"/>', mtime=0)
		self.server.queue(200, raw, {"Content-Type": "application/gzip"})
		client = _client(self.server)
		client.authenticate()
		response = client.download_return("<demande/>")

		request = self.server.requests[1]
		self.assertEqual(request["path"], "/telecharger-retour-dsn/1.0/")
		self.assertEqual(request["headers"]["authorization"], f"DPAELogin jeton={support.FAKE_TOKEN}")
		self.assertEqual(response.body, raw)
		self.assertEqual(response.header("content-type"), "application/gzip")

	def test_download_http_error_keeps_body(self):
		self.queue_auth()
		self.server.queue(404, b"<erreur>retour purge</erreur>")
		client = _client(self.server)
		client.authenticate()
		with self.assertRaises(dpae.DpaeHttpError) as raised:
			client.download_return()
		self.assertEqual(raised.exception.status, 404)
		self.assertIn(b"retour purge", raised.exception.body)

	def test_returns_require_a_token(self):
		client = _client(self.server)
		with self.assertRaises(dpae.DpaeAuthError):
			client.consult_returns()
		with self.assertRaises(dpae.DpaeAuthError):
			client.download_return()
		self.assertEqual(self.server.requests, [])


class TestSecretHygiene(ClientTestCase):
	def test_password_and_token_never_reach_logs_or_repr(self):
		self.queue_auth()
		self.server.queue(200, b"<accuse/>")
		self.server.queue(200, b"<retours/>")
		self.server.queue(200, b"<retour/>")

		config = support.fictional_config(self.server.base_url)
		client = dpae.DpaeClient(config, logging.getLogger(LOGGER_NAME))

		with support.capture_logs(LOGGER_NAME) as records:
			client.authenticate()
			client.deposit(dpae.build_dpae_xml(support.fictional_dues()))
			client.consult_returns("<demande/>")
			client.download_return("<demande/>")

		self.assertTrue(records, "the client is expected to log something")
		joined = "\n".join(records)
		self.assertNotIn(support.FAKE_PASSWORD, joined)
		self.assertNotIn(support.FAKE_TOKEN, joined)
		self.assertNotIn(support.FAKE_PASSWORD, repr(config))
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


if __name__ == "__main__":
	unittest.main()
