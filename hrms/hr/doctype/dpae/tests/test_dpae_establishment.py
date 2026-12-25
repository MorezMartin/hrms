# License: GNU General Public License v3. See license.txt

"""The ``etablissement`` link of a ``DPAE``, replayed offline with the harness.

``bench`` is not available on this forge, so this suite installs the in-memory
Frappe double of :mod:`dpae_doctype_harness`:

    python3 -m unittest discover -s hrms/hr/doctype/dpae/tests -p 'test_*.py'

Covered, as the contract requires: the prefill of the single active establishment
of the company (one, none, several), the refusal of a missing, inactive or
foreign establishment on a validated declaration and on every rendered flow, the
canonical establishment — a re-pointed link never keeps the previous SIRET or the
previous employer block, and no flow renders them — the server-side URSSAF
configuration built from ``doc.get_password("motdepasse")``, and the absence of
the secret in a response, a ``repr`` or a log.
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

DPAE_METADATA = harness.load_metadata(harness.DPAE_DOCTYPE)
DPAE_SOURCE = harness.CONTROLLER_PATH


def forbidden(*args, **kwargs):
	raise AssertionError("network access attempted by the DPAE DocType")


class EstablishmentLinkTestCase(unittest.TestCase):
	"""Common setup: fresh declarations, no network, HR Manager by default."""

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

	def act_as(self, *roles):
		self.store.session_roles = set(roles)

	def create(self, detail=harness.DETAIL, **kwargs):
		return CONTROLLER.create_from_timesheet_detail(detail, **kwargs)

	def deactivate_all(self):
		for row in self.store.tables[harness.ETABLISSEMENT_DOCTYPE].values():
			row["active"] = 0

	def source(self):
		with open(DPAE_SOURCE, encoding="utf-8") as handle:
			return handle.read()

	def stored(self, name, **values):
		"""Write columns of a stored declaration, as a document save would."""

		row = self.store.tables[harness.DPAE_DOCTYPE][name]
		row.update(values)
		return row


class EstablishmentFieldTest(EstablishmentLinkTestCase):
	"""The DocType carries the link, and creation prefills what it may."""

	def test_the_link_is_declared(self):
		fields = {field["fieldname"]: field for field in DPAE_METADATA["fields"]}
		self.assertIn("etablissement", fields)
		self.assertEqual(fields["etablissement"]["fieldtype"], "Link")
		self.assertEqual(fields["etablissement"]["options"], "Etablissement")

	def test_the_single_active_establishment_is_prefilled(self):
		doc = self.create()
		self.assertEqual(doc.etablissement, harness.ETABLISSEMENT)
		for fieldname, value in harness.ETABLISSEMENT_DATA.items():
			with self.subTest(field=fieldname):
				self.assertEqual(getattr(doc, fieldname), value)

	def test_an_inactive_establishment_is_never_prefilled(self):
		# Only the inactive one is left for the company: nothing is copied.
		self.store.tables[harness.ETABLISSEMENT_DOCTYPE][harness.ETABLISSEMENT]["active"] = 0
		doc = self.create()
		self.assertIn(doc.etablissement, (None, ""))
		for fieldname in harness.ETABLISSEMENT_DATA:
			with self.subTest(field=fieldname):
				self.assertIn(getattr(doc, fieldname), (None, ""))

	def test_no_establishment_leaves_the_link_empty(self):
		self.deactivate_all()
		doc = self.create()
		self.assertIn(doc.etablissement, (None, ""))
		for fieldname in harness.ETABLISSEMENT_DATA:
			with self.subTest(field=fieldname):
				self.assertIn(getattr(doc, fieldname), (None, ""))

	def test_several_establishments_are_never_chosen_for_hr(self):
		harness.insert_etablissement(self.store, siret="98765432109876", nom="AUTRE")
		candidates = CONTROLLER.active_etablissements(harness.COMPANY)
		self.assertEqual(len(candidates), 2)
		doc = self.create()
		# No arbitrary pick among several SIRETs: HR chooses explicitly.
		self.assertIn(doc.etablissement, (None, ""))
		for fieldname in harness.ETABLISSEMENT_DATA:
			with self.subTest(field=fieldname):
				self.assertIn(getattr(doc, fieldname), (None, ""))

	def test_a_company_without_establishment_gets_no_candidate(self):
		self.assertEqual(CONTROLLER.active_etablissements("_Inconnue"), [])
		self.assertEqual(CONTROLLER.active_etablissements(None), [])


class EstablishmentValidationTest(EstablishmentLinkTestCase):
	"""A validated declaration, and every flow, needs a coherent establishment."""

	def test_a_draft_may_be_saved_without_an_establishment(self):
		doc = self.create()
		doc.etablissement = None
		self.store.insert(doc)
		self.assertIn(doc.etablissement, (None, ""))

	def test_a_validated_declaration_requires_an_establishment(self):
		doc = harness.complete_declaration(self.store, etablissement=None)
		doc.status = "Validé"
		with self.assertRaises(harness.ValidationError) as raised:
			doc.validate()
		self.assertIn("etablissement", str(raised.exception))

	def test_an_inactive_establishment_is_refused(self):
		doc = harness.complete_declaration(self.store, etablissement=harness.INACTIVE_ETABLISSEMENT)
		doc.status = "Validé"
		with self.assertRaises(harness.ValidationError) as raised:
			doc.validate()
		message = str(raised.exception)
		self.assertIn("etablissement", message)
		self.assertIn(harness.INACTIVE_ETABLISSEMENT, message)
		self.assertIn("inactif", message)

	def test_a_foreign_establishment_is_refused(self):
		doc = harness.complete_declaration(self.store, etablissement=harness.OTHER_COMPANY_ETABLISSEMENT)
		doc.status = "Validé"
		with self.assertRaises(harness.ValidationError) as raised:
			doc.validate()
		message = str(raised.exception)
		self.assertIn("etablissement", message)
		self.assertIn(harness.OTHER_COMPANY_ETABLISSEMENT, message)

	def test_a_foreign_establishment_is_refused_on_a_draft_too(self):
		# The draft tolerance covers what HR has not entered yet, not a link that
		# describes another company.
		doc = self.create()
		self.assertEqual(doc.status, "Brouillon")
		doc.etablissement = harness.OTHER_COMPANY_ETABLISSEMENT
		with self.assertRaises(harness.ValidationError) as raised:
			doc.validate()
		self.assertIn("etablissement", str(raised.exception))

	def test_an_unknown_establishment_is_refused(self):
		doc = harness.complete_declaration(self.store, etablissement="ETB-INEXISTANT")
		doc.status = "Validé"
		with self.assertRaises(harness.ValidationError) as raised:
			doc.validate()
		self.assertIn("ETB-INEXISTANT", str(raised.exception))

	def test_a_coherent_establishment_passes(self):
		doc = harness.complete_declaration(self.store, etablissement=harness.ETABLISSEMENT)
		doc.status = "Validé"
		doc.validate()
		self.assertEqual(doc.etablissement, harness.ETABLISSEMENT)

	def test_a_flow_requires_an_establishment_whatever_the_status_is(self):
		doc = harness.complete_declaration(self.store)
		self.stored(doc.name, etablissement=None, status="Brouillon")
		with self.assertRaises(harness.ValidationError) as raised:
			CONTROLLER.generate_test_xml(doc.name)
		self.assertIn("etablissement", str(raised.exception))

	def test_a_flow_requires_a_coherent_establishment(self):
		doc = harness.complete_declaration(self.store)
		self.stored(doc.name, etablissement=harness.OTHER_COMPANY_ETABLISSEMENT)
		with self.assertRaises(harness.ValidationError) as raised:
			CONTROLLER.generate_test_xml(doc.name)
		self.assertIn(harness.OTHER_COMPANY_ETABLISSEMENT, str(raised.exception))

	def test_the_prefilled_draft_renders_its_flow(self):
		doc = self.create()
		for fieldname, value in harness.COMPLETE_DECLARATION.items():
			setattr(doc, fieldname, value)
		doc.status = "Validé"
		self.store.insert(doc)
		xml = CONTROLLER.generate_test_xml(doc.name)
		self.assertIn("<FR_DUE_Upload.Test.Indicator>1</FR_DUE_Upload.Test.Indicator>", xml)
		self.assertIn(harness.ETABLISSEMENT_DATA["siret"], xml)


class EstablishmentConfigTest(EstablishmentLinkTestCase):
	"""The subscriber account is read server-side, secret included, and not returned."""

	def test_the_configuration_is_built_from_the_establishment(self):
		config = CONTROLLER.load_config_from_etablissement(harness.ETABLISSEMENT)
		self.assertEqual(config.siret, harness.ETABLISSEMENT_DATA["siret"])
		self.assertEqual(config.nom, "FICTIF")
		self.assertEqual(config.prenom, "Jean")
		self.assertEqual(config.service, "25")

	def test_the_secret_never_appears_in_a_repr_or_a_log(self):
		config = CONTROLLER.load_config_from_etablissement(harness.ETABLISSEMENT)
		# The value was really read from the establishment...
		self.assertEqual(config.motdepasse, harness.FICTIVE_PASSWORD)
		# ... and the object that carries it hides it from anything printable.
		self.assertNotIn(harness.FICTIVE_PASSWORD, repr(config))
		self.assertNotIn(harness.FICTIVE_PASSWORD, str(config))
		self.assertEqual(self.store.log_lines, [])

	def test_the_secret_is_read_through_get_password(self):
		self.assertIn('doc.get_password("motdepasse"', self.source())

	def test_hr_manager_and_system_manager_may_build_it(self):
		for role in ("HR Manager", "System Manager"):
			with self.subTest(role=role):
				self.act_as(role)
				config = CONTROLLER.load_config_from_etablissement(harness.ETABLISSEMENT)
				self.assertEqual(config.siret, harness.ETABLISSEMENT_DATA["siret"])

	def test_hr_user_and_other_roles_are_refused(self):
		for role in ("HR User", "Employee", "Sales User"):
			with self.subTest(role=role):
				self.act_as(role)
				with self.assertRaises(harness.PermissionError):
					CONTROLLER.load_config_from_etablissement(harness.ETABLISSEMENT)

	def test_a_missing_password_is_named_without_any_value(self):
		self.store.auth.pop((harness.ETABLISSEMENT_DOCTYPE, harness.ETABLISSEMENT, "motdepasse"))
		with self.assertRaises(CONTROLLER.DpaeConfigError) as raised:
			CONTROLLER.load_config_from_etablissement(harness.ETABLISSEMENT)
		message = str(raised.exception)
		self.assertIn("motdepasse", message)
		self.assertNotIn(harness.FICTIVE_PASSWORD, message)

	def test_an_empty_establishment_is_refused(self):
		with self.assertRaises(harness.ValidationError) as raised:
			CONTROLLER.load_config_from_etablissement("")
		self.assertIn("etablissement", str(raised.exception))

	def test_the_configuration_endpoint_is_not_whitelisted(self):
		self.assertFalse(getattr(CONTROLLER.load_config_from_etablissement, "whitelisted", False))
		self.assertFalse(getattr(CONTROLLER.load_config_from_environment, "whitelisted", False))

	def test_the_environment_loader_is_not_the_production_path(self):
		docstring = CONTROLLER.load_config_from_environment.__doc__ or ""
		self.assertIn("Offline", docstring)
		self.assertIn("load_config_from_etablissement", docstring)

	def test_the_declaration_projection_carries_no_secret(self):
		doc = self.create()
		payload = str(CONTROLLER.get_declarations([harness.DETAIL]))
		self.assertIn(doc.name, payload)
		self.assertNotIn(harness.FICTIVE_PASSWORD, payload)
		self.assertNotIn("motdepasse", payload.lower())


if __name__ == "__main__":
	unittest.main()


class EstablishmentCanonicalTest(EstablishmentLinkTestCase):
	"""The linked establishment is the only source of the SIRET and of the prefill.

	Re-pointing the link to another establishment of the same company must not
	leave the previous SIRET or the previous employer block behind: a validated
	declaration and every rendered flow require exact equality, a draft only
	tolerates a field HR has not filled yet. None of these cases may ever render
	the previous SIRET.
	"""

	OTHER_SIRET = "98765432109876"

	def complete(self, status="Validé"):
		doc = self.create()
		for fieldname, value in harness.COMPLETE_DECLARATION.items():
			setattr(doc, fieldname, value)
		doc.status = status
		self.store.insert(doc)
		return doc

	def second_establishment(self, **overrides):
		"""A second active establishment of the same company, with another SIRET.

		Its employer data is the one of :data:`harness.ETABLISSEMENT_DATA` unless a
		test overrides a field, so a case can isolate the SIRET from the block.
		"""

		return harness.insert_etablissement(
			self.store, siret=self.OTHER_SIRET, nom="AUTRE", **overrides
		)

	def assert_refused(self, doc, fieldname="siret"):
		with self.assertRaises(harness.ValidationError) as raised:
			doc.validate()
		message = str(raised.exception)
		self.assertIn(f"Champ « {fieldname} »", message)
		if fieldname == "siret":
			# The stale SIRET is named, next to the one the establishment carries.
			self.assertIn(harness.ETABLISSEMENT_DATA["siret"], message)
		return message

	def test_a_draft_refuses_a_link_that_contradicts_its_siret(self):
		doc = self.create()
		self.assertEqual(doc.status, "Brouillon")
		second = self.second_establishment()
		doc.etablissement = second.name
		self.assert_refused(doc)

	def test_a_validated_declaration_refuses_the_previous_siret(self):
		doc = self.complete()
		second = self.second_establishment()
		doc.etablissement = second.name
		self.assert_refused(doc)

	def test_a_contradicting_employer_field_is_refused_on_a_draft(self):
		doc = self.create()
		second = self.second_establishment(employer_town="LYON")
		doc.etablissement = second.name
		doc.siret = second.siret
		doc.ape_code = second.ape_code
		doc.urssaf_code = second.urssaf_code
		doc.employer_street_designation = second.employer_street_designation
		doc.employer_postal_code = second.employer_postal_code
		doc.employer_phone_number = second.employer_phone_number
		# ``employer_town`` still carries the previous establishment's town.
		self.assert_refused(doc, fieldname="employer_town")

	def test_a_draft_still_tolerates_a_field_hr_has_not_filled(self):
		doc = self.create()
		doc.employer_phone_number = None
		doc.validate()
		self.assertEqual(doc.etablissement, harness.ETABLISSEMENT)

	def test_a_validated_declaration_refuses_a_missing_employer_field(self):
		doc = self.complete()
		doc.employer_phone_number = None
		with self.assertRaises(harness.ValidationError) as raised:
			doc.validate()
		self.assertIn("employer_phone_number", str(raised.exception))

	def test_the_flow_never_renders_the_previous_siret(self):
		doc = self.complete()
		second = self.second_establishment()
		self.stored(doc.name, etablissement=second.name)

		with self.assertRaises(harness.ValidationError) as raised:
			CONTROLLER.generate_test_xml(doc.name)
		message = str(raised.exception)
		self.assertIn("Champ « siret »", message)
		self.assertIn(harness.ETABLISSEMENT_DATA["siret"], message)
		# The refusal names the establishment's SIRET but returns no payload at all,
		# so the previous SIRET never reaches a flow.
		self.assertNotIn("<FR_Employer", message)

		# Once the declaration carries the new establishment, the flow names it and
		# the previous SIRET is gone from the payload.
		self.stored(doc.name, siret=second.siret)
		xml = CONTROLLER.generate_test_xml(doc.name)
		self.assertIn(second.siret, xml)
		self.assertNotIn(harness.ETABLISSEMENT_DATA["siret"], xml)

	def test_the_flow_refuses_a_contradicting_employer_block(self):
		doc = self.complete()
		second = self.second_establishment(employer_town="LYON")
		self.stored(doc.name, etablissement=second.name, siret=second.siret)
		with self.assertRaises(harness.ValidationError) as raised:
			CONTROLLER.generate_test_xml(doc.name)
		self.assertIn("employer_town", str(raised.exception))
