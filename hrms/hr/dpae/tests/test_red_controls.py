# License: GNU General Public License v3. See license.txt

"""Red controls: each test pins a defect of a previous delivery.

The controls written against the delivery rejected by the architect **fail on
commit ab674a5**; the last three classes each carry a control that **fails on
commit 3aa4707**, the delivery this change corrects. All of them pass on the
current package. Read as a list, they say what used to be wrong:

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
  through, and a malformed or ambiguous document was read as "test" and sent;
* the birthplace field of the NIR was read as a two-digit department followed by
  three commune digits whatever the case, so an overseas department was compared
  with the ``97`` prefix of the NIR and ``975`` passed for a declared ``971``;
* no request stated ``Accept-Encoding``, so ``urllib`` added ``identity`` and the
  gzip answers documented by the guide were never offered;
* ``NAT5491_FIELDS_WITHOUT_XML_ELEMENT`` listed fields no available source
  mandates — including a "NIR in a single element" entry contradicting the two
  documented ``FR_NNI`` elements;
* the telephone was only checked for its encoding, the postal code accepted
  ``00000``, no identity or address text was bounded to 32 characters, the
  APE/NAF code was pinned to "4 digits then an uppercase letter" and the URSSAF
  code to exactly three digits, and an end date preceding the start date was
  accepted;
* the historic Corsican ``20`` was tolerated on one side only — a declared ``20``
  facing a NIR ``2A``/``2B`` — and refused the other way round;
* a gzip answer cut before its final block was inflated as far as it went and
  returned as a document, because ``decompressor.eof`` was never asserted.

They are replayed against the previous implementation with
``DPAE_PACKAGE_DIR=<old package> python3 -m unittest test_red_controls -v``; the
support module then drops the fields and keywords that implementation did not
have, so a control fails on behaviour rather than crashing on a missing symbol.
The controls added for this change fail on commit 6b95daeb.
"""

from __future__ import annotations

import copy
import datetime
import gzip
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


def _employer(**values):
	dues = _dues()
	for name, value in values.items():
		setattr(dues.employer, name, value)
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
				# The end date follows the start: this control is about the window,
				# so the end-before-start rule must stay silent here.
				self.assertEqual(support.issues_of(_contract(start_date=start, end_date=start)), [])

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


class TestRedNirKey(unittest.TestCase):
	"""The INSEE key is recomputed; the birth department is compared."""

	def test_the_key_is_recomputed_from_the_nir(self):
		# Red on 6036bf61: any two-digit key was accepted, 99 included.
		compute = getattr(dpae, "compute_nir_key", None)
		self.assertIsNotNone(compute, "compute_nir_key must exist")
		self.assertEqual(compute(support.FICTIVE_NIR), "40")
		self.assertEqual(compute("2700175000000"), "87")

	def test_corse_keys_use_the_19_18_substitution(self):
		# Red on 6036bf61: no key was computed at all, so no Corsican key either.
		compute = getattr(dpae, "compute_nir_key", None)
		self.assertIsNotNone(compute, "compute_nir_key must exist")
		self.assertEqual(compute("170012A001001"), "66")
		self.assertEqual(compute("270012B001001"), "43")

	def test_an_arbitrary_key_is_refused(self):
		# Red on 6036bf61: structure and coherence only, the key was trusted.
		dues = _dues()
		dues.employee_groups[0].employee.nir_key = "99"
		fields = _fields(support.issues_of(dues))
		self.assertIn(f"{GROUP}.employee.nir_key", fields)

	def test_an_embedded_wrong_key_is_refused(self):
		dues = _dues()
		employee = dues.employee_groups[0].employee
		employee.nir = support.FICTIVE_NIR + "99"
		employee.nir_key = None
		self.assertIn(f"{GROUP}.employee.nir", _fields(support.issues_of(dues)))

	def test_a_department_inconsistent_with_the_nir_is_refused(self):
		# Red on 6036bf61: the declared department was never compared with the NIR.
		dues = _dues()
		dues.employee_groups[0].employee.birth_department_code = "69"
		issues = support.issues_of(dues)
		self.assertIn(f"{GROUP}.employee.nir", _fields(issues))
		message = next(i.message for i in issues if i.field == f"{GROUP}.employee.nir")
		self.assertIn("birth department", message)


