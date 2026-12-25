# License: GNU General Public License v3. See license.txt

"""The ``dpae_status`` field of ``Timesheet Detail``, replayed offline.

``bench`` is not available on this forge, so this suite installs the in-memory
Frappe double of :mod:`dpae_doctype_harness`, from the repository root:

    python3 -m unittest discover -s hrms/hr/doctype/dpae/tests -p 'test_*.py'

Every status — no declaration, draft, ``Validé``, ``Test``, and ``Déclaré``
produced only by the server-side confirmation — the idempotent backfill of the
existing lines, and the two guards that keep the value server-owned: the
``Timesheet`` validate hook that rewrites a payload, and a parent ``Declared``
transition that reads the declarations themselves so a forced line value cannot
declare a sheet.

The projection is written from ``on_update``, after the declaration is stored,
so this suite also covers its atomicity: an insert refused by the mandatory check
and an update refused by the link check leave every line status exactly as it
was. ``AtomicityTest`` asserts it, and ``PersistenceGateRedControlTest`` proves it
is new — the interrupted controller of ``8d93ad6`` is executed under the same
double and really does declare the line of a refused insert.

The last three classes are the red controls against the commits this package
builds on: ``270c1c7`` (``RedControlTest``) had no line status at all, ``8d93ad6``
(``PersistenceGateRedControlTest``) projected from ``validate``, and ``00c6154``
(``DeclaredIntegrityRedControlTest``) still let a ``Déclaré`` declaration move to
another line or step back to ``Validé``. All three prove the behaviour is absent
before, instead of asserting it is present now.

A ``Déclaré`` declaration is frozen: ``DeclaredIntegrityTest`` covers the refused
move, the refused status exit, the refused edit of a declared field and the
accepted unchanged re-save, none of which writes a line status.
"""

from __future__ import annotations

import ast
import os
import socket
import subprocess
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import dpae_doctype_harness as harness

STORE = harness.install()
CONTROLLER = STORE.controller
LINE_STATUS = STORE.line_status

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = harness.REPO_ROOT
SETUP_PATH = os.path.join(REPO_ROOT, "hrms", "setup.py")
PATCHES_PATH = os.path.join(REPO_ROOT, "hrms", "patches.txt")
HOOKS_PATH = os.path.join(REPO_ROOT, "hrms", "hooks.py")
CONTROLLER_PATH = os.path.join(REPO_ROOT, "hrms", "hr", "doctype", "dpae", "dpae.py")
PATCH_PATH = os.path.join(
	REPO_ROOT, "hrms", "patches", "v16_0", "add_dpae_status_to_timesheet_detail.py"
)

#: The commit this package builds on. Its behaviour is the red control's target.
BASE_COMMIT = "270c1c771c8d11ebc578a182bb4c48c295b43727"
#: The interrupted commit this correction replaces: it projected from ``validate``.
INTERRUPTED_COMMIT = "8d93ad679480af56cbad07002862bf152f796f3e"
#: The commit before the declared-content guard: a ``Déclaré`` still moved there.
PRE_INTEGRITY_COMMIT = "00c6154b986c8df6abe3dd03caad5afdcfd07f08"

#: A second line of ``TIMESHEET``, so a sheet can be partially covered.
SECOND_DETAIL = "dpae-line-0003"
#: A line of ``TIMESHEET`` that no declaration covers.
THIRD_DETAIL = "dpae-line-0004"

ALL_STATUSES = ["Non déclaré", "Brouillon", "Validé", "Test", "Déclaré"]


def forbidden(*args, **kwargs):
	raise AssertionError("network access attempted while handling a line status")


def source_of(path):
	with open(path, encoding="utf-8") as handle:
		return handle.read()


class LineStatusTestCase(unittest.TestCase):
	"""Common setup: fresh fixtures, no network, HR Manager by default."""

	def setUp(self):
		harness.reset()
		self.store = STORE
		self.controller = CONTROLLER
		self.line_status = LINE_STATUS
		self._socket = socket.socket
		self._getaddrinfo = socket.getaddrinfo
		socket.socket = forbidden
		socket.getaddrinfo = forbidden

	def tearDown(self):
		socket.socket = self._socket
		socket.getaddrinfo = self._getaddrinfo
		harness.reset()

	def line(self, detail=harness.DETAIL):
		return self.store.tables["Timesheet Detail"][detail]

	def stored_line_status(self, detail=harness.DETAIL):
		return self.line(detail).get("dpae_status")

	def add_line(self, name=SECOND_DETAIL, timesheet=harness.TIMESHEET):
		self.store.tables["Timesheet Detail"][name] = {
			"doctype": "Timesheet Detail",
			"name": name,
			"parent": timesheet,
			"parenttype": "Timesheet",
			"parentfield": "time_logs",
			"sales_order": None,
			"from_time": f"{harness.START_DATE} 13:00:00",
			"to_time": f"{harness.START_DATE} 15:00:00",
			"hours": 2.0,
		}
		return name

	def complete(self, **overrides):
		"""A complete declaration on :data:`harness.DETAIL`, saved once."""

		return harness.complete_declaration(self.store, **overrides)

	def declare(self, detail=harness.DETAIL):
		"""A declaration on ``detail`` whose status a deposit would have written.

		No endpoint of this package produces ``Déclaré`` outside
		:func:`confirm_declaration`, so this writes the column directly when a test
		needs the state without walking the whole HR parcours.
		"""

		doc = self.controller.create_from_timesheet_detail(detail)
		doc.status = "Déclaré"
		self.store.tables[harness.DPAE_DOCTYPE][doc.name]["status"] = "Déclaré"
		# What a real confirmation leaves behind: the status, and the line it
		# projects on. Declaring the column alone would describe a half-state no
		# server path produces.
		self.line_status.sync_detail_status(detail, "Déclaré")
		return doc


