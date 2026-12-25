# License: GNU General Public License v3. See license.txt

"""Local validation tests: every mandatory field, every NAT/5491 rule."""

from __future__ import annotations

import copy
import datetime
import unittest
from typing import ClassVar

import dpae_test_support as support

dpae = support.load_package()

GROUP = "employee_groups[0]"

#: (label, mutation, expected field path)
REQUIRED_FIELDS = [
	("SIRET", lambda d: setattr(d.employer, "siret", None), "employer.siret"),
	("APE/NAF", lambda d: setattr(d.employer, "ape_code", None), "employer.ape_code"),
	("URSSAF code", lambda d: setattr(d.employer, "urssaf_code", None), "employer.urssaf_code"),
	(
		"employer street",
		lambda d: setattr(d.employer, "street_designation", None),
		"employer.street_designation",
	),
	("employer town", lambda d: setattr(d.employer, "town", None), "employer.town"),
	("employer postal code", lambda d: setattr(d.employer, "postal_code", None), "employer.postal_code"),
	(
		"employee surname",
		lambda d: setattr(d.employee_groups[0].employee, "surname", None),
		f"{GROUP}.employee.surname",
	),
	(
		"employee first name",
		lambda d: setattr(d.employee_groups[0].employee, "christian_name", None),
		f"{GROUP}.employee.christian_name",
	),
	(
		"sex code",
		lambda d: setattr(d.employee_groups[0].employee, "sex_code", None),
		f"{GROUP}.employee.sex_code",
	),
	("NIR", lambda d: setattr(d.employee_groups[0].employee, "nir", None), f"{GROUP}.employee.nir"),
	(
		"NIR key",
		lambda d: setattr(d.employee_groups[0].employee, "nir_key", None),
		f"{GROUP}.employee.nir_key",
	),
	(
		"birth date",
		lambda d: setattr(d.employee_groups[0].employee, "birth_date", None),
		f"{GROUP}.employee.birth_date",
	),
	(
		"birth town",
		lambda d: setattr(d.employee_groups[0].employee, "birth_town", None),
		f"{GROUP}.employee.birth_town",
	),
	(
		"birth department",
		lambda d: setattr(d.employee_groups[0].employee, "birth_department_code", None),
		f"{GROUP}.employee.birth_department_code",
	),
	(
		"contract start date",
		lambda d: setattr(d.employee_groups[0].contract, "start_date", None),
		f"{GROUP}.contract.start_date",
	),
	(
		"contract start time",
		lambda d: setattr(d.employee_groups[0].contract, "start_time", None),
		f"{GROUP}.contract.start_time",
	),
	(
		"contract type",
		lambda d: setattr(d.employee_groups[0].contract, "contract_type", None),
		f"{GROUP}.contract.contract_type",
	),
	(
		"contract nature",
		lambda d: setattr(d.employee_groups[0].contract, "nature_code", None),
		f"{GROUP}.contract.nature_code",
	),
	(
		"health service",
		lambda d: setattr(d.employee_groups[0].contract, "health_service_code", None),
		f"{GROUP}.contract.health_service_code",
	),
]


def _dues():
	return copy.deepcopy(support.official_example_dues())


def _issues(mutation, **kwargs):
	dues = _dues()
	mutation(dues)
	return support.issues_of(dues, **kwargs)


def _fields(issues):
	return [issue.field for issue in issues]


class TestRequiredFields(unittest.TestCase):
	def test_reference_declaration_is_clean(self):
		self.assertEqual(support.issues_of(_dues()), [])

	def test_each_mandatory_field_is_reported(self):
		for label, mutation, field in REQUIRED_FIELDS:
			with self.subTest(label=label):
				issues = _issues(mutation)
				self.assertTrue(issues, f"{label} was accepted while missing")
				self.assertIn(field, _fields(issues))
				message = next(issue.message for issue in issues if issue.field == field)
				self.assertTrue(message.strip())

	def test_messages_name_the_field_for_a_human(self):
		issues = _issues(lambda d: setattr(d.employer, "siret", None))
		self.assertIn("SIRET", issues[0].message)

		issues = _issues(lambda d: setattr(d.employee_groups[0].employee, "nir", None))
		self.assertTrue(any("NIR" in issue.message for issue in issues))

		issues = _issues(lambda d: setattr(d.employee_groups[0].employee, "birth_department_code", None))
		self.assertTrue(any("birth department" in issue.message for issue in issues))

	def test_all_errors_are_collected_at_once(self):
		def wipe(dues):
			dues.employer.siret = None
			dues.employer.ape_code = None
			dues.employee_groups[0].employee.nir = None
			dues.employee_groups[0].contract.start_time = None

		self.assertEqual(
			set(_fields(_issues(wipe))),
			{
				"employer.siret",
				"employer.ape_code",
				f"{GROUP}.employee.nir",
				f"{GROUP}.contract.start_time",
			},
		)