class TestRedFlowRoot(unittest.TestCase):
	"""A flow is read through its root and its direct indicator only."""

	MARKER = b"FR_DUE_Upload.Test.Indicator"

	def test_a_flow_rooted_elsewhere_is_refused(self):
		# Red on 6036bf61: the indicator was searched through the whole tree, so a
		# document rooted on anything at all was read as a flow.
		payload = b"<F><" + self.MARKER + b">1</" + self.MARKER + b"></F>"
		with self.assertRaises(dpae.DpaeConfigError):
			dpae.read_test_indicator(payload)

	def test_a_nested_indicator_is_refused(self):
		# Red on 6036bf61: only the count mattered, so a single nested indicator
		# was read as the mode of the flow.
		payload = (
			b"<FR_DUE_Upload><FR_DuesGroup><" + self.MARKER + b">1</" + self.MARKER
			+ b"></FR_DuesGroup></FR_DUE_Upload>"
		)
		with self.assertRaises(dpae.DpaeConfigError):
			dpae.read_test_indicator(payload)

	def test_a_nested_real_indicator_is_not_read_as_a_test_flow(self):
		# Red on 6036bf61: this document was read as "test" (one nested element).
		payload = (
			b"<FR_DUE_Upload><FR_DuesGroup><" + self.MARKER + b">120</" + self.MARKER
			+ b"></FR_DuesGroup></FR_DUE_Upload>"
		)
		with self.assertRaises(dpae.DpaeConfigError):
			dpae.read_test_indicator(payload)

	def test_a_flow_wrapped_in_another_root_is_refused(self):
		payload = (
			b"<Flux><FR_DUE_Upload><" + self.MARKER + b">1</" + self.MARKER
			+ b"></FR_DUE_Upload></Flux>"
		)
		with self.assertRaises(dpae.DpaeConfigError):
			dpae.read_test_indicator(payload)

	def test_a_nested_real_flow_is_not_deposited(self):
		# Red on 6036bf61: with the opt-in, this flow was read as real and sent.
		server = support.LoopbackServer().__enter__()
		self.addCleanup(server.__exit__, None, None, None)
		server.queue(200, b"<reponse><jeton>%s</jeton></reponse>" % support.FAKE_TOKEN.encode())
		client = dpae.DpaeClient(support.fictional_config(server.base_url, allow_real_deposit=True))
		client.authenticate()
		payload = (
			b"<FR_DUE_Upload><FR_DuesGroup><" + self.MARKER + b">120</" + self.MARKER
			+ b"></FR_DuesGroup></FR_DUE_Upload>"
		)
		before = len(server.requests)
		with self.assertRaises(dpae.DpaeConfigError):
			client.deposit(payload)
		self.assertEqual(len(server.requests), before)


class TestRedConcentratorPort(unittest.TestCase):
	"""service=98 states 8443 on the three return services, never on auth."""

	def test_a_concentrator_gets_8443_by_default(self):
		# Red on 6036bf61: the port was only applied when passed explicitly, so the
		# default concentrator call reached the standard port.
		config = support.fictional_config("https://depot.dpae-edi.urssaf.fr", service="98")
		self.assertIn(":8443", config.deposit_endpoint())
		self.assertIn(":8443", config.list_returns_flux_endpoint("FLUX-1"))
		self.assertIn(":8443", config.download_return_endpoint("FLUX-1", "RET-1"))

	def test_authentication_never_carries_the_port(self):
		config = support.fictional_config("https://mon.urssaf.fr/authentifier_dpae", service="98")
		self.assertNotIn(":8443", config.auth_endpoint())

	def test_a_direct_declarant_is_not_forced_onto_8443(self):
		config = support.fictional_config("https://depot.dpae-edi.urssaf.fr", service="25")
		self.assertNotIn(":8443", config.deposit_endpoint())


class TestRedCredentialBounds(unittest.TestCase):
	"""Swagger bounds are enforced locally; the previous code had none."""

	def _config(self, **values):
		base = {
			"siret": "99999999999999",
			"nom": "FICTIF",
			"prenom": "Camille",
			"motdepasse": support.FAKE_PASSWORD,
		}
		base.update(values)
		return dpae.DpaeConfig(**base)

	def test_an_over_long_nom_is_refused(self):
		# Red on 6036bf61: no upper bound existed.
		with self.assertRaises(dpae.DpaeConfigError):
			self._config(nom="N" * 65)
		self.assertEqual(len(self._config(nom="N" * 64).nom), 64)

	def test_an_over_long_prenom_is_refused(self):
		with self.assertRaises(dpae.DpaeConfigError):
			self._config(prenom="P" * 40)
		self.assertEqual(len(self._config(prenom="P" * 39).prenom), 39)

	def test_a_too_short_password_is_refused(self):
		# Red on 6036bf61: a one-character password was accepted.
		with self.assertRaises(dpae.DpaeConfigError):
			self._config(motdepasse="court")
		with self.assertRaises(dpae.DpaeConfigError):
			self._config(motdepasse="m" * 31)


