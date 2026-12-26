# License: GNU General Public License v3. See license.txt

"""The ``Declared`` transition of a ``Timesheet``, replayed offline.

``bench`` is not available on this forge, so this suite installs the in-memory
Frappe double of :mod:`dpae_doctype_harness`:

    python3 -m unittest discover -s hrms/hr/doctype/dpae/tests -p 'test_*.py'

Covered, as the contract requires: ``Declared`` belongs to the vocabulary and to
the display, and only a non-whitelisted server-side confirmation produces it
(``confirm_declaration``, gated on the module's proof and on an HR Manager or
System Manager; a plain save never reaches it). The internal
``sync_timesheet_declared_status`` moves the parent ``Timesheet`` to ``Declared``
when **every** line carries a ``Déclaré`` DPAE, and leaves it untouched for a
draft, a ``Validé``, a ``Test``, a line without a declaration, a partially covered
timesheet or a sheet that is cancelled, billed or completed — and only for a
caller holding an HR role and the write permission on that timesheet.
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

	def test_a_billed_timesheet_is_never_rewritten(self):
		self.declare()
		self.store.tables["Timesheet"][harness.TIMESHEET]["status"] = "Billed"
		self.assertEqual(CONTROLLER.sync_timesheet_declared_status(harness.TIMESHEET), "Billed")
		self.assertEqual(self.timesheet_status(), "Billed")

	def test_a_completed_timesheet_is_never_rewritten(self):
		self.declare()
		self.store.tables["Timesheet"][harness.TIMESHEET]["status"] = "Completed"
		self.assertEqual(CONTROLLER.sync_timesheet_declared_status(harness.TIMESHEET), "Completed")
		self.assertEqual(self.timesheet_status(), "Completed")

	def test_a_cancelled_timesheet_is_never_rewritten(self):
		self.declare()
		self.store.tables["Timesheet"][harness.TIMESHEET]["status"] = "Cancelled"
		self.assertEqual(CONTROLLER.sync_timesheet_declared_status(harness.TIMESHEET), "Cancelled")
		self.assertEqual(self.timesheet_status(), "Cancelled")

	def test_a_cancelled_document_is_never_rewritten(self):
		# ``docstatus 2`` is the structural mark of a cancelled document: it is
		# enough on its own, even if the status column was left behind.
		self.declare()
		self.store.tables["Timesheet"][harness.TIMESHEET]["docstatus"] = 2
		self.assertEqual(CONTROLLER.sync_timesheet_declared_status(harness.TIMESHEET), "Draft")
		self.assertEqual(self.timesheet_status(), "Draft")
		self.assertEqual(self.store.tables["Timesheet"][harness.TIMESHEET]["docstatus"], 2)

	def test_a_non_hr_caller_cannot_move_the_timesheet(self):
		self.declare()
		for roles in ({"Sales User"}, {"Employee"}, {"Accounts User"}):
			with self.subTest(roles=sorted(roles)):
				self.store.session_roles = set(roles)
				with self.assertRaises(harness.PermissionError):
					CONTROLLER.sync_timesheet_declared_status(harness.TIMESHEET)
				self.assertEqual(self.timesheet_status(), "Draft")
				self.store.session_roles = {"HR Manager"}

	def test_the_document_level_write_permission_is_checked(self):
		frappe = sys.modules["frappe"]
		self.declare()
		calls = []
		original = frappe.has_permission

		def refusing(doctype, ptype="read", doc=None, throw=False, **kwargs):
			calls.append((doctype, ptype))
			if ptype == "write":
				raise harness.PermissionError(f"no write permission on {doctype} {doc}")
			return original(doctype, ptype, doc=doc, throw=throw, **kwargs)

		frappe.has_permission = refusing
		try:
			with self.assertRaises(harness.PermissionError):
				CONTROLLER.sync_timesheet_declared_status(harness.TIMESHEET)
		finally:
			frappe.has_permission = original
		self.assertIn(("Timesheet", "write"), calls)
		self.assertEqual(self.timesheet_status(), "Draft")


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


class DeclarationConfirmationTest(DeclaredTransitionTestCase):
	"""``Déclaré`` is reachable by a server-side proof only, never by a save.

	``confirm_declaration`` is the one path: not whitelisted, gated on an HR
	Manager or System Manager, requiring a ``Validé`` and complete declaration,
	and lifting the guard of ``validate_status`` for its own save through a
	non-persisted ``flags`` attribute. No payload can forge that proof.
	"""

	def validated(self, **overrides):
		"""A complete declaration stored as ``Validé``, as HR's own save leaves it."""

		doc = harness.complete_declaration(self.store, status="Validé", **overrides)
		# The fixture, not the operation: this suite plays sessions without the
		# ``write`` permission on a declaration and still needs the one they act
		# on stored, exactly as a bench fixture inserts with ``ignore_permissions``.
		doc.flags.ignore_permissions = True
		doc.insert()
		doc.flags.pop("ignore_permissions", None)
		return doc

	def stored_status(self, name):
		return self.store.tables[harness.DPAE_DOCTYPE][name]["status"]

	def test_a_server_side_confirmation_produces_the_declared_status(self):
		doc = self.validated()
		confirmed = CONTROLLER.confirm_declaration(doc, CONTROLLER.DECLARATION_CONFIRMATION)
		self.assertEqual(confirmed, "Déclaré")
		self.assertEqual(self.stored_status(doc.name), "Déclaré")

	def test_the_confirmation_accepts_the_name_of_the_declaration(self):
		doc = self.validated()
		CONTROLLER.confirm_declaration(doc.name, CONTROLLER.DECLARATION_CONFIRMATION)
		self.assertEqual(self.stored_status(doc.name), "Déclaré")

	def test_the_guard_is_not_persisted(self):
		doc = self.validated()
		CONTROLLER.confirm_declaration(doc, CONTROLLER.DECLARATION_CONFIRMATION)
		row = self.store.tables[harness.DPAE_DOCTYPE][doc.name]
		self.assertNotIn("flags", row)
		self.assertEqual(dict(doc.flags), {})

	def test_the_proof_does_not_survive_its_own_save(self):
		doc = self.validated()
		CONTROLLER.confirm_declaration(doc, CONTROLLER.DECLARATION_CONFIRMATION)
		# The proof lived on ``flags`` for that one save: it is gone, so a later
		# save cannot replay the confirmation. A ``Déclaré`` document is frozen
		# anyway — stepping back to ``Validé`` to re-declare it is refused — and
		# ``confirm_declaration`` itself only starts from ``Validé``.
		self.assertEqual(dict(doc.flags), {})
		with self.assertRaises(harness.ValidationError):
			CONTROLLER.confirm_declaration(doc, CONTROLLER.DECLARATION_CONFIRMATION)
		doc.status = "Validé"
		with self.assertRaises(harness.ValidationError):
			doc.save()
		self.assertEqual(self.stored_status(doc.name), "Déclaré")

	def test_a_forged_proof_is_refused(self):
		doc = self.validated()
		for forged in (True, "oui", 1, object(), {"dpae_declaration_confirmed": True}):
			with self.subTest(proof=repr(forged)):
				with self.assertRaises(harness.ValidationError):
					CONTROLLER.confirm_declaration(doc, forged)
		self.assertEqual(self.stored_status(doc.name), "Validé")
		self.assertEqual(self.timesheet_status(), "Draft")

	def test_a_proof_cannot_be_fabricated(self):
		with self.assertRaises(ValueError):
			CONTROLLER.DeclarationConfirmation("jeton")
		forged = object.__new__(CONTROLLER.DeclarationConfirmation)
		doc = self.validated()
		with self.assertRaises(harness.ValidationError):
			CONTROLLER.confirm_declaration(doc, forged)
		self.assertEqual(self.stored_status(doc.name), "Validé")

	def test_a_boolean_flag_on_the_document_is_not_a_proof(self):
		doc = self.validated()
		doc.flags.dpae_declaration_confirmed = True
		doc.status = "Déclaré"
		with self.assertRaises(harness.ValidationError) as raised:
			doc.validate()
		self.assertIn("Déclaré", str(raised.exception))

	def test_the_confirmation_is_not_whitelisted(self):
		self.assertFalse(getattr(CONTROLLER.confirm_declaration, "whitelisted", False))
		self.assertFalse(getattr(CONTROLLER.DeclarationConfirmation, "whitelisted", False))

	def test_only_an_hr_manager_or_a_system_manager_confirms(self):
		for roles in ({"HR User"}, {"Sales User"}, {"Employee"}):
			with self.subTest(roles=sorted(roles)):
				harness.reset()
				self.store.session_roles = set(roles)
				doc = self.validated()
				before = self.stored_status(doc.name)
				with self.assertRaises(harness.PermissionError):
					CONTROLLER.confirm_declaration(doc, CONTROLLER.DECLARATION_CONFIRMATION)
				self.assertEqual(self.stored_status(doc.name), before)
				self.assertEqual(before, "Validé")
		harness.reset()
		self.store.session_roles = {"System Manager"}
		doc = self.validated()
		self.assertEqual(
			CONTROLLER.confirm_declaration(doc, CONTROLLER.DECLARATION_CONFIRMATION), "Déclaré"
		)

	def test_a_draft_cannot_be_confirmed(self):
		doc = harness.complete_declaration(self.store, status="Brouillon")
		with self.assertRaises(harness.ValidationError) as raised:
			CONTROLLER.confirm_declaration(doc, CONTROLLER.DECLARATION_CONFIRMATION)
		self.assertIn("Validé", str(raised.exception))
		self.assertEqual(self.stored_status(doc.name), "Brouillon")

	def test_a_test_flow_cannot_be_confirmed(self):
		doc = self.validated()
		doc.status = "Test"
		doc.insert()
		with self.assertRaises(harness.ValidationError):
			CONTROLLER.confirm_declaration(doc, CONTROLLER.DECLARATION_CONFIRMATION)
		self.assertEqual(self.stored_status(doc.name), "Test")

	def test_the_confirmation_revalidates_the_establishment(self):
		doc = self.validated()
		self.store.tables[harness.DPAE_DOCTYPE][doc.name]["etablissement"] = None
		reloaded = self.store.get_doc(harness.DPAE_DOCTYPE, doc.name)
		with self.assertRaises(harness.ValidationError) as raised:
			CONTROLLER.confirm_declaration(reloaded, CONTROLLER.DECLARATION_CONFIRMATION)
		self.assertIn("etablissement", str(raised.exception))
		self.assertEqual(self.stored_status(doc.name), "Validé")

	def test_a_confirmed_declaration_is_displayed_and_declares_its_timesheet(self):
		doc = self.validated()
		CONTROLLER.confirm_declaration(doc, CONTROLLER.DECLARATION_CONFIRMATION)
		self.assertEqual(
			CONTROLLER.get_declarations([harness.DETAIL]),
			{harness.DETAIL: {"dpae": doc.name, "status": "Déclaré"}},
		)
		# The confirmation carries the aggregate in the same server workflow: a
		# sheet whose every line is declared is ``Declared`` without a second call.
		self.assertEqual(self.timesheet_status(), "Declared")


if __name__ == "__main__":
	unittest.main()
