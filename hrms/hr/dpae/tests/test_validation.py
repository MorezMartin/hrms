# License: GNU General Public License v3. See license.txt

"""Local validation tests: every mandatory field is covered and named."""

from __future__ import annotations

import copy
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


def _issues(mutation):
	dues = copy.deepcopy(support.fictional_dues())
	mutation(dues)
	return dpae.validate_dues(dues)


class TestRequiredFields(unittest.TestCase):
	def test_reference_declaration_is_clean(self):
		self.assertEqual(dpae.validate_dues(support.fictional_dues()), [])

	def test_each_mandatory_field_is_reported(self):
		for label, mutation, field in REQUIRED_FIELDS:
			with self.subTest(label=label):
				issues = _issues(mutation)
				self.assertTrue(issues, f"{label} was accepted while missing")
				self.assertIn(field, [issue.field for issue in issues])
				message = next(issue.message for issue in issues if issue.field == field)
				self.assertTrue(message.strip())

	def test_messages_name_the_field_for_a_human(self):
		issues = _issues(lambda d: setattr(d.employer, "siret", None))
		self.assertIn("SIRET", issues[0].message)

		issues = _issues(lambda d: setattr(d.employee_groups[0].employee, "nir", None))
		self.assertTrue(any("NIR" in issue.message for issue in issues))

	def test_all_errors_are_collected_at_once(self):
		def wipe(dues):
			dues.employer.siret = None
			dues.employer.ape_code = None
			dues.employee_groups[0].employee.nir = None
			dues.employee_groups[0].contract.start_time = None

		fields = {issue.field for issue in _issues(wipe)}
		self.assertEqual(
			fields,
			{
				"employer.siret",
				"employer.ape_code",
				f"{GROUP}.employee.nir",
				f"{GROUP}.contract.start_time",
			},
		)


class TestInvalidFormats(unittest.TestCase):
	CASES: ClassVar[list] = [
		("siret", "1234567890123", "employer.siret", "14 digits"),
		("siret", "9999999999999A", "employer.siret", "14 digits"),
		("ape_code", "8110z", "employer.ape_code", "uppercase"),
		("ape_code", "811Z", "employer.ape_code", "uppercase"),
		("urssaf_code", "25", "employer.urssaf_code", "3 digits"),
		("postal_code", "1400", "employer.postal_code", "5 digits"),
	]

	def test_employer_formats(self):
		for name, value, field, fragment in self.CASES:
			with self.subTest(field=field, value=value):
				issues = _issues(lambda d, n=name, v=value: setattr(d.employer, n, v))
				matching = [issue for issue in issues if issue.field == field]
				self.assertTrue(matching, f"{field} accepted {value!r}")
				self.assertIn(fragment, matching[0].message)

	EMPLOYEE_CASES: ClassVar[list] = [
		("nir", "1234", f"{GROUP}.employee.nir", "13 digits"),
		("nir", "10000000000000", f"{GROUP}.employee.nir", "13 digits"),
		("nir_key", "9", f"{GROUP}.employee.nir_key", "2 digits"),
		("sex_code", "3", f"{GROUP}.employee.sex_code", "1 or 2"),
		("birth_date", "1970-13-01", f"{GROUP}.employee.birth_date", "YYYY-MM-DD"),
		("birth_date", "01/01/1970", f"{GROUP}.employee.birth_date", "YYYY-MM-DD"),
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
		("start_date", "2015-02-30", f"{GROUP}.contract.start_date", "YYYY-MM-DD"),
		("start_time", "12h30", f"{GROUP}.contract.start_time", "HH:MM"),
		("start_time", "25:00:00", f"{GROUP}.contract.start_time", "out of range"),
		("start_time", "12:75", f"{GROUP}.contract.start_time", "out of range"),
		("nature_code", "CD I", f"{GROUP}.contract.nature_code", "spaces"),
		("health_service_code", "3A7", f"{GROUP}.contract.health_service_code", "numeric"),
		("end_date", "2015-09-31", f"{GROUP}.contract.end_date", "YYYY-MM-DD"),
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
			dues.employee_groups[0].employee.birth_department_code = "2A"
			dues.employee_groups[0].contract.health_service_code = "387"

		dues = copy.deepcopy(support.fictional_dues())
		variants(dues)
		self.assertEqual(dpae.validate_dues(dues), [])


class TestStructuralAndEncodingIssues(unittest.TestCase):
	def test_missing_payload(self):
		self.assertEqual([issue.field for issue in dpae.validate_dues(None)], ["dues"])

	def test_missing_blocks(self):
		dues = support.fictional_dues()
		dues.employer = None
		dues.employee_groups[0].employee = None
		fields = {issue.field for issue in dpae.validate_dues(dues)}
		self.assertIn("employer", fields)
		self.assertIn(f"{GROUP}.employee", fields)

	def test_missing_contract(self):
		dues = support.fictional_dues()
		dues.employee_groups[0].contract = None
		fields = {issue.field for issue in dpae.validate_dues(dues)}
		self.assertIn(f"{GROUP}.contract", fields)

	def test_unencodable_value_names_the_field(self):
		issues = _issues(lambda d: setattr(d.employer, "town", "東京"))
		self.assertIn("employer.town", [issue.field for issue in issues])
		self.assertTrue(any("ISO-8859-1" in issue.message for issue in issues))

	def test_validation_error_carries_every_issue(self):
		dues = support.fictional_dues()
		dues.employer.siret = None
		dues.employer.town = None
		try:
			dpae.build_dpae_xml(dues)
		except dpae.DpaeValidationError as error:
			self.assertEqual(len(error.issues), 2)
			self.assertEqual({issue.field for issue in error.issues}, {"employer.siret", "employer.town"})
		else:
			self.fail("a declaration with missing fields must not be rendered")


if __name__ == "__main__":
	unittest.main()
