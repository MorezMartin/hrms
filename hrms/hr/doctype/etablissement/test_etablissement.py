# License: GNU General Public License v3. See license.txt

"""Bench suite of the ``Etablissement`` DocType.

Same intent as ``tests/test_etablissement_doctype.py``, played against a real
site: a 14-digit unique SIRET, the ``25``/``98`` service vocabulary, the password
stored masked and read back server-side only, and ``permlevel: 1`` reserved to
System Manager.

    bench --site <site> run-tests --doctype Etablissement

The offline suite stays authoritative on this forge, where ``bench`` is not
installed; this one is the integration counterpart to replay on a site.
"""

from __future__ import annotations

import frappe

from hrms.tests.utils import HRMSTestSuite

FICTIVE_PASSWORD = "motdepasse-fictif"


class TestEtablissement(HRMSTestSuite):
	def setUp(self):
		super().setUp()
		self.etablissement = self.make_etablissement()

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def make_etablissement(self, **values):
		payload = {
			"doctype": "Etablissement",
			"company": "_Test Company",
			"siret": "12345678901234",
			"nom": "FICTIF",
			"prenom": "Jean",
			"service": "25",
			"active": 1,
			"motdepasse": FICTIVE_PASSWORD,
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

	def test_a_siret_is_fourteen_digits(self):
		with self.assertRaises(frappe.ValidationError) as raised:
			self.make_etablissement(siret="1234567890123")
		self.assertIn("siret", str(raised.exception))

	def test_a_duplicate_siret_is_refused(self):
		with self.assertRaises(frappe.ValidationError) as raised:
			self.make_etablissement()
		self.assertIn("siret", str(raised.exception))

	def test_the_service_is_two_five_or_nine_eight(self):
		with self.assertRaises(frappe.ValidationError) as raised:
			self.make_etablissement(siret="98765432109876", service="99")
		self.assertIn("service", str(raised.exception))

	def test_the_password_is_stored_masked_and_readable_on_the_server(self):
		stored = frappe.db.get_value("Etablissement", self.etablissement.name, "motdepasse")
		self.assertNotEqual(stored, FICTIVE_PASSWORD)

		doc = frappe.get_doc("Etablissement", self.etablissement.name)
		self.assertEqual(doc.get_password("motdepasse"), FICTIVE_PASSWORD)

	def test_only_system_manager_holds_permlevel_one(self):
		meta = frappe.get_meta("Etablissement")
		field = meta.get_field("motdepasse")
		self.assertEqual(field.fieldtype, "Password")
		self.assertEqual(field.permlevel, 1)

		levels = {(perm.role, perm.permlevel or 0) for perm in meta.permissions}
		self.assertIn(("System Manager", 1), levels)
		self.assertNotIn(("HR Manager", 1), levels)
		self.assertNotIn(("HR User", 1), levels)

	def test_two_establishments_of_one_company_are_accepted(self):
		other = self.make_etablissement(siret="98765432109876", nom="AUTRE")
		self.assertEqual(other.company, self.etablissement.company)
		self.assertNotEqual(other.name, self.etablissement.name)
