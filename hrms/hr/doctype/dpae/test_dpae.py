# License: GNU General Public License v3. See license.txt

"""Bench suite of the ``DPAE`` DocType.

Same parcours as ``tests/test_dpae_doctype.py``, played against a real site:
an active establishment of the test company, an employee, a submitted timesheet
with one line, the draft created from that line (employer block prefilled from the
establishment), the local validation, the duplicate refusal, the permission
refusal and the test flow.

    bench --site <site> run-tests --doctype DPAE

The offline suite stays authoritative on this forge, where ``bench`` is not
installed; this one is the integration counterpart to replay on a site.
"""

from __future__ import annotations

import frappe
from frappe.utils import add_days, nowdate

from erpnext.projects.doctype.timesheet.test_timesheet import make_timesheet
from erpnext.setup.doctype.employee.test_employee import make_employee

from hrms.hr.doctype.dpae.dpae import (
	DECLARATION_CONFIRMATION,
	STATUS_DECLARED,
	STATUS_VALIDATED,
	confirm_declaration,
	create_from_timesheet_detail,
	generate_test_xml,
	sync_timesheet_declared_status,
	withdraw_timesheet_declared_status,
)
from hrms.tests.utils import HRMSTestSuite

#: Fictive identity, SIRET, address and NIR of the doctype suite: male, born
#: 1970-01-01 in Paris (department 75), INSEE key 40.
FICTIVE_NIR = "1700175000000"
FICTIVE_NIR_KEY = "40"