class FieldSchemaTest(LineStatusTestCase):
	"""The custom field says what the contract asks, and nothing more."""

	def test_the_field_is_a_select_of_the_five_statuses(self):
		field = self.line_status.timesheet_detail_field()
		self.assertEqual(field["fieldname"], "dpae_status")
		self.assertEqual(field["fieldtype"], "Select")
		self.assertEqual(field["options"].split("\n"), ALL_STATUSES)

	def test_the_field_is_server_owned(self):
		field = self.line_status.timesheet_detail_field()
		self.assertEqual(field["read_only"], 1)
		self.assertEqual(field["no_copy"], 1)
		self.assertEqual(field["default"], "Non déclaré")

	def test_the_field_is_listed_next_to_the_sales_order(self):
		field = self.line_status.timesheet_detail_field()
		self.assertEqual(field["in_list_view"], 1)
		self.assertEqual(field["insert_after"], "sales_order")

	def test_the_fieldname_is_not_the_business_status(self):
		# ``status`` belongs to the parent Timesheet; a line must not shadow it.
		field = self.line_status.timesheet_detail_field()
		self.assertNotEqual(field["fieldname"], "status")

	def test_every_call_returns_a_fresh_definition(self):
		first = self.line_status.timesheet_detail_field()
		first["read_only"] = 0
		self.assertEqual(self.line_status.timesheet_detail_field()["read_only"], 1)

	def test_the_hrms_setup_installs_the_field(self):
		source = source_of(SETUP_PATH)
		self.assertIn('"Timesheet Detail": [timesheet_detail_field()]', source)
		self.assertIn(
			"from hrms.hr.doctype.dpae.line_status import timesheet_detail_field", source
		)

	def test_the_patch_is_registered_after_the_model_sync(self):
		patches = source_of(PATCHES_PATH)
		lines = [line.strip() for line in patches.splitlines()]
		self.assertIn("hrms.patches.v16_0.add_dpae_status_to_timesheet_detail", lines)
		post_model_sync = patches.split("[post_model_sync]", 1)[1]
		self.assertIn("hrms.patches.v16_0.add_dpae_status_to_timesheet_detail", post_model_sync)

	def test_the_patch_creates_the_field_then_backfills(self):
		tree = ast.parse(source_of(PATCH_PATH))
		calls = [
			node.func.id
			for node in ast.walk(tree)
			if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
		]
		self.assertEqual(calls, ["install_custom_field", "backfill_detail_statuses"])

	def test_the_patch_reaches_no_network_and_no_erpnext(self):
		source = source_of(PATCH_PATH)
		for forbidden_module in ("urllib", "requests", "http", "socket", "erpnext"):
			self.assertNotIn(forbidden_module, source)


class InstallationTest(LineStatusTestCase):
	"""The installation goes through Frappe and is idempotent."""

	def test_the_field_is_created_once(self):
		self.line_status.install_custom_field()
		self.assertEqual(
			list(self.store.custom_fields), [("Timesheet Detail", "dpae_status")]
		)

	def test_a_second_installation_adds_nothing(self):
		self.line_status.install_custom_field()
		first = dict(self.store.custom_fields[("Timesheet Detail", "dpae_status")])
		self.line_status.install_custom_field()
		second = self.store.custom_fields[("Timesheet Detail", "dpae_status")]
		self.assertEqual(len(self.store.custom_fields), 1)
		self.assertEqual(first, second)

	def test_the_installation_asks_frappe_to_ignore_validation(self):
		self.line_status.install_custom_field()
		self.assertEqual(len(self.store.custom_field_calls), 1)
		self.assertTrue(self.store.custom_field_calls[0]["ignore_validate"])

	def test_the_installation_writes_no_other_doctype(self):
		self.line_status.install_custom_field()
		installed = [set(call["fields"]) for call in self.store.custom_field_calls]
		self.assertEqual(installed, [{"Timesheet Detail"}])

	def test_the_installation_makes_no_network_call(self):
		# ``socket`` is closed in setUp: this only passes because nothing opens one.
		self.line_status.install_custom_field()
		self.assertEqual(len(self.store.custom_fields), 1)


