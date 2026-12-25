# License: GNU General Public License v3. See license.txt

"""Tests of the ``DPAE`` DocType, replayed offline with a Python harness.

``bench`` is not available on this forge, so this suite installs the in-memory
Frappe double of :mod:`dpae_doctype_harness` and exercises the real controller and
the real ``dpae.json`` metadata. Run it from the repository root:

    python3 -m unittest discover -s hrms/hr/doctype/dpae/tests -p 'test_*.py'

Covered, as the contract requires: creation from a ``Timesheet Detail``,
incoherent links, duplicates, permissions, missing fields, local validation and
the test flow. Every test runs with sockets forbidden, which proves that neither
a save nor a render reaches the network. ``test_dpae.py``, next to the
controller, holds the same parcours for a real ``bench run-tests``.
"""

from __future__ import annotations

import os
import socket
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import dpae_doctype_harness as harness

STORE = harness.install()
CONTROLLER = STORE.controller


def forbidden(*args, **kwargs):
	raise AssertionError("network access attempted by the DPAE DocType")


class DpaeTestCase(unittest.TestCase):
	"""Common setup: fresh declarations, no network, HR Manager by default."""

	def setUp(self):
		harness.reset()
		self.store = STORE
		self.controller = CONTROLLER
		self._socket = socket.socket
		self._getaddrinfo = socket.getaddrinfo
		socket.socket = forbidden
		socket.getaddrinfo = forbidden

	def tearDown(self):
		socket.socket = self._socket
		socket.getaddrinfo = self._getaddrinfo
		harness.reset()

	def act_as(self, *roles):
		self.store.session_roles = set(roles)

	def stored(self, name):
		return self.store.tables[harness.DPAE_DOCTYPE].get(name)


class DpaeMetadataTest(DpaeTestCase):
	"""The DocType is the one the contract describes."""

	def setUp(self):
		super().setUp()
		self.meta = harness.load_metadata()
		self.fields = {field["fieldname"]: field for field in self.meta["fields"]}

	def test_document_is_not_submittable(self):
		self.assertEqual(self.meta["is_submittable"], 0)
		self.assertEqual([state["state"] for state in self.meta.get("states", [])], [])

	def test_links_are_declared(self):
		expected = {
			"timesheet_detail": "Timesheet Detail",
			"timesheet": "Timesheet",
			"employee": "Employee",
			"sales_order": "Sales Order",
			"company": "Company",
		}
		for fieldname, options in expected.items():
			with self.subTest(field=fieldname):
				field = self.fields[fieldname]
				self.assertEqual(field["fieldtype"], "Link")
				self.assertEqual(field["options"], options)
		self.assertEqual(self.fields["timesheet_detail"].get("unique"), 1)

	def test_status_vocabulary_stops_before_any_deposit(self):
		# ``Déclaré`` belongs to the vocabulary but is reserved for the deposit
		# confirmation workflow: no draft, validation or test flow produces it.
		options = self.fields["status"]["options"].split("\n")
		self.assertEqual(options, ["Brouillon", "Validé", "Test", "Déclaré"])
		self.assertEqual(self.fields["status"]["default"], "Brouillon")
		for forbidden_status in ("Déposé", "Réel", "Real", "Deposited"):
			self.assertNotIn(forbidden_status, options)

	def test_dpae_fields_are_present(self):
		expected = (
			"siret",
			"ape_code",
			"urssaf_code",
			"employer_street_designation",
			"employer_postal_code",
			"employer_town",
			"employer_phone_number",
			"surname",
			"christian_name",
			"sex_code",
			"nir",
			"nir_key",
			"birth_date",
			"birth_town",
			"birth_department_code",
			"contract_type",
			"nature_code",
			"start_date",
			"start_time",
			"end_date",
			"health_service_code",
			"declared_on",
		)
		for fieldname in expected:
			with self.subTest(field=fieldname):
				self.assertIn(fieldname, self.fields)

	def test_contract_type_and_sex_vocabularies_are_the_published_codes(self):
		self.assertEqual(self.fields["contract_type"]["options"].split("\n"), ["1", "2", "3"])
		self.assertEqual(self.fields["sex_code"]["options"].split("\n"), ["1", "2"])

	def test_no_credential_is_stored_in_the_doctype(self):
		sensitive = ("motdepasse", "password", "passwd", "token", "jeton", "secret", "apikey", "api_key")
		for fieldname, field in self.fields.items():
			with self.subTest(field=fieldname):
				self.assertNotIn(field.get("fieldtype"), ("Password",))
				for word in sensitive:
					self.assertNotIn(word, fieldname.lower())

	def test_declared_on_is_the_injected_reference_date(self):
		self.assertEqual(self.fields["declared_on"]["fieldtype"], "Date")
		self.assertEqual(self.fields["declared_on"]["default"], "Today")