class TestDPAE(HRMSTestSuite):
	def setUp(self):
		super().setUp()
		self.etablissement = self.make_etablissement()
		self.employee = make_employee("dpae_test@example.com", company="_Test Company")
		self.timesheet = make_timesheet(self.employee, company="_Test Company")
		self.timesheet_detail = self.timesheet.time_logs[0].name

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def make_etablissement(self, **values):
		"""The single active establishment of the test company, SIRET included."""

		payload = {
			"doctype": "Etablissement",
			"company": "_Test Company",
			"siret": "12345678901234",
			"nom": "FICTIF",
			"prenom": "Jean",
			"service": "25",
			"active": 1,
			"motdepasse": "motdepasse-fictif",
			"ape_code": "6201Z",
			"urssaf_code": "751",
			"employer_street_designation": "1 RUE FICTIVE",
			"employer_postal_code": "75001",
			"employer_town": "PARIS",
			"employer_phone_number": "0102030405",
			**values,
		}
		doc = frappe.get_doc(payload)
		doc.insert(ignore_permissions=True)
		return doc

	def make_declaration(self, **values):
		doc = create_from_timesheet_detail(self.timesheet_detail)
		for fieldname, value in values.items():
			doc.set(fieldname, value)
		return doc

	def complete(self, status=STATUS_VALIDATED):
		doc = self.make_declaration()
		doc.update(
			{
				"siret": "12345678901234",
				"ape_code": "6201Z",
				"urssaf_code": "751",
				"employer_street_designation": "1 RUE FICTIVE",
				"employer_postal_code": "75001",
				"employer_town": "PARIS",
				"employer_phone_number": "0102030405",
				"surname": "DUPONT",
				"christian_name": "JEAN",
				"sex_code": "1",
				"nir": FICTIVE_NIR,
				"nir_key": FICTIVE_NIR_KEY,
				"birth_date": "1970-01-01",
				"birth_town": "PARIS",
				"birth_department_code": "75",
				"contract_type": "2",
				"nature_code": "CDI",
				"health_service_code": "MT01",
				"start_date": add_days(nowdate(), -1),
				"start_time": "09:00",
				"status": status,
			}
		)
		doc.save()
		return doc

	def test_draft_is_created_from_the_timesheet_detail(self):
		doc = create_from_timesheet_detail(self.timesheet_detail)

		self.assertEqual(doc.doctype, "DPAE")
		self.assertEqual(doc.docstatus, 0)
		self.assertEqual(doc.timesheet_detail, self.timesheet_detail)
		self.assertEqual(doc.timesheet, self.timesheet.name)
		self.assertEqual(doc.employee, self.employee)
		self.assertEqual(doc.company, self.timesheet.company)
		self.assertEqual(doc.status, "Brouillon")
		self.assertEqual(doc.declared_on, nowdate())

	def test_only_read_values_are_prefilled(self):
		doc = create_from_timesheet_detail(self.timesheet_detail)

		employee = frappe.get_doc("Employee", self.employee)
		self.assertEqual(doc.surname, employee.last_name)
		self.assertEqual(doc.christian_name, employee.first_name)
		self.assertEqual(doc.birth_date, employee.date_of_birth)

		for fieldname in (
			"nir",
			"nir_key",
			"birth_town",
			"birth_department_code",
			"health_service_code",
			"contract_type",
			"nature_code",
		):
			self.assertFalse(doc.get(fieldname), f"{fieldname} must be entered by HR")

		# The employer block is the one of the single active establishment.
		self.assertEqual(doc.etablissement, self.etablissement.name)
		self.assertEqual(doc.siret, "12345678901234")
		self.assertEqual(doc.employer_town, "PARIS")

	def test_a_line_is_declared_once(self):
		create_from_timesheet_detail(self.timesheet_detail)

		with self.assertRaises(frappe.ValidationError):
			create_from_timesheet_detail(self.timesheet_detail)

	def test_a_complete_declaration_validates(self):
		doc = self.complete()

		self.assertEqual(doc.status, STATUS_VALIDATED)

	def test_an_incomplete_declaration_cannot_be_validated(self):
		doc = self.make_declaration()
		doc.status = STATUS_VALIDATED

		with self.assertRaises(frappe.ValidationError) as raised:
			doc.save()
		message = str(raised.exception)
		self.assertIn("nir", message)
		self.assertIn("health_service_code", message)

	def test_incoherent_links_are_refused(self):
		doc = self.make_declaration()
		doc.timesheet = make_timesheet(make_employee("dpae_other@example.com", company="_Test Company")).name

		with self.assertRaises(frappe.ValidationError):
			doc.save()

	def test_an_emptied_sales_order_is_refused(self):
		doc = self.complete()

		if not doc.sales_order:
			self.skipTest("the timesheet line of this site carries no sales order")

		doc.sales_order = None
		with self.assertRaises(frappe.ValidationError) as raised:
			doc.save()
		self.assertIn("sales_order", str(raised.exception))

	def test_the_test_flow_is_rendered_in_test_mode(self):
		doc = self.complete()

		xml = generate_test_xml(doc.name)

		self.assertIn("<FR_DUE_Upload.Test.Indicator>1</FR_DUE_Upload.Test.Indicator>", xml)
		self.assertIn('encoding="ISO-8859-1"', xml)
		self.assertEqual(frappe.db.get_value("DPAE", doc.name, "status"), STATUS_VALIDATED)

	def test_only_hr_may_declare_and_render(self):
		doc = self.complete()
		frappe.set_user("Guest")

		with self.assertRaises(frappe.PermissionError):
			create_from_timesheet_detail(self.timesheet_detail)
		with self.assertRaises(frappe.PermissionError):
			generate_test_xml(doc.name)

	def test_the_linked_establishment_is_canonical_for_the_siret(self):
		doc = self.complete()
		other = self.make_etablissement(siret="98765432109876", nom="AUTRE")

		doc.etablissement = other.name
		with self.assertRaises(frappe.ValidationError) as raised:
			doc.save()
		message = str(raised.exception)
		self.assertIn("siret", message)
		self.assertIn("12345678901234", message)

		self.assertEqual(
			frappe.db.get_value("DPAE", doc.name, "etablissement"), self.etablissement.name
		)

		# A stored link cannot make a flow render the previous SIRET either.
		frappe.db.set_value("DPAE", doc.name, "etablissement", other.name)
		with self.assertRaises(frappe.ValidationError) as raised:
			generate_test_xml(doc.name)
		self.assertIn("siret", str(raised.exception))

	def test_a_server_side_confirmation_declares_the_line_and_its_timesheet(self):
		doc = self.complete()

		self.assertEqual(confirm_declaration(doc.name, DECLARATION_CONFIRMATION), STATUS_DECLARED)
		self.assertEqual(frappe.db.get_value("DPAE", doc.name, "status"), STATUS_DECLARED)
		# The confirmation promotes the parent in the same server workflow; the
		# explicit transition below must stay idempotent on a sheet already declared.
		self.assertEqual(
			frappe.db.get_value("Timesheet", self.timesheet.name, "status"), "Declared"
		)
		self.assertEqual(
			sync_timesheet_declared_status(self.timesheet.name), "Declared"
		)
		self.assertEqual(frappe.db.get_value("Timesheet", self.timesheet.name, "status"), "Declared")

	def test_a_plain_save_cannot_produce_the_declared_status(self):
		doc = self.complete()
		doc.status = STATUS_DECLARED

		with self.assertRaises(frappe.ValidationError):
			doc.save()
		self.assertEqual(frappe.db.get_value("DPAE", doc.name, "status"), STATUS_VALIDATED)

	def test_a_billed_timesheet_is_not_declared(self):
		doc = self.complete()
		confirm_declaration(doc.name, DECLARATION_CONFIRMATION)
		frappe.db.set_value("Timesheet", self.timesheet.name, "status", "Billed")

		self.assertEqual(sync_timesheet_declared_status(self.timesheet.name), "Billed")
		self.assertEqual(frappe.db.get_value("Timesheet", self.timesheet.name, "status"), "Billed")

	def test_the_line_status_field_is_installed(self):
		meta = frappe.get_meta("Timesheet Detail")
		self.assertTrue(meta.has_field("status"))
		self.assertFalse(meta.has_field("dpae_status"))

		field = meta.get_field("status")
		self.assertEqual(field.fieldtype, "Select")
		self.assertEqual(field.read_only, 1)
		self.assertEqual(field.no_copy, 1)
		self.assertEqual(field.default, "Draft")
		self.assertEqual(
			field.options.split("\n"),
			[
				"Draft",
				"Sent",
				"Declared",
				"Submitted",
				"Billed",
				"Payslip",
				"Completed",
				"Cancelled",
			],
		)

	def test_the_line_carries_the_status_of_its_timesheet(self):
		"""The declaration status stays in the DPAE; the line reads its sheet."""

		doc = self.complete()
		sheet_status = frappe.db.get_value("Timesheet", self.timesheet.name, "status")

		self.assertEqual(
			frappe.db.get_value("Timesheet Detail", self.timesheet_detail, "status"),
			sheet_status,
		)
		self.assertNotEqual(sheet_status, STATUS_VALIDATED)

		confirm_declaration(doc.name, DECLARATION_CONFIRMATION)

		self.assertEqual(
			frappe.db.get_value("Timesheet Detail", self.timesheet_detail, "status"),
			"Declared",
		)

	def test_the_timesheet_memorises_the_status_before_the_declaration(self):
		meta = frappe.get_meta("Timesheet")
		self.assertTrue(meta.has_field("pre_declared_status"))

		field = meta.get_field("pre_declared_status")
		self.assertEqual(field.fieldtype, "Select")
		self.assertEqual(field.read_only, 1)
		self.assertEqual(field.no_copy, 1)
		self.assertEqual(field.hidden, 1)
		self.assertEqual(
			field.options.split("\n"),
			[
				"Draft",
				"Sent",
				"Declared",
				"Submitted",
				"Billed",
				"Payslip",
				"Completed",
				"Cancelled",
			],
		)

	def test_a_sent_timesheet_is_restored_when_its_declaration_leaves(self):
		"""The declaration cycle memorises ``Sent`` and puts it back on withdrawal."""

		doc = self.complete()
		frappe.db.set_value("Timesheet", self.timesheet.name, "status", "Sent")

		confirm_declaration(doc.name, DECLARATION_CONFIRMATION)

		self.assertEqual(
			frappe.db.get_value("Timesheet", self.timesheet.name, "status"), "Declared"
		)
		self.assertEqual(
			frappe.db.get_value("Timesheet", self.timesheet.name, "pre_declared_status"),
			"Sent",
		)

		self.assertEqual(
			withdraw_timesheet_declared_status(
				self.timesheet.name, undeclared_details=(self.timesheet_detail,)
			),
			"Sent",
		)
		self.assertEqual(
			frappe.db.get_value("Timesheet", self.timesheet.name, "status"), "Sent"
		)
		self.assertIsNone(
			frappe.db.get_value("Timesheet", self.timesheet.name, "pre_declared_status")
		)
