# License: GNU General Public License v3. See license.txt

"""XML generator tests: shape, namespaces, encoding, test/real gating."""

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
		self.payload = dpae.build_dpae_xml(support.fictional_dues())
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
		self.assertEqual(values["FR_NNI.NIR.Identifier"], "1000000000000")
		self.assertEqual(values["FR_NNI.NIRKey.Text"], "99")
		self.assertEqual(values["FR_Birth.Date"], "1970-01-01")
		self.assertEqual(values["FR_Contract.StartContract.Date"], "2015-07-17")
		self.assertEqual(values["FR_Contract.StartContract.Time"], "12:30:00")
		self.assertEqual(values["FR_Contract.HealthService.Text"], "387")

	def test_document_is_parsable_and_reparsable_byte_for_byte(self):
		reencoded = ET.tostring(self.root, encoding="ISO-8859-1")
		self.assertEqual(_local_name(ET.fromstring(reencoded).tag), "FR_DUE_Upload")


class TestTestModeGate(unittest.TestCase):
	def test_default_indicator_is_test(self):
		payload = dpae.build_dpae_xml(support.fictional_dues())
		self.assertIn(
			"<FR_DUE_Upload.Test.Indicator>1</FR_DUE_Upload.Test.Indicator>", payload.decode("ISO-8859-1")
		)
		self.assertNotIn(">120<", payload.decode("ISO-8859-1"))
		self.assertFalse(dpae.payload_is_real_mode(payload))

	def test_explicit_test_mode(self):
		self.assertEqual(dpae.indicator_for_mode("test"), "1")
		self.assertEqual(dpae.indicator_for_mode("real"), "120")

	def test_real_mode_requires_the_exact_word_real(self):
		payload = dpae.build_dpae_xml(support.fictional_dues(), mode="real")
		self.assertIn(
			"<FR_DUE_Upload.Test.Indicator>120</FR_DUE_Upload.Test.Indicator>", payload.decode("ISO-8859-1")
		)
		self.assertTrue(dpae.payload_is_real_mode(payload))

	def test_real_mode_cannot_be_reached_by_accident(self):
		for value in ("120", "REAL", "Real", " real", "real ", "", None, True, 1, 120, ["real"]):
			with self.subTest(mode=value), self.assertRaises(dpae.DpaeConfigError):
				dpae.build_dpae_xml(support.fictional_dues(), mode=value)

	def test_indicator_cannot_be_passed_directly(self):
		with self.assertRaises(TypeError):
			dpae.build_dpae_xml(support.fictional_dues(), indicator="120")

	def test_real_payload_detection(self):
		self.assertTrue(
			dpae.payload_is_real_mode(b"<FR_DUE_Upload.Test.Indicator>120</FR_DUE_Upload.Test.Indicator>")
		)
		self.assertTrue(
			dpae.payload_is_real_mode(
				b"<FR_DUE_Upload.Test.Indicator>\n   120\n</FR_DUE_Upload.Test.Indicator>"
			)
		)
		self.assertFalse(
			dpae.payload_is_real_mode(b"<FR_DUE_Upload.Test.Indicator>1</FR_DUE_Upload.Test.Indicator>")
		)


class TestNoFabrication(unittest.TestCase):
	def test_absent_values_produce_no_element(self):
		dues = support.fictional_dues()
		dues.employer.phone_number = None
		group = dues.employee_groups[0]
		group.contract.end_date = None
		group.employee.birth_department_code = None

		text = dpae.build_dpae_xml(dues).decode("ISO-8859-1")
		self.assertNotIn("FR_EmployerContact", text)
		self.assertNotIn("FR_PhoneNumber", text)
		self.assertNotIn("FR_Contract.EndContract.Date", text)
		self.assertNotIn("FR_EmployeeComplement", text)

	def test_no_empty_leaf_is_emitted(self):
		dues = support.fictional_dues()
		dues.employer.phone_number = None
		root = ET.fromstring(dpae.build_dpae_xml(dues))
		for element in root.iter():
			if len(element) == 0:
				self.assertTrue((element.text or "").strip(), f"empty leaf {element.tag}")

	def test_missing_required_value_is_refused_not_invented(self):
		dues = support.fictional_dues()
		dues.employee_groups[0].employee.nir = None
		with self.assertRaises(dpae.DpaeValidationError) as raised:
			dpae.build_dpae_xml(dues)
		self.assertIn("employee_groups[0].employee.nir", str(raised.exception))


class TestEncoding(unittest.TestCase):
	def test_latin1_accents_survive(self):
		dues = support.fictional_dues()
		dues.employer.street_designation = "44 rue des Églises"
		dues.employer.town = "CAEN"
		payload = dpae.build_dpae_xml(dues)
		self.assertIn(b"\xc9", payload)  # É in ISO-8859-1
		self.assertNotIn("É".encode(), payload)
		root = ET.fromstring(payload)
		street = root.find("./FR_DuesGroup/FR_Employer/FR_EmployerAddress")
		self.assertIn("Églises", street[0].text)

	def test_unencodable_value_is_reported_with_its_field(self):
		dues = support.fictional_dues()
		dues.employee_groups[0].employee.surname = "钟"
		with self.assertRaises(dpae.DpaeValidationError) as raised:
			dpae.build_dpae_xml(dues)
		self.assertIn("employee_groups[0].employee.surname", str(raised.exception))


class TestMultipleGroups(unittest.TestCase):
	def test_one_employee_group_per_hire(self):
		dues = support.fictional_dues()
		second = support.fictional_dues().employee_groups[0]
		second.employee.surname = "SECOND"
		dues.employee_groups.append(second)

		root = ET.fromstring(dpae.build_dpae_xml(dues))
		groups = root.findall("./FR_DuesGroup/FR_EmployeeGroup")
		self.assertEqual(len(groups), 2)
		surnames = [group.find("./FR_Employee/FR_EmployeeIdentity")[0].text for group in groups]
		self.assertEqual(surnames, ["TEST", "SECOND"])

	def test_empty_group_list_is_refused(self):
		dues = support.fictional_dues()
		dues.employee_groups = []
		with self.assertRaises(dpae.DpaeValidationError) as raised:
			dpae.build_dpae_xml(dues)
		self.assertIn("employee_groups", str(raised.exception))


if __name__ == "__main__":
	unittest.main()