class TestRedHttpGuards(unittest.TestCase):
	"""No redirection followed, gzip answers decoded under a bound."""

	DOCUMENT = b"<retours><retour code='AR'/></retours>"

	def setUp(self):
		self.server = support.LoopbackServer().__enter__()
		self.addCleanup(self.server.__exit__, None, None, None)

	def _client(self, **overrides):
		self.server.queue(200, b"<reponse><jeton>%s</jeton></reponse>" % support.FAKE_TOKEN.encode())
		client = dpae.DpaeClient(support.fictional_config(self.server.base_url, **overrides))
		client.authenticate()
		return client

	def test_a_301_on_deposit_is_not_followed(self):
		# Red on 6036bf61: urllib followed a 301/303 on a POST and replayed the
		# request as a GET on the Location target.
		for code in (301, 303):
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
				self.assertEqual(len(server.requests), before + 1, "no second hop")

	def test_a_redirect_on_a_get_is_not_followed(self):
		# Red on 6036bf61: every 3xx on a GET was followed silently.
		client = self._client()
		self.server.queue(302, b"", {"Location": f"{self.server.base_url}/ailleurs"})
		before = len(self.server.requests)
		with self.assertRaises(dpae.DpaeHttpError) as raised:
			client.list_returns_by_declarant("20260105123000")
		self.assertEqual(raised.exception.status, 302)
		self.assertEqual(len(self.server.requests), before + 1)

	def test_a_307_on_deposit_is_not_followed(self):
		# Guard, not a red control: urllib already refuses to redirect a 307 on a
		# POST, and this keeps that property pinned.
		client = self._client()
		self.server.queue(307, b"", {"Location": f"{self.server.base_url}/deposer-dsn/1.0/"})
		before = len(self.server.requests)
		with self.assertRaises(dpae.DpaeHttpError) as raised:
			client.deposit(support.build_flow())
		self.assertEqual(raised.exception.status, 307)
		self.assertEqual(len(self.server.requests), before + 1)

	def test_a_gzip_answer_is_decoded(self):
		# Red on 6036bf61: the raw gzip bytes were handed back as text.
		client = self._client()
		self.server.queue(200, gzip.compress(self.DOCUMENT, mtime=0), {"Content-Encoding": "gzip"})
		response = client.list_returns_by_declarant("20260105123000")
		self.assertIn("<retour", response.text)

	def test_an_inflated_answer_is_bounded(self):
		# Red on 6036bf61: no bound existed, so a bomb was inflated in memory.
		response_error = getattr(dpae, "DpaeResponseError", dpae.DpaeError)
		self.server.queue(200, b"<jeton>t</jeton>")
		client = dpae.DpaeClient(support.fictional_config(self.server.base_url, max_response_bytes=4096))
		client.authenticate()
		bomb = gzip.compress(b"0" * (1024 * 1024), mtime=0)
		self.server.queue(200, bomb, {"Content-Encoding": "gzip"})
		with self.assertRaises(response_error):
			client.list_returns_by_declarant("20260105123000")


class TestRedTruncatedGzip(unittest.TestCase):
	"""A compressed stream cut before its final block is refused, not truncated."""

	DOCUMENT = b"<retours><retour code='AR'/></retours>"

	def setUp(self):
		self.server = support.LoopbackServer().__enter__()
		self.addCleanup(self.server.__exit__, None, None, None)

	def _client(self):
		self.server.queue(200, b"<reponse><jeton>%s</jeton></reponse>" % support.FAKE_TOKEN.encode())
		client = dpae.DpaeClient(support.fictional_config(self.server.base_url))
		client.authenticate()
		return client

	def _response_error(self):
		return getattr(dpae, "DpaeResponseError", dpae.DpaeError)

	def test_a_gzip_answer_cut_by_one_five_or_ten_bytes_is_refused(self):
		# Red on 6b95daeb: zlib returns the bytes it managed to inflate without
		# raising, and decompressor.eof was never asserted — so a partial document
		# was handed back as if it were complete.
		payload = gzip.compress(self.DOCUMENT, mtime=0)
		self.assertGreater(len(payload), 10)
		for cut in (1, 5, 10):
			with self.subTest(cut=cut):
				client = self._client()
				self.server.queue(200, payload[:-cut], {"Content-Encoding": "gzip"})
				with self.assertRaises(self._response_error()):
					client.list_returns_by_declarant("20260105123000")

	def test_a_truncated_deposit_answer_is_refused_too(self):
		# Red on 6b95daeb: same inflation path, same silent partial payload.
		payload = gzip.compress(b"<accuse>ok</accuse>", mtime=0)
		client = self._client()
		self.server.queue(200, payload[:-5], {"Content-Encoding": "gzip"})
		with self.assertRaises(self._response_error()):
			client.deposit(support.build_flow())


