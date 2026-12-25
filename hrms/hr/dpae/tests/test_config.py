# License: GNU General Public License v3. See license.txt

"""Configuration tests: guide defaults, endpoints, optional concentrator port."""

from __future__ import annotations

import unittest

import dpae_test_support as support

dpae = support.load_package()


def _config(**overrides):
	values = {
		"siret": "99999999999999",
		"nom": "FICTIF",
		"prenom": "Camille",
		"motdepasse": support.FAKE_PASSWORD,
	}
	values.update(overrides)
	return dpae.DpaeConfig(**values)


class TestGuideDefaults(unittest.TestCase):
	def test_service_table_matches_the_guide(self):
		self.assertEqual(dpae.DEFAULT_AUTH_URL, "https://mon.urssaf.fr/authentifier_dpae")
		self.assertEqual(dpae.DEFAULT_DEPOSIT_URL, "https://depot.dpae-edi.urssaf.fr")
		self.assertEqual(dpae.DEFAULT_CONSULT_URL, "https://consultation.dpae-edi.urssaf.fr")
		self.assertEqual(dpae.DEFAULT_DOWNLOAD_URL, "https://telechargement.dpae-edi.urssaf.fr")

	def test_documented_resource_paths(self):
		self.assertEqual(dpae.DEPOSIT_PATH, "/deposer-dsn/1.0/")
		self.assertEqual(dpae.CONSULT_PATH, "/consulter-retours-dsn/1.0/")
		self.assertEqual(dpae.DOWNLOAD_PATH, "/telecharger-retour-dsn/1.0/")

	def test_indicators_and_service_codes(self):
		self.assertEqual(dpae.TEST_INDICATOR, "1")
		self.assertEqual(dpae.REAL_INDICATOR, "120")
		self.assertEqual(dpae.SERVICE_DIRECT, "25")
		self.assertEqual(dpae.SERVICE_CONCENTRATOR, "98")
		self.assertEqual(dpae.CONCENTRATOR_PORT, 8443)

	def test_default_endpoints(self):
		config = _config()
		self.assertEqual(config.auth_endpoint(), "https://mon.urssaf.fr/authentifier_dpae")
		self.assertEqual(config.deposit_endpoint(), "https://depot.dpae-edi.urssaf.fr/deposer-dsn/1.0/")
		self.assertEqual(
			config.consult_endpoint(), "https://consultation.dpae-edi.urssaf.fr/consulter-retours-dsn/1.0/"
		)
		self.assertEqual(
			config.download_endpoint(),
			"https://telechargement.dpae-edi.urssaf.fr/telecharger-retour-dsn/1.0/",
		)
		self.assertEqual(config.service, "25")
		self.assertFalse(config.allow_real_deposit)


class TestConcentratorPort(unittest.TestCase):
	def test_port_applies_to_deposit_consult_and_download(self):
		config = _config(service="98", concentrator_port=8443)
		self.assertEqual(config.deposit_endpoint(), "https://depot.dpae-edi.urssaf.fr:8443/deposer-dsn/1.0/")
		self.assertEqual(
			config.consult_endpoint(),
			"https://consultation.dpae-edi.urssaf.fr:8443/consulter-retours-dsn/1.0/",
		)
		self.assertEqual(
			config.download_endpoint(),
			"https://telechargement.dpae-edi.urssaf.fr:8443/telecharger-retour-dsn/1.0/",
		)

	def test_port_never_applies_to_authentication(self):
		config = _config(service="98", concentrator_port=8443)
		self.assertEqual(config.auth_endpoint(), "https://mon.urssaf.fr/authentifier_dpae")

	def test_port_is_optional_for_a_direct_declarant(self):
		self.assertIsNone(_config().concentrator_port)
		self.assertNotIn(":8443", _config().deposit_endpoint())


class TestConfigValidation(unittest.TestCase):
	def test_siret_must_be_fourteen_digits(self):
		for value in ("", "1234", "9999999999999A", "999999999999999"):
			with self.subTest(siret=value), self.assertRaises(dpae.DpaeConfigError):
				_config(siret=value)

	def test_service_must_be_documented(self):
		self.assertEqual(_config(service="98").service, "98")
		for value in ("", "99", "025", "direct"):
			with self.subTest(service=value), self.assertRaises(dpae.DpaeConfigError):
				_config(service=value)

	def test_credentials_must_be_present(self):
		for name in ("nom", "prenom", "motdepasse"):
			with self.subTest(field=name), self.assertRaises(dpae.DpaeConfigError):
				_config(**{name: "  "})

	def test_port_and_timeout_bounds(self):
		for port in (0, 70000, -1, "8443", True):
			with self.subTest(port=port), self.assertRaises(dpae.DpaeConfigError):
				_config(concentrator_port=port)
		for timeout in (0, -1, "30"):
			with self.subTest(timeout=timeout), self.assertRaises(dpae.DpaeConfigError):
				_config(timeout=timeout)

	def test_paths_must_be_absolute(self):
		with self.assertRaises(dpae.DpaeConfigError):
			_config(deposit_path="deposer-dsn/1.0/")

	def test_password_is_not_reachable_through_repr(self):
		config = _config()
		self.assertNotIn(support.FAKE_PASSWORD, repr(config))
		self.assertNotIn(support.FAKE_PASSWORD, str(config))


class TestBuildEndpoint(unittest.TestCase):
	def test_base_with_path_is_kept(self):
		self.assertEqual(
			dpae.build_endpoint("http://127.0.0.1:8080/gateway", "/deposer-dsn/1.0/"),
			"http://127.0.0.1:8080/gateway/deposer-dsn/1.0/",
		)

	def test_port_override_replaces_the_base_port(self):
		self.assertEqual(
			dpae.build_endpoint("https://depot.dpae-edi.urssaf.fr:4430", "/deposer-dsn/1.0/", 8443),
			"https://depot.dpae-edi.urssaf.fr:8443/deposer-dsn/1.0/",
		)

	def test_invalid_base_is_refused(self):
		for base in ("", "   ", "depot.dpae-edi.urssaf.fr", "ftp://host"):
			with self.subTest(base=base), self.assertRaises(dpae.DpaeConfigError):
				dpae.build_endpoint(base, "/deposer-dsn/1.0/")


if __name__ == "__main__":
	unittest.main()