class TestInvalidFormats(unittest.TestCase):
	EMPLOYER_CASES: ClassVar[list] = [
		("siret", "1234567890123", "14 digits"),
		("siret", "9999999999999A", "14 digits"),
		# APE/NAF: only the width is sourced (4 or 5 characters), so a 3- or
		# 6-character code is refused and no uppercase rule is invented.
		("ape_code", "811", "4 or 5 characters"),
		("ape_code", "811000", "4 or 5 characters"),
		# URSSAF code: one to three digits.
		("urssaf_code", "2571", "1 to 3 digits"),
		("urssaf_code", "2A5", "1 to 3 digits"),
		("postal_code", "1400", "5 digits"),
		("postal_code", "00000", "00000"),
		("phone_number", "060000000", "10 digits"),
		("phone_number", "06 00 00 00 00", "10 digits"),
	]

	def test_employer_formats(self):
		for name, value, fragment in self.EMPLOYER_CASES:
			field = f"employer.{name}"
			with self.subTest(field=field, value=value):
				issues = _issues(lambda d, n=name, v=value: setattr(d.employer, n, v))
				matching = [issue for issue in issues if issue.field == field]
				self.assertTrue(matching, f"{field} accepted {value!r}")
				self.assertIn(fragment, matching[0].message)

	EMPLOYEE_CASES: ClassVar[list] = [
		("nir", "1234", f"{GROUP}.employee.nir", "NIR length"),
		("nir", "10000000000000", f"{GROUP}.employee.nir", "NIR length"),
		("nir", "1000000000000A", f"{GROUP}.employee.nir", "NIR length"),
		("nir_key", "9", f"{GROUP}.employee.nir_key", "2 digits"),
		("sex_code", "3", f"{GROUP}.employee.sex_code", "1 or 2"),
		("birth_date", "1970-13-01", f"{GROUP}.employee.birth_date", "calendar"),
		("birth_date", "01/01/1970", f"{GROUP}.employee.birth_date", "YYYY-MM-DD"),
		("birth_date", "19700101", f"{GROUP}.employee.birth_date", "YYYY-MM-DD"),
		("birth_department_code", "7", f"{GROUP}.employee.birth_department_code", "department code"),
	]

	def test_employee_formats(self):
		for name, value, field, fragment in self.EMPLOYEE_CASES:
			with self.subTest(field=field, value=value):
				issues = _issues(lambda d, n=name, v=value: setattr(d.employee_groups[0].employee, n, v))
				matching = [issue for issue in issues if issue.field == field]
				self.assertTrue(matching, f"{field} accepted {value!r}")
				self.assertIn(fragment, matching[0].message)

	CONTRACT_CASES: ClassVar[list] = [
		("start_date", "17/07/2015", f"{GROUP}.contract.start_date", "YYYY-MM-DD"),
		("start_date", "2015-02-30", f"{GROUP}.contract.start_date", "calendar"),
		("start_time", "12h30", f"{GROUP}.contract.start_time", "HH:MM"),
		("start_time", "25:00:00", f"{GROUP}.contract.start_time", "out of range"),
		("start_time", "12:75", f"{GROUP}.contract.start_time", "out of range"),
		("nature_code", "CD I", f"{GROUP}.contract.nature_code", "spaces"),
		(
			"health_service_code",
			"3A7",
			f"{GROUP}.contract.health_service_code",
			"referenced code",
		),
		("end_date", "2015-09-31", f"{GROUP}.contract.end_date", "calendar"),
	]

	def test_contract_formats(self):
		for name, value, field, fragment in self.CONTRACT_CASES:
			with self.subTest(field=field, value=value):
				issues = _issues(lambda d, n=name, v=value: setattr(d.employee_groups[0].contract, n, v))
				matching = [issue for issue in issues if issue.field == field]
				self.assertTrue(matching, f"{field} accepted {value!r}")
				self.assertIn(fragment, matching[0].message)

	def test_surrounding_whitespace_is_rejected(self):
		issues = _issues(lambda d: setattr(d.employee_groups[0].employee, "surname", " TEST"))
		self.assertTrue(any("whitespace" in issue.message for issue in issues))

	def test_accepted_variants(self):
		def variants(dues):
			dues.employee_groups[0].contract.start_time = "12:30"
			# Corsica: the NIR carries 2A and so does the declared department.
			dues.employee_groups[0].employee.nir = "170012A001001"
			dues.employee_groups[0].employee.nir_key = support.nir_key_for("170012A001001")
			dues.employee_groups[0].employee.birth_department_code = "2A"

		dues = _dues()
		variants(dues)
		self.assertEqual(support.issues_of(dues), [])