class SyncTest(LineStatusTestCase):
	"""One line, one status, derived from the declaration it carries."""

	def test_a_line_without_declaration_is_undeclared(self):
		self.assertEqual(self.line_status.line_status(harness.DETAIL), "Non déclaré")

	def test_a_draft_declares_the_line_as_a_draft(self):
		self.controller.create_from_timesheet_detail(harness.DETAIL)
		self.assertEqual(self.stored_line_status(), "Brouillon")

	def test_a_validated_declaration_marks_the_line_validated(self):
		doc = self.complete()
		doc.status = "Validé"
		doc.save()
		self.assertEqual(self.stored_line_status(), "Validé")

	def test_a_test_declaration_marks_the_line_as_test(self):
		doc = self.complete()
		doc.status = "Test"
		doc.save()
		self.assertEqual(self.stored_line_status(), "Test")

	def test_only_the_server_confirmation_declares_the_line(self):
		doc = self.complete()
		doc.status = "Validé"
		doc.save()
		self.assertEqual(self.stored_line_status(), "Validé")
		self.controller.confirm_declaration(doc, self.controller.DECLARATION_CONFIRMATION)
		self.assertEqual(self.stored_line_status(), "Déclaré")

	def test_a_plain_save_cannot_declare_the_line(self):
		doc = self.complete()
		doc.status = "Déclaré"
		with self.assertRaises(harness.ValidationError):
			doc.save()
		self.assertEqual(self.stored_line_status(), "Brouillon")

	def test_a_test_flow_does_not_declare_the_line(self):
		doc = self.complete()
		doc.status = "Validé"
		doc.save()
		self.controller.generate_test_xml(doc.name)
		self.assertEqual(self.stored_line_status(), "Validé")

	def test_the_declaration_touches_its_own_line_only(self):
		self.add_line()
		self.controller.create_from_timesheet_detail(harness.DETAIL)
		self.assertEqual(self.stored_line_status(harness.DETAIL), "Brouillon")
		self.assertIsNone(self.stored_line_status(SECOND_DETAIL))

	def test_the_sync_never_moves_the_parent_timesheet(self):
		self.controller.create_from_timesheet_detail(harness.DETAIL)
		self.assertEqual(self.store.db.get_value("Timesheet", harness.TIMESHEET, "status"), "Draft")

	def test_a_removed_declaration_undeclares_the_line(self):
		doc = self.declare()
		self.assertEqual(self.stored_line_status(), "Déclaré")
		self.store.doctype_classes[harness.DPAE_DOCTYPE].on_trash(doc)
		self.assertEqual(self.stored_line_status(), "Non déclaré")

	def test_a_moved_declaration_undeclares_the_line_it_leaves(self):
		"""A line nobody declares any more must not keep claiming a status."""

		self.add_line()
		self.store.tables["Timesheet Detail"][SECOND_DETAIL]["sales_order"] = harness.SALES_ORDER
		doc = self.complete()
		doc.status = "Validé"
		doc.save()
		self.assertEqual(self.stored_line_status(), "Validé")

		doc.timesheet_detail = SECOND_DETAIL
		doc.save()

		self.assertEqual(self.stored_line_status(), "Non déclaré")
		self.assertEqual(self.stored_line_status(SECOND_DETAIL), "Validé")

	def test_the_sync_is_not_reachable_from_a_client(self):
		for name in dir(self.line_status):
			target = getattr(self.line_status, name)
			self.assertFalse(
				getattr(target, "whitelisted", False),
				f"{name} must not be exposed as an RPC endpoint",
			)

	def test_the_controller_exposes_no_new_whitelisted_endpoint(self):
		whitelisted = {
			name
			for name in dir(self.controller)
			if getattr(getattr(self.controller, name), "whitelisted", False)
		}
		self.assertEqual(
			whitelisted,
			{"create_from_timesheet_detail", "get_declarations", "generate_test_xml"},
		)


class AtomicityTest(LineStatusTestCase):
	"""A refused save writes no line status: the projection is post-persistence."""

	def draft(self, **overrides):
		"""A complete draft the double has not stored yet, so a test can refuse it."""

		values = {
			"timesheet_detail": harness.DETAIL,
			"timesheet": harness.TIMESHEET,
			"company": harness.COMPANY,
			"sales_order": harness.SALES_ORDER,
			"status": "Brouillon",
			"declared_on": harness.DECLARED_ON,
			"etablissement": harness.ETABLISSEMENT,
			**harness.COMPLETE_DECLARATION,
		}
		values.update(overrides)
		return self.store.new_doc(harness.DPAE_DOCTYPE, **values)

	def test_a_refused_insert_writes_no_line_status(self):
		# ``employee`` is mandatory and absent: the insert never reaches the store.
		doc = self.draft()
		with self.assertRaises(harness.MandatoryError):
			doc.insert()
		self.assertIsNone(self.stored_line_status())
		self.assertEqual(self.line_status.line_status(harness.DETAIL), "Non déclaré")

	def test_a_refused_insert_creates_no_declaration_at_all(self):
		doc = self.draft()
		with self.assertRaises(harness.MandatoryError):
			doc.insert()
		self.assertEqual(self.store.tables[harness.DPAE_DOCTYPE], {})

	def test_a_refused_insert_leaves_the_other_lines_alone(self):
		self.add_line()
		self.add_line(THIRD_DETAIL)
		self.store.tables["Timesheet Detail"][SECOND_DETAIL]["sales_order"] = harness.SALES_ORDER
		self.controller.create_from_timesheet_detail(harness.DETAIL)
		self.assertEqual(self.stored_line_status(), "Brouillon")

		doc = self.draft(timesheet_detail=SECOND_DETAIL)
		with self.assertRaises(harness.MandatoryError):
			doc.insert()

		self.assertEqual(self.stored_line_status(), "Brouillon")
		self.assertIsNone(self.stored_line_status(SECOND_DETAIL))
		self.assertIsNone(self.stored_line_status(THIRD_DETAIL))

	def test_a_refused_update_keeps_the_stored_status(self):
		doc = self.complete()
		doc.status = "Validé"
		doc.save()
		self.assertEqual(self.stored_line_status(), "Validé")

		# The same update, refused by the mandatory check after ``validate``.
		doc.employee = None
		with self.assertRaises(harness.MandatoryError):
			doc.save()

		self.assertEqual(self.stored_line_status(), "Validé")
		self.assertEqual(
			self.store.db.get_value(harness.DPAE_DOCTYPE, doc.name, "employee"), harness.EMPLOYEE
		)

	def test_a_refused_link_change_keeps_both_lines(self):
		"""A move to a line of another sheet is refused: neither line moves."""

		doc = self.complete()
		doc.status = "Validé"
		doc.save()
		self.assertEqual(self.stored_line_status(), "Validé")

		doc.timesheet_detail = harness.OTHER_DETAIL
		with self.assertRaises(harness.ValidationError):
			doc.save()

		self.assertEqual(self.stored_line_status(), "Validé")
		self.assertIsNone(self.stored_line_status(harness.OTHER_DETAIL))
		self.assertEqual(
			self.store.db.get_value(harness.DPAE_DOCTYPE, doc.name, "timesheet_detail"),
			harness.DETAIL,
		)

	def test_a_refused_link_change_does_not_undeclare_the_line_it_would_leave(self):
		"""``release_previous_line`` only runs on a stored move, never before it."""

		self.add_line()
		self.store.tables["Timesheet Detail"][SECOND_DETAIL]["sales_order"] = harness.SALES_ORDER
		doc = self.complete()
		doc.status = "Validé"
		doc.save()
		doc.save()
		self.assertEqual(self.stored_line_status(), "Validé")

		# Both the line and the sheet move, but the order no longer matches, so
		# the update is refused — and the line this declaration would leave keeps
		# the status its declaration still gives it.
		doc.timesheet_detail = harness.OTHER_DETAIL
		doc.timesheet = harness.OTHER_TIMESHEET
		with self.assertRaises(harness.ValidationError):
			doc.save()

		self.assertEqual(self.stored_line_status(), "Validé")
		self.assertIsNone(self.stored_line_status(harness.OTHER_DETAIL))

	def test_a_refused_status_is_written_nowhere(self):
		doc = self.complete()
		doc.status = "Validé"
		doc.save()

		doc.status = "Déposé"
		with self.assertRaises(harness.ValidationError):
			doc.save()

		self.assertEqual(self.stored_line_status(), "Validé")
		self.assertEqual(
			self.store.db.get_value(harness.DPAE_DOCTYPE, doc.name, "status"), "Validé"
		)

	def test_calling_validate_alone_writes_nothing(self):
		doc = self.draft()
		doc.employee = harness.EMPLOYEE
		doc.validate()
		self.assertIsNone(self.stored_line_status())

	def test_the_projection_runs_after_the_row_is_stored(self):
		"""At the moment of the write, the declaration is already in the table."""

		seen = []
		original = CONTROLLER.sync_detail_status

		def spy(detail_name, declaration_status=None):
			seen.append(len(self.store.tables[harness.DPAE_DOCTYPE]))
			return original(detail_name, declaration_status)

		CONTROLLER.sync_detail_status = spy
		self.addCleanup(setattr, CONTROLLER, "sync_detail_status", original)

		self.complete()
		self.assertEqual(seen, [1])

	def test_the_controller_projects_from_on_update_not_from_validate(self):
		tree = ast.parse(source_of(CONTROLLER_PATH))
		controller = next(
			node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "DPAE"
		)
		methods = {
			node.name: node for node in controller.body if isinstance(node, ast.FunctionDef)
		}

		def calls(method):
			return {
				node.func.attr
				for node in ast.walk(methods[method])
				if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
			}

		writers = {
			"project_line_status",
			"release_previous_line",
			"reset_detail_status",
			"sync_detail_status",
		}
		self.assertEqual(calls("validate") & writers, set())
		self.assertIn("project_line_status", calls("on_update"))
		self.assertIn("on_update", methods)


