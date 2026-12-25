# License: GNU General Public License v3. See license.txt

"""Red controls: each test pins a defect of the previous delivery.

Every test here is written so that it **fails on commit 2cafaf0** — the delivery
rejected by the architect — and passes on the corrected one. Read as a list, they
say what used to be wrong:

* authentication announced ``Content-Type: text/plain`` instead of
  ``application/xml``, and its root element was presented as confirmed;
* consultation and download were POST requests carrying a body, on invented
  resources (``/consulter-retours-dsn``, ``/telecharger-retour-dsn``) instead of
  the documented GET resources with path parameters;
* validation ignored the ``NAT/5491`` rules: NIR forced to 13 digits only (no 15
  character form, no ``2A``/``2B``), birth department optional, no contract type
  restriction, occupational health service always mandatory (even for a CTT), no
  hire-date window, and several employees accepted in one unit flow.

They are replayed against the previous implementation with
``DPAE_PACKAGE_DIR=<old package> python3 -m unittest ... -p 'test_red_controls.py'``;
the support module then drops the fields and keywords that implementation did not
have, so a control fails on behaviour rather than crashing on a missing symbol.
"""

from __future__ import annotations

import unittest

import dpae_test_support as support

dpae = support.load_package()

GROUP = "employee_groups[0]"
LOGGER_NAME = "hrms.hr.dpae"


def _dues():
	dues = support.official_example_dues()
	return dues


def _fields(issues):
	return [issue.field for issue in issues]


class RedTransportCase(unittest.TestCase):
	def setUp(self):
		self.server = support.LoopbackServer().__enter__()
		self.addCleanup(self.server.__exit__, None, None, None)

	def authenticated(self, **overrides):
		self.server.queue(200, b"<reponse><jeton>%s</jeton></reponse>" % support.FAKE_TOKEN.encode())
		client = dpae.DpaeClient(support.fictional_config(self.server.base_url, **overrides))
		client.authenticate()
		return client

	def require(self, client, name):
		"""Fail cleanly when the service is missing (it was, on the old delivery)."""

		method = getattr(client, name, None)
		self.assertIsNotNone(method, f"service {name} is missing")
		return method


class TestRedAuthenticationHeader(RedTransportCase):
	def test_authentication_declares_application_xml(self):
		# Red on 2cafaf0: the header was "text/plain".
		self.authenticated()
		request = self.server.requests[0]
		self.assertEqual(request["headers"]["content-type"], "application/xml")
		self.assertNotEqual(request["headers"]["content-type"], "text/plain")

	def test_default_root_element_is_a_hypothesis_and_stays_configurable(self):
		# Red on 2cafaf0: the root was hard-coded and documented as confirmed.
		client = dpae.DpaeClient(
			support.fictional_config(self.server.base_url, auth_root_element="Authentification")
		)
		self.server.queue(200, b"<reponse><jeton>%s</jeton></reponse>" % support.FAKE_TOKEN.encode())
		client.authenticate()
		self.assertIn(b"<Authentification>", self.server.requests[0]["body"])
		self.assertNotIn(b"<Authentication>", self.server.requests[0]["body"])


class TestRedConsultationIsNotAPost(RedTransportCase):
	def test_declarant_consultation_is_a_bodyless_get(self):
		# Red on 2cafaf0: POST on /consulter-retours-dsn/1.0/ with a body.
		client = self.authenticated()
		consult = self.require(client, "list_returns_by_declarant")
		self.server.queue(200, b"<retours/>")
		consult("2026-01-05", "2026-02-05")

		request = self.server.last_request
		self.assertEqual(request["method"], "GET")
		self.assertEqual(request["path"], "/lister-retours-declarant/1.0/2026-01-05/2026-02-05")
		self.assertEqual(request["body"], b"")

	def test_flow_consultation_is_a_bodyless_get(self):
		# Red on 2cafaf0: the /lister-retours-flux resource did not exist.
		client = self.authenticated()
		consult = self.require(client, "list_returns_by_flux")
		self.server.queue(200, b"<retours/>")
		consult("FLUX-1")

		request = self.server.last_request
		self.assertEqual(request["method"], "GET")
		self.assertEqual(request["path"], "/lister-retours-flux/1.0/FLUX-1")
		self.assertEqual(request["body"], b"")

	def test_download_is_a_get_with_two_path_parameters(self):
		# Red on 2cafaf0: POST on /telecharger-retour-dsn/1.0/ with a body, so the
		# method took a payload instead of the two identifiers.
		import inspect

		client = self.authenticated()
		download = self.require(client, "download_return")
		self.assertEqual(list(inspect.signature(download).parameters), ["id_flux", "id_retour"])
		self.server.queue(200, b"<retour/>")
		download("FLUX-1", "RET-1")

		request = self.server.last_request
		self.assertEqual(request["method"], "GET")
		self.assertEqual(request["path"], "/telecharger-retour/1.0/FLUX-1/RET-1")
		self.assertEqual(request["body"], b"")

	def test_the_legacy_post_consultation_method_is_gone(self):
		# Red on 2cafaf0: consult_returns() posted a caller-supplied body.
		client = self.authenticated()
		self.assertFalse(hasattr(client, "consult_returns"))
		self.assertTrue(hasattr(client, "list_returns_by_declarant"))