class TestFieldWidths(unittest.TestCase):
	"""``NAT/5491`` widths: telephone, postal code, 32-character texts, end date."""

	def test_the_telephone_is_optional_but_ten_digits(self):
		self.assertEqual(dpae.PHONE_NUMBER_LENGTH, 10)
		for value in (None, ""):
			with self.subTest(phone=repr(value)):
				self.assertEqual(_issues(lambda d, v=value: setattr(d.employer, "phone_number", v)), [])
		self.assertEqual(_issues(lambda d: setattr(d.employer, "phone_number", "0600000000")), [])
		for value in ("060000000", "06000000000", "06 00 00 00 0", "060000000A"):
			with self.subTest(phone=value):
				fields = _fields(_issues(lambda d, v=value: setattr(d.employer, "phone_number", v)))
				self.assertIn("employer.phone_number", fields)

	def test_the_postal_code_is_five_digits_and_never_00000(self):
		self.assertEqual(dpae.POSTAL_CODE_FORBIDDEN, "00000")
		for value in ("14000", "97100"):
			with self.subTest(postal_code=value):
				self.assertEqual(_issues(lambda d, v=value: setattr(d.employer, "postal_code", v)), [])
		for value in ("00000", "1400", "140000", "1400A"):
			with self.subTest(postal_code=value):
				fields = _fields(_issues(lambda d, v=value: setattr(d.employer, "postal_code", v)))
				self.assertIn("employer.postal_code", fields)

	def test_identity_and_address_texts_stop_at_32_characters(self):
		self.assertEqual(dpae.MAX_TEXT_FIELD_LENGTH, 32)
		limit = dpae.MAX_TEXT_FIELD_LENGTH
		employer_fields = ("street_designation", "town")
		employee_fields = ("surname", "christian_name", "birth_town")

		def write(block, name, value):
			def mutation(d):
				setattr(block(d), name, value)

			return mutation

		for name in employer_fields:
			field = f"employer.{name}"
			with self.subTest(field=field):
				self.assertEqual(_issues(write(lambda d: d.employer, name, "A" * limit)), [])
				fields = _fields(_issues(write(lambda d: d.employer, name, "A" * (limit + 1))))
				self.assertIn(field, fields)
		for name in employee_fields:
			field = f"{GROUP}.employee.{name}"
			with self.subTest(field=field):
				self.assertEqual(_issues(write(lambda d: d.employee_groups[0].employee, name, "A" * limit)), [])
				fields = _fields(
					_issues(write(lambda d: d.employee_groups[0].employee, name, "A" * (limit + 1)))
				)
				self.assertIn(field, fields)

	def test_the_ape_naf_code_is_checked_on_its_length_alone(self):
		self.assertEqual(tuple(dpae.APE_CODE_LENGTHS), (4, 5))
		for value in ("8110", "8110Z", "811Z", "8110z"):
			with self.subTest(ape_code=value):
				self.assertEqual(_issues(lambda d, v=value: setattr(d.employer, "ape_code", v)), [])
		for value in ("811", "8110ZZ"):
			with self.subTest(ape_code=value):
				fields = _fields(_issues(lambda d, v=value: setattr(d.employer, "ape_code", v)))
				self.assertIn("employer.ape_code", fields)

	def test_the_urssaf_code_is_one_to_three_digits(self):
		self.assertEqual(dpae.URSSAF_CODE_MAX_LENGTH, 3)
		for value in ("2", "25", "257"):
			with self.subTest(urssaf_code=value):
				self.assertEqual(_issues(lambda d, v=value: setattr(d.employer, "urssaf_code", v)), [])
		for value in ("", "2571", "25A", "2 5"):
			with self.subTest(urssaf_code=value):
				fields = _fields(_issues(lambda d, v=value: setattr(d.employer, "urssaf_code", v)))
				self.assertIn("employer.urssaf_code", fields)

	def test_the_end_date_cannot_precede_the_start_date(self):
		# The official example hires on 2015-07-17 and ends on 2015-09-15.
		def set_end(value):
			return lambda d: setattr(d.employee_groups[0].contract, "end_date", value)

		for value in ("2015-09-15", "2015-07-17", None):
			with self.subTest(end_date=value):
				self.assertEqual(_issues(set_end(value)), [])

		issues = _issues(set_end("2015-07-16"))
		matching = [issue for issue in issues if issue.field == f"{GROUP}.contract.end_date"]
		self.assertTrue(matching, "an end date before the start date was accepted")
		self.assertIn("precedes the start date", matching[0].message)

	def test_an_unusable_start_date_does_not_cascade_into_the_end_comparison(self):
		# The ordering rule applies only when both dates parsed.
		dues = _dues()
		dues.employee_groups[0].contract.start_date = "17/07/2015"
		fields = _fields(support.issues_of(dues))
		self.assertIn(f"{GROUP}.contract.start_date", fields)
		self.assertNotIn(f"{GROUP}.contract.end_date", fields)


