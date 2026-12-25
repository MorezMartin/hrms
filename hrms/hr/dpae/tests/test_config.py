# License: GNU General Public License v3. See license.txt

"""Configuration tests: guide defaults, GET endpoints, optional concentrator port."""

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

	def test_documented_resources(self):
		self.assertEqual(dpae.DEPOSIT_PATH, "/deposer-dsn/1.0/")
		self.assertEqual(dpae.LIST_DECLARANT_PATH, "/lister-retours-declarant/1.0")
		self.assertEqual(dpae.LIST_FLUX_PATH, "/lister-retours-flux/1.0")
		self.assertEqual(dpae.DOWNLOAD_PATH, "/telecharger-retour/1.0")

	def test_the_invented_legacy_paths_are_gone(self):
		defaults = " ".join(
			(
				dpae.DEPOSIT_PATH,
				dpae.LIST_DECLARANT_PATH,
				dpae.LIST_FLUX_PATH,
				dpae.DOWNLOAD_PATH,
			)
		)
		self.assertNotIn("consulter-retours-dsn", defaults)
		self.assertNotIn("telecharger-retour-dsn", defaults)

	def test_content_types_are_distinct(self):
		self.assertEqual(dpae.AUTH_CONTENT_TYPE, "application/xml")
		self.assertEqual(dpae.DEPOSIT_CONTENT_TYPE, "text/plain")
		self.assertNotEqual(dpae.AUTH_CONTENT_TYPE, dpae.DEPOSIT_CONTENT_TYPE)

	def test_indicators_service_codes_and_retention(self):
		self.assertEqual(dpae.TEST_INDICATOR, "1")
		self.assertEqual(dpae.REAL_INDICATOR, "120")
		self.assertEqual(dpae.SERVICE_DIRECT, "25")
		self.assertEqual(dpae.SERVICE_CONCENTRATOR, "98")
		self.assertEqual(dpae.CONCENTRATOR_PORT, 8443)
		self.assertEqual(dpae.CONSULTATION_RETENTION_MONTHS, 13)
		self.assertEqual(dpae.DOWNLOAD_RETENTION_MONTHS, 3)

	def test_default_endpoints(self):
		config = _config()
		self.assertEqual(config.auth_endpoint(), "https://mon.urssaf.fr/authentifier_dpae")
		self.assertEqual(config.deposit_endpoint(), "https://depot.dpae-edi.urssaf.fr/deposer-dsn/1.0/")
		self.assertEqual(
			config.list_returns_declarant_endpoint("2026-01-05"),
			"https://consultation.dpae-edi.urssaf.fr/lister-retours-declarant/1.0/2026-01-05",
		)
		self.assertEqual(
			config.list_returns_declarant_endpoint("2026-01-05", "2026-02-05"),
			"https://consultation.dpae-edi.urssaf.fr/lister-retours-declarant/1.0/2026-01-05/2026-02-05",
		)
		self.assertEqual(
			config.list_returns_flux_endpoint("FLUX-1"),
			"https://consultation.dpae-edi.urssaf.fr/lister-retours-flux/1.0/FLUX-1",
		)
		self.assertEqual(
			config.download_return_endpoint("FLUX-1", "RET-1"),
			"https://telechargement.dpae-edi.urssaf.fr/telecharger-retour/1.0/FLUX-1/RET-1",
		)
		self.assertEqual(config.service, "25")
		self.assertFalse(config.allow_real_deposit)

	def test_paths_are_configurable(self):
		config = _config(
			list_declarant_path="/retours/declarant/1.0",
			list_flux_path="/retours/flux/1.0",
			download_path="/retours/fichier/1.0",
		)
		self.assertIn(
			"/retours/declarant/1.0/2026-01-05", config.list_returns_declarant_endpoint("2026-01-05")
		)
		self.assertIn("/retours/flux/1.0/FLUX-1", config.list_returns_flux_endpoint("FLUX-1"))
		self.assertIn("/retours/fichier/1.0/F/R", config.download_return_endpoint("F", "R"))


class TestConcentratorPort(unittest.TestCase):
	def test_port_applies_to_deposit_consult_and_download(self):
		config = _config(service="98", concentrator_port=8443)
		self.assertEqual(config.deposit_endpoint(), "https://depot.dpae-edi.urssaf.fr:8443/deposer-dsn/1.0/")
		self.assertEqual(
			config.list_returns_declarant_endpoint("2026-01-05"),
			"https://consultation.dpae-edi.urssaf.fr:8443/lister-retours-declarant/1.0/2026-01-05",
		)
		self.assertEqual(
			config.list_returns_flux_endpoint("FLUX-1"),
			"https://consultation.dpae-edi.urssaf.fr:8443/lister-retours-flux/1.0/FLUX-1",
		)
		self.assertEqual(
			config.download_return_endpoint("FLUX-1", "RET-1"),
			"https://telechargement.dpae-edi.urssaf.fr:8443/telecharger-retour/1.0/FLUX-1/RET-1",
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

	def test_deposit_path_must_be_absolute(self):
		with self.assertRaises(dpae.DpaeConfigError):
			_config(deposit_path="deposer-dsn/1.0/")

	def test_parameterised_paths_reject_a_trailing_slash(self):
		for name in ("list_declarant_path", "list_flux_path", "download_path"):
			with self.subTest(field=name), self.assertRaises(dpae.DpaeConfigError):
				_config(**{name: "/retours/1.0/"})
			with self.subTest(field=name, case="relative"), self.assertRaises(dpae.DpaeConfigError):
				_config(**{name: "retours/1.0"})

	def test_auth_root_element_default_is_a_hypothesis(self):
		config = _config()
		self.assertEqual(config.auth_root_element, "Authentication")
		self.assertEqual(config.auth_root_element, dpae.DEFAULT_AUTH_ROOT_ELEMENT)
		self.assertEqual(_config(auth_root_element="Authentification").auth_root_element, "Authentification")
		for value in ("", "  ", "1bad", "bad name", "bad<name>", None, 42):
			with self.subTest(value=value), self.assertRaises(dpae.DpaeConfigError):
				_config(auth_root_element=value)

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


class TestParameterEncoding(unittest.TestCase):
	def test_dates_must_be_real_iso_days(self):
		for value in ("2026-01-05", "2024-02-29"):
			with self.subTest(value=value):
				self.assertEqual(dpae.encode_path_date(value, "d"), value)
		for value in ("2026-02-30", "2026-1-5", "05/01/2026", "", None, 20260105, "2026-01-05/x"):
			with self.subTest(value=value), self.assertRaises(dpae.DpaeRequestError):
				dpae.encode_path_date(value, "d")

	def test_identifiers_must_be_a_single_safe_segment(self):
		self.assertEqual(dpae.encode_path_id("FLUX_2026.01-01", "id"), "FLUX_2026.01-01")
		for value in ("", None, "A/B", "A B", "../x", "A?x", "A#y", "-lead"):
			with self.subTest(value=value), self.assertRaises(dpae.DpaeRequestError):
				dpae.encode_path_id(value, "id")

	def test_error_messages_name_the_parameter(self):
		with self.assertRaises(dpae.DpaeRequestError) as raised:
			dpae.encode_path_date("nope", "date_debut")
		self.assertIn("date_debut", str(raised.exception))

		with self.assertRaises(dpae.DpaeRequestError) as raised:
			dpae.encode_path_id("A/B", "id_retour")
		self.assertIn("id_retour", str(raised.exception))


if __name__ == "__main__":
	unittest.main()
