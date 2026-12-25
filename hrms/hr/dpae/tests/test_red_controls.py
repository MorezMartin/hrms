# License: GNU General Public License v3. See license.txt

"""Red controls: each test pins a defect of the previous delivery (``ab674a5``).

Every test here **fails on commit ab674a5** — the delivery rejected by the
architect — and passes on the corrected one. Read as a list, they say what used
to be wrong:

* ``CONTRACT_TYPE_LABELS`` mapped ``1`` to CDI and ``2`` to CDD, the reverse of
  NAT/5491, and the message shown to an operator repeated the inversion;
* the hire-date window was an 8-day DSN rule that also refused any past date,
  where NAT/5491 allows plus or minus one year, past dates included;
* consultation dates were ISO ``YYYY-MM-DD`` instead of the Swagger
  ``yyyyMMddHHmmss``, and the identifier parameters had no length bound: an
  over-long identifier was concatenated into the URL;
* a space or a slash in an identifier was rejected through an invented charset
  instead of being percent-encoded;
* the authentication root defaulted to ``Authentication`` instead of the
  ``identifiants`` work hypothesis, and was presented as confirmed;
* the NIR was only length- and structure-checked: the sex digit, the birth month
  and the birth year were never compared with the declared identity;
* the occupational health service accepted digits only, so the documented
  ``MT01``/``MT999`` markers were refused;
* the deposit gate searched a substring, so a namespaced real indicator slipped
  through, and a malformed or ambiguous document was read as "test" and sent.

They are replayed against the previous implementation with
``DPAE_PACKAGE_DIR=<old package> python3 -m unittest test_red_controls -v``; the
support module then drops the fields and keywords that implementation did not
have, so a control fails on behaviour rather than crashing on a missing symbol.
"""

from __future__ import annotations

import copy
import datetime
import unittest

import dpae_test_support as support

dpae = support.load_package()

GROUP = "employee_groups[0]"


def _dues():
	return support.official_example_dues()


def _fields(issues):
	return [issue.field for issue in issues]


def _employee(**values):
	dues = _dues()
	for name, value in values.items():
		setattr(dues.employee_groups[0].employee, name, value)
	return dues


def _contract(**values):
	dues = _dues()
	for name, value in values.items():
		setattr(dues.employee_groups[0].contract, name, value)
	return dues


class TestRedContractTypesAndWindow(unittest.TestCase):
	def test_the_contract_type_labels_are_not_reversed(self):
		# Red on ab674a5: {"1": "CDI", "2": "CDD"} — 1 is CDD, 2 is CDI.
		self.assertEqual(getattr(dpae, "CONTRACT_TYPE_LABELS", None), {"1": "CDD", "2": "CDI", "3": "CTT"})
		self.assertEqual(getattr(dpae, "CONTRACT_TYPE_CTT", None), "3")

	def test_the_operator_message_names_the_right_types(self):
		# Red on ab674a5: the message said "1 CDI, 2 CDD, 3 CTT".
		issues = support.issues_of(_contract(contract_type="4"))
		message = next(i.message for i in issues if i.field == f"{GROUP}.contract.contract_type")
		self.assertIn("1 CDD", message)
		self.assertIn("2 CDI", message)
		self.assertIn("3 CTT", message)

	def test_the_eight_day_window_is_gone(self):
		# Red on ab674a5: HIRE_WINDOW_DAYS = 8 was exported and enforced.
		self.assertFalse(hasattr(dpae, "HIRE_WINDOW_DAYS"))
		self.assertEqual(getattr(dpae, "HIRE_WINDOW_YEARS", None), 1)

	def test_a_past_hire_date_inside_one_year_is_accepted(self):
		# Red on ab674a5: any date before the filing was refused.
		# Filed 2015-07-10, hired 2015-01-01: six months back, legal under NAT/5491.
		self.assertEqual(support.issues_of(_contract(start_date="2015-01-01")), [])

	def test_the_exact_one_year_bounds_are_accepted(self):
		# Red on ab674a5: the 8-day window refused both of these.
		for start in ("2014-07-10", "2016-07-10"):
			with self.subTest(start=start):
				self.assertEqual(support.issues_of(_contract(start_date=start)), [])

	def test_one_day_beyond_the_past_bound_is_refused(self):
		# Red on ab674a5: the message spoke of a registration window, not a year.
		issues = support.issues_of(_contract(start_date="2014-07-09"))
		message = next(i.message for i in issues if i.field == f"{GROUP}.contract.start_date")
		self.assertIn("before the declaration date", message)
		self.assertIn("year", message)