class DeclaredIntegrityTest(LineStatusTestCase):
	"""A ``Déclaré`` declaration is frozen; only an unchanged re-save passes."""

	def confirmed(self, detail=harness.DETAIL):
		"""A genuinely confirmed declaration — the only path to ``Déclaré``."""

		doc = self.complete()
		doc.status = "Validé"
		doc.save()
		self.controller.confirm_declaration(doc, self.controller.DECLARATION_CONFIRMATION)
		self.assertEqual(self.stored_line_status(detail), "Déclaré")
		return doc

	def move_target(self):
		"""A second line of the same sheet, carrying the same order."""

		self.add_line()
		self.store.tables["Timesheet Detail"][SECOND_DETAIL]["sales_order"] = harness.SALES_ORDER
		return SECOND_DETAIL

	def test_an_unchanged_resave_is_accepted(self):
		doc = self.confirmed()
		doc.save()
		doc.save()
		self.assertEqual(
			self.store.db.get_value(harness.DPAE_DOCTYPE, doc.name, "status"), "Déclaré"
		)
		self.assertEqual(self.stored_line_status(), "Déclaré")

	def test_an_unchanged_resave_moves_no_line(self):
		self.add_line()
		doc = self.confirmed()
		before = dict(self.line())
		doc.save()
		self.assertEqual(self.line(), before)
		self.assertIsNone(self.stored_line_status(SECOND_DETAIL))

	def test_moving_a_declared_declaration_is_refused(self):
		target = self.move_target()
		doc = self.confirmed()
		doc.timesheet_detail = target
		with self.assertRaises(harness.ValidationError) as raised:
			doc.save()

		message = str(raised.exception)
		self.assertIn("timesheet_detail", message)
		self.assertIn("Déclaré", message)
		# Neither the line it would leave nor the line it would reach moves.
		self.assertEqual(self.stored_line_status(), "Déclaré")
		self.assertIsNone(self.stored_line_status(target))
		self.assertEqual(
			self.store.db.get_value(harness.DPAE_DOCTYPE, doc.name, "timesheet_detail"),
			harness.DETAIL,
		)

	def test_leaving_the_declared_status_is_refused(self):
		doc = self.confirmed()
		for status in ("Brouillon", "Validé", "Test"):
			with self.subTest(status=status):
				doc.status = status
				with self.assertRaises(harness.ValidationError) as raised:
					doc.save()
				self.assertIn("status", str(raised.exception))
				self.assertEqual(
					self.store.db.get_value(harness.DPAE_DOCTYPE, doc.name, "status"), "Déclaré"
				)
				self.assertEqual(self.stored_line_status(), "Déclaré")
				doc.status = "Déclaré"

	def test_a_business_field_change_is_refused(self):
		for fieldname, value in (
			("contract_type", "1"),
			("start_time", "08:30"),
			("siret", "99999999999999"),
			("employer_town", "LYON"),
			("declared_on", "2026-12-26"),
			("timesheet", harness.OTHER_TIMESHEET),
		):
			with self.subTest(field=fieldname):
				harness.reset()
				doc = self.confirmed()
				before = self.store.db.get_value(harness.DPAE_DOCTYPE, doc.name, fieldname)
				setattr(doc, fieldname, value)
				with self.assertRaises(harness.ValidationError) as raised:
					doc.save()
				self.assertIn(fieldname, str(raised.exception))
				self.assertEqual(
					self.store.db.get_value(harness.DPAE_DOCTYPE, doc.name, fieldname), before
				)
				self.assertEqual(self.stored_line_status(), "Déclaré")

	def test_the_refusal_never_quotes_the_nir(self):
		doc = self.confirmed()
		substituted = "2700175000001"
		doc.nir = substituted
		with self.assertRaises(harness.ValidationError) as raised:
			doc.save()

		message = str(raised.exception)
		self.assertIn("nir", message)
		self.assertNotIn(substituted, message)
		self.assertNotIn(harness.FICTIVE_NIR, message)
		self.assertNotIn(harness.FICTIVE_NIR_KEY, message)

	def test_every_value_field_of_the_doctype_is_frozen(self):
		"""No business field of ``dpae.json`` may escape the comparison."""

		declared = {
			field["fieldname"]
			for field in self.store.meta["fields"]
			if field["fieldtype"] not in ("Section Break", "Column Break")
		}
		self.assertEqual(declared - set(self.controller.DECLARED_FIELDS), set())
		self.assertNotIn("name", self.controller.DECLARED_FIELDS)

	def test_the_guard_runs_first_in_validate(self):
		tree = ast.parse(source_of(CONTROLLER_PATH))
		controller = next(
			node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "DPAE"
		)
		validate = next(
			node
			for node in controller.body
			if isinstance(node, ast.FunctionDef) and node.name == "validate"
		)
		first = validate.body[0]
		self.assertIsInstance(first, ast.Expr)
		self.assertEqual(first.value.func.attr, "validate_declared_content")

	def test_a_validated_declaration_can_still_move(self):
		"""The guard freezes ``Déclaré`` only: HR keeps editing what is not."""

		target = self.move_target()
		doc = self.complete()
		doc.status = "Validé"
		doc.save()
		doc.timesheet_detail = target
		doc.save()
		self.assertEqual(self.stored_line_status(), "Non déclaré")
		self.assertEqual(self.stored_line_status(target), "Validé")

	def test_a_draft_can_still_be_edited(self):
		doc = self.complete()
		doc.contract_type = "1"
		doc.start_time = "08:30"
		doc.save()
		self.assertEqual(self.stored_line_status(), "Brouillon")