class TestRedLegacyPathsAreGone(unittest.TestCase):
	def test_declared_resources_are_the_documented_ones(self):
		# Red on 2cafaf0: the constants did not exist and the defaults were the
		# invented /consulter-retours-dsn and /telecharger-retour-dsn.
		self.assertEqual(getattr(dpae, "LIST_DECLARANT_PATH", None), "/lister-retours-declarant/1.0")
		self.assertEqual(getattr(dpae, "LIST_FLUX_PATH", None), "/lister-retours-flux/1.0")
		self.assertEqual(getattr(dpae, "DOWNLOAD_PATH", None), "/telecharger-retour/1.0")

	def test_no_default_path_points_at_an_invented_resource(self):
		config = dpae.DpaeConfig(
			siret="99999999999999", nom="FICTIF", prenom="Camille", motdepasse=support.FAKE_PASSWORD
		)
		declared = " ".join(
			(
				getattr(config, "deposit_path", ""),
				getattr(config, "list_declarant_path", ""),
				getattr(config, "list_flux_path", ""),
				getattr(config, "download_path", ""),
			)
		)
		self.assertNotIn("consulter-retours-dsn", declared)
		self.assertNotIn("telecharger-retour-dsn", declared)


class TestRedValidationNir(unittest.TestCase):
	def _employee(self, **values):
		dues = _dues()
		for name, value in values.items():
			setattr(dues.employee_groups[0].employee, name, value)
		return dues

	def test_fifteen_character_nir_is_accepted(self):
		# Red on 2cafaf0: the NIR regex was ^\d{13}$.
		self.assertEqual(support.issues_of(self._employee(nir="100000000000099", nir_key=None)), [])

	def test_corse_department_inside_the_nir_is_accepted(self):
		# Red on 2cafaf0: 2A/2B were rejected as non-digits.
		for nir in ("170012A001001", "270012B001001"):
			with self.subTest(nir=nir):
				self.assertEqual(support.issues_of(self._employee(nir=nir, nir_key="99")), [])


class TestRedValidationNAT5491(unittest.TestCase):
	def _contract(self, **values):
		dues = _dues()
		for name, value in values.items():
			setattr(dues.employee_groups[0].contract, name, value)
		return dues

	def test_birth_department_is_mandatory(self):
		# Red on 2cafaf0: birth_department_code was optional.
		dues = _dues()
		dues.employee_groups[0].employee.birth_department_code = None
		self.assertIn(f"{GROUP}.employee.birth_department_code", _fields(support.issues_of(dues)))

	def test_contract_type_is_restricted_to_1_2_3(self):
		# Red on 2cafaf0: no contract type was validated at all.
		fields = _fields(support.issues_of(self._contract(contract_type="4")))
		self.assertIn(f"{GROUP}.contract.contract_type", fields)

	def test_health_service_is_not_forced_for_a_ctt(self):
		# Red on 2cafaf0: the health service was always mandatory.
		self.assertEqual(support.issues_of(self._contract(contract_type="3", health_service_code=None)), [])

	def test_hiring_outside_the_window_is_refused(self):
		# Red on 2cafaf0: any parseable start date was accepted.
		issues = support.issues_of(self._contract(start_date="2015-01-01"))
		self.assertIn(f"{GROUP}.contract.start_date", _fields(issues))

	def test_the_2015_example_is_outside_the_window_by_default(self):
		# Red on 2cafaf0: validate_dues() ignored the registration window entirely.
		issues = dpae.validate_dues(_dues())
		self.assertIn(f"{GROUP}.contract.start_date", _fields(issues))

	def test_two_employees_in_one_flow_are_refused(self):
		# Red on 2cafaf0: multi-hire was accepted implicitly in a unit flow.
		dues = _dues()
		dues.employee_groups.append(support.official_example_dues().employee_groups[0])
		self.assertIn("employee_groups", _fields(support.issues_of(dues)))


if __name__ == "__main__":
	unittest.main()