class TestNirRules(unittest.TestCase):
	"""NAT/5491: 13 characters, or 15 with the key, 2A/2B and coherence."""

	def _employee(self, nir, nir_key=None, **values):
		dues = _dues()
		employee = dues.employee_groups[0].employee
		employee.nir = nir
		employee.nir_key = nir_key
		for name, value in values.items():
			setattr(employee, name, value)
		return dues

	def _keyed(self, nir_base, **values):
		"""The declaration with a NIR whose key is the one INSEE computes."""

		return self._employee(nir_base, support.nir_key_for(nir_base), **values)

	def test_thirteen_character_nir_with_separate_key(self):
		self.assertEqual(support.issues_of(self._keyed(support.FICTIVE_NIR)), [])

	def test_fifteen_character_nir_carries_its_key(self):
		self.assertEqual(
			support.issues_of(self._employee(support.FICTIVE_NIR + support.FICTIVE_NIR_KEY)), []
		)

	def test_fifteen_character_nir_tolerates_a_redundant_matching_key(self):
		self.assertEqual(
			support.issues_of(
				self._employee(support.FICTIVE_NIR + support.FICTIVE_NIR_KEY, support.FICTIVE_NIR_KEY)
			),
			[],
		)

	def test_the_key_is_recomputed_with_the_insee_rule(self):
		# cle = 97 - (NIR modulo 97), computed by hand for these bases.
		self.assertEqual(dpae.NIR_KEY_MODULUS, 97)
		self.assertEqual(dpae.compute_nir_key("1700175000000"), "40")
		self.assertEqual(dpae.compute_nir_key("2700175000000"), "87")
		self.assertEqual(
			dpae.compute_nir_key("1700175000000"), support.nir_key_for("1700175000000")
		)

	def test_corse_keys_follow_the_19_18_substitution(self):
		# 2A/2B are read as 19/18 before the modulo, never stripped.
		self.assertEqual(dpae.compute_nir_key("170012A001001"), "66")
		self.assertEqual(dpae.compute_nir_key("270012B001001"), "43")
		for base in ("170012A001001", "270012B001001"):
			substituted = base.replace("2A", "19").replace("2B", "18")
			with self.subTest(base=base):
				self.assertEqual(dpae.compute_nir_key(base), f"{97 - int(substituted) % 97:02d}")

	def test_corse_departments_are_accepted(self):
		cases = (("170012A001001", "1", "2A"), ("270012B001001", "2", "2B"))
		for nir, sex_code, department in cases:
			with self.subTest(nir=nir):
				self.assertEqual(
					support.issues_of(
						self._keyed(nir, sex_code=sex_code, birth_department_code=department)
					),
					[],
				)

	def test_an_arbitrary_key_is_never_accepted(self):
		# 00, 01, 98 and 99 are values, not keys: only the recomputed one passes.
		for key in ("00", "01", "98", "99"):
			with self.subTest(key=key):
				fields = _fields(support.issues_of(self._employee(support.FICTIVE_NIR, key)))
				self.assertIn(f"{GROUP}.employee.nir_key", fields)

	def test_a_wrong_embedded_key_is_refused(self):
		issues = support.issues_of(self._employee(support.FICTIVE_NIR + "99"))
		self.assertIn(f"{GROUP}.employee.nir", _fields(issues))
		message = next(i.message for i in issues if i.field == f"{GROUP}.employee.nir")
		self.assertIn("INSEE key", message)

	def test_the_computed_key_always_sits_between_01_and_97(self):
		for base in (
			"1700175000000",
			"2700175000000",
			"170012A001001",
			"270012B001001",
			"1700197500000",
		):
			with self.subTest(base=base):
				key = dpae.compute_nir_key(base)
				self.assertEqual(len(key), 2)
				self.assertTrue(1 <= int(key) <= 97, key)

	def test_a_base_that_is_not_thirteen_characters_is_a_caller_error(self):
		for value in ("17001750000", "17001750000000", ""):
			with self.subTest(value=value), self.assertRaises(dpae.DpaeConfigError):
				dpae.compute_nir_key(value)

	def test_the_birth_department_must_match_the_nir(self):
		issues = support.issues_of(self._keyed(support.FICTIVE_NIR, birth_department_code="69"))
		message = next(i.message for i in issues if i.field == f"{GROUP}.employee.nir")
		self.assertIn("birth department", message)

	def test_an_overseas_department_is_the_three_digit_nir_department(self):
		# INSEE reads the birthplace as three department digits then two commune
		# digits overseas: 971 is the department and 50 the commune, so the valid
		# form for a declared 971 is 1700197150000, whose INSEE key is 87.
		self.assertEqual(dpae.compute_nir_key("1700197150000"), "87")
		self.assertEqual(
			support.issues_of(self._keyed("1700197150000", birth_department_code="971")), []
		)

	def test_an_overseas_nir_is_not_matched_through_a_97_prefix(self):
		# 1700197500000 reads as department 975 (commune 00), not as Guadeloupe.
		issues = support.issues_of(self._keyed("1700197500000", birth_department_code="971"))
		message = next(i.message for i in issues if i.field == f"{GROUP}.employee.nir")
		self.assertIn("975", message)
		self.assertIn("birth department", message)

	def test_a_two_digit_overseas_department_is_refused(self):
		# '97' alone is not a department: the comparison is exact.
		issues = support.issues_of(self._keyed("1700197150000", birth_department_code="97"))
		self.assertIn(f"{GROUP}.employee.nir", _fields(issues))

	def test_an_overseas_nir_refuses_a_metropolitan_department(self):
		issues = support.issues_of(self._keyed("1700197150000", birth_department_code="75"))
		self.assertIn(f"{GROUP}.employee.nir", _fields(issues))

	def test_a_birth_abroad_is_compared_on_the_99_code(self):
		# INSEE: a birth abroad is 99 followed by the three digits of the country.
		self.assertEqual(
			support.issues_of(self._keyed("1700199123000", birth_department_code="99")), []
		)

	def test_the_nir_structure_is_read_along_the_insee_layout(self):
		self.assertEqual(dpae.parse_nir_base("1700197150000")[3], "971")
		self.assertEqual(dpae.parse_nir_base("1700175000000")[3], "75")
		self.assertEqual(dpae.parse_nir_base("170012A001001")[3], "2A")
		for value in ("170019715000", "17001971500000", "17001AB001001", "17001971500A0"):
			with self.subTest(value=value):
				self.assertIsNone(dpae.parse_nir_base(value))

	def test_a_corse_nir_refuses_a_mainland_department(self):
		issues = support.issues_of(self._keyed("170012A001001", birth_department_code="75"))
		self.assertIn(f"{GROUP}.employee.nir", _fields(issues))

	def test_the_historic_corse_code_is_tolerated(self):
		# A NIR recoded before 1976 carries 2A/2B where the form still says 20.
		self.assertEqual(
			support.issues_of(self._keyed("170012A001001", birth_department_code="20")), []
		)

	def test_the_historic_corse_tolerance_is_symmetric(self):
		# The reverse case: a NIR still saying 20 faces a form declaring 2A/2B.
		for declared in ("2A", "2B"):
			with self.subTest(birth_department_code=declared):
				self.assertEqual(
					support.issues_of(self._keyed("1700120001001", birth_department_code=declared)), []
				)

	def test_the_two_corse_letters_remain_distinct_departments(self):
		# 20 designates the whole island before 1976; 2A and 2B do not merge.
		self.assertTrue(dpae.departments_agree("20", "2A"))
		self.assertTrue(dpae.departments_agree("2A", "20"))
		self.assertTrue(dpae.departments_agree("20", "2B"))
		self.assertTrue(dpae.departments_agree("2B", "20"))
		self.assertFalse(dpae.departments_agree("2A", "2B"))
		self.assertFalse(dpae.departments_agree("2B", "2A"))

	def test_thirteen_character_nir_requires_a_key(self):
		fields = _fields(support.issues_of(self._employee(support.FICTIVE_NIR, None)))
		self.assertIn(f"{GROUP}.employee.nir_key", fields)

	def test_wrong_key_for_a_fifteen_character_nir_is_refused(self):
		fields = _fields(
			support.issues_of(self._employee(support.FICTIVE_NIR + support.FICTIVE_NIR_KEY, "01"))
		)
		self.assertIn(f"{GROUP}.employee.nir_key", fields)

	def test_non_numeric_key_inside_a_fifteen_character_nir_is_refused(self):
		issues = support.issues_of(self._employee("1700175000000AB", None))
		self.assertIn(f"{GROUP}.employee.nir", _fields(issues))

	def test_sex_digit_must_be_one_or_two(self):
		issues = support.issues_of(self._employee("900017500000040", None))
		self.assertTrue(any("NIR structure" in issue.message for issue in issues))

	def test_sex_digit_must_match_the_declared_sex(self):
		# The fixture is male (sex code 1) with a NIR whose first digit is 1.
		issues = support.issues_of(self._keyed(support.FICTIVE_NIR, sex_code="2"))
		message = next(i.message for i in issues if i.field == f"{GROUP}.employee.nir")
		self.assertIn("sex digit", message)
		self.assertEqual(support.issues_of(self._keyed("2700175000000", sex_code="2")), [])

	def test_month_and_year_must_match_the_birth_date(self):
		# NIR 70/01 belongs to the 1970-01-01 birth date of the fixture.
		for birth_date in ("1970-02-01", "1971-01-01"):
			with self.subTest(birth_date=birth_date):
				issues = support.issues_of(self._keyed(support.FICTIVE_NIR, birth_date=birth_date))
				message = next(i.message for i in issues if i.field == f"{GROUP}.employee.nir")
				self.assertIn("does not match the declared birth date", message)

	def test_the_birth_month_must_be_a_real_month(self):
		for month in ("00", "13"):
			with self.subTest(month=month):
				nir = f"1700{month}75000000"
				issues = support.issues_of(self._keyed(nir))
				self.assertIn(f"{GROUP}.employee.nir", _fields(issues))