class BackfillTest(LineStatusTestCase):
	"""Existing lines are initialised from their declarations, twice safely."""

	def seeded_line(self, detail, declaration_status):
		"""A pre-existing line, with its declaration and a wrong stored value."""

		self.add_line(detail)
		doc = self.store.new_doc(
			harness.DPAE_DOCTYPE,
			timesheet_detail=detail,
			timesheet=harness.TIMESHEET,
			employee=harness.EMPLOYEE,
			company=harness.COMPANY,
			status=declaration_status,
			declared_on=harness.DECLARED_ON,
			etablissement=harness.ETABLISSEMENT,
			**harness.COMPLETE_DECLARATION,
		)
		doc.insert()
		self.store.tables[harness.DPAE_DOCTYPE][doc.name]["status"] = declaration_status
		self.line(detail)["dpae_status"] = "Déclaré"
		return doc

	def test_every_status_is_rebuilt_from_its_declaration(self):
		harness.reset()
		self.seeded_line(harness.DETAIL, "Validé")
		self.seeded_line(SECOND_DETAIL, "Test")
		# ``OTHER_DETAIL`` carries no declaration either: it is initialised too.
		written = self.line_status.backfill_detail_statuses()
		self.assertEqual(written, 3)
		self.assertEqual(self.stored_line_status(harness.DETAIL), "Validé")
		self.assertEqual(self.stored_line_status(SECOND_DETAIL), "Test")
		self.assertEqual(self.stored_line_status(harness.OTHER_DETAIL), "Non déclaré")

	def test_a_line_without_declaration_reads_undeclared(self):
		self.add_line()
		self.line(SECOND_DETAIL)["dpae_status"] = "Déclaré"
		self.assertEqual(self.line_status.backfill_detail_statuses(), 3)
		self.assertEqual(self.stored_line_status(SECOND_DETAIL), "Non déclaré")

	def test_the_backfill_is_idempotent(self):
		self.seeded_line(harness.DETAIL, "Validé")
		self.assertEqual(self.line_status.backfill_detail_statuses(), 2)
		self.assertEqual(self.line_status.backfill_detail_statuses(), 0)
		self.assertEqual(self.stored_line_status(), "Validé")

	def test_an_unknown_declaration_status_is_never_claimed(self):
		self.seeded_line(harness.DETAIL, "Validé")
		dpae_name = next(iter(self.store.tables[harness.DPAE_DOCTYPE]))
		self.store.tables[harness.DPAE_DOCTYPE][dpae_name]["status"] = "Déposé"
		self.line_status.backfill_detail_statuses()
		self.assertEqual(self.stored_line_status(), "Non déclaré")

	def test_a_bare_table_is_initialised_then_left_alone(self):
		# The two seeded lines and the one of the other timesheet, none declared.
		self.assertEqual(self.line_status.backfill_detail_statuses(), 2)
		self.assertEqual(self.stored_line_status(), "Non déclaré")
		self.assertEqual(self.line_status.backfill_detail_statuses(), 0)

	def test_the_backfill_carries_no_secret(self):
		self.seeded_line(harness.DETAIL, "Validé")
		self.line_status.backfill_detail_statuses()
		line = self.line()
		for secret in ("nir", "nir_key", "motdepasse", "decryption_key", "token"):
			self.assertNotIn(secret, line)
		# The declaration still carries its NIR: the projection did not move it.
		dpae = next(iter(self.store.tables[harness.DPAE_DOCTYPE].values()))
		self.assertEqual(dpae["nir"], harness.FICTIVE_NIR)