class TestRedDomNirDepartment(unittest.TestCase):
	"""An overseas NIR carries a three-digit department, not its ``97`` prefix."""

	def test_a_three_digit_department_is_accepted(self):
		# Acceptance anchor: the form the amended contract names for 971.
		issues = support.issues_of(
			_employee(
				nir="1700197150000",
				nir_key=support.nir_key_for("1700197150000"),
				birth_department_code="971",
			)
		)
		self.assertEqual(issues, [])

	def test_a_975_nir_does_not_designate_guadeloupe(self):
		# Red on 3aa4707: departments_agree compared 971 with the 97 prefix, so a
		# NIR whose department is 975 passed for a declared 971.
		issues = support.issues_of(
			_employee(
				nir="1700197500000",
				nir_key=support.nir_key_for("1700197500000"),
				birth_department_code="971",
			)
		)
		self.assertIn(f"{GROUP}.employee.nir", _fields(issues))

	def test_the_prefix_is_not_a_department(self):
		# Red on 3aa4707: departments_agree("97", "971") answered True.
		self.assertFalse(dpae.departments_agree("97", "971"))
		self.assertTrue(dpae.departments_agree("971", "971"))
		self.assertTrue(dpae.departments_agree("2A", "20"))

	def test_the_parser_exposes_the_department_width(self):
		# Red on 3aa4707: no parser existed, the department was a two-digit group.
		parse = getattr(dpae, "parse_nir_base", None)
		self.assertIsNotNone(parse, "parse_nir_base must exist")
		self.assertEqual(parse("1700197150000")[3], "971")
		self.assertEqual(parse("1700197500000")[3], "975")
		self.assertEqual(parse("1700175000000")[3], "75")
		self.assertEqual(parse("170012A001001")[3], "2A")


class TestRedCorsicaTolerance(unittest.TestCase):
	"""The historic ``20`` faces ``2A``/``2B`` on both sides, not one."""

	def test_a_nir_carrying_20_faces_a_declared_2a_and_2b(self):
		# Red on 6b95daeb: departments_agree only tolerated 20 as the *declared*
		# value, so a NIR still carrying the pre-1976 code was refused against a
		# form declaring 2A or 2B — the tolerance was one-sided.
		for declared in ("2A", "2B"):
			with self.subTest(birth_department_code=declared):
				issues = support.issues_of(
					_employee(
						nir="1700120001001",
						nir_key=support.nir_key_for("1700120001001"),
						birth_department_code=declared,
					)
				)
				self.assertEqual(issues, [])

	def test_the_tolerance_stays_symmetric_at_the_department_level(self):
		# Red on 6b95daeb: departments_agree("20", "2A") answered False.
		agree = getattr(dpae, "departments_agree", None)
		self.assertIsNotNone(agree, "departments_agree must exist")
		self.assertTrue(agree("20", "2A"))
		self.assertTrue(agree("20", "2B"))
		self.assertTrue(agree("2A", "20"))
		self.assertFalse(agree("2A", "2B"))