class TestContractTypeRules(unittest.TestCase):
	"""NAT/5491: contract types are 1 (CDD), 2 (CDI) and 3 (CTT)."""

	def _contract(self, **values):
		dues = _dues()
		for name, value in values.items():
			setattr(dues.employee_groups[0].contract, name, value)
		return dues

	def test_the_three_documented_types_are_accepted(self):
		for contract_type in ("1", "2", "3"):
			with self.subTest(contract_type=contract_type):
				self.assertEqual(support.issues_of(self._contract(contract_type=contract_type)), [])

	def test_unknown_contract_type_is_refused(self):
		for contract_type in ("4", "0", "CDI", "01", " 1", ""):
			with self.subTest(contract_type=contract_type):
				issues = support.issues_of(self._contract(contract_type=contract_type))
				matching = [i for i in issues if i.field == f"{GROUP}.contract.contract_type"]
				self.assertTrue(matching, f"contract_type accepted {contract_type!r}")

	def test_the_message_names_the_three_types(self):
		issues = support.issues_of(self._contract(contract_type="4"))
		message = next(i.message for i in issues if i.field == f"{GROUP}.contract.contract_type")
		self.assertIn("1 CDD", message)
		self.assertIn("2 CDI", message)
		self.assertIn("3 CTT", message)

	def test_the_labels_are_the_nat5491_ones(self):
		# 1 is CDD and 2 is CDI: the reversed mapping was the delivered defect.
		self.assertEqual(dpae.CONTRACT_TYPE_LABELS, {"1": "CDD", "2": "CDI", "3": "CTT"})
		self.assertEqual(dpae.CONTRACT_TYPE_CTT, "3")