class TestRedConsultationParameters(unittest.TestCase):
	def _config(self):
		return support.fictional_config("http://127.0.0.1")

	def test_consultation_dates_are_fourteen_digits(self):
		# Red on ab674a5: the endpoint only accepted YYYY-MM-DD.
		config = self._config()
		try:
			url = config.list_returns_declarant_endpoint("20260105123000", "20260205123000")
		except Exception as exc:
			self.fail(f"a 14-digit date must be accepted, got {exc!r}")
		self.assertTrue(url.endswith("/20260105123000/20260205123000"), url)

	def test_an_iso_date_is_refused(self):
		# Red on ab674a5: "2026-01-05" was the accepted format.
		config = self._config()
		with self.assertRaises(dpae.DpaeRequestError):
			config.list_returns_declarant_endpoint("2026-01-05")

	def test_the_flow_id_is_bounded_to_fifty_characters(self):
		# Red on ab674a5: no length bound existed.
		config = self._config()
		with self.assertRaises(dpae.DpaeRequestError):
			config.list_returns_flux_endpoint("F" * 51)

	def test_the_return_id_is_bounded_to_ten_characters(self):
		# Red on ab674a5: no length bound existed.
		config = self._config()
		with self.assertRaises(dpae.DpaeRequestError):
			config.download_return_endpoint("F", "R" * 11)

	def test_spaces_and_slashes_are_encoded_not_refused(self):
		# Red on ab674a5: a restrictive [A-Za-z0-9._-] charset refused both.
		config = self._config()
		try:
			url = config.list_returns_flux_endpoint("FLUX 2026/01")
		except Exception as exc:
			self.fail(f"an opaque identifier must be percent-encoded, got {exc!r}")
		self.assertTrue(url.endswith("/FLUX%202026%2F01"), url)


class TestRedAuthenticationRoot(unittest.TestCase):
	def test_the_default_root_is_identifiants(self):
		# Red on ab674a5: the default was "Authentication".
		self.assertEqual(getattr(dpae, "DEFAULT_AUTH_ROOT_ELEMENT", None), "identifiants")
		config = support.fictional_config("http://127.0.0.1")
		self.assertEqual(config.auth_root_element, "identifiants")

	def test_the_authentication_payload_uses_that_root(self):
		# Red on ab674a5: the body opened on <Authentication>.
		config = support.fictional_config("http://127.0.0.1")
		client = dpae.DpaeClient(config)
		body = client.build_auth_body()
		self.assertIn(b"<identifiants>", body)
		self.assertNotIn(b"<Authentication>", body)


class TestRedNirCoherence(unittest.TestCase):
	def test_the_birth_month_must_match_the_declared_birth_date(self):
		# Red on ab674a5: the NIR was never compared with birth_date.
		issues = support.issues_of(_employee(birth_date="1970-02-01"))
		self.assertIn(f"{GROUP}.employee.nir", _fields(issues))

	def test_the_birth_year_must_match_the_declared_birth_date(self):
		# Red on ab674a5: same gap on the year.
		issues = support.issues_of(_employee(birth_date="1971-01-01"))
		self.assertIn(f"{GROUP}.employee.nir", _fields(issues))

	def test_the_sex_digit_must_match_the_declared_sex(self):
		# Red on ab674a5: the sex digit was not compared with sex_code.
		issues = support.issues_of(_employee(sex_code="2"))
		self.assertIn(f"{GROUP}.employee.nir", _fields(issues))

	def test_an_impossible_birth_month_is_refused(self):
		# Red on ab674a5: month 00 matched the structural regex.
		issues = support.issues_of(_employee(nir="1700007500000"))
		self.assertIn(f"{GROUP}.employee.nir", _fields(issues))