class ClientCannotForceTest(LineStatusTestCase):
	"""The value is derived, so a payload cannot author it."""

	def reconcile(self, rows):
		doc = harness._dict(time_logs=rows)
		self.line_status.reconcile_timesheet_detail_statuses(doc)
		return rows

	def test_the_hook_is_registered_on_the_timesheet(self):
		source = source_of(HOOKS_PATH)
		self.assertIn(
			'"hrms.hr.doctype.dpae.line_status.reconcile_timesheet_detail_statuses"',
			source,
		)
		self.assertIn('"Timesheet": {', source)

	def test_a_forced_declared_is_rewritten_from_the_draft(self):
		self.controller.create_from_timesheet_detail(harness.DETAIL)
		row = harness._dict(name=harness.DETAIL, dpae_status="Déclaré")
		self.reconcile([row])
		self.assertEqual(row.dpae_status, "Brouillon")

	def test_a_line_without_declaration_cannot_claim_any_status(self):
		row = harness._dict(name=None, dpae_status="Déclaré")
		self.reconcile([row])
		self.assertEqual(row.dpae_status, "Non déclaré")

	def test_the_hook_tolerates_the_event_name_frappe_passes(self):
		rows = [harness._dict(name=harness.DETAIL, dpae_status="Déclaré")]
		self.line_status.reconcile_timesheet_detail_statuses(
			harness._dict(time_logs=rows), "validate"
		)
		self.assertEqual(rows[0].dpae_status, "Non déclaré")

	def test_reconciling_writes_nothing_in_the_database(self):
		before = dict(self.line())
		self.reconcile([harness._dict(name=harness.DETAIL, dpae_status="Déclaré")])
		self.assertEqual(self.line(), before)

	def test_a_forced_line_status_cannot_declare_the_timesheet(self):
		self.controller.create_from_timesheet_detail(harness.DETAIL)
		self.line()["dpae_status"] = "Déclaré"
		self.assertEqual(
			self.controller.sync_timesheet_declared_status(harness.TIMESHEET), "Draft"
		)
		self.assertEqual(self.store.db.get_value("Timesheet", harness.TIMESHEET, "status"), "Draft")

	def test_a_declared_line_of_the_right_kind_still_declares_the_timesheet(self):
		doc = self.complete()
		doc.status = "Validé"
		doc.save()
		self.controller.confirm_declaration(doc, self.controller.DECLARATION_CONFIRMATION)
		self.assertEqual(self.stored_line_status(), "Déclaré")
		self.assertEqual(
			self.controller.sync_timesheet_declared_status(harness.TIMESHEET), "Declared"
		)

	def test_the_parent_transition_never_rewrites_the_line(self):
		doc = self.complete()
		doc.status = "Validé"
		doc.save()
		self.controller.confirm_declaration(doc, self.controller.DECLARATION_CONFIRMATION)
		before = dict(self.line())
		self.controller.sync_timesheet_declared_status(harness.TIMESHEET)
		self.assertEqual(self.line(), before)

	def test_a_partial_sheet_stays_undeclared_whatever_the_lines_say(self):
		self.add_line()
		self.controller.create_from_timesheet_detail(harness.DETAIL)
		self.line(harness.DETAIL)["dpae_status"] = "Déclaré"
		self.line(SECOND_DETAIL)["dpae_status"] = "Déclaré"
		self.assertEqual(
			self.controller.sync_timesheet_declared_status(harness.TIMESHEET), "Draft"
		)

	def test_a_cancelled_sheet_is_not_moved_by_a_forced_line(self):
		self.controller.create_from_timesheet_detail(harness.DETAIL)
		self.line()["dpae_status"] = "Déclaré"
		self.store.tables["Timesheet"][harness.TIMESHEET]["status"] = "Cancelled"
		self.assertEqual(
			self.controller.sync_timesheet_declared_status(harness.TIMESHEET), "Cancelled"
		)


class ReportExposureTest(LineStatusTestCase):
	"""The status travels without the payroll identifiers."""

	def test_the_declaration_projection_returns_a_name_and_a_status(self):
		doc = self.declare()
		self.assertEqual(
			self.controller.get_declarations([harness.DETAIL]),
			{harness.DETAIL: {"dpae": doc.name, "status": "Déclaré"}},
		)

	def test_the_projection_never_carries_the_nir_or_the_password(self):
		self.declare()
		payload = repr(self.controller.get_declarations([harness.DETAIL]))
		self.assertNotIn(harness.FICTIVE_NIR, payload)
		self.assertNotIn(harness.FICTIVE_PASSWORD, payload)

	def test_the_line_row_carries_no_payroll_identifier(self):
		self.declare()
		line = self.line()
		for secret in ("nir", "nir_key", "motdepasse", "token"):
			self.assertNotIn(secret, line)
		self.assertEqual(line["dpae_status"], "Déclaré")


