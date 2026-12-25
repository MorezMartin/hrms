# License: GNU General Public License v3. See license.txt

"""Tests of the ``Etablissement`` DocType, replayed offline with a harness.

``bench`` is not available on this forge, so this suite installs the in-memory
Frappe double of :mod:`dpae_doctype_harness` and exercises the real controller
and the real ``etablissement.json`` metadata. Run it from the repository root:

    python3 -m unittest discover -s hrms/hr/doctype/dpae/tests -p 'test_*.py'

Covered, as the contract requires: the schema of the new DocType, the ``Password``
storage (masked row, secret reachable only through ``get_password``), the
permissions (System Manager alone on ``permlevel: 1``, no export for HR roles),
several SIRETs in one company, and the absence of any secret leak in a row, a log
line or a fixture.
"""

from __future__ import annotations

import json
import os
import socket
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import dpae_doctype_harness as harness

STORE = harness.install()
CONTROLLER = STORE.controllers[harness.ETABLISSEMENT_DOCTYPE]

CONTROLLER_SOURCE = os.path.join(harness.ETABLISSEMENT_DIR, "etablissement.py")


def forbidden(*args, **kwargs):
	raise AssertionError("network access attempted by the Etablissement DocType")


class EtablissementTestCase(unittest.TestCase):
	"""Common setup: fresh fixtures, no network."""

	def setUp(self):
		harness.reset()
		self.store = STORE
		self._socket = socket.socket
		self._getaddrinfo = socket.getaddrinfo
		socket.socket = forbidden
		socket.getaddrinfo = forbidden

	def tearDown(self):
		socket.socket = self._socket
		socket.getaddrinfo = self._getaddrinfo
		harness.reset()

	def row(self, name=harness.ETABLISSEMENT):
		return self.store.tables[harness.ETABLISSEMENT_DOCTYPE][name]

	def source(self):
		with open(CONTROLLER_SOURCE, encoding="utf-8") as handle:
			return handle.read()


class EtablissementMetadataTest(EtablissementTestCase):
	"""The DocType is the one the contract describes."""

	def setUp(self):
		super().setUp()
		self.meta = harness.load_metadata(harness.ETABLISSEMENT_DOCTYPE)
		self.fields = {field["fieldname"]: field for field in self.meta["fields"]}

	def test_the_doctype_is_named_with_the_frappe_convention(self):
		self.assertEqual(self.meta["doctype"], "DocType")
		self.assertEqual(self.meta["name"], "Etablissement")
		self.assertEqual(self.meta["module"], "HR")
		self.assertEqual(self.meta["is_submittable"], 0)
		self.assertTrue(self.meta["autoname"])

	def test_the_identifiers_are_declared(self):
		self.assertEqual(self.fields["company"]["fieldtype"], "Link")
		self.assertEqual(self.fields["company"]["options"], "Company")
		self.assertEqual(self.fields["company"].get("reqd"), 1)

		siret = self.fields["siret"]
		self.assertEqual(siret["fieldtype"], "Data")
		self.assertEqual(siret.get("reqd"), 1)
		self.assertEqual(siret.get("unique"), 1)

		self.assertEqual(self.fields["nom"].get("reqd"), 1)
		self.assertEqual(self.fields["prenom"].get("reqd"), 1)
		self.assertEqual(self.fields["active"]["fieldtype"], "Check")
		self.assertEqual(self.fields["active"].get("default"), "1")

	def test_the_service_is_the_published_vocabulary(self):
		self.assertEqual(self.fields["service"]["fieldtype"], "Select")
		self.assertEqual(self.fields["service"]["options"].split("\n"), ["25", "98"])
		self.assertEqual(self.fields["service"].get("default"), "25")
		self.assertEqual(self.fields["service"].get("reqd"), 1)

	def test_the_password_is_a_permlevel_1_password_field(self):
		password = self.fields["motdepasse"]
		self.assertEqual(password["fieldtype"], "Password")
		self.assertEqual(password.get("permlevel"), 1)
		self.assertEqual(password.get("no_copy"), 1)
		for flag in ("in_list_view", "in_standard_filter"):
			with self.subTest(flag=flag):
				self.assertFalse(password.get(flag))

	def test_no_secret_field_carries_another_name(self):
		sensitive = ("password", "passwd", "token", "jeton", "secret", "apikey", "api_key")
		for fieldname, field in self.fields.items():
			with self.subTest(field=fieldname):
				if fieldname == "motdepasse":
					self.assertEqual(field["fieldtype"], "Password")
					continue
				self.assertNotEqual(field.get("fieldtype"), "Password")
				for word in sensitive:
					self.assertNotIn(word, fieldname.lower())

	def test_the_employer_fields_a_dpae_copies_are_declared(self):
		for fieldname in harness.ETABLISSEMENT_DATA:
			with self.subTest(field=fieldname):
				self.assertIn(fieldname, self.fields)
				self.assertNotEqual(self.fields[fieldname]["fieldtype"], "Password")

	def test_every_declared_field_is_ordered(self):
		ordered = set(self.meta["field_order"])
		for fieldname in self.fields:
			with self.subTest(field=fieldname):
				self.assertIn(fieldname, ordered)