class TestHealthServiceRules(unittest.TestCase):
	"""NAT/5491: the occupational health service is mandatory, except for a CTT."""

	def _contract(self, **values):
		dues = _dues()
		for name, value in values.items():
			setattr(dues.employee_groups[0].contract, name, value)
		return dues

	def test_missing_health_service_is_refused_for_cdi_and_cdd(self):
		for contract_type in ("1", "2"):
			with self.subTest(contract_type=contract_type):
				fields = _fields(
					support.issues_of(self._contract(contract_type=contract_type, health_service_code=None))
				)
				self.assertIn(f"{GROUP}.contract.health_service_code", fields)

	def test_missing_health_service_is_allowed_for_a_ctt(self):
		self.assertEqual(support.issues_of(self._contract(contract_type="3", health_service_code=None)), [])

	def test_a_supplied_health_service_stays_validated_for_a_ctt(self):
		issues = support.issues_of(self._contract(contract_type="3", health_service_code="3A7"))
		self.assertIn(f"{GROUP}.contract.health_service_code", _fields(issues))

	def test_the_generic_mt_codes_are_accepted(self):
		# NAT/5491: a referenced code, or one of the generic markers.
		for code in ("MT01", "MT999"):
			with self.subTest(code=code):
				self.assertEqual(support.issues_of(self._contract(health_service_code=code)), [])

	def test_a_referenced_numeric_code_is_accepted(self):
		self.assertEqual(support.issues_of(self._contract(health_service_code="387")), [])

	def test_an_unknown_mt_marker_is_refused(self):
		for code in ("MT1", "MT00", "MT1000", "mt01", "MT 01"):
			with self.subTest(code=code):
				issues = support.issues_of(self._contract(health_service_code=code))
				matching = [i for i in issues if i.field == f"{GROUP}.contract.health_service_code"]
				self.assertTrue(matching, f"health service accepted {code!r}")
				self.assertIn("MT01", matching[0].message)


