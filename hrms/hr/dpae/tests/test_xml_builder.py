# License: GNU General Public License v3. See license.txt

"""XML generator tests: shape, namespaces, encoding, test/real gating, NIR split."""

from __future__ import annotations

import unittest
import xml.etree.ElementTree as ET

import dpae_test_support as support

dpae = support.load_package()

#: Document order of the official example: (depth, local name without prefix).
EXPECTED_SKELETON = [
	(0, "FR_DUE_Upload"),
	(1, "FR_DUE_Upload.Test.Indicator"),
	(1, "FR_DuesGroup"),
	(2, "FR_Employer"),
	(3, "FR_EmployerIdentity"),
	(4, "FR_Organization.SIRET.Identifier"),
	(4, "FR_Organization.APE.Code"),
	(3, "FR_Employer.URSSAF.Code"),
	(3, "FR_EmployerAddress"),
	(4, "FR_PostalAddress.StreetDesignation.Text"),
	(4, "FR_PostalAddress.Town.Text"),
	(4, "FR_PostalAddress.Postal.Code"),
	(3, "FR_EmployerContact"),
	(4, "FR_PhoneNumber"),
	(5, "FR_PhoneAddress.PhoneNumber.Text"),
	(2, "FR_EmployeeGroup"),
	(3, "FR_Employee"),
	(4, "FR_EmployeeIdentity"),
	(5, "FR_PersonIdentity.Surname.Text"),
	(5, "FR_PersonIdentity.ChristianName.Text"),
	(5, "FR_PersonIdentity.Sex.Code"),
	(5, "FR_NNI"),
	(6, "FR_NNI.NIR.Identifier"),
	(6, "FR_NNI.NIRKey.Text"),
	(5, "FR_Birth"),
	(6, "FR_Birth.Date"),
	(6, "FR_Birth.Town.Text"),
	(4, "FR_EmployeeComplement"),
	(5, "FR_EmployeeComplement.Birth_Department.Code"),
	(3, "FR_Contract"),
	(4, "FR_Contract.StartContract.Date"),
	(4, "FR_Contract.StartContract.Time"),
	(4, "FR_Contract.EndContract.Date"),
	(4, "FR_Contract.Nature.Code"),
	(4, "FR_Contract.HealthService.Text"),
]

EXPECTED_NAMESPACES = {
	"cct": "urn:oasis:names:tc:ubl:corecomponentTypes:1.0:0.70",
	"rxdt": "http://www.repxml.org/DataTypes",
	"rxorg": "http://www.repxml.org/Organization",
	"rxpadr": "http://www.repxml.org/PostalAddress",
	"rxpers": "http://www.repxml.org/Person_Identity",
	"rxphadr": "http://www.repxml.org/PhoneAddress",
	"xsi": "http://www.w3.org/2001/XMLSchema-instance",
}


def _local_name(tag: str) -> str:
	return tag.rsplit("}", 1)[-1]


def _value(root, name: str):
	"""Value of the first element whose local name is ``name``.

	A dotted tag like ``FR_NNI.NIR.Identifier`` cannot be used as an ElementTree
	path: the dots are read as separators, so the elements are matched by name.
	"""

	for element in root.iter():
		if _local_name(element.tag) == name:
			return element.text
	return None


def _skeleton(root) -> list[tuple[int, str]]:
	shape = []

	def walk(element, depth):
		shape.append((depth, _local_name(element.tag)))
		for child in element:
			walk(child, depth + 1)

	walk(root, 0)
	return shape


