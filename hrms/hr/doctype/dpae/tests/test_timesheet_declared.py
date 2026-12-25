# License: GNU General Public License v3. See license.txt

"""The ``Declared`` transition of a ``Timesheet``, replayed offline.

``bench`` is not available on this forge, so this suite installs the in-memory
Frappe double of :mod:`dpae_doctype_harness`:

    python3 -m unittest discover -s hrms/hr/doctype/dpae/tests -p 'test_*.py'

Covered, as the contract requires: ``Declared`` belongs to the vocabulary and to
the display, but only the future deposit-confirmation workflow may produce it. The
internal ``sync_timesheet_declared_status`` moves the parent ``Timesheet`` to
``Declared`` when **every** line carries a ``Déclaré`` DPAE, and leaves it
untouched for a draft, a ``Validé``, a ``Test``, a line without a declaration or a
partially covered timesheet. No whitelisted method offers the status.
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

#: A second line of ``TIMESHEET``, so a timesheet can be partially covered.
SECOND_DETAIL = "dpae-line-0003"

WHITELISTED = {
	"create_from_timesheet_detail",
	"get_declarations",
	"generate_test_xml",
}


def forbidden(*args, **kwargs):
	raise AssertionError("network access attempted by the DPAE DocType")


class DeclaredTransitionTestCase(unittest.TestCase):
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

	def timesheet_status(self, name=harness.TIMESHEET):
		return self.store.db.get_value("Timesheet", name, "status")

	def declare(self, detail=harness.DETAIL, status="Déclaré"):
		"""Declare one line, then give its DPAE the state a deposit would write.

		No endpoint of this package produces ``Déclaré``, so the suite writes the
		column as the future confirmation workflow will.
		"""

		doc = CONTROLLER.create_from_timesheet_detail(detail)
		self.store.tables[harness.DPAE_DOCTYPE][doc.name]["status"] = status
		return doc

	def add_second_line(self):
		self.store.tables["Timesheet Detail"][SECOND_DETAIL] = {
			"doctype": "Timesheet Detail",
			"name": SECOND_DETAIL,
			"parent": harness.TIMESHEET,
			"parenttype": "Timesheet",
			"parentfield": "time_logs",
			"sales_order": None,
			"from_time": f"{harness.START_DATE} 13:00:00",
			"to_time": f"{harness.START_DATE} 15:00:00",
			"hours": 2.0,
		}
		return SECOND_DETAIL


class DeclaredPositiveTest(DeclaredTransitionTestCase):
	"""Every line declared: the parent Timesheet becomes ``Declared``."""

	def test_a_fully_declared_timesheet_becomes_declared(self):
		self.declare()
		self.assertEqual(CONTROLLER.sync_timesheet_declared_status(harness.TIMESHEET), "Declared")
		self.assertEqual(self.timesheet_status(), "Declared")

	def test_two_declared_lines_declare_the_timesheet(self):
		self.add_second_line()
		self.declare(harness.DETAIL)
		self.declare(SECOND_DETAIL)
		self.assertEqual(CONTROLLER.sync_timesheet_declared_status(harness.TIMESHEET), "Declared")
		self.assertEqual(self.timesheet_status(), "Declared")

	def test_the_transition_writes_the_parent_only(self):
		doc = self.declare()
		before = dict(self.store.tables[harness.DPAE_DOCTYPE][doc.name])
		CONTROLLER.sync_timesheet_declared_status(harness.TIMESHEET)
		self.assertEqual(self.store.tables[harness.DPAE_DOCTYPE][doc.name], before)
		self.assertEqual(self.store.tables[harness.DPAE_DOCTYPE][doc.name]["status"], "Déclaré")

	def test_the_declared_status_is_displayed_as_is(self):
		doc = self.declare()
		states = CONTROLLER.get_declarations([harness.DETAIL])
		self.assertEqual(states[harness.DETAIL], {"dpae": doc.name, "status": "Déclaré"})


class DeclaredNegativeTest(DeclaredTransitionTestCase):
	"""Anything short of full coverage leaves the parent untouched."""

	def assert_untouched(self):
		self.assertEqual(self.timesheet_status(), "Draft")
		self.assertEqual(CONTROLLER.sync_timesheet_declared_status(harness.TIMESHEET), "Draft")
		self.assertEqual(self.timesheet_status(), "Draft")

	def test_a_draft_does_not_declare_the_timesheet(self):
		self.declare(status="Brouillon")
		self.assert_untouched()

	def test_a_validated_declaration_does_not_declare_the_timesheet(self):
		self.declare(status="Validé")
		self.assert_untouched()

	def test_a_test_declaration_does_not_declare_the_timesheet(self):
		self.declare(status="Test")
		self.assert_untouched()

	def test_a_line_without_any_declaration_does_not_declare_the_timesheet(self):
		self.assertEqual(CONTROLLER.sync_timesheet_declared_status(harness.OTHER_TIMESHEET), "Draft")
		self.assertEqual(self.timesheet_status(harness.OTHER_TIMESHEET), "Draft")

	def test_a_partially_covered_timesheet_is_not_declared(self):
		self.add_second_line()
		self.declare(harness.DETAIL)
		self.assert_untouched()

	def test_one_mixed_line_keeps_the_whole_timesheet_undeclared(self):
		self.add_second_line()
		self.declare(harness.DETAIL)
		self.declare(SECOND_DETAIL, status="Validé")
		self.assert_untouched()

	def test_a_declared_line_of_another_timesheet_proves_nothing(self):
		self.declare(harness.DETAIL)
		self.assertEqual(CONTROLLER.sync_timesheet_declared_status(harness.OTHER_TIMESHEET), "Draft")

	def test_an_unknown_timesheet_is_refused(self):
		with self.assertRaises(harness.ValidationError) as raised:
			CONTROLLER.sync_timesheet_declared_status("TS-INEXISTANTE")
		self.assertIn("timesheet", str(raised.exception))

	def test_an_empty_timesheet_is_refused(self):
		with self.assertRaises(harness.ValidationError) as raised:
			CONTROLLER.sync_timesheet_declared_status("")
		self.assertIn("timesheet", str(raised.exception))


class DeclaredGatingTest(DeclaredTransitionTestCase):
	"""``Déclaré`` is in the vocabulary but no endpoint can force it."""

	def test_the_transition_is_internal(self):
		self.assertFalse(getattr(CONTROLLER.sync_timesheet_declared_status, "whitelisted", False))

	def test_no_whitelisted_function_is_added_for_the_status(self):
		whitelisted = {
			name
			for name in dir(CONTROLLER)
			if getattr(getattr(CONTROLLER, name), "whitelisted", False)
		}
		self.assertEqual(whitelisted, WHITELISTED)

	def test_the_transition_never_writes_a_declaration_status(self):
		with open(harness.CONTROLLER_PATH, encoding="utf-8") as handle:
			source = handle.read()
		self.assertNotIn('set_value("DPAE"', source)
		self.assertNotIn('@frappe.whitelist()\ndef sync_timesheet_declared_status', source)

	def test_the_status_belongs_to_the_parent_and_not_to_the_child(self):
		with open(harness.METADATA_PATHS[harness.DPAE_DOCTYPE], encoding="utf-8") as handle:
			fields = {field["fieldname"]: field for field in json.loads(handle.read())["fields"]}
		self.assertEqual(fields["status"]["fieldtype"], "Select")
		# A ``Timesheet Detail`` line carries no status: the declaration status is
		# not duplicated onto a child row, and no child table is declared here.
		self.assertNotIn("Table", {field["fieldtype"] for field in fields.values()})
		self.assertEqual(fields["timesheet_detail"]["fieldtype"], "Link")

	def test_a_plain_save_cannot_produce_the_declared_status(self):
		doc = harness.complete_declaration(self.store, status="Déclaré")
		with self.assertRaises(harness.ValidationError) as raised:
			doc.validate()
		self.assertIn("status", str(raised.exception))
		self.assertIn("Déclaré", str(raised.exception))
		self.assertEqual(self.timesheet_status(), "Draft")

	def test_a_declaration_already_declared_may_be_resaved(self):
		# The future confirmation workflow writes the stored status; the document
		# stays valid afterwards, so the guard blocks the desk and not the workflow.
		doc = harness.complete_declaration(self.store)
		self.store.tables[harness.DPAE_DOCTYPE][doc.name]["status"] = "Déclaré"
		reloaded = self.store.get_doc(harness.DPAE_DOCTYPE, doc.name)
		self.assertEqual(reloaded.status, "Déclaré")
		reloaded.validate()
		self.assertEqual(reloaded.status, "Déclaré")


if __name__ == "__main__":
	unittest.main()