class TestHireWindow(unittest.TestCase):
	"""NAT/5491: the hire date sits within plus or minus one year of the filing.

	A hire date in the past is legitimate: the DSN-specific 8-day rule does not
	apply to the DPAE, so no "no past date" rule exists here.
	"""

	def _dues_for(self, start_date):
		dues = _dues()
		contract = dues.employee_groups[0].contract
		contract.start_date = start_date
		# The end date follows the start date: this class is about the hire
		# window, and the end-before-start rule must stay out of the way.
		contract.end_date = start_date
		return dues

	def test_the_window_is_one_year_not_eight_days(self):
		self.assertEqual(dpae.HIRE_WINDOW_YEARS, 1)
		self.assertFalse(hasattr(dpae, "HIRE_WINDOW_DAYS"))

	def test_the_official_example_is_inside_the_window(self):
		# Hire on 2015-07-17, filed on 2015-07-10.
		self.assertEqual(support.issues_of(_dues()), [])

	def test_a_past_hire_date_inside_the_window_is_accepted(self):
		# Filed on 2015-07-10 for a hire on 2015-01-01: six months back, accepted.
		self.assertEqual(support.issues_of(self._dues_for("2015-01-01")), [])

	def test_both_bounds_are_inclusive(self):
		reference = support.OFFICIAL_REFERENCE
		for start in (
			dpae.shift_years(reference, -1),
			reference,
			dpae.shift_years(reference, 1),
		):
			with self.subTest(start=start.isoformat()):
				self.assertEqual(support.issues_of(self._dues_for(start.isoformat())), [])

	def test_beyond_the_past_bound_is_refused(self):
		reference = support.OFFICIAL_REFERENCE
		too_early = (dpae.shift_years(reference, -1) - datetime.timedelta(days=1)).isoformat()
		issues = support.issues_of(self._dues_for(too_early))
		message = next(i.message for i in issues if i.field == f"{GROUP}.contract.start_date")
		self.assertIn("before the declaration date", message)

	def test_beyond_the_future_bound_is_refused(self):
		reference = support.OFFICIAL_REFERENCE
		too_late = (dpae.shift_years(reference, 1) + datetime.timedelta(days=1)).isoformat()
		issues = support.issues_of(self._dues_for(too_late))
		message = next(i.message for i in issues if i.field == f"{GROUP}.contract.start_date")
		self.assertIn("after the declaration date", message)

	def test_the_reference_date_is_injectable(self):
		self.assertEqual(dpae.validate_dues(_dues(), declared_on="2015-07-10"), [])
		self.assertEqual(dpae.validate_dues(_dues(), declared_on=datetime.date(2015, 7, 10)), [])

	def test_the_default_reference_date_is_today(self):
		# The 2015 example is more than one year away from any later filing date.
		issues = dpae.validate_dues(_dues())
		self.assertIn(f"{GROUP}.contract.start_date", _fields(issues))

	def test_turning_the_window_off_is_explicit_only(self):
		self.assertEqual(support.issues_of(self._dues_for("1999-01-01"), enforce_hire_window=False), [])

	def test_an_invalid_reference_date_is_a_caller_error(self):
		with self.assertRaises(dpae.DpaeConfigError):
			dpae.validate_dues(_dues(), declared_on="10/07/2015")

	def test_a_leap_day_reference_clamps_instead_of_raising(self):
		leap = datetime.date(2024, 2, 29)
		self.assertEqual(dpae.shift_years(leap, -1), datetime.date(2023, 2, 28))
		self.assertEqual(dpae.shift_years(leap, 1), datetime.date(2025, 2, 28))