class TestXmlShape(unittest.TestCase):
	def setUp(self):
		self.payload = support.build_flow()
		self.text = self.payload.decode("ISO-8859-1")
		self.root = ET.fromstring(self.payload)

	def test_declaration_and_encoding(self):
		self.assertTrue(self.text.startswith('<?xml version="1.0" encoding="ISO-8859-1" ?>'))
		self.assertEqual(_local_name(self.root.tag), "FR_DUE_Upload")
		# ISO-8859-1 output must not contain UTF-8 multi-byte sequences.
		self.assertNotIn("É".encode(), self.payload)

	def test_root_namespace_declarations(self):
		for prefix, uri in EXPECTED_NAMESPACES.items():
			self.assertIn(f'xmlns:{prefix}="{uri}"', self.text)

	def test_namespaced_elements_keep_their_prefix(self):
		for element in (
			"<rxorg:FR_Organization.SIRET.Identifier>",
			"<rxorg:FR_Organization.APE.Code>",
			"<rxpadr:FR_PostalAddress.StreetDesignation.Text>",
			"<rxpadr:FR_PostalAddress.Town.Text>",
			"<rxpadr:FR_PostalAddress.Postal.Code>",
			"<rxphadr:FR_PhoneAddress.PhoneNumber.Text>",
			"<rxpers:FR_PersonIdentity.Surname.Text>",
			"<rxpers:FR_PersonIdentity.ChristianName.Text>",
			"<rxpers:FR_PersonIdentity.Sex.Code>",
			"<rxpers:FR_NNI>",
			"<rxpers:FR_NNI.NIR.Identifier>",
			"<rxpers:FR_NNI.NIRKey.Text>",
			"<rxpers:FR_Birth>",
			"<rxpers:FR_Birth.Date>",
			"<rxpers:FR_Birth.Town.Text>",
		):
			self.assertIn(element, self.text)

	def test_structure_matches_official_example(self):
		self.assertEqual(_skeleton(self.root), EXPECTED_SKELETON)

	def test_employee_group_holds_employee_then_contract(self):
		group = self.root.find("./FR_DuesGroup/FR_EmployeeGroup")
		self.assertIsNotNone(group)
		self.assertEqual([_local_name(child.tag) for child in group], ["FR_Employee", "FR_Contract"])

	def test_values_are_the_provided_ones(self):
		values = {_local_name(element.tag): (element.text or "") for element in self.root.iter()}
		self.assertEqual(values["FR_Organization.SIRET.Identifier"], "99999999999999")
		self.assertEqual(values["FR_Organization.APE.Code"], "8110Z")
		self.assertEqual(values["FR_Employer.URSSAF.Code"], "257")
		self.assertEqual(values["FR_PersonIdentity.Surname.Text"], "TEST")
		self.assertEqual(values["FR_NNI.NIR.Identifier"], "1700175000000")
		self.assertEqual(values["FR_NNI.NIRKey.Text"], support.FICTIVE_NIR_KEY)
		self.assertEqual(values["FR_Birth.Date"], "1970-01-01")
		self.assertEqual(values["FR_Contract.StartContract.Date"], "2015-07-17")
		self.assertEqual(values["FR_Contract.StartContract.Time"], "12:30:00")
		# The label of the official example is rendered verbatim, not derived.
		self.assertEqual(values["FR_Contract.Nature.Code"], "CDI")
		self.assertEqual(values["FR_Contract.HealthService.Text"], "387")

	def test_document_is_parsable_and_reparsable(self):
		reencoded = ET.tostring(self.root, encoding="ISO-8859-1")
		self.assertEqual(_local_name(ET.fromstring(reencoded).tag), "FR_DUE_Upload")


class TestNirRendering(unittest.TestCase):
	def test_fifteen_character_nir_is_split_into_identifier_and_key(self):
		dues = support.official_example_dues()
		employee = dues.employee_groups[0].employee
		employee.nir = support.FICTIVE_NIR + support.FICTIVE_NIR_KEY
		employee.nir_key = None

		root = ET.fromstring(support.build_flow(dues))
		self.assertEqual(_value(root, "FR_NNI.NIR.Identifier"), support.FICTIVE_NIR)
		self.assertEqual(_value(root, "FR_NNI.NIRKey.Text"), support.FICTIVE_NIR_KEY)

	def test_thirteen_character_nir_keeps_the_separate_key(self):
		dues = support.official_example_dues()
		employee = dues.employee_groups[0].employee
		employee.nir = support.FICTIVE_NIR
		employee.nir_key = support.FICTIVE_NIR_KEY

		root = ET.fromstring(support.build_flow(dues))
		self.assertEqual(_value(root, "FR_NNI.NIR.Identifier"), support.FICTIVE_NIR)
		self.assertEqual(_value(root, "FR_NNI.NIRKey.Text"), support.FICTIVE_NIR_KEY)

	def test_split_nir_invents_nothing(self):
		key = support.FICTIVE_NIR_KEY
		self.assertEqual(dpae.split_nir(support.FICTIVE_NIR, key), (support.FICTIVE_NIR, key))
		self.assertEqual(
			dpae.split_nir(support.FICTIVE_NIR + key, None), (support.FICTIVE_NIR, key)
		)
		self.assertEqual(dpae.split_nir(support.FICTIVE_NIR, None), (support.FICTIVE_NIR, None))