class DpaeDraftCreationTest(DpaeTestCase):
	"""``create_from_timesheet_detail`` returns a draft built from what it reads."""

	def create(self, detail=harness.DETAIL, **kwargs):
		return self.controller.create_from_timesheet_detail(detail, **kwargs)

	def test_draft_is_created_from_the_detail(self):
		doc = self.create()
		self.assertTrue(doc.name)
		self.assertEqual(doc.timesheet_detail, harness.DETAIL)
		self.assertEqual(doc.timesheet, harness.TIMESHEET)
		self.assertEqual(doc.employee, harness.EMPLOYEE)
		self.assertEqual(doc.employee_name, harness.EMPLOYEE_NAME)
		self.assertEqual(doc.company, harness.COMPANY)
		self.assertEqual(doc.sales_order, harness.SALES_ORDER)
		self.assertEqual(doc.status, "Brouillon")
		self.assertEqual(doc.declared_on, harness._nowdate())
		self.assertIsNotNone(self.stored(doc.name))

	def test_identity_sex_and_dates_come_from_the_records(self):
		doc = self.create()
		self.assertEqual(doc.surname, "Dupont")
		self.assertEqual(doc.christian_name, "Jean")
		self.assertEqual(doc.sex_code, "1")
		self.assertEqual(doc.birth_date, "1970-01-01")
		self.assertEqual(doc.start_date, harness.START_DATE)
		self.assertEqual(doc.start_time, "09:00")

	def test_hr_only_fields_stay_empty(self):
		# The employer block is prefilled from the single active establishment of
		# the company; everything only HR can attest stays empty.
		doc = self.create()
		for fieldname in ("nir", "nir_key", "birth_town", "birth_department_code"):
			with self.subTest(field=fieldname):
				self.assertIn(getattr(doc, fieldname), (None, ""))
		for fieldname in ("contract_type", "nature_code", "health_service_code", "end_date"):
			with self.subTest(field=fieldname):
				self.assertIn(getattr(doc, fieldname), (None, ""))

	def test_unknown_gender_leaves_the_sex_code_empty(self):
		doc = self.create(detail=harness.OTHER_DETAIL)
		self.assertIsNone(doc.sex_code or None)
		self.assertEqual(doc.surname, "Fictive")
		self.assertEqual(doc.employee, harness.OTHER_EMPLOYEE)
		self.assertIsNone(doc.sales_order or None)

	def test_unknown_detail_is_refused(self):
		with self.assertRaises(harness.ValidationError) as raised:
			self.create(detail="does-not-exist")
		self.assertIn("timesheet_detail", str(raised.exception))
		self.assertEqual(self.store.tables[harness.DPAE_DOCTYPE], {})

	def test_empty_detail_is_refused(self):
		with self.assertRaises(harness.ValidationError) as raised:
			self.controller.create_from_timesheet_detail("")
		self.assertIn("timesheet_detail", str(raised.exception))

	def test_detail_of_another_timesheet_is_refused(self):
		with self.assertRaises(harness.ValidationError) as raised:
			self.create(timesheet=harness.OTHER_TIMESHEET)
		self.assertIn("timesheet", str(raised.exception))
		self.assertEqual(self.store.tables[harness.DPAE_DOCTYPE], {})

	def test_duplicate_is_refused(self):
		first = self.create()
		with self.assertRaises(harness.ValidationError) as raised:
			self.controller.create_from_timesheet_detail(harness.DETAIL)
		self.assertIn("timesheet_detail", str(raised.exception))
		self.assertIn(first.name, str(raised.exception))
		self.assertEqual(len(self.store.tables[harness.DPAE_DOCTYPE]), 1)

	def test_hr_user_and_hr_manager_may_create(self):
		for role in ("HR User", "HR Manager"):
			with self.subTest(role=role):
				harness.reset()
				self.act_as(role)
				doc = self.controller.create_from_timesheet_detail(harness.DETAIL)
				self.assertTrue(self.stored(doc.name))

	def test_other_roles_are_refused(self):
		self.act_as("Employee")
		with self.assertRaises(harness.PermissionError):
			self.controller.create_from_timesheet_detail(harness.DETAIL)
		self.assertEqual(self.store.tables[harness.DPAE_DOCTYPE], {})


