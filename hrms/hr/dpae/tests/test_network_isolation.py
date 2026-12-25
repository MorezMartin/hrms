# License: GNU General Public License v3. See license.txt

"""Proof that the suite and the imported package stay strictly offline.

Importing this module installs a process-wide guard that refuses every
non-loopback socket connection and DNS resolution. Discovery imports all test
modules before running the first test, so the whole suite runs under that guard:
any accidental call to ``urssaf.fr`` would fail loudly here instead of silently
reaching the network.
"""

from __future__ import annotations

import os
import subprocess
import sys
import unittest

import dpae_test_support as support

dpae = support.load_package()

BLOCKED = support.install_external_network_guard()


class TestNoExternalCall(unittest.TestCase):
	def test_defaults_are_the_guide_values_nothing_else(self):
		# Read-only comparison: these strings are never contacted by the tests.
		hosts = {
			dpae.DEFAULT_AUTH_URL,
			dpae.DEFAULT_DEPOSIT_URL,
			dpae.DEFAULT_CONSULT_URL,
			dpae.DEFAULT_DOWNLOAD_URL,
		}
		for url in hosts:
			self.assertTrue(url.startswith("https://"))
		self.assertEqual(
			[url for url in hosts if "api.urssaf.fr" in url],
			[],
			"no api.urssaf.fr host is documented for DPAE",
		)
		self.assertIn("https://mon.urssaf.fr/authentifier_dpae", hosts)

	def test_full_flow_only_touches_loopback(self):
		with support.LoopbackServer() as server:
			client = dpae.DpaeClient(support.fictional_config(server.base_url))
			server.queue(200, b"<reponse><jeton>%s</jeton></reponse>" % support.FAKE_TOKEN.encode())
			server.queue(200, b"<accuse/>")
			server.queue(200, b"<retours/>")
			server.queue(200, b"<retours/>")
			server.queue(200, b"<retour/>")

			client.authenticate()
			client.deposit(support.build_flow())
			client.list_returns_by_declarant("20260105123000", "20260205123000")
			client.list_returns_by_flux("FLUX-1")
			client.download_return("FLUX-1", "RET-1")

			self.assertEqual(len(server.requests), 5)
			self.assertEqual(
				[request["method"] for request in server.requests],
				["POST", "POST", "GET", "GET", "GET"],
			)
			for request in server.requests:
				self.assertTrue(request["path"].startswith("/"))

		self.assertEqual(BLOCKED, [], f"the suite tried to reach: {BLOCKED}")

	def test_import_and_construction_make_no_network_call(self):
		script = "\n".join(
			[
				"import socket, sys, urllib.request",
				f"sys.path.insert(0, {support.TESTS_DIR!r})",
				"import dpae_test_support as support",
				"def boom(*args, **kwargs):",
				"    raise AssertionError('network call attempted during import')",
				"socket.socket.connect = boom",
				"socket.create_connection = boom",
				"socket.getaddrinfo = boom",
				"urllib.request.urlopen = boom",
				"package = support.load_package()",
				"assert package.build_dpae_xml is not None",
				"config = package.DpaeConfig(",
				"    siret='99999999999999', nom='FICTIF', prenom='Camille', motdepasse='fictif-loopback'",
				")",
				"client = package.DpaeClient(config)",
				"assert client.has_token is False",
				"print('NO_NETWORK_AT_IMPORT')",
			]
		)
		result = subprocess.run(
			[sys.executable, "-c", script],
			capture_output=True,
			text=True,
			timeout=120,
			cwd=support.TESTS_DIR,
			env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
		)
		self.assertEqual(result.returncode, 0, f"stdout={result.stdout!r} stderr={result.stderr!r}")
		self.assertIn("NO_NETWORK_AT_IMPORT", result.stdout)

	def test_package_imports_no_frappe_module(self):
		sources = [
			os.path.join(support.PACKAGE_DIR, name)
			for name in sorted(os.listdir(support.PACKAGE_DIR))
			if name.endswith(".py")
		]
		self.assertTrue(sources)
		for path in sources:
			with open(path, encoding="utf-8") as handle:
				content = handle.read()
			with self.subTest(module=os.path.basename(path)):
				self.assertNotIn("import frappe", content)
				self.assertNotIn("from frappe", content)

	def test_return_services_take_path_parameters_not_a_body(self):
		# The return services are GET with path parameters: their signatures carry
		# dates and identifiers, never a request payload.
		import inspect

		def parameters(name):
			return list(inspect.signature(getattr(dpae.DpaeClient, name)).parameters)

		self.assertEqual(parameters("list_returns_by_declarant"), ["self", "date_debut", "date_fin"])
		self.assertEqual(parameters("list_returns_by_flux"), ["self", "id_flux"])
		self.assertEqual(parameters("download_return"), ["self", "id_flux", "id_retour"])
		self.assertFalse(hasattr(dpae.DpaeClient, "consult_returns"))


def tearDownModule():
	if BLOCKED:
		raise AssertionError(f"tests attempted external network access: {BLOCKED}")


if __name__ == "__main__":
	unittest.main()