class TestTestModeGate(unittest.TestCase):
	def test_default_indicator_is_test(self):
		payload = support.build_flow()
		self.assertIn(
			"<FR_DUE_Upload.Test.Indicator>1</FR_DUE_Upload.Test.Indicator>", payload.decode("ISO-8859-1")
		)
		self.assertNotIn(">120<", payload.decode("ISO-8859-1"))
		self.assertFalse(dpae.payload_is_real_mode(payload))

	def test_explicit_test_mode(self):
		self.assertEqual(dpae.indicator_for_mode("test"), "1")
		self.assertEqual(dpae.indicator_for_mode("real"), "120")

	def test_real_mode_requires_the_exact_word_real(self):
		payload = support.build_flow(mode="real")
		self.assertIn(
			"<FR_DUE_Upload.Test.Indicator>120</FR_DUE_Upload.Test.Indicator>",
			payload.decode("ISO-8859-1"),
		)
		self.assertTrue(dpae.payload_is_real_mode(payload))

	def test_real_mode_cannot_be_reached_by_accident(self):
		for value in ("120", "REAL", "Real", " real", "real ", "", None, True, 1, 120, ["real"]):
			with self.subTest(mode=value), self.assertRaises(dpae.DpaeConfigError):
				support.build_flow(mode=value)

	def test_indicator_cannot_be_passed_directly(self):
		with self.assertRaises(TypeError):
			support.build_flow(indicator="120")

	def _document(self, indicator, *, prefix=""):
		marker = f"{prefix}FR_DUE_Upload.Test.Indicator"
		return (
			f'<{prefix}FR_DUE_Upload xmlns:d="urn:x"><{marker}>{indicator}</{marker}>'
			f"</{prefix}FR_DUE_Upload>"
		).encode()

	def test_real_payload_detection(self):
		self.assertTrue(dpae.payload_is_real_mode(self._document("120")))
		self.assertTrue(dpae.payload_is_real_mode(self._document("\n   120\n")))
		self.assertFalse(dpae.payload_is_real_mode(self._document("1")))
		self.assertEqual(dpae.read_test_indicator(self._document("1")), "1")
		self.assertEqual(dpae.read_test_indicator(self._document("120")), "120")

	def test_a_prefixed_flow_is_read_through_its_namespace(self):
		self.assertEqual(dpae.read_test_indicator(self._document("120", prefix="d:")), "120")

	def test_a_document_rooted_elsewhere_is_refused(self):
		# The mode of a document that is not an FR_DUE_Upload flow proves nothing.
		for payload in (
			b"<FR_DUE_Upload.Test.Indicator>1</FR_DUE_Upload.Test.Indicator>",
			b"<F><FR_DUE_Upload.Test.Indicator>1</FR_DUE_Upload.Test.Indicator></F>",
			b"<FR_DUE_UploadX><FR_DUE_Upload.Test.Indicator>1</FR_DUE_Upload.Test.Indicator></FR_DUE_UploadX>",
		):
			with self.subTest(payload=payload[:40]), self.assertRaises(dpae.DpaePayloadError) as raised:
				dpae.read_test_indicator(payload)
			self.assertIn("rooted on", str(raised.exception))

	def test_a_nested_indicator_is_refused(self):
		# Only a direct child of the root is the indicator the service reads.
		payload = (
			b"<FR_DUE_Upload><FR_DUE_Upload.Test.Indicator>1</FR_DUE_Upload.Test.Indicator>"
			b"<FR_DuesGroup><FR_DUE_Upload.Test.Indicator>120</FR_DUE_Upload.Test.Indicator>"
			b"</FR_DuesGroup></FR_DUE_Upload>"
		)
		with self.assertRaises(dpae.DpaePayloadError) as raised:
			dpae.read_test_indicator(payload)
		self.assertIn("nested", str(raised.exception))

	def test_an_indicator_only_nested_is_refused(self):
		payload = (
			b"<FR_DUE_Upload><FR_DuesGroup>"
			b"<FR_DUE_Upload.Test.Indicator>1</FR_DUE_Upload.Test.Indicator>"
			b"</FR_DuesGroup></FR_DUE_Upload>"
		)
		with self.assertRaises(dpae.DpaePayloadError):
			dpae.read_test_indicator(payload)

	def test_two_direct_indicators_are_refused(self):
		payload = (
			b"<FR_DUE_Upload><FR_DUE_Upload.Test.Indicator>1</FR_DUE_Upload.Test.Indicator>"
			b"<FR_DUE_Upload.Test.Indicator>1</FR_DUE_Upload.Test.Indicator></FR_DUE_Upload>"
		)
		with self.assertRaises(dpae.DpaePayloadError) as raised:
			dpae.read_test_indicator(payload)
		self.assertIn("2", str(raised.exception))

	def test_an_unknown_indicator_value_is_refused(self):
		for value in ("0", "2", "", "TST", "12O", "1200"):
			with self.subTest(value=value):
				with self.assertRaises(dpae.DpaePayloadError):
					dpae.read_test_indicator(self._document(value))

	def test_whitespace_cannot_mask_the_real_indicator(self):
		# Surrounding and inner whitespace is stripped before the comparison, so a
		# value written to look like a test indicator still reads as the real one.
		for value in (" 120 ", "1 20", "\n120\n", "\t120"):
			with self.subTest(value=value):
				self.assertEqual(dpae.read_test_indicator(self._document(value)), "120")