class TestRedNat5491FieldWidths(unittest.TestCase):
	"""The widths relayed by NAT/5491 are applied — and only those."""

	def test_a_telephone_that_is_not_ten_digits_is_refused(self):
		# Red on 6b95daeb: the telephone was only checked for ISO-8859-1, so a
		# nine-digit number and a spaced one were accepted.
		for value in ("060000000", "06 00 00 00 0"):
			with self.subTest(phone=value):
				fields = _fields(support.issues_of(_employer(phone_number=value)))
				self.assertIn("employer.phone_number", fields)

	def test_a_ten_digit_telephone_is_accepted(self):
		self.assertEqual(support.issues_of(_employer(phone_number="0600000000")), [])
		self.assertEqual(support.issues_of(_employer(phone_number=None)), [])

	def test_the_postal_code_00000_is_refused(self):
		# Red on 6b95daeb: 00000 matched the five-digit pattern and passed.
		fields = _fields(support.issues_of(_employer(postal_code="00000")))
		self.assertIn("employer.postal_code", fields)

	def test_a_text_field_longer_than_32_characters_is_refused(self):
		# Red on 6b95daeb: no identity or address text carried a width bound.
		too_long = "A" * 33
		with self.subTest(field="employee.surname"):
			fields = _fields(support.issues_of(_employee(surname=too_long)))
			self.assertIn(f"{GROUP}.employee.surname", fields)
		with self.subTest(field="employer.town"):
			fields = _fields(support.issues_of(_employer(town=too_long)))
			self.assertIn("employer.town", fields)

	def test_a_four_character_ape_naf_code_is_accepted(self):
		# Red on 6b95daeb: the pattern was "4 digits then an uppercase letter", so
		# a four-character code — allowed by the source — was refused.
		self.assertEqual(support.issues_of(_employer(ape_code="8110")), [])
		self.assertEqual(support.issues_of(_employer(ape_code="811Z")), [])

	def test_a_one_and_two_digit_urssaf_code_are_accepted(self):
		# Red on 6b95daeb: exactly three digits were required.
		self.assertEqual(support.issues_of(_employer(urssaf_code="2")), [])
		self.assertEqual(support.issues_of(_employer(urssaf_code="25")), [])

	def test_an_end_date_before_the_start_date_is_refused(self):
		# Red on 6b95daeb: the two dates were validated independently, so
		# end_date=2015-07-16 passed for a hire on 2015-07-17.
		issues = support.issues_of(_contract(end_date="2015-07-16"))
		self.assertIn(f"{GROUP}.contract.end_date", _fields(issues))

	def test_an_end_date_on_the_start_day_is_accepted(self):
		self.assertEqual(support.issues_of(_contract(end_date="2015-07-17")), [])


class TestRedAcceptEncoding(unittest.TestCase):
	"""Every call announces gzip; ``urllib`` would otherwise send ``identity``."""

	def setUp(self):
		self.server = support.LoopbackServer().__enter__()
		self.addCleanup(self.server.__exit__, None, None, None)

	def _client(self):
		self.server.queue(200, b"<reponse><jeton>%s</jeton></reponse>" % support.FAKE_TOKEN.encode())
		client = dpae.DpaeClient(support.fictional_config(self.server.base_url))
		client.authenticate()
		return client

	def test_authentication_states_gzip(self):
		# Red on 3aa4707: no Accept-Encoding was set, so urllib sent identity.
		self._client()
		self.assertEqual(self.server.requests[0]["headers"].get("accept-encoding"), "gzip")

	def test_deposit_and_get_state_gzip(self):
		# Red on 3aa4707: same defect on the deposit and on the return services.
		client = self._client()
		self.server.queue(200, b"<accuse/>")
		client.deposit(support.build_flow())
		self.server.queue(200, b"<retours/>")
		client.list_returns_by_declarant("20260105123000")

		annotations = [request["headers"].get("accept-encoding") for request in self.server.requests]
		self.assertEqual(annotations, ["gzip", "gzip", "gzip"])


class TestRedNat5491Limits(unittest.TestCase):
	"""The ``NAT/5491`` limits list carries sourced fields only."""

	def test_the_list_carries_no_unsourced_field(self):
		# Red on 3aa4707: seven entries, none sourced, among them a "NIR in a single
		# element" entry that the two documented FR_NNI elements contradict.
		limits = dpae.NAT5491_FIELDS_WITHOUT_XML_ELEMENT
		self.assertEqual(len(limits), 2)
		joined = " ".join(limits).lower()
		for unsourced in (
			"un seul élément",
			"convention collective",
			"numéro de contrat",
			"motif de recours",
			"statut du salarié",
			"titre de séjour",
		):
			with self.subTest(field=unsourced):
				self.assertNotIn(unsourced, joined)

	def test_the_sourced_fields_are_the_ones_the_contract_relays(self):
		joined = " ".join(dpae.NAT5491_FIELDS_WITHOUT_XML_ELEMENT).lower()
		self.assertIn("raison sociale", joined)
		self.assertIn("type de contrat", joined)


if __name__ == "__main__":
	unittest.main()