class EtablissementPermissionTest(EtablissementTestCase):
	"""The most restrictive permissions the contract allows."""

	def setUp(self):
		super().setUp()
		self.permissions = harness.load_metadata(harness.ETABLISSEMENT_DOCTYPE)["permissions"]

	def permissions_for(self, role, permlevel=0):
		return [
			perm
			for perm in self.permissions
			if perm["role"] == role and perm.get("permlevel", 0) == permlevel
		]

	def test_only_system_manager_holds_permlevel_1(self):
		levels = [perm for perm in self.permissions if perm.get("permlevel", 0) > 0]
		self.assertEqual({perm["role"] for perm in levels}, {"System Manager"})
		self.assertTrue(all(perm.get("read") and perm.get("write") for perm in levels))

	def test_system_manager_administers_the_doctype(self):
		(perm,) = self.permissions_for("System Manager")
		for right in ("read", "write", "create", "delete", "export", "report", "print"):
			with self.subTest(right=right):
				self.assertEqual(perm.get(right), 1)

	def test_hr_manager_reads_and_writes_the_non_secret_data(self):
		(perm,) = self.permissions_for("HR Manager")
		self.assertEqual(perm.get("read"), 1)
		self.assertEqual(perm.get("write"), 1)
		for right in ("export", "delete", "create"):
			with self.subTest(right=right):
				self.assertFalse(perm.get(right))
		self.assertEqual(self.permissions_for("HR Manager", permlevel=1), [])

	def test_hr_user_only_reads(self):
		(perm,) = self.permissions_for("HR User")
		self.assertEqual(perm.get("read"), 1)
		for right in ("write", "create", "delete", "export", "report", "print"):
			with self.subTest(right=right):
				self.assertFalse(perm.get(right))
		self.assertEqual(self.permissions_for("HR User", permlevel=1), [])

	def test_no_role_but_system_manager_may_export(self):
		exporters = {perm["role"] for perm in self.permissions if perm.get("export")}
		self.assertEqual(exporters, {"System Manager"})

	def test_hr_manager_may_not_print_report_mail_or_share(self):
		(perm,) = self.permissions_for("HR Manager")
		for right in ("print", "report", "email", "share"):
			with self.subTest(right=right):
				self.assertFalse(perm.get(right))

	def test_hr_user_may_not_print_report_mail_or_share(self):
		(perm,) = self.permissions_for("HR User")
		for right in ("print", "report", "email", "share"):
			with self.subTest(right=right):
				self.assertFalse(perm.get(right))

	def test_the_secret_is_outside_every_permission_level_a_desk_role_holds(self):
		# ``permlevel: 1`` is granted to System Manager alone, so no other role
		# reaches the field even with a report or an export of its own.
		field = next(
			field
			for field in harness.load_metadata(harness.ETABLISSEMENT_DOCTYPE)["fields"]
			if field["fieldname"] == "motdepasse"
		)
		self.assertEqual(field.get("permlevel"), 1)
		level_one = {perm["role"] for perm in self.permissions_for("System Manager", permlevel=1)}
		self.assertEqual(level_one, {"System Manager"})