class DpaeValidationTest(DpaeTestCase):
	"""``validate`` checks the links, the uniqueness and the declaration itself."""

	def test_draft_may_stay_incomplete(self):
		doc = self.controller.create_from_timesheet_detail(harness.DETAIL)
		self.assertIn(doc.nir, (None, ""))
		self.assertIsNotNone(self.stored(doc.name))

	def test_valid_declaration_passes(self):
		doc = harness.complete_declaration(self.store, status="Validé")
		doc.validate()
		self.assertEqual(doc.status, "Validé")

	def test_incoherent_timesheet_is_refused(self):
		doc = harness.complete_declaration(self.store, status="Validé", timesheet=harness.OTHER_TIMESHEET)
		with self.assertRaises(harness.ValidationError) as raised:
			doc.validate()
		self.assertIn("timesheet", str(raised.exception))

	def test_incoherent_employee_is_refused(self):
		doc = harness.complete_declaration(self.store, status="Validé", employee=harness.OTHER_EMPLOYEE)
		with self.assertRaises(harness.ValidationError) as raised:
			doc.validate()
		self.assertIn("employee", str(raised.exception))

	def test_incoherent_company_is_refused(self):
		doc = harness.complete_declaration(self.store, status="Validé", company="_Other Company")
		with self.assertRaises(harness.ValidationError) as raised:
			doc.validate()
		self.assertIn("company", str(raised.exception))

	def test_unverifiable_sales_order_is_refused(self):
		doc = self.controller.create_from_timesheet_detail(harness.OTHER_DETAIL)
		doc.sales_order = harness.SALES_ORDER
		with self.assertRaises(harness.ValidationError) as raised:
			doc.validate()
		self.assertIn("sales_order", str(raised.exception))

	def test_wrong_sales_order_is_refused(self):
		self.assert_sales_order_refused(sales_order=harness.OTHER_SALES_ORDER)

	def assert_sales_order_refused(self, **overrides):
		"""The line carries ``SALES_ORDER``; ``overrides`` break the link."""

		doc = harness.complete_declaration(self.store, status="Validé", **overrides)
		self.assertEqual(
			self.store.db.get_value("Timesheet Detail", harness.DETAIL, "sales_order"), harness.SALES_ORDER
		)
		with self.assertRaises(harness.ValidationError) as raised:
			doc.validate()
		message = str(raised.exception)
		self.assertIn("Champ « sales_order »", message)
		self.assertIn(harness.SALES_ORDER, message)
		return message

	def test_emptied_sales_order_is_refused(self):
		self.assert_sales_order_refused(sales_order=None)

	def test_blank_sales_order_is_refused(self):
		self.assert_sales_order_refused(sales_order="")

	def test_emptied_sales_order_is_refused_on_a_draft(self):
		# The incomplete-draft tolerance covers what HR has not entered yet, not a
		# link that contradicts the declared line: emptying it is refused even on
		# a « Brouillon ».
		draft = self.controller.create_from_timesheet_detail(harness.DETAIL)
		self.assertEqual(draft.status, "Brouillon")
		draft.sales_order = None
		with self.assertRaises(harness.ValidationError) as raised:
			draft.validate()
		self.assertIn("sales_order", str(raised.exception))

	def test_emptied_sales_order_cannot_be_saved(self):
		draft = self.controller.create_from_timesheet_detail(harness.DETAIL)
		draft.sales_order = ""
		with self.assertRaises(harness.ValidationError) as raised:
			self.store.insert(draft)
		self.assertIn("sales_order", str(raised.exception))
		self.assertEqual(len(self.store.tables[harness.DPAE_DOCTYPE]), 1)

	def test_a_line_without_order_keeps_the_declaration_empty(self):
		doc = self.controller.create_from_timesheet_detail(harness.OTHER_DETAIL)
		self.assertIn(doc.sales_order, (None, ""))
		doc.validate()
		self.assertIsNone(self.store.db.get_value("Timesheet Detail", harness.OTHER_DETAIL, "sales_order"))

	def test_duplicate_is_refused_on_save(self):
		first = harness.complete_declaration(self.store, status="Validé")
		with self.assertRaises(harness.ValidationError) as raised:
			harness.complete_declaration(self.store, status="Brouillon")
		self.assertIn("timesheet_detail", str(raised.exception))
		self.assertIn(first.name, str(raised.exception))
		self.assertEqual(len(self.store.tables[harness.DPAE_DOCTYPE]), 1)

	def test_a_document_may_be_revalidated_against_itself(self):
		doc = harness.complete_declaration(self.store, status="Validé")
		doc.validate()
		self.assertEqual(
			self.store.db.exists(harness.DPAE_DOCTYPE, {"timesheet_detail": harness.DETAIL}), doc.name
		)

	def test_validated_status_requires_every_mandatory_field(self):
		draft = self.controller.create_from_timesheet_detail(harness.DETAIL)
		draft.status = "Validé"
		with self.assertRaises(harness.ValidationError) as raised:
			draft.validate()
		message = str(raised.exception)
		# The identity and the dates were read from the records, the employer block
		# came from the single active establishment; what HR has not entered yet is
		# named field by field.
		for fieldname in (
			"nir",
			"birth_town",
			"birth_department_code",
			"contract_type",
			"nature_code",
			"health_service_code",
		):
			with self.subTest(field=fieldname):
				self.assertIn(fieldname, message)
		self.assertNotIn("« surname »", message)
		self.assertNotIn("« start_date »", message)

	def test_status_is_limited_to_the_declared_vocabulary(self):
		doc = harness.complete_declaration(self.store, status="Déposé")
		with self.assertRaises(harness.ValidationError) as raised:
			doc.validate()
		self.assertIn("status", str(raised.exception))

	def test_every_issue_names_its_frappe_field(self):
		doc = harness.complete_declaration(self.store, status="Validé", siret="123")
		with self.assertRaises(harness.ValidationError) as raised:
			doc.validate()
		message = str(raised.exception)
		self.assertIn("Champ « siret »", message)
		self.assertIn("14 digits", message)

	def test_hire_window_uses_the_document_declaration_date(self):
		doc = harness.complete_declaration(
			self.store, status="Validé", start_date="2010-01-01", declared_on=harness.DECLARED_ON
		)
		with self.assertRaises(harness.ValidationError) as raised:
			doc.validate()
		message = str(raised.exception)
		self.assertIn("start_date", message)
		self.assertIn(harness.DECLARED_ON, message)

	def test_the_window_moves_with_the_declaration_date(self):
		doc = harness.complete_declaration(
			self.store, status="Validé", start_date="2010-01-01", declared_on="2010-02-01"
		)
		doc.validate()
		self.assertEqual(doc.start_date, "2010-01-01")

	def test_missing_links_do_not_crash_the_controller(self):
		doc = self.store.new_doc(harness.DPAE_DOCTYPE, status="Brouillon", declared_on=harness.DECLARED_ON)
		doc.validate_links()
		doc.validate_unique_timesheet_detail()

	def test_publication_maps_every_socle_field(self):
		mapping = {
			"employer.postal_code": "employer_postal_code",
			"employer.street_designation": "employer_street_designation",
			"employer.phone_number": "employer_phone_number",
			"employee_groups[0].employee.nir": "nir",
			"employee_groups[0].employee.birth_department_code": "birth_department_code",
			"employee_groups[0].contract.health_service_code": "health_service_code",
			"employee_groups[0].contract.end_date": "end_date",
			"employee_groups": "timesheet_detail",
			"dues": "timesheet_detail",
		}
		for issue_field, fieldname in mapping.items():
			with self.subTest(field=issue_field):
				self.assertEqual(self.controller.frappe_field_for(issue_field), fieldname)