class TestRedHealthService(unittest.TestCase):
	def test_the_generic_mt_markers_are_accepted(self):
		# Red on ab674a5: digits only, so MT01 and MT999 were refused.
		for code in ("MT01", "MT999"):
			with self.subTest(code=code):
				self.assertEqual(support.issues_of(_contract(health_service_code=code)), [])

	def test_an_unknown_mt_marker_is_refused(self):
		# Red on ab674a5: the message said "must be numeric" and knew no marker.
		issues = support.issues_of(_contract(health_service_code="MT42"))
		message = next(i.message for i in issues if i.field == f"{GROUP}.contract.health_service_code")
		self.assertIn("MT01", message)
		self.assertIn("MT999", message)


class TestRedFailClosedDeposit(unittest.TestCase):
	def setUp(self):
		self.server = support.LoopbackServer().__enter__()
		self.addCleanup(self.server.__exit__, None, None, None)
		self.server.queue(200, b"<reponse><jeton>%s</jeton></reponse>" % support.FAKE_TOKEN.encode())

	def _client(self):
		# The explicit opt-in isolates the parse refusal from the real-mode one.
		client = dpae.DpaeClient(support.fictional_config(self.server.base_url, allow_real_deposit=True))
		client.authenticate()
		return client

	def test_a_malformed_payload_is_refused_before_the_network(self):
		# Red on ab674a5: the substring gate answered False and the flow was sent.
		client = self._client()
		before = len(self.server.requests)
		with self.assertRaises(dpae.DpaeConfigError):
			client.deposit(b"<FR_DUE_Upload><oops>")
		self.assertEqual(len(self.server.requests), before, "a malformed flow must not be sent")

	def test_a_namespaced_real_indicator_is_detected(self):
		# Red on ab674a5: the compact substring search missed the prefixed tag.
		self.assertTrue(
			dpae.payload_is_real_mode(
				b'<d:FR_DUE_Upload xmlns:d="urn:x">'
				b"<d:FR_DUE_Upload.Test.Indicator> 120 </d:FR_DUE_Upload.Test.Indicator>"
				b"</d:FR_DUE_Upload>"
			)
		)

	def test_an_ambiguous_indicator_is_refused(self):
		# Red on ab674a5: two indicators were read as a plain real flow, and with
		# the opt-in it was even sent.
		marker = b"FR_DUE_Upload.Test.Indicator"
		payload = b"<F><" + marker + b">1</" + marker + b"><" + marker + b">120</" + marker + b"></F>"
		with self.assertRaises(dpae.DpaeConfigError):
			dpae.payload_is_real_mode(payload)

	def test_a_payload_without_indicator_is_refused(self):
		# Red on ab674a5: an absent indicator was silently treated as "test".
		with self.assertRaises(dpae.DpaeConfigError):
			dpae.payload_is_real_mode(b"<FR_DUE_Upload><FR_DuesGroup/></FR_DUE_Upload>")

	def test_a_real_flow_still_needs_the_explicit_flag(self):
		# Regression guard: the strict parse must not weaken the real-mode gate.
		client = dpae.DpaeClient(support.fictional_config(self.server.base_url))
		client.authenticate()
		before = len(self.server.requests)
		with self.assertRaises(dpae.DpaeConfigError):
			client.deposit(support.build_flow(mode="real"))
		self.assertEqual(len(self.server.requests), before)


class TestRedFlowShape(unittest.TestCase):
	def test_the_fixture_is_accepted_and_one_employee_only(self):
		# Sanity anchor: the corrected fixture must stay valid, so the red controls
		# above fail because of the rule and not because the document is unusable.
		self.assertEqual(support.issues_of(_dues()), [])
		dues = _dues()
		dues.employee_groups.append(copy.deepcopy(dues.employee_groups[0]))
		self.assertIn("employee_groups", _fields(support.issues_of(dues)))

	def test_the_reference_date_stays_injectable(self):
		self.assertEqual(dpae.validate_dues(_dues(), declared_on=datetime.date(2015, 7, 10)), [])


if __name__ == "__main__":
	unittest.main()