class TestNoFabrication(unittest.TestCase):
	def test_absent_values_produce_no_element(self):
		dues = support.official_example_dues()
		dues.employer.phone_number = None
		group = dues.employee_groups[0]
		group.contract.end_date = None

		text = support.build_flow(dues).decode("ISO-8859-1")
		self.assertNotIn("FR_EmployerContact", text)
		self.assertNotIn("FR_PhoneNumber", text)
		self.assertNotIn("FR_Contract.EndContract.Date", text)

	def test_no_empty_leaf_is_emitted(self):
		dues = support.official_example_dues()
		dues.employer.phone_number = None
		root = ET.fromstring(support.build_flow(dues))
		for element in root.iter():
			if len(element) == 0:
				self.assertTrue((element.text or "").strip(), f"empty leaf {element.tag}")

	def test_missing_required_value_is_refused_not_invented(self):
		dues = support.official_example_dues()
		dues.employee_groups[0].employee.nir = None
		with self.assertRaises(dpae.DpaeValidationError) as raised:
			support.build_flow(dues)
		self.assertIn("employee_groups[0].employee.nir", str(raised.exception))

	def test_contract_type_is_not_rendered_as_a_guess(self):
		# contract_type is a NAT/5491 control; the XML carries the supplied label
		# only, so no invented type vocabulary can appear in the document.
		dues = support.official_example_dues()
		dues.employee_groups[0].contract.contract_type = "2"
		text = support.build_flow(dues).decode("ISO-8859-1")
		self.assertIn("<FR_Contract.Nature.Code>CDI</FR_Contract.Nature.Code>", text)
		self.assertIn("<FR_Contract.HealthService.Text>387</FR_Contract.HealthService.Text>", text)


class TestEncoding(unittest.TestCase):
	def test_latin1_accents_survive(self):
		dues = support.official_example_dues()
		dues.employer.street_designation = "44 rue des Églises"
		payload = support.build_flow(dues)
		self.assertIn(b"\xc9", payload)  # É in ISO-8859-1
		self.assertNotIn("É".encode(), payload)
		root = ET.fromstring(payload)
		street = root.find("./FR_DuesGroup/FR_Employer/FR_EmployerAddress")
		self.assertIn("Églises", street[0].text)

	def test_unencodable_value_is_reported_with_its_field(self):
		dues = support.official_example_dues()
		dues.employee_groups[0].employee.surname = "钟"
		with self.assertRaises(dpae.DpaeValidationError) as raised:
			support.build_flow(dues)
		self.assertIn("employee_groups[0].employee.surname", str(raised.exception))


class TestSingleEmployeePerFlow(unittest.TestCase):
	def _two_employees(self):
		dues = support.official_example_dues()
		second = support.official_example_dues().employee_groups[0]
		second.employee.surname = "SECOND"
		dues.employee_groups.append(second)
		return dues

	def test_two_employees_are_refused_by_default(self):
		with self.assertRaises(dpae.DpaeValidationError) as raised:
			support.build_flow(self._two_employees())
		self.assertIn("employee_groups", str(raised.exception))

	def test_multi_hire_requires_an_explicit_opt_in(self):
		payload = support.build_flow(self._two_employees(), allow_multiple_employees=True)
		root = ET.fromstring(payload)
		groups = root.findall("./FR_DuesGroup/FR_EmployeeGroup")
		self.assertEqual(len(groups), 2)
		surnames = [group.find("./FR_Employee/FR_EmployeeIdentity")[0].text for group in groups]
		self.assertEqual(surnames, ["TEST", "SECOND"])

	def test_empty_group_list_is_refused(self):
		dues = support.official_example_dues()
		dues.employee_groups = []
		with self.assertRaises(dpae.DpaeValidationError) as raised:
			support.build_flow(dues)
		self.assertIn("employee_groups", str(raised.exception))


if __name__ == "__main__":
	unittest.main()