class EtablissementPasswordStorageTest(EtablissementTestCase):
	"""A ``Password`` field is masked in the row and encrypted aside."""

	def test_the_row_carries_the_masked_placeholder_only(self):
		row = self.row()
		self.assertEqual(row["motdepasse"], harness.MASKED_PASSWORD)
		self.assertNotIn(harness.FICTIVE_PASSWORD, str(row))

	def test_the_secret_is_only_reachable_through_get_password(self):
		doc = self.store.get_doc(harness.ETABLISSEMENT_DOCTYPE, harness.ETABLISSEMENT)
		self.assertEqual(doc.get_password("motdepasse"), harness.FICTIVE_PASSWORD)
		self.assertEqual(
			self.store.db.get_value(harness.ETABLISSEMENT_DOCTYPE, harness.ETABLISSEMENT, "motdepasse"),
			harness.MASKED_PASSWORD,
		)

	def test_a_new_establishment_stores_its_password_masked(self):
		doc = harness.insert_etablissement(self.store, siret="98765432109876")
		row = self.row(doc.name)
		self.assertEqual(row["motdepasse"], harness.MASKED_PASSWORD)
		self.assertEqual(doc.get_password("motdepasse"), harness.FICTIVE_PASSWORD)
		self.assertEqual(
			self.store.auth[(harness.ETABLISSEMENT_DOCTYPE, doc.name, "motdepasse")],
			harness.FICTIVE_PASSWORD,
		)

	def test_resaving_the_masked_value_keeps_the_secret(self):
		doc = self.store.get_doc(harness.ETABLISSEMENT_DOCTYPE, harness.ETABLISSEMENT)
		doc.nom = "FICTIF-RENOMME"
		doc.insert()
		self.assertEqual(doc.get_password("motdepasse"), harness.FICTIVE_PASSWORD)
		self.assertEqual(self.row()["nom"], "FICTIF-RENOMME")

	def test_no_log_line_and_no_fixture_carries_the_secret(self):
		self.assertEqual(self.store.log_lines, [])
		for row in self.store.tables[harness.ETABLISSEMENT_DOCTYPE].values():
			with self.subTest(name=row["name"]):
				self.assertNotIn(harness.FICTIVE_PASSWORD, str(row))
		with open(harness.METADATA_PATHS[harness.ETABLISSEMENT_DOCTYPE], encoding="utf-8") as handle:
			self.assertNotIn(harness.FICTIVE_PASSWORD, handle.read())

	def test_the_controller_never_logs(self):
		source = self.source()
		self.assertNotIn("logger(", source)
		self.assertNotIn("frappe.logger", source)