class RedControlTest(LineStatusTestCase):
	"""The behaviour did not exist at the base commit, proven, not assumed."""

	@classmethod
	def setUpClass(cls):
		cls.base_sources = {}

	@staticmethod
	def base_source(path):
		result = subprocess.run(
			["git", "-C", REPO_ROOT, "show", f"{BASE_COMMIT}:{path}"],
			capture_output=True,
			text=True,
			check=False,
			timeout=60,
		)
		if result.returncode != 0:
			raise unittest.SkipTest(f"cannot read {path} at {BASE_COMMIT}: {result.stderr.strip()}")
		return result.stdout

	def test_the_base_setup_has_no_timesheet_detail_custom_field(self):
		source = self.base_source("hrms/setup.py")
		self.assertNotIn("Timesheet Detail", source)
		self.assertNotIn("timesheet_detail_field", source)

	def test_the_base_patches_do_not_install_it(self):
		source = self.base_source("hrms/patches.txt")
		self.assertNotIn("add_dpae_status_to_timesheet_detail", source)

	def test_the_base_controller_has_no_line_sync(self):
		source = self.base_source("hrms/hr/doctype/dpae/dpae.py")
		self.assertNotIn("sync_detail_status", source)
		self.assertNotIn("line_status", source)
		self.assertNotIn("dpae_status", source)

	def test_the_base_line_status_module_does_not_exist(self):
		result = subprocess.run(
			["git", "-C", REPO_ROOT, "cat-file", "-e", f"{BASE_COMMIT}:hrms/hr/doctype/dpae/line_status.py"],
			capture_output=True,
			text=True,
			check=False,
			timeout=60,
		)
		self.assertNotEqual(result.returncode, 0)

	def test_the_base_hook_does_not_reconcile_the_lines(self):
		source = self.base_source("hrms/hooks.py")
		self.assertNotIn("reconcile_timesheet_detail_statuses", source)

	def test_the_base_controller_leaves_the_line_untouched(self):
		"""Run the base controller and check the line really kept no status.

		The base module is executed from the commit itself, under the same double,
		so this is the pre-change behaviour and not a re-reading of the sources.
		"""

		source = self.base_source("hrms/hr/doctype/dpae/dpae.py")
		module = types.ModuleType("dpae_base_under_test")
		module.__file__ = os.path.join(REPO_ROOT, "hrms", "hr", "doctype", "dpae", "dpae.py")
		exec(compile(source, module.__file__, "exec"), module.__dict__)

		self.assertFalse(hasattr(module, "sync_detail_status"))
		self.assertFalse(hasattr(module.DPAE, "sync_line_status"))

		saved = self.store.doctype_classes[harness.DPAE_DOCTYPE]
		self.store.doctype_classes[harness.DPAE_DOCTYPE] = module.DPAE
		try:
			module.create_from_timesheet_detail(harness.DETAIL)
		finally:
			self.store.doctype_classes[harness.DPAE_DOCTYPE] = saved

		self.assertNotIn("dpae_status", self.line())


class PersistenceGateRedControlTest(LineStatusTestCase):
	"""The gate is new: at ``8d93ad6`` the projection ran inside ``validate``.

	The interrupted commit published the line status before the declaration was
	stored, so an insert refused for a missing mandatory field still declared the
	line of a declaration that never existed. The controller of that commit is
	executed here, from the commit itself and under the same double, which makes
	this the pre-correction behaviour and not a re-reading of the sources.
	"""

	def interrupted_source(self, path):
		result = subprocess.run(
			["git", "-C", REPO_ROOT, "show", f"{INTERRUPTED_COMMIT}:{path}"],
			capture_output=True,
			text=True,
			check=False,
			timeout=60,
		)
		if result.returncode != 0:
			raise unittest.SkipTest(
				f"cannot read {path} at {INTERRUPTED_COMMIT}: {result.stderr.strip()}"
			)
		return result.stdout

	def load_interrupted_controller(self):
		source = self.interrupted_source("hrms/hr/doctype/dpae/dpae.py")
		module = types.ModuleType("dpae_interrupted_under_test")
		module.__file__ = CONTROLLER_PATH
		exec(compile(source, module.__file__, "exec"), module.__dict__)
		return module

	def use_interrupted_controller(self, module):
		original = self.store.doctype_classes[harness.DPAE_DOCTYPE]
		self.store.doctype_classes[harness.DPAE_DOCTYPE] = module.DPAE
		self.addCleanup(
			self.store.doctype_classes.__setitem__, harness.DPAE_DOCTYPE, original
		)

	def refused_insert(self):
		"""A draft without ``employee``: the mandatory check refuses it."""

		doc = self.store.new_doc(
			harness.DPAE_DOCTYPE,
			timesheet_detail=harness.DETAIL,
			timesheet=harness.TIMESHEET,
			company=harness.COMPANY,
			sales_order=harness.SALES_ORDER,
			status="Brouillon",
			declared_on=harness.DECLARED_ON,
			etablissement=harness.ETABLISSEMENT,
			**harness.COMPLETE_DECLARATION,
		)
		with self.assertRaises(harness.MandatoryError):
			doc.insert()

	def test_the_interrupted_controller_projects_from_validate(self):
		tree = ast.parse(self.interrupted_source("hrms/hr/doctype/dpae/dpae.py"))
		controller = next(
			node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "DPAE"
		)
		validate = next(
			node
			for node in controller.body
			if isinstance(node, ast.FunctionDef) and node.name == "validate"
		)
		self.assertIn(
			"sync_line_status",
			{
				node.func.attr
				for node in ast.walk(validate)
				if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
			},
		)
		self.assertFalse(
			any(
				isinstance(node, ast.FunctionDef) and node.name == "on_update"
				for node in controller.body
			)
		)

	def test_the_interrupted_controller_declares_the_line_of_a_refused_insert(self):
		module = self.load_interrupted_controller()
		self.use_interrupted_controller(module)

		self.refused_insert()

		# No declaration was stored — and the line still says a draft exists.
		self.assertEqual(self.store.tables[harness.DPAE_DOCTYPE], {})
		self.assertEqual(self.stored_line_status(), "Brouillon")

	def test_the_corrected_controller_leaves_that_line_undeclared(self):
		"""The very same refused insert, through the controller under test."""

		self.refused_insert()

		self.assertEqual(self.store.tables[harness.DPAE_DOCTYPE], {})
		self.assertIsNone(self.stored_line_status())

	def test_a_projection_slipped_back_into_validate_is_caught(self):
		"""Sensitivity of the atomicity tests: an eager projection is detected."""

		controller = CONTROLLER

		class EagerProjection(controller.DPAE):
			def validate(self):
				self.project_line_status()
				super().validate()

		original = self.store.doctype_classes[harness.DPAE_DOCTYPE]
		self.store.doctype_classes[harness.DPAE_DOCTYPE] = EagerProjection
		self.addCleanup(
			self.store.doctype_classes.__setitem__, harness.DPAE_DOCTYPE, original
		)

		doc = self.store.new_doc(
			harness.DPAE_DOCTYPE,
			timesheet_detail=harness.DETAIL,
			timesheet=harness.TIMESHEET,
			company=harness.COMPANY,
			sales_order=harness.SALES_ORDER,
			status="Validé",
			declared_on=harness.DECLARED_ON,
			etablissement=harness.ETABLISSEMENT,
			**harness.COMPLETE_DECLARATION,
			employee=harness.EMPLOYEE,
		)
		# The link refuses the save — after the eager projection already wrote.
		doc.timesheet = harness.OTHER_TIMESHEET
		with self.assertRaises(harness.ValidationError):
			doc.insert()

		self.assertEqual(self.store.tables[harness.DPAE_DOCTYPE], {})
		self.assertEqual(self.stored_line_status(), "Validé")