class DpaeTestFlowTest(DpaeTestCase):
	"""The test flow is rendered on demand, in test mode, and never stored."""

	def complete(self, **overrides):
		return harness.complete_declaration(self.store, status="Validé", **overrides)

	def test_flow_is_rendered_in_test_mode(self):
		doc = self.complete()
		xml = self.controller.generate_test_xml(doc.name)
		self.assertIn("<FR_DUE_Upload.Test.Indicator>1</FR_DUE_Upload.Test.Indicator>", xml)
		self.assertNotIn("<FR_DUE_Upload.Test.Indicator>120", xml)
		self.assertIn("FR_EmployeeGroup", xml)
		self.assertIn(harness.FICTIVE_NIR, xml)

	def test_flow_is_iso_8859_1(self):
		doc = self.complete()
		xml = self.controller.generate_test_xml(doc.name)
		self.assertIn('encoding="ISO-8859-1"', xml)
		self.assertIn(xml, xml.encode("ISO-8859-1").decode("ISO-8859-1"))

	def test_flow_is_not_persisted(self):
		doc = self.complete()
		before = dict(self.store.tables[harness.DPAE_DOCTYPE])
		xml = self.controller.generate_test_xml(doc.name)
		self.assertNotIn(
			xml,
			[
				str(value)
				for row in self.store.tables[harness.DPAE_DOCTYPE].values()
				for value in row.values()
			],
		)
		self.assertEqual(set(self.store.tables[harness.DPAE_DOCTYPE]), set(before))
		self.assertEqual(self.stored(doc.name), before[doc.name])

	def test_flow_is_not_kept_on_the_controller_module_fields(self):
		doc = self.complete()
		self.controller.generate_test_xml(doc.name)
		fieldnames = {field["fieldname"] for field in harness.load_metadata()["fields"]}
		self.assertEqual(fieldnames & {"xml", "test_xml", "flow", "dpae_xml"}, set())

	def test_incomplete_declaration_cannot_be_rendered(self):
		doc = self.controller.create_from_timesheet_detail(harness.DETAIL)
		with self.assertRaises(harness.ValidationError) as raised:
			self.controller.generate_test_xml(doc.name)
		message = str(raised.exception)
		for fieldname in ("nir", "health_service_code", "contract_type"):
			with self.subTest(field=fieldname):
				self.assertIn(fieldname, message)

	def test_flow_requires_hr_permission(self):
		doc = self.complete()
		self.act_as("Employee")
		with self.assertRaises(harness.PermissionError):
			self.controller.generate_test_xml(doc.name)

	def test_unknown_document_is_refused(self):
		with self.assertRaises(harness.DoesNotExistError):
			self.controller.generate_test_xml("DPAE-2026-99999")

	def test_empty_name_is_refused(self):
		with self.assertRaises(harness.ValidationError) as raised:
			self.controller.generate_test_xml("")
		self.assertIn("name", str(raised.exception))

	def test_logs_carry_no_nir_and_no_credential(self):
		doc = self.complete()
		self.controller.generate_test_xml(doc.name)
		self.assertTrue(self.store.log_lines, "the rendering should leave one trace")
		joined = "\n".join(self.store.log_lines)
		self.assertIn(doc.name, joined)
		self.assertNotIn(harness.FICTIVE_NIR, joined)
		self.assertNotIn(harness.FICTIVE_NIR_KEY + "\n", joined)
		for word in ("motdepasse", "password", "token", "jeton"):
			self.assertNotIn(word, joined.lower())
		self.assertNotIn("FR_DUE_Upload", joined)

	def test_rendering_is_deterministic(self):
		doc = self.complete()
		first = self.controller.generate_test_xml(doc.name)
		second = self.controller.generate_test_xml(doc.name)
		self.assertEqual(first, second)