class EtablissementValidationTest(EtablissementTestCase):
	"""A SIRET is 14 digits, unique, and the service is 25 or 98."""

	def test_the_active_flag_defaults_to_one(self):
		doc = harness.insert_etablissement(self.store, siret="98765432109876", active=None)
		self.assertEqual(str(doc.active), "1")

	def test_a_short_siret_is_refused(self):
		with self.assertRaises(harness.ValidationError) as raised:
			harness.insert_etablissement(self.store, siret="1234567890123")
		self.assertIn("siret", str(raised.exception))
		self.assertIn("14", str(raised.exception))

	def test_a_non_numeric_siret_is_refused(self):
		for siret in ("1234567890123A", "1234 5678 901234"):
			with self.subTest(siret=siret):
				harness.reset()
				with self.assertRaises(harness.ValidationError) as raised:
					harness.insert_etablissement(self.store, siret=siret)
				self.assertIn("siret", str(raised.exception))

	def test_a_surrounded_siret_is_trimmed_not_accepted_raw(self):
		doc = harness.insert_etablissement(self.store, siret=" 98765432109876 ")
		self.assertEqual(doc.siret, "98765432109876")

	def test_a_duplicate_siret_is_refused(self):
		with self.assertRaises(harness.ValidationError) as raised:
			harness.insert_etablissement(self.store, siret=harness.ETABLISSEMENT_DATA["siret"])
		message = str(raised.exception)
		self.assertIn("siret", message)
		self.assertIn(harness.ETABLISSEMENT, message)
		self.assertEqual(len(self.store.tables[harness.ETABLISSEMENT_DOCTYPE]), 3)

	def test_two_establishments_of_one_company_are_accepted(self):
		doc = harness.insert_etablissement(self.store, siret="98765432109876", nom="AUTRE")
		self.assertEqual(doc.company, harness.COMPANY)
		self.assertEqual(len(self.store.tables[harness.ETABLISSEMENT_DOCTYPE]), 4)

	def test_both_service_codes_are_accepted(self):
		for service in ("25", "98"):
			with self.subTest(service=service):
				harness.reset()
				doc = harness.insert_etablissement(self.store, siret="98765432109876", service=service)
				self.assertEqual(doc.service, service)

	def test_an_unknown_service_is_refused(self):
		with self.assertRaises(harness.ValidationError) as raised:
			harness.insert_etablissement(self.store, siret="98765432109876", service="99")
		self.assertIn("service", str(raised.exception))


class EtablissementChangeTrackingTest(EtablissementTestCase):
	"""``track_changes`` is off, and a ``Version`` payload could not leak anyway."""

	def meta(self) -> dict:
		return harness.load_metadata(harness.ETABLISSEMENT_DOCTYPE)

	def test_track_changes_is_disabled(self):
		self.assertEqual(self.meta()["track_changes"], 0)

	def test_a_saved_establishment_writes_no_version_payload(self):
		harness.insert_etablissement(self.store, siret="98765432109876")
		self.assertEqual(self.store.versions, [])

	def test_a_forced_version_payload_never_carries_the_secret(self):
		# The metadata is the first guard; the second is that a version captures
		# the stored row, where a Password field is masked. Both are checked, so
		# re-enabling ``track_changes`` by accident would still not leak.
		meta = self.store.metadata[harness.ETABLISSEMENT_DOCTYPE]
		meta["track_changes"] = 1
		try:
			harness.insert_etablissement(self.store, siret="98765432109876")
			versions = list(self.store.versions)
		finally:
			meta["track_changes"] = 0
			self.store.versions.clear()
		self.assertTrue(versions)
		for version in versions:
			self.assertEqual(version["ref_doctype"], harness.ETABLISSEMENT_DOCTYPE)
			self.assertNotIn(harness.FICTIVE_PASSWORD, version["data"])
			self.assertIn(harness.MASKED_PASSWORD, version["data"])

	def test_no_prefill_payload_carries_the_secret(self):
		rows = self.store.db.get_all(
			harness.ETABLISSEMENT_DOCTYPE,
			filters={"company": harness.COMPANY, "active": 1},
			fields=["name", *CONTROLLER.PREFILL_FIELDS],
		)
		self.assertTrue(rows)
		payload = json.dumps(rows, default=str)
		self.assertNotIn(harness.FICTIVE_PASSWORD, payload)
		self.assertNotIn("motdepasse", payload)

	def test_the_password_field_is_not_copied(self):
		field = next(
			field
			for field in self.meta()["fields"]
			if field["fieldname"] == "motdepasse"
		)
		self.assertEqual(field.get("no_copy"), 1)
		self.assertNotEqual(field.get("in_list_view"), 1)
		self.assertNotEqual(field.get("in_standard_filter"), 1)


if __name__ == "__main__":
	unittest.main()