class DeclaredIntegrityRedControlTest(LineStatusTestCase):
	"""The frozen ``Déclaré`` is new: at ``00c6154`` both transitions landed.

	The architect probes found a confirmed declaration could be pointed at
	another line — projecting ``Déclaré`` on a line the service never received —
	and could be stepped back to ``Validé``. The controller of that commit is
	executed here, from the commit itself and under the same double, so this is
	the pre-correction behaviour and not a re-reading of the sources.
	"""

	def pre_integrity_source(self, path):
		result = subprocess.run(
			["git", "-C", REPO_ROOT, "show", f"{PRE_INTEGRITY_COMMIT}:{path}"],
			capture_output=True,
			text=True,
			check=False,
			timeout=60,
		)
		if result.returncode != 0:
			raise unittest.SkipTest(
				f"cannot read {path} at {PRE_INTEGRITY_COMMIT}: {result.stderr.strip()}"
			)
		return result.stdout

	def load_pre_integrity_controller(self):
		source = self.pre_integrity_source("hrms/hr/doctype/dpae/dpae.py")
		module = types.ModuleType("dpae_pre_integrity_under_test")
		module.__file__ = CONTROLLER_PATH
		exec(compile(source, module.__file__, "exec"), module.__dict__)
		return module

	def use_controller(self, controller_class):
		original = self.store.doctype_classes[harness.DPAE_DOCTYPE]
		self.store.doctype_classes[harness.DPAE_DOCTYPE] = controller_class
		self.addCleanup(
			self.store.doctype_classes.__setitem__, harness.DPAE_DOCTYPE, original
		)

	def confirmed(self):
		"""The ``Déclaré`` state, built by the corrected controller."""

		doc = self.complete()
		doc.status = "Validé"
		doc.save()
		CONTROLLER.confirm_declaration(doc, CONTROLLER.DECLARATION_CONFIRMATION)
		self.assertEqual(self.stored_line_status(), "Déclaré")
		return doc

	def move_target(self):
		self.add_line()
		self.store.tables["Timesheet Detail"][SECOND_DETAIL]["sales_order"] = harness.SALES_ORDER
		return SECOND_DETAIL

	def test_the_pre_integrity_source_has_no_guard(self):
		self.assertNotIn(
			"validate_declared_content", self.pre_integrity_source("hrms/hr/doctype/dpae/dpae.py")
		)
		self.assertIn("validate_declared_content", source_of(CONTROLLER_PATH))
		self.assertNotIn("DECLARED_FIELDS", self.pre_integrity_source("hrms/hr/doctype/dpae/dpae.py"))

	def test_the_pre_integrity_controller_moves_a_declared_declaration(self):
		target = self.move_target()
		doc = self.confirmed()

		self.use_controller(self.load_pre_integrity_controller().DPAE)
		moved = self.store.get_doc(harness.DPAE_DOCTYPE, doc.name)
		moved.timesheet_detail = target
		moved.save()

		# The declaration left its line and declared the other one.
		self.assertEqual(self.stored_line_status(harness.DETAIL), "Non déclaré")
		self.assertEqual(self.stored_line_status(target), "Déclaré")

	def test_the_pre_integrity_controller_leaves_the_declared_status(self):
		doc = self.confirmed()

		self.use_controller(self.load_pre_integrity_controller().DPAE)
		downgraded = self.store.get_doc(harness.DPAE_DOCTYPE, doc.name)
		downgraded.status = "Validé"
		downgraded.save()

		self.assertEqual(
			self.store.db.get_value(harness.DPAE_DOCTYPE, doc.name, "status"), "Validé"
		)
		self.assertEqual(self.stored_line_status(), "Validé")

	def test_the_corrected_controller_refuses_that_move(self):
		"""The very same move, through the controller under test."""

		target = self.move_target()
		doc = self.confirmed()
		doc.timesheet_detail = target
		with self.assertRaises(harness.ValidationError):
			doc.save()

		self.assertEqual(self.stored_line_status(harness.DETAIL), "Déclaré")
		self.assertIsNone(self.stored_line_status(target))

	def test_a_guard_that_skips_the_stored_row_is_caught(self):
		"""Sensitivity: without the comparison, the move lands again."""

		class BlindGuard(CONTROLLER.DPAE):
			def validate_declared_content(self):
				return None

		target = self.move_target()
		doc = self.confirmed()
		self.use_controller(BlindGuard)

		moved = self.store.get_doc(harness.DPAE_DOCTYPE, doc.name)
		moved.timesheet_detail = target
		moved.save()

		self.assertEqual(self.stored_line_status(target), "Déclaré")


if __name__ == "__main__":
	unittest.main()