class TestSingleEmployeePerFlow(unittest.TestCase):
	def _two(self):
		dues = _dues()
		second = copy.deepcopy(dues.employee_groups[0])
		second.employee.surname = "SECOND"
		dues.employee_groups.append(second)
		return dues

	def test_two_employees_are_refused_by_default(self):
		fields = _fields(support.issues_of(self._two()))
		self.assertIn("employee_groups", fields)

	def test_multi_hire_needs_an_explicit_decision(self):
		self.assertEqual(support.issues_of(self._two(), allow_multiple_employees=True), [])

	def test_an_empty_flow_is_refused(self):
		dues = _dues()
		dues.employee_groups = []
		self.assertIn("employee_groups", _fields(support.issues_of(dues)))


class TestStructuralAndEncodingIssues(unittest.TestCase):
	def test_missing_payload(self):
		self.assertEqual([issue.field for issue in dpae.validate_dues(None)], ["dues"])

	def test_missing_blocks(self):
		dues = _dues()
		dues.employer = None
		dues.employee_groups[0].employee = None
		fields = set(_fields(support.issues_of(dues)))
		self.assertIn("employer", fields)
		self.assertIn(f"{GROUP}.employee", fields)

	def test_missing_contract(self):
		dues = _dues()
		dues.employee_groups[0].contract = None
		self.assertIn(f"{GROUP}.contract", set(_fields(support.issues_of(dues))))

	def test_unencodable_value_names_the_field(self):
		issues = _issues(lambda d: setattr(d.employer, "town", "東京"))
		self.assertIn("employer.town", _fields(issues))
		self.assertTrue(any("ISO-8859-1" in issue.message for issue in issues))

	def test_validation_error_carries_every_issue(self):
		dues = _dues()
		dues.employer.siret = None
		dues.employer.town = None
		try:
			support.build_flow(dues)
		except dpae.DpaeValidationError as error:
			self.assertEqual(len(error.issues), 2)
			self.assertEqual({issue.field for issue in error.issues}, {"employer.siret", "employer.town"})
		else:
			self.fail("a declaration with missing fields must not be rendered")


if __name__ == "__main__":
	unittest.main()
