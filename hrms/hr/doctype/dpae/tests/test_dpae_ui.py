# License: GNU General Public License v3. See license.txt

"""The Timesheet action: what the form asks, and what the server answers.

``bench`` is not installed on this forge, so this suite replays the same offline
harness as the DocType one (:mod:`dpae_doctype_harness`), from the repository
root:

    python3 -m unittest discover -s hrms/hr/doctype/dpae/tests -p 'test_*.py'

Covered, as the contract requires: the declaration of a line reduced to its name
and its status, the HR-only gate of the reading endpoint, the creation of a draft
from a single line, and the form asset — which offers the action to HR roles
only, asks which line to declare when several exist, and names no payroll
identifier.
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
CONTROLLER = STORE.controller

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(TESTS_DIR)))))
FORM_ASSET = os.path.join(REPO_ROOT, "hrms", "public", "js", "erpnext", "timesheet.js")


def forbidden(*args, **kwargs):
	raise AssertionError("network access attempted by the DPAE endpoints")


class DeclarationsTestCase(unittest.TestCase):
	"""Common setup: fictive fixtures, no network, HR Manager by default."""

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

	def declared(self, detail=harness.DETAIL):
		return self.controller.create_from_timesheet_detail(detail)

	def form_source(self):
		with open(FORM_ASSET, encoding="utf-8") as handle:
			return handle.read()


class DeclarationsEndpointTest(DeclarationsTestCase):
	"""``get_declarations`` answers with a name and a status, and nothing else."""

	def test_a_declared_line_maps_to_its_draft(self):
		doc = self.declared()
		self.assertEqual(
			self.controller.get_declarations([harness.DETAIL]),
			{harness.DETAIL: {"dpae": doc.name, "status": "Brouillon"}},
		)

	def test_undeclared_lines_are_absent(self):
		self.assertEqual(self.controller.get_declarations([harness.DETAIL]), {})
		self.assertEqual(self.controller.get_declarations([harness.OTHER_DETAIL]), {})

	def test_empty_input_asks_nothing(self):
		self.assertEqual(self.controller.get_declarations(None), {})
		self.assertEqual(self.controller.get_declarations([]), {})

	def test_only_the_declared_lines_of_the_list_are_answered(self):
		doc = self.declared()
		states = self.controller.get_declarations([harness.DETAIL, harness.OTHER_DETAIL])
		self.assertEqual(list(states), [harness.DETAIL])
		self.assertEqual(states[harness.DETAIL]["dpae"], doc.name)

	def test_a_json_encoded_list_is_accepted(self):
		doc = self.declared()
		states = self.controller.get_declarations(json.dumps([harness.DETAIL]))
		self.assertEqual(states[harness.DETAIL], {"dpae": doc.name, "status": "Brouillon"})

	def test_a_malformed_list_is_refused_on_the_line_field(self):
		with self.assertRaises(harness.ValidationError) as raised:
			self.controller.get_declarations("{not json")
		self.assertIn("timesheet_detail", str(raised.exception))

	def test_a_json_value_that_is_not_a_list_is_refused(self):
		with self.assertRaises(harness.ValidationError) as raised:
			self.controller.get_declarations('"' + harness.DETAIL + '"')
		self.assertIn("timesheet_detail", str(raised.exception))

	def test_hr_user_and_hr_manager_may_read(self):
		for role in ("HR User", "HR Manager"):
			with self.subTest(role=role):
				harness.reset()
				self.declared()
				self.act_as(role)
				states = self.controller.get_declarations([harness.DETAIL])
				self.assertIn(harness.DETAIL, states)

	def test_other_roles_are_refused(self):
		self.declared()
		self.act_as("Employee")
		with self.assertRaises(harness.PermissionError):
			self.controller.get_declarations([harness.DETAIL])

	def test_the_endpoint_is_whitelisted(self):
		self.assertTrue(getattr(self.controller.get_declarations, "whitelisted", False))

	def test_the_answer_carries_no_payroll_identifier(self):
		doc = self.declared()
		# A real draft carries the NIR once HR fills it in: it must not travel
		# through this projection, even when it is stored on the document.
		self.store.tables[harness.DPAE_DOCTYPE][doc.name]["nir"] = harness.FICTIVE_NIR
		self.store.tables[harness.DPAE_DOCTYPE][doc.name]["nir_key"] = harness.FICTIVE_NIR_KEY

		states = self.controller.get_declarations([harness.DETAIL])
		self.assertEqual(set(states[harness.DETAIL]), {"dpae", "status"})
		payload = json.dumps(states)
		self.assertNotIn(harness.FICTIVE_NIR, payload)
		self.assertNotIn("nir", payload)
		for word in ("motdepasse", "password", "token", "jeton"):
			self.assertNotIn(word, payload.lower())


class TimesheetFormAssetTest(DeclarationsTestCase):
	"""The Timesheet asset: HR only, line choice, existing creation, no secret."""

	def test_the_action_is_offered_on_the_timesheet_form(self):
		source = self.form_source()
		self.assertIn('frappe.ui.form.on("Timesheet"', source)
		self.assertIn("add_custom_button", source)

	def test_the_action_is_gated_on_hr_roles(self):
		source = self.form_source()
		self.assertIn('"HR User"', source)
		self.assertIn('"HR Manager"', source)
		self.assertIn("has_dpae_role()", source)
		self.assertIn("has_dpae_role() && frm.doc.docstatus < 2", source)

	def test_the_form_asks_which_line_to_declare(self):
		source = self.form_source()
		self.assertIn("get_declarations", source)
		self.assertIn("frappe.prompt", source)
		self.assertIn('fieldname: "timesheet_detail"', source)

	def test_the_form_calls_the_existing_creation_and_opens_the_draft(self):
		source = self.form_source()
		self.assertIn("create_from_timesheet_detail", source)
		self.assertIn('frappe.set_route("Form", "DPAE"', source)

	def test_the_form_names_no_payroll_identifier(self):
		source = self.form_source().lower()
		for word in ("nir", "password", "mot de passe", "motdepasse", "token", "jeton"):
			with self.subTest(word=word):
				self.assertNotIn(word, source)
		self.assertNotIn("console.log", source)


if __name__ == "__main__":
	unittest.main()