class DpaeCredentialsTest(DpaeTestCase):
	"""The subscriber account lives in the environment, never in the DocType."""

	def test_config_is_read_from_the_environment(self):
		config = self.controller.load_config_from_environment(
			{
				"DPAE_SIRET": "12345678901234",
				"DPAE_NOM": "FICTIF",
				"DPAE_PRENOM": "Jean",
				"DPAE_MOTDEPASSE": "motdepasse-fictif",
			}
		)
		self.assertEqual(config.siret, "12345678901234")
		self.assertEqual(config.service, "25")
		self.assertNotIn("motdepasse-fictif", repr(config))

	def test_concentrator_service_is_honoured(self):
		config = self.controller.load_config_from_environment(
			{
				"DPAE_SIRET": "12345678901234",
				"DPAE_NOM": "FICTIF",
				"DPAE_PRENOM": "Jean",
				"DPAE_MOTDEPASSE": "motdepasse-fictif",
				"DPAE_SERVICE": "98",
			}
		)
		self.assertEqual(config.service, "98")

	def test_missing_variables_are_named_without_echoing_values(self):
		with self.assertRaises(self.controller.DpaeConfigError) as raised:
			self.controller.load_config_from_environment({"DPAE_SIRET": "12345678901234"})
		message = str(raised.exception)
		self.assertIn("DPAE_NOM", message)
		self.assertIn("DPAE_MOTDEPASSE", message)
		self.assertNotIn("12345678901234", message)

	def test_blank_variables_are_refused(self):
		with self.assertRaises(self.controller.DpaeConfigError) as raised:
			self.controller.load_config_from_environment(
				{
					"DPAE_SIRET": "12345678901234",
					"DPAE_NOM": "FICTIF",
					"DPAE_PRENOM": "Jean",
					"DPAE_MOTDEPASSE": "   ",
				}
			)
		self.assertIn("DPAE_MOTDEPASSE", str(raised.exception))

	def test_the_document_reads_no_credential_from_its_own_fields(self):
		with open(self.controller.__file__, encoding="utf-8") as handle:
			xml_source = handle.read()
		self.assertNotIn("self.motdepasse", xml_source)
		self.assertNotIn("self.password", xml_source)
		self.assertIn("os.environ", xml_source)


if __name__ == "__main__":
	unittest.main()
