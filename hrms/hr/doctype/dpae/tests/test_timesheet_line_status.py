# License: GNU General Public License v3. See license.txt

"""The generic ``status`` field of ``Timesheet Detail``, replayed offline.

``bench`` is not available on this forge, so this suite installs the in-memory
Frappe double of :mod:`dpae_doctype_harness`, from the repository root:

    python3 -m unittest discover -s hrms/hr/doctype/dpae/tests -p 'test_*.py'

The contract replaces the ``dpae_status`` projection by the generic ``status`` of
the line: exactly the ``Timesheet.status`` vocabulary, the status of the parent
sheet, and ``Declared`` only when the linked ``DPAE`` is ``Déclaré`` — a state
the server-side confirmation alone produces. The declaration vocabulary
(``Brouillon``, ``Validé``, ``Test``, ``Déclaré``) stays in ``DPAE.status`` and is
never copied onto a line.

Covered here: the schema and the exact order of the options, the installation
through ``get_custom_fields`` and the idempotent ``v16_0`` patch, every parent
status, the four declaration statuses, the refusal of a client-authored value,
the parent aggregate (promotion and withdrawal) and the atomicity of the
projection — it is written from ``on_update``, after the declaration is stored,
so an insert or an update this DocType refuses leaves every line untouched.

``GenericStatusRedControlTest`` executes the ``line_status`` module of the base
commit ``e94ebb6`` under the same double and shows it really does carry the
former ``dpae_status`` model — a field named and worded otherwise, copying
``Brouillon`` onto the line — so the new contract is proven absent before, not
merely asserted present now. ``PersistenceGateRedControlTest`` and
``DeclaredIntegrityRedControlTest`` replay the two earlier corrections the same
way.

``WithdrawalTest`` is the other half of the aggregate: a ``Declared`` sheet that
loses a declaration is no longer fully covered, so it is put back to ``Draft``
instead of keeping an orphan ``Declared``.

The aggregate has three rules of its own, covered next: an ``EmptySheetTest``
refuses ``Declared`` on a sheet without any line and withdraws one that carries
it, ``PromotionPermissionTest`` and the permission cases of ``WithdrawalTest``
gate both transitions on :data:`hrms.hr.doctype.dpae.dpae.AGGREGATE_ROLES` and
the ``write`` permission of the sheet, and ``AutomaticPromotionTest`` proves that
a confirmation promotes its sheet in the same server workflow — atomically, since
a refused promotion rolls the confirmation back. ``AggregateGateRedControlTest``
executes the ``line_status`` and ``dpae`` modules of ``c2c3efe`` under the same
double and shows the three probes fail there: the empty sheet is accepted, the
confirmation leaves the sheet ``Draft``, and a ``Sales User`` withdraws without a
permission.

Two last gates close the aggregate: ``RefusedDraftOnDeclaredSheetTest`` shows a
draft refused on an already ``Declared`` sheet leaves no declaration and no line
behind — the roles and the ``write`` permission are checked in ``validate``,
before anything is stored, instead of from ``on_update`` where the row was
already written — and ``ConfirmationSavepointTest`` shows the confirmation
cancels **any** exception, from the promotion as well as from ``doc.save()`` or
its projection, and releases its savepoint when it succeeds.
``RefusedSaveRedControlTest`` executes the ``dpae`` module of ``425bd483`` under
the same double and shows the refused draft stayed in the table there, with no
savepoint release at all.

The ``Sent`` cycle closes the aggregate: ``PreDeclaredFieldTest`` covers the
technical ``pre_declared_status`` field and its idempotent patch,
``SentRestorationTest`` the status memorised at promotion and restored at
withdrawal, ``LineChangeInvalidationTest`` the invalidation a business change
forces — and the nothing an unchanged re-save forces — and
``DeclaredLineEditRefusedTest`` / ``DirectDetailHookTest`` the refusal of a line
a ``Déclaré`` declaration already covers, through the sheet hook as well as
through the ``Timesheet Detail`` doc_events. ``DirectDetailSettlementTest`` then
plays the whole cycle with no savepoint of its own: the transaction must date
from before the row is written, so a refused settlement restores the row *and*
the sheet, on an insert, an update and a deletion alike. ``SentCycleRedControlTest``
executes the ``line_status`` and ``dpae`` modules of ``dd535db`` under the same
double and shows none of it existed there: no field, no memo, a withdrawal
answering ``Draft`` over a sheet that was ``Sent``, and a business change accepted
on a sheet claiming ``Sent``. ``DirectTransactionRedControlTest`` reads the same
way at ``a2a7786``: no ``on_update`` on the row, and a savepoint taken once the
row was stored, which left the refused insert in the table.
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
LINE_STATUS_PATH = os.path.join(REPO_ROOT, "hrms", "hr", "doctype", "dpae", "line_status.py")
PATCH_PATH = os.path.join(
	REPO_ROOT, "hrms", "patches", "v16_0", "add_status_to_timesheet_detail.py"
)
PRE_DECLARED_PATCH_PATH = os.path.join(
	REPO_ROOT, "hrms", "patches", "v16_0", "add_pre_declared_status_to_timesheet.py"
)

#: The commit this package builds on: the former ``dpae_status`` model.
BASE_COMMIT = "e94ebb611a0e715c74e1918e21a2c0f76546a0b2"
#: The interrupted commit that already fixed the ``validate`` projection.
INTERRUPTED_COMMIT = "8d93ad679480af56cbad07002862bf152f796f3e"
#: The commit before the declared-content guard: a ``Déclaré`` still moved there.
PRE_INTEGRITY_COMMIT = "00c6154b986c8df6abe3dd03caad5afdcfd07f08"
#: The commit of this package before the aggregate gate: empty sheets passed, the
#: confirmation did not promote, and a withdrawal needed no permission.
PRE_AGGREGATE_COMMIT = "c2c3efe79eeebb737c3080849758681dcb934860"
#: The commit of this package before the pre-persistence gate and the savepoint
#: release: a draft refused on a ``Declared`` sheet stayed in the table.
PRE_SAVEPOINT_COMMIT = "425bd483634b81cb0ff85bc2248a015aac2d9f5b"
#: The commit of this package before the ``Sent`` cycle: no memorised status, no
#: line-change invalidation and no refusal of a declared line edit.
PRE_SENT_COMMIT = "dd535dbed70437129fcc03d05d194cdb99f04123"
#: The commit of this package before the direct hook was fixed: it refused an
#: unchanged re-save of a declared line and rewrote the parent from ``validate``.
PRE_DIRECT_FIX_COMMIT = "7d1539f43a953d6ef393f1fe8c8360b7f77dbc0f"
#: The commit of this package before the direct transaction: it registered no
#: ``on_update`` on the row and opened its savepoint once the row was written.
PRE_TRANSACTION_COMMIT = "a2a778630d56a1bdce5f5080c72ddd1b9d73734f"

#: A second line of ``TIMESHEET``, so a sheet can be partially covered.
SECOND_DETAIL = "dpae-line-0003"
#: A line of ``TIMESHEET`` that no declaration covers.
THIRD_DETAIL = "dpae-line-0004"

#: The options of ``Timesheet.status``, as the contract lists them.
TIMESHEET_STATUSES = [
	"Draft",
	"Sent",
	"Declared",
	"Submitted",
	"Billed",
	"Payslip",
	"Completed",
	"Cancelled",
]

#: The vocabulary of ``DPAE.status``, which never reaches a line.
DECLARATION_STATUSES = ["Brouillon", "Validé", "Test", "Déclaré"]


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
		return self.line(detail).get("status")

	def sheet(self, name=harness.TIMESHEET):
		return self.store.tables["Timesheet"][name]

	def parent_status(self, status, name=harness.TIMESHEET):
		"""Set the status of a sheet, as its own save would leave it."""

		self.sheet(name)["status"] = status
		return status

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

	def validated(self, **overrides):
		"""A complete declaration stored as ``Validé``, as HR's own save leaves it."""

		doc = self.complete(**overrides)
		doc.status = "Validé"
		doc.save()
		return doc

	def confirmed(self, detail=harness.DETAIL):
		"""A genuinely confirmed declaration — the only path to ``Déclaré``."""

		doc = self.validated()
		self.controller.confirm_declaration(doc, self.controller.DECLARATION_CONFIRMATION)
		self.assertEqual(self.stored_line_status(detail), "Declared")
		return doc

	def declare(self, detail=harness.DETAIL):
		"""A declaration on ``detail`` whose status a deposit would have written.

		No endpoint of this package produces ``Déclaré`` outside
		:func:`confirm_declaration`, so this writes the column directly when a
		test needs the state without walking the whole HR parcours.
		"""

		doc = self.controller.create_from_timesheet_detail(detail)
		doc.status = "Déclaré"
		self.store.tables[harness.DPAE_DOCTYPE][doc.name]["status"] = "Déclaré"
		# What a real confirmation leaves behind: the status, and the line it
		# projects on. Declaring the column alone would describe a half-state no
		# server path produces.
		self.line_status.sync_detail_status(detail, "Déclaré")
		return doc

	def delete_declaration(self, doc):
		"""Run the deletion hook while the row is still in the table, as Frappe does."""

		self.store.doctype_classes[harness.DPAE_DOCTYPE].on_trash(doc)
		del self.store.tables[harness.DPAE_DOCTYPE][doc.name]

	def refuse_timesheet_write(self):
		"""Make ``frappe.has_permission`` refuse the write on a ``Timesheet``.

		The double grants it to every HR role, so the document-level gate of the
		aggregate transitions cannot be observed without denying that one
		permission explicitly.
		"""

		frappe = sys.modules["frappe"]
		original = frappe.has_permission

		def refusing(doctype, ptype="read", doc=None, throw=False, **kwargs):
			if doctype == "Timesheet" and ptype == "write":
				raise harness.PermissionError(f"no {ptype} permission on {doctype}")
			return original(doctype, ptype, doc=doc, throw=throw, **kwargs)

		frappe.has_permission = refusing
		self.addCleanup(setattr, frappe, "has_permission", original)

	def use_controller(self, controller_class):
		"""Run ``controller_class`` in place of the shipped ``DPAE`` for one test."""

		original = self.store.doctype_classes[harness.DPAE_DOCTYPE]
		self.store.doctype_classes[harness.DPAE_DOCTYPE] = controller_class
		self.addCleanup(
			self.store.doctype_classes.__setitem__, harness.DPAE_DOCTYPE, original
		)


class FieldSchemaTest(LineStatusTestCase):
	"""The custom field says what the contract asks, and nothing more."""

	def test_the_field_is_a_select_of_the_timesheet_statuses(self):
		field = self.line_status.timesheet_detail_field()
		self.assertEqual(field["fieldname"], "status")
		self.assertEqual(field["fieldtype"], "Select")
		self.assertEqual(field["options"].split("\n"), TIMESHEET_STATUSES)

	def test_the_options_are_the_ones_of_the_contract(self):
		# The module carries the list once: a drift from the contract shows up here.
		self.assertEqual(list(self.line_status.TIMESHEET_STATUSES), TIMESHEET_STATUSES)

	def test_the_field_is_server_owned(self):
		field = self.line_status.timesheet_detail_field()
		self.assertEqual(field["read_only"], 1)
		self.assertEqual(field["no_copy"], 1)
		self.assertEqual(field["default"], "Draft")

	def test_the_field_is_listed_next_to_the_sales_order(self):
		field = self.line_status.timesheet_detail_field()
		self.assertEqual(field["in_list_view"], 1)
		self.assertEqual(field["insert_after"], "sales_order")

	def test_the_fieldname_is_the_generic_status(self):
		self.assertEqual(self.line_status.LINE_STATUS_FIELD, "status")

	def test_every_call_returns_a_fresh_definition(self):
		first = self.line_status.timesheet_detail_field()
		first["read_only"] = 0
		self.assertEqual(self.line_status.timesheet_detail_field()["read_only"], 1)

	def test_the_former_dpae_field_is_retired(self):
		"""No active ``dpae_status`` field is installed or referenced any more."""

		for path in (LINE_STATUS_PATH, SETUP_PATH, PATCHES_PATH, PATCH_PATH):
			with self.subTest(path=os.path.basename(path)):
				self.assertNotIn("dpae_status", source_of(path))

	def test_the_hrms_setup_installs_the_field(self):
		source = source_of(SETUP_PATH)
		self.assertIn('"Timesheet Detail": [timesheet_detail_field()]', source)
		self.assertIn("timesheet_detail_field,", source)
		self.assertIn("timesheet_pre_declared_field,", source)
		# ... and the technical field sits in the ``Timesheet`` list itself.
		timesheet_block = source.split('"Timesheet": [', 1)[1].split('"Timesheet Detail"', 1)[0]
		self.assertIn("timesheet_pre_declared_field()", timesheet_block)

	def test_the_patch_is_registered_after_the_model_sync(self):
		patches = source_of(PATCHES_PATH)
		lines = [line.strip() for line in patches.splitlines()]
		self.assertIn("hrms.patches.v16_0.add_status_to_timesheet_detail", lines)
		post_model_sync = patches.split("[post_model_sync]", 1)[1]
		self.assertIn("hrms.patches.v16_0.add_status_to_timesheet_detail", post_model_sync)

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

	def test_the_patch_drops_no_column_and_deletes_no_row(self):
		"""Retiring a field is a code change, not a database deletion."""

		source = source_of(PATCH_PATH)
		lowered = source.lower()
		for destructive in ("drop column", "drop_column", "delete_doc", "truncate", "db.delete"):
			with self.subTest(statement=destructive):
				self.assertNotIn(destructive, lowered)


class InstallationTest(LineStatusTestCase):
	"""The installation goes through Frappe and is idempotent."""

	def test_the_field_is_created_once(self):
		self.line_status.install_custom_field()
		self.assertEqual(list(self.store.custom_fields), [("Timesheet Detail", "status")])

	def test_a_second_installation_adds_nothing(self):
		self.line_status.install_custom_field()
		first = dict(self.store.custom_fields[("Timesheet Detail", "status")])
		self.line_status.install_custom_field()
		second = self.store.custom_fields[("Timesheet Detail", "status")]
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
	"""One line, one status, derived from its sheet and its declaration."""

	def test_a_line_without_declaration_reads_its_sheet(self):
		self.assertEqual(self.line_status.line_status(harness.DETAIL), "Draft")

	def test_a_draft_declaration_keeps_the_line_on_its_sheet(self):
		self.controller.create_from_timesheet_detail(harness.DETAIL)
		# ``Brouillon`` belongs to the declaration: the line says ``Draft``.
		self.assertEqual(self.stored_line_status(), "Draft")

	def test_a_validated_declaration_keeps_the_line_on_its_sheet(self):
		self.validated()
		self.assertEqual(self.stored_line_status(), "Draft")

	def test_a_test_declaration_keeps_the_line_on_its_sheet(self):
		doc = self.complete()
		doc.status = "Test"
		doc.save()
		self.assertEqual(self.stored_line_status(), "Draft")

	def test_only_the_server_confirmation_declares_the_line(self):
		doc = self.validated()
		self.assertEqual(self.stored_line_status(), "Draft")
		self.controller.confirm_declaration(doc, self.controller.DECLARATION_CONFIRMATION)
		self.assertEqual(self.stored_line_status(), "Declared")

	def test_a_plain_save_cannot_declare_the_line(self):
		doc = self.complete()
		doc.status = "Déclaré"
		with self.assertRaises(harness.ValidationError):
			doc.save()
		self.assertEqual(self.stored_line_status(), "Draft")

	def test_a_test_flow_does_not_declare_the_line(self):
		doc = self.validated()
		self.controller.generate_test_xml(doc.name)
		self.assertEqual(self.stored_line_status(), "Draft")

	def test_every_parent_status_is_mirrored(self):
		self.validated()
		for status in TIMESHEET_STATUSES:
			if status == "Declared":
				continue
			with self.subTest(status=status):
				self.parent_status(status)
				self.line_status.sync_detail_status(harness.DETAIL)
				self.assertEqual(self.stored_line_status(), status)

	def test_a_parent_declared_is_never_inherited_without_proof(self):
		"""``Declared`` aggregates proven declarations: a line cannot inherit it."""

		self.parent_status("Declared")
		self.line_status.sync_detail_status(harness.DETAIL)
		self.assertEqual(self.stored_line_status(), "Draft")
		self.assertEqual(
			self.line_status.expected_line_status("Brouillon", "Declared"), "Draft"
		)

	def test_an_unknown_declaration_status_never_declares(self):
		doc = self.validated()
		self.store.tables[harness.DPAE_DOCTYPE][doc.name]["status"] = "Déposé"
		self.line_status.sync_detail_status(harness.DETAIL)
		self.assertEqual(self.stored_line_status(), "Draft")

	def test_no_declaration_status_is_copied_onto_the_line(self):
		"""``Brouillon``, ``Validé`` and ``Test`` stay in ``DPAE.status``."""

		doc = self.complete()
		for status in DECLARATION_STATUSES:
			if status == "Déclaré":
				continue
			with self.subTest(status=status):
				doc.status = status
				doc.save()
				self.assertNotIn(self.stored_line_status(), DECLARATION_STATUSES)
				self.assertEqual(self.stored_line_status(), "Draft")

	def test_the_declaration_touches_its_own_line_only(self):
		self.add_line()
		self.controller.create_from_timesheet_detail(harness.DETAIL)
		self.assertEqual(self.stored_line_status(harness.DETAIL), "Draft")
		self.assertIsNone(self.stored_line_status(SECOND_DETAIL))

	def test_the_sync_never_promotes_the_parent_timesheet(self):
		self.controller.create_from_timesheet_detail(harness.DETAIL)
		self.assertEqual(self.sheet()["status"], "Draft")

	def test_a_removed_declaration_puts_the_line_back_on_its_sheet(self):
		doc = self.declare()
		self.assertEqual(self.stored_line_status(), "Declared")
		self.parent_status("Submitted")
		self.delete_declaration(doc)
		self.assertEqual(self.stored_line_status(), "Submitted")

	def test_a_moved_declaration_resets_the_line_it_leaves(self):
		"""A line nobody declares any more must not keep claiming a status."""

		self.add_line()
		self.store.tables["Timesheet Detail"][SECOND_DETAIL]["sales_order"] = harness.SALES_ORDER
		doc = self.validated()
		self.assertEqual(self.stored_line_status(), "Draft")

		doc.timesheet_detail = SECOND_DETAIL
		doc.save()

		self.assertEqual(self.stored_line_status(), "Draft")
		self.assertEqual(self.stored_line_status(SECOND_DETAIL), "Draft")

		self.controller.confirm_declaration(doc, self.controller.DECLARATION_CONFIRMATION)
		self.assertEqual(self.stored_line_status(SECOND_DETAIL), "Declared")
		self.assertEqual(self.stored_line_status(), "Draft")

	def test_the_projection_writes_the_line_not_the_sheet(self):
		"""A declaration save projects on its line and never rewrites the sheet."""

		doc = self.validated()
		before = dict(self.sheet())
		doc.save()
		self.assertEqual(self.sheet(), before)
		self.assertEqual(self.stored_line_status(), "Draft")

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


class ClientCannotForceTest(LineStatusTestCase):
	"""The value is derived, so a payload cannot author it."""

	def reconcile(self, rows, status=None):
		doc = harness._dict(time_logs=rows, status=status)
		self.line_status.reconcile_timesheet_detail_statuses(doc)
		return rows

	def test_the_hook_is_registered_on_the_timesheet(self):
		source = source_of(HOOKS_PATH)
		self.assertIn(
			'"hrms.hr.doctype.dpae.line_status.reconcile_timesheet_detail_statuses"',
			source,
		)
		self.assertIn('"Timesheet": {', source)

	def test_a_forced_declared_is_rewritten_from_the_sheet(self):
		self.controller.create_from_timesheet_detail(harness.DETAIL)
		row = harness._dict(name=harness.DETAIL, status="Declared")
		self.reconcile([row], status="Draft")
		self.assertEqual(row.status, "Draft")

	def test_a_line_without_name_reads_the_sheet(self):
		row = harness._dict(name=None, status="Declared")
		self.reconcile([row], status="Sent")
		self.assertEqual(row.status, "Sent")

	def test_the_hook_tolerates_the_event_name_frappe_passes(self):
		rows = [harness._dict(name=harness.DETAIL, status="Declared")]
		self.line_status.reconcile_timesheet_detail_statuses(
			harness._dict(time_logs=rows, status="Draft"), "validate"
		)
		self.assertEqual(rows[0].status, "Draft")

	def test_reconciling_writes_nothing_in_the_database(self):
		before = dict(self.line())
		self.reconcile([harness._dict(name=harness.DETAIL, status="Declared")], status="Draft")
		self.assertEqual(self.line(), before)

	def test_a_payload_cannot_claim_the_parent_declared(self):
		"""A ``Declared`` sheet needs a ``Déclaré`` declaration on every line."""

		self.controller.create_from_timesheet_detail(harness.DETAIL)
		rows = [harness._dict(name=harness.DETAIL, status="Declared")]
		with self.assertRaises(harness.ValidationError) as raised:
			self.reconcile(rows, status="Declared")
		self.assertIn("Declared", str(raised.exception))
		self.assertEqual(rows[0].status, "Declared")

	def test_a_forced_line_status_cannot_declare_the_timesheet(self):
		self.controller.create_from_timesheet_detail(harness.DETAIL)
		self.line()["status"] = "Declared"
		self.assertEqual(
			self.controller.sync_timesheet_declared_status(harness.TIMESHEET), "Draft"
		)
		self.assertEqual(self.sheet()["status"], "Draft")

	def test_a_partial_sheet_stays_undeclared_whatever_the_lines_say(self):
		self.add_line()
		self.controller.create_from_timesheet_detail(harness.DETAIL)
		self.line(harness.DETAIL)["status"] = "Declared"
		self.line(SECOND_DETAIL)["status"] = "Declared"
		self.assertEqual(
			self.controller.sync_timesheet_declared_status(harness.TIMESHEET), "Draft"
		)
		self.assertEqual(self.sheet()["status"], "Draft")

	def test_two_declarations_of_one_sheet_keep_their_own_line(self):
		"""Differing declarations never rewrite each other's line."""

		self.add_line()
		self.store.tables["Timesheet Detail"][SECOND_DETAIL]["sales_order"] = harness.SALES_ORDER
		self.declare(harness.DETAIL)
		second = self.store.new_doc(
			harness.DPAE_DOCTYPE,
			timesheet_detail=SECOND_DETAIL,
			timesheet=harness.TIMESHEET,
			employee=harness.EMPLOYEE,
			employee_name=harness.EMPLOYEE_NAME,
			company=harness.COMPANY,
			sales_order=harness.SALES_ORDER,
			etablissement=harness.ETABLISSEMENT,
			status="Validé",
			declared_on=harness.DECLARED_ON,
			**harness.COMPLETE_DECLARATION,
		)
		second.insert()

		self.assertEqual(self.stored_line_status(harness.DETAIL), "Declared")
		self.assertEqual(self.stored_line_status(SECOND_DETAIL), "Draft")
		self.assertEqual(
			self.controller.sync_timesheet_declared_status(harness.TIMESHEET), "Draft"
		)
		self.assertEqual(self.stored_line_status(harness.DETAIL), "Declared")
		self.assertEqual(self.stored_line_status(SECOND_DETAIL), "Draft")

	def test_the_native_docstatus_is_not_used_as_a_status(self):
		"""The line status is derived from the sheet's status, never from a docstatus.

		The parent's ``docstatus`` may guard a write — a cancelled sheet is left
		alone — but the value projected on a line never reads one.
		"""

		self.confirmed()
		self.assertNotIn("docstatus", self.line())

		tree = ast.parse(source_of(LINE_STATUS_PATH))
		functions = {
			node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)
		}
		for name in (
			"expected_line_status",
			"line_status",
			"sync_detail_status",
			"reset_detail_status",
			"reconcile_timesheet_detail_statuses",
			"backfill_detail_statuses",
		):
			with self.subTest(function=name):
				identifiers = {
					node.id for node in ast.walk(functions[name]) if isinstance(node, ast.Name)
				}
				attributes = {
					node.attr
					for node in ast.walk(functions[name])
					if isinstance(node, ast.Attribute)
				}
				self.assertNotIn("docstatus", identifiers | attributes)

	def test_a_fully_proven_sheet_may_be_declared(self):
		self.confirmed()
		row = harness._dict(name=harness.DETAIL, status="Submitted")
		self.reconcile([row], status="Declared")
		self.assertEqual(row.status, "Declared")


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
		self.assertEqual(self.line_status.line_status(harness.DETAIL), "Draft")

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
		self.assertEqual(self.stored_line_status(), "Draft")

		doc = self.draft(timesheet_detail=SECOND_DETAIL)
		with self.assertRaises(harness.MandatoryError):
			doc.insert()

		self.assertEqual(self.stored_line_status(), "Draft")
		self.assertIsNone(self.stored_line_status(SECOND_DETAIL))
		self.assertIsNone(self.stored_line_status(THIRD_DETAIL))

	def test_a_refused_update_keeps_the_stored_status(self):
		doc = self.validated()
		self.assertEqual(self.stored_line_status(), "Draft")

		# The same update, refused by the mandatory check after ``validate``.
		doc.employee = None
		with self.assertRaises(harness.MandatoryError):
			doc.save()

		self.assertEqual(self.stored_line_status(), "Draft")
		self.assertEqual(
			self.store.db.get_value(harness.DPAE_DOCTYPE, doc.name, "employee"), harness.EMPLOYEE
		)

	def test_a_refused_link_change_keeps_both_lines(self):
		"""A move to a line of another sheet is refused: neither line moves."""

		doc = self.validated()
		doc.timesheet_detail = harness.OTHER_DETAIL
		with self.assertRaises(harness.ValidationError):
			doc.save()

		self.assertEqual(self.stored_line_status(), "Draft")
		self.assertIsNone(self.stored_line_status(harness.OTHER_DETAIL))
		self.assertEqual(
			self.store.db.get_value(harness.DPAE_DOCTYPE, doc.name, "timesheet_detail"),
			harness.DETAIL,
		)

	def test_a_refused_link_change_does_not_reset_the_line_it_would_leave(self):
		"""The previous link is consumed on a stored move, never before it."""

		self.add_line()
		self.store.tables["Timesheet Detail"][SECOND_DETAIL]["sales_order"] = harness.SALES_ORDER
		doc = self.validated()
		doc.save()
		self.assertEqual(self.stored_line_status(), "Draft")

		# Both the line and the sheet move, but the order no longer matches, so
		# the update is refused — and no line is rewritten by the refusal.
		before = dict(self.line())
		doc.timesheet_detail = harness.OTHER_DETAIL
		doc.timesheet = harness.OTHER_TIMESHEET
		with self.assertRaises(harness.ValidationError):
			doc.save()

		self.assertEqual(self.line(), before)
		self.assertIsNone(self.stored_line_status(harness.OTHER_DETAIL))

	def test_a_refused_status_is_written_nowhere(self):
		doc = self.validated()
		doc.status = "Déposé"
		with self.assertRaises(harness.ValidationError):
			doc.save()

		self.assertEqual(self.stored_line_status(), "Draft")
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
			"withdraw_timesheet_status",
			"take_previous_link",
			"reset_detail_status",
			"sync_detail_status",
		}
		self.assertEqual(calls("validate") & writers, set())
		self.assertIn("project_line_status", calls("on_update"))
		self.assertIn("on_update", methods)


class WithdrawalTest(LineStatusTestCase):
	"""A ``Declared`` sheet never outlives the declarations that prove it."""

	def declared_sheet(self):
		"""One line, one confirmed declaration, and the sheet promoted."""

		self.confirmed()
		self.assertEqual(
			self.controller.sync_timesheet_declared_status(harness.TIMESHEET), "Declared"
		)
		self.assertEqual(self.sheet()["status"], "Declared")
		return self.store.get_doc(
			harness.DPAE_DOCTYPE, next(iter(self.store.tables[harness.DPAE_DOCTYPE]))
		)

	def test_deleting_the_declaration_withdraws_the_aggregate(self):
		doc = self.declared_sheet()
		self.delete_declaration(doc)
		self.assertEqual(self.sheet()["status"], "Draft")
		self.assertEqual(self.stored_line_status(), "Draft")

	def test_deleting_one_of_two_declarations_withdraws_the_aggregate(self):
		self.add_line()
		self.declare(harness.DETAIL)
		second = self.declare(SECOND_DETAIL)
		self.assertEqual(
			self.controller.sync_timesheet_declared_status(harness.TIMESHEET), "Declared"
		)
		self.delete_declaration(second)
		self.assertEqual(self.sheet()["status"], "Draft")
		self.assertEqual(self.stored_line_status(harness.DETAIL), "Declared")
		self.assertEqual(self.stored_line_status(SECOND_DETAIL), "Draft")

	def test_a_link_change_withdraws_the_aggregate(self):
		"""A ``Déclaré`` never moves, so the aggregate path is exercised alone.

		The freeze refuses the link change itself (``DeclaredIntegrityTest``); this
		is the entry point that change would take, and it must withdraw the sheet
		the declarations no longer cover.
		"""

		self.declared_sheet()
		self.assertEqual(
			self.controller.withdraw_timesheet_declared_status(
				harness.TIMESHEET, undeclared_details=(harness.DETAIL,)
			),
			"Draft",
		)
		self.assertEqual(self.sheet()["status"], "Draft")

	def test_the_line_of_a_withdrawn_sheet_is_recomputed(self):
		doc = self.declared_sheet()
		self.delete_declaration(doc)
		self.assertEqual(self.line_status.line_status(harness.DETAIL), "Draft")

	def test_a_billed_sheet_is_never_withdrawn(self):
		doc = self.declared_sheet()
		self.parent_status("Billed")
		self.delete_declaration(doc)
		self.assertEqual(self.sheet()["status"], "Billed")

	def test_a_completed_sheet_is_never_withdrawn(self):
		doc = self.declared_sheet()
		self.parent_status("Completed")
		self.delete_declaration(doc)
		self.assertEqual(self.sheet()["status"], "Completed")

	def test_a_cancelled_document_is_never_withdrawn(self):
		doc = self.declared_sheet()
		self.sheet()["docstatus"] = 2
		self.delete_declaration(doc)
		self.assertEqual(self.sheet()["status"], "Declared")

	def test_a_sheet_that_is_not_declared_is_not_touched(self):
		self.declare()
		self.assertEqual(
			self.controller.withdraw_timesheet_declared_status(harness.TIMESHEET), "Draft"
		)
		self.assertEqual(self.sheet()["status"], "Draft")

	def test_the_withdrawal_exposes_no_endpoint(self):
		self.assertFalse(
			getattr(CONTROLLER.withdraw_timesheet_declared_status, "whitelisted", False)
		)

	def test_a_withdrawal_grants_no_status(self):
		"""Withdrawing can only ever take ``Declared`` back, never write it."""

		self.declare()
		for status in TIMESHEET_STATUSES:
			if status == "Declared":
				continue
			with self.subTest(status=status):
				self.parent_status(status)
				result = self.controller.withdraw_timesheet_declared_status(harness.TIMESHEET)
				self.assertEqual(result, status)
				self.assertEqual(self.sheet()["status"], status)

	def test_a_sales_user_cannot_withdraw(self):
		"""Withdrawing moves a ``Timesheet``: a sales role has no business there."""

		self.declared_sheet()
		self.store.session_roles = {"Sales User"}
		with self.assertRaises(harness.PermissionError):
			self.controller.withdraw_timesheet_declared_status(
				harness.TIMESHEET, undeclared_details=(harness.DETAIL,)
			)
		self.assertEqual(self.sheet()["status"], "Declared")
		self.assertEqual(self.stored_line_status(), "Declared")

	def test_an_accounts_user_cannot_withdraw(self):
		self.declared_sheet()
		self.store.session_roles = {"Accounts User"}
		with self.assertRaises(harness.PermissionError):
			self.controller.withdraw_timesheet_declared_status(
				harness.TIMESHEET, undeclared_details=(harness.DETAIL,)
			)
		self.assertEqual(self.sheet()["status"], "Declared")

	def test_the_write_permission_is_checked_before_the_withdrawal(self):
		self.declared_sheet()
		self.refuse_timesheet_write()
		with self.assertRaises(harness.PermissionError):
			self.controller.withdraw_timesheet_declared_status(
				harness.TIMESHEET, undeclared_details=(harness.DETAIL,)
			)
		self.assertEqual(self.sheet()["status"], "Declared")
		self.assertEqual(self.stored_line_status(), "Declared")

	def test_an_hr_user_may_withdraw(self):
		self.declared_sheet()
		self.store.session_roles = {"HR User"}
		self.assertEqual(
			self.controller.withdraw_timesheet_declared_status(
				harness.TIMESHEET, undeclared_details=(harness.DETAIL,)
			),
			"Draft",
		)
		self.assertEqual(self.sheet()["status"], "Draft")

	def test_a_system_manager_may_withdraw(self):
		self.declared_sheet()
		self.store.session_roles = {"System Manager"}
		self.assertEqual(
			self.controller.withdraw_timesheet_declared_status(
				harness.TIMESHEET, undeclared_details=(harness.DETAIL,)
			),
			"Draft",
		)
		self.assertEqual(self.sheet()["status"], "Draft")


class EmptySheetTest(LineStatusTestCase):
	"""An empty sheet is not covered: no line, no proof, no ``Declared``."""

	def empty_sheet(self, name=harness.TIMESHEET):
		"""Drop every line of ``name``: the sheet proves nothing any more."""

		for detail, row in list(self.store.tables["Timesheet Detail"].items()):
			if row.get("parent") == name:
				del self.store.tables["Timesheet Detail"][detail]
		return name

	def test_a_declared_empty_sheet_is_refused_at_validation(self):
		with self.assertRaises(harness.ValidationError) as raised:
			self.line_status.reconcile_timesheet_detail_statuses(
				harness._dict(time_logs=[], status="Declared")
			)
		self.assertIn("ligne", str(raised.exception))

	def test_an_empty_sheet_is_never_promoted(self):
		self.empty_sheet()
		self.assertEqual(
			self.controller.sync_timesheet_declared_status(harness.TIMESHEET), "Draft"
		)
		self.assertEqual(self.sheet()["status"], "Draft")

	def test_an_empty_declared_sheet_is_withdrawn(self):
		"""The aggregate it kept cannot be justified any more: it is taken back."""

		self.empty_sheet()
		self.parent_status("Declared")
		self.assertEqual(
			self.controller.withdraw_timesheet_declared_status(harness.TIMESHEET), "Draft"
		)
		self.assertEqual(self.sheet()["status"], "Draft")

	def test_the_withdrawal_of_an_empty_sheet_touches_no_other_sheet(self):
		self.empty_sheet()
		self.parent_status("Declared")
		self.controller.withdraw_timesheet_declared_status(harness.TIMESHEET)
		self.assertEqual(sorted(self.store.tables["Timesheet Detail"]), [harness.OTHER_DETAIL])
		self.assertEqual(
			self.store.tables["Timesheet"][harness.OTHER_TIMESHEET]["status"], "Draft"
		)

	def test_a_line_makes_the_sheet_coverable_again(self):
		"""The rule is about the lines, not about a flag: one proven line is enough."""

		self.empty_sheet()
		self.assertEqual(
			self.controller.sync_timesheet_declared_status(harness.TIMESHEET), "Draft"
		)
		self.add_line()
		self.assertEqual(
			self.controller.sync_timesheet_declared_status(harness.TIMESHEET), "Draft"
		)
		self.declare(SECOND_DETAIL)
		self.assertEqual(
			self.controller.sync_timesheet_declared_status(harness.TIMESHEET), "Declared"
		)


class PromotionPermissionTest(LineStatusTestCase):
	"""Promoting moves the same ``Timesheet``: the reach of the roles is exact."""

	def proven_sheet(self):
		"""A sheet whose only line carries a ``Déclaré`` declaration, not promoted."""

		self.declare()
		self.assertEqual(self.sheet()["status"], "Draft")
		return harness.TIMESHEET

	def test_an_hr_user_may_promote(self):
		self.proven_sheet()
		self.store.session_roles = {"HR User"}
		self.assertEqual(
			self.controller.sync_timesheet_declared_status(harness.TIMESHEET), "Declared"
		)
		self.assertEqual(self.sheet()["status"], "Declared")

	def test_a_system_manager_may_promote(self):
		self.proven_sheet()
		self.store.session_roles = {"System Manager"}
		self.assertEqual(
			self.controller.sync_timesheet_declared_status(harness.TIMESHEET), "Declared"
		)
		self.assertEqual(self.sheet()["status"], "Declared")

	def test_an_accounts_user_cannot_promote(self):
		self.proven_sheet()
		self.store.session_roles = {"Accounts User"}
		with self.assertRaises(harness.PermissionError):
			self.controller.sync_timesheet_declared_status(harness.TIMESHEET)
		self.assertEqual(self.sheet()["status"], "Draft")

	def test_an_employee_cannot_promote(self):
		self.proven_sheet()
		self.store.session_roles = {"Employee"}
		with self.assertRaises(harness.PermissionError):
			self.controller.sync_timesheet_declared_status(harness.TIMESHEET)
		self.assertEqual(self.sheet()["status"], "Draft")

	def test_the_aggregate_roles_cover_both_transitions(self):
		"""One tuple gates promotion, withdrawal and invalidation: no drift."""

		self.assertIn(
			'AGGREGATE_ROLES = ("HR User", "HR Manager", "System Manager")',
			source_of(LINE_STATUS_PATH),
		)
		self.assertIn("AGGREGATE_ROLES", source_of(CONTROLLER_PATH))
		self.assertIs(self.controller.AGGREGATE_ROLES, self.line_status.AGGREGATE_ROLES)
		self.assertEqual(
			self.controller.AGGREGATE_ROLES, ("HR User", "HR Manager", "System Manager")
		)


class AutomaticPromotionTest(LineStatusTestCase):
	"""A confirmation carries the aggregate in the same server workflow."""

	def test_a_single_line_confirmation_declares_its_sheet(self):
		"""The probe: ``Déclaré`` on the DPAE, ``Declared`` on the line and the sheet."""

		doc = self.complete()
		self.assertEqual(self.sheet()["status"], "Draft")
		doc.status = "Validé"
		doc.save()
		self.assertEqual(self.stored_line_status(), "Draft")

		self.controller.confirm_declaration(doc, self.controller.DECLARATION_CONFIRMATION)

		self.assertEqual(self.stored_line_status(), "Declared")
		self.assertEqual(self.sheet()["status"], "Declared")

	def test_a_partial_sheet_stays_draft_after_a_confirmation(self):
		self.add_line()
		self.confirmed()
		self.assertEqual(self.sheet()["status"], "Draft")

	def test_a_billed_sheet_is_not_promoted_by_a_confirmation(self):
		doc = self.complete()
		doc.status = "Validé"
		doc.save()
		self.parent_status("Billed")
		self.controller.confirm_declaration(doc, self.controller.DECLARATION_CONFIRMATION)
		self.assertEqual(self.sheet()["status"], "Billed")

	def test_a_refused_promotion_rolls_the_confirmation_back(self):
		"""Atomicity: no ``Déclaré`` declaration without the ``Declared`` sheet."""

		doc = self.validated()
		self.refuse_timesheet_write()
		with self.assertRaises(harness.PermissionError):
			self.controller.confirm_declaration(doc, self.controller.DECLARATION_CONFIRMATION)
		self.assertEqual(self.store.tables[harness.DPAE_DOCTYPE][doc.name]["status"], "Validé")
		self.assertEqual(self.stored_line_status(), "Draft")
		self.assertEqual(self.sheet()["status"], "Draft")

	def test_the_rollback_leaves_no_confirmed_declaration_at_all(self):
		doc = self.validated()
		self.refuse_timesheet_write()
		with self.assertRaises(harness.PermissionError):
			self.controller.confirm_declaration(doc, self.controller.DECLARATION_CONFIRMATION)
		statuses = [
			row.get("status") for row in self.store.tables[harness.DPAE_DOCTYPE].values()
		]
		self.assertEqual(statuses, ["Validé"])

	def test_a_confirmation_after_the_refusal_still_promotes(self):
		"""The rollback leaves the declaration usable: nothing was half-stored."""

		doc = self.validated()
		self.refuse_timesheet_write()
		with self.assertRaises(harness.PermissionError):
			self.controller.confirm_declaration(doc, self.controller.DECLARATION_CONFIRMATION)
		# The gate that refused the promotion is gone with the patched call: a
		# second confirmation starts from the intact ``Validé`` row.
		sys.modules["frappe"].has_permission = self.store.has_permission
		reloaded = self.store.get_doc(harness.DPAE_DOCTYPE, doc.name)
		self.assertEqual(reloaded.status, "Validé")
		self.assertEqual(
			self.controller.confirm_declaration(reloaded, self.controller.DECLARATION_CONFIRMATION),
			"Déclaré",
		)
		self.assertEqual(self.sheet()["status"], "Declared")


class DeclaredIntegrityTest(LineStatusTestCase):
	"""A ``Déclaré`` declaration is frozen; only an unchanged re-save passes."""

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
		self.assertEqual(self.stored_line_status(), "Declared")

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
		self.assertEqual(self.stored_line_status(), "Declared")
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
				self.assertEqual(self.stored_line_status(), "Declared")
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
				self.assertEqual(self.stored_line_status(), "Declared")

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
		doc = self.validated()
		doc.timesheet_detail = target
		doc.save()
		self.assertEqual(self.stored_line_status(), "Draft")
		self.assertEqual(self.stored_line_status(target), "Draft")

	def test_a_draft_can_still_be_edited(self):
		doc = self.complete()
		doc.contract_type = "1"
		doc.start_time = "08:30"
		doc.save()
		self.assertEqual(self.stored_line_status(), "Draft")


class BackfillTest(LineStatusTestCase):
	"""Existing lines are initialised from their sheet and declaration, twice safely."""

	def seeded_line(self, detail, declaration_status):
		"""A pre-existing line, with its declaration and a wrong stored value."""

		self.add_line(detail)
		doc = self.store.new_doc(
			harness.DPAE_DOCTYPE,
			timesheet_detail=detail,
			timesheet=harness.TIMESHEET,
			employee=harness.EMPLOYEE,
			company=harness.COMPANY,
			status="Brouillon",
			declared_on=harness.DECLARED_ON,
			etablissement=harness.ETABLISSEMENT,
			**harness.COMPLETE_DECLARATION,
		)
		doc.insert()
		# The column as the confirmation workflow leaves it: a save cannot write it.
		self.store.tables[harness.DPAE_DOCTYPE][doc.name]["status"] = declaration_status
		self.line(detail)["status"] = "Completed"
		return doc

	def test_every_status_is_rebuilt_from_its_sheet_and_declaration(self):
		harness.reset()
		self.parent_status("Submitted")
		self.seeded_line(harness.DETAIL, "Validé")
		self.seeded_line(SECOND_DETAIL, "Déclaré")
		# ``OTHER_DETAIL`` belongs to the other sheet, also initialised.
		written = self.line_status.backfill_detail_statuses()
		self.assertEqual(written, 3)
		self.assertEqual(self.stored_line_status(harness.DETAIL), "Submitted")
		self.assertEqual(self.stored_line_status(SECOND_DETAIL), "Declared")
		self.assertEqual(self.stored_line_status(harness.OTHER_DETAIL), "Draft")

	def test_a_line_without_declaration_reads_its_sheet(self):
		self.add_line()
		self.parent_status("Sent")
		self.line(SECOND_DETAIL)["status"] = "Declared"
		self.assertEqual(self.line_status.backfill_detail_statuses(), 3)
		self.assertEqual(self.stored_line_status(SECOND_DETAIL), "Sent")

	def test_the_backfill_is_idempotent(self):
		self.seeded_line(harness.DETAIL, "Validé")
		self.assertEqual(self.line_status.backfill_detail_statuses(), 2)
		self.assertEqual(self.line_status.backfill_detail_statuses(), 0)
		self.assertEqual(self.stored_line_status(), "Draft")

	def test_an_unknown_declaration_status_is_never_claimed(self):
		self.seeded_line(harness.DETAIL, "Validé")
		dpae_name = next(iter(self.store.tables[harness.DPAE_DOCTYPE]))
		self.store.tables[harness.DPAE_DOCTYPE][dpae_name]["status"] = "Déposé"
		self.line_status.backfill_detail_statuses()
		self.assertEqual(self.stored_line_status(), "Draft")

	def test_a_bare_table_is_initialised_then_left_alone(self):
		# The two seeded lines and the one of the other timesheet.
		self.assertEqual(self.line_status.backfill_detail_statuses(), 2)
		self.assertEqual(self.stored_line_status(), "Draft")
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
		self.assertEqual(line["status"], "Declared")


class GenericStatusRedControlTest(LineStatusTestCase):
	"""The generic status is new: at ``e94ebb6`` the field was ``dpae_status``.

	The ``line_status`` module of the base commit is executed here, from the
	commit itself and under the same double, so this is the pre-change behaviour
	and not a re-reading of the sources: it carries another fieldname, another
	vocabulary, and it really does copy a declaration status onto the line.
	"""

	@classmethod
	def setUpClass(cls):
		result = subprocess.run(
			["git", "-C", REPO_ROOT, "show", f"{BASE_COMMIT}:hrms/hr/doctype/dpae/line_status.py"],
			capture_output=True,
			text=True,
			check=False,
			timeout=60,
		)
		if result.returncode != 0:
			raise unittest.SkipTest(f"cannot read the base line_status: {result.stderr.strip()}")
		cls.base_source = result.stdout
		module = types.ModuleType("line_status_base_under_test")
		module.__file__ = LINE_STATUS_PATH
		exec(compile(cls.base_source, module.__file__, "exec"), module.__dict__)
		cls.base_module = module

	def test_the_base_field_is_not_the_generic_status(self):
		field = self.base_module.timesheet_detail_field()
		self.assertEqual(field["fieldname"], "dpae_status")
		self.assertNotEqual(field["fieldname"], "status")

	def test_the_base_options_are_the_declaration_vocabulary(self):
		field = self.base_module.timesheet_detail_field()
		options = field["options"].split("\n")
		self.assertNotEqual(options, TIMESHEET_STATUSES)
		self.assertEqual(options, ["Non déclaré", *DECLARATION_STATUSES])

	def test_the_base_model_copies_a_declaration_status_onto_the_line(self):
		"""Criterion 3 forbids it: the base model does it for every value."""

		for status in DECLARATION_STATUSES:
			with self.subTest(status=status):
				self.assertEqual(self.base_module.dpae_status_for(status), status)
		self.assertEqual(
			self.line_status.expected_line_status("Déclaré", "Draft"), "Declared"
		)
		self.assertEqual(self.line_status.expected_line_status("Brouillon", "Draft"), "Draft")

	def test_the_base_projection_writes_another_column(self):
		"""Run the base writer under the double: the new field stays untouched."""

		self.base_module.sync_detail_status(harness.DETAIL, "Brouillon")
		self.assertEqual(self.line().get("dpae_status"), "Brouillon")
		self.assertIsNone(self.line().get("status"))

	def test_the_base_module_has_no_parent_rule(self):
		for name in ("expected_line_status", "uncovered_lines"):
			self.assertFalse(
				hasattr(self.base_module, name), f"the base module cannot carry {name}"
			)
		self.assertTrue(hasattr(self.line_status, "expected_line_status"))
		self.assertTrue(hasattr(self.line_status, "uncovered_lines"))

	def test_the_base_controller_cannot_withdraw_the_aggregate(self):
		result = subprocess.run(
			["git", "-C", REPO_ROOT, "show", f"{BASE_COMMIT}:hrms/hr/doctype/dpae/dpae.py"],
			capture_output=True,
			text=True,
			check=False,
			timeout=60,
		)
		self.assertEqual(result.returncode, 0, result.stderr)
		self.assertNotIn("withdraw_timesheet_declared_status", result.stdout)
		self.assertIn("withdraw_timesheet_declared_status", source_of(CONTROLLER_PATH))


class PersistenceGateRedControlTest(LineStatusTestCase):
	"""The gate is new: at ``8d93ad6`` the projection ran inside ``validate``.

	The interrupted commit published the line status before the declaration was
	stored, so an insert refused for a missing mandatory field still wrote on the
	line of a declaration that never existed. The controller of that commit is
	executed here, from the commit itself and under the same double.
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

	def test_the_interrupted_controller_writes_on_a_refused_insert(self):
		module = self.load_interrupted_controller()
		self.use_interrupted_controller(module)

		self.refused_insert()

		# No declaration was stored — and the line still says a draft exists.
		self.assertEqual(self.store.tables[harness.DPAE_DOCTYPE], {})
		self.assertIsNotNone(self.stored_line_status())

	def test_the_corrected_controller_leaves_that_line_untouched(self):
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
		self.assertIsNotNone(self.stored_line_status())


class DeclaredIntegrityRedControlTest(LineStatusTestCase):
	"""The frozen ``Déclaré`` is new: at ``00c6154`` both transitions landed.

	The architect probes found a confirmed declaration could be pointed at
	another line — projecting ``Declared`` on a line the service never received —
	and could be stepped back to ``Validé``. The controller of that commit is
	executed here, from the commit itself and under the same double.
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

	def move_target(self):
		self.add_line()
		self.store.tables["Timesheet Detail"][SECOND_DETAIL]["sales_order"] = harness.SALES_ORDER
		return SECOND_DETAIL

	def test_the_pre_integrity_source_has_no_guard(self):
		source = self.pre_integrity_source("hrms/hr/doctype/dpae/dpae.py")
		self.assertNotIn("validate_declared_content", source)
		self.assertNotIn("DECLARED_FIELDS", source)
		self.assertIn("validate_declared_content", source_of(CONTROLLER_PATH))

	def test_the_pre_integrity_controller_moves_a_declared_declaration(self):
		target = self.move_target()
		doc = self.confirmed()

		self.use_controller(self.load_pre_integrity_controller().DPAE)
		moved = self.store.get_doc(harness.DPAE_DOCTYPE, doc.name)
		moved.timesheet_detail = target
		moved.save()

		# The declaration left its line and declared the other one.
		self.assertEqual(self.stored_line_status(harness.DETAIL), "Draft")
		self.assertEqual(self.stored_line_status(target), "Declared")

	def test_the_pre_integrity_controller_leaves_the_declared_status(self):
		doc = self.confirmed()

		self.use_controller(self.load_pre_integrity_controller().DPAE)
		downgraded = self.store.get_doc(harness.DPAE_DOCTYPE, doc.name)
		downgraded.status = "Validé"
		downgraded.save()

		self.assertEqual(
			self.store.db.get_value(harness.DPAE_DOCTYPE, doc.name, "status"), "Validé"
		)
		self.assertEqual(self.stored_line_status(), "Draft")

	def test_the_corrected_controller_refuses_that_move(self):
		"""The very same move, through the controller under test."""

		target = self.move_target()
		doc = self.confirmed()
		doc.timesheet_detail = target
		with self.assertRaises(harness.ValidationError):
			doc.save()

		self.assertEqual(self.stored_line_status(harness.DETAIL), "Declared")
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

		self.assertEqual(self.stored_line_status(target), "Declared")


class AggregateGateRedControlTest(LineStatusTestCase):
	"""The aggregate gate is new: at ``c2c3efe`` all three probes failed.

	The architect probes found an empty sheet accepted as ``Declared``, a
	confirmation that left its sheet ``Draft`` while the declaration said
	``Déclaré``, and a withdrawal a ``Sales User`` performed without any
	permission. The two modules of that commit are executed here, from the commit
	itself and under the same double, so this is the shipped behaviour and not a
	re-reading of the sources.
	"""

	@classmethod
	def setUpClass(cls):
		cls.base_line_status = cls.load_module(
			"line_status_pre_aggregate_under_test",
			cls.source_at("hrms/hr/doctype/dpae/line_status.py"),
			LINE_STATUS_PATH,
		)
		cls.base_controller = cls.load_module(
			"dpae_pre_aggregate_under_test",
			cls.source_at("hrms/hr/doctype/dpae/dpae.py"),
			CONTROLLER_PATH,
		)

	@classmethod
	def source_at(cls, path):
		result = subprocess.run(
			["git", "-C", REPO_ROOT, "show", f"{PRE_AGGREGATE_COMMIT}:{path}"],
			capture_output=True,
			text=True,
			check=False,
			timeout=60,
		)
		if result.returncode != 0:
			raise unittest.SkipTest(
				f"cannot read {path} at {PRE_AGGREGATE_COMMIT}: {result.stderr.strip()}"
			)
		return result.stdout

	@classmethod
	def load_module(cls, name, source, path):
		module = types.ModuleType(name)
		module.__file__ = path
		exec(compile(source, module.__file__, "exec"), module.__dict__)
		return module

	def test_the_base_accepted_a_declared_empty_sheet(self):
		self.base_line_status.reconcile_timesheet_detail_statuses(
			harness._dict(time_logs=[], status="Declared")
		)
		with self.assertRaises(harness.ValidationError):
			self.line_status.reconcile_timesheet_detail_statuses(
				harness._dict(time_logs=[], status="Declared")
			)

	def test_the_base_confirmation_left_the_sheet_draft(self):
		"""The probe: ``Déclaré`` on the DPAE, ``Declared`` on the line, ``Draft`` above."""

		self.use_controller(self.base_controller.DPAE)
		doc = harness.complete_declaration(self.store)
		doc.status = "Validé"
		doc.save()
		self.base_controller.confirm_declaration(
			doc, self.base_controller.DECLARATION_CONFIRMATION
		)
		self.assertEqual(
			self.store.tables[harness.DPAE_DOCTYPE][doc.name]["status"], "Déclaré"
		)
		self.assertEqual(self.stored_line_status(), "Declared")
		self.assertEqual(self.sheet()["status"], "Draft")

	def test_the_base_withdrawal_needed_no_permission(self):
		self.declare()
		self.parent_status("Declared")
		self.store.session_roles = {"Sales User"}
		self.assertEqual(
			self.base_controller.withdraw_timesheet_declared_status(
				harness.TIMESHEET, undeclared_details=(harness.DETAIL,)
			),
			"Draft",
		)
		self.assertEqual(self.sheet()["status"], "Draft")

	def test_the_base_left_an_empty_declared_sheet_declared(self):
		self.store.tables["Timesheet Detail"].pop(harness.DETAIL)
		self.parent_status("Declared")
		self.assertEqual(
			self.base_controller.withdraw_timesheet_declared_status(harness.TIMESHEET),
			"Declared",
		)
		self.assertEqual(self.sheet()["status"], "Declared")

	def test_the_corrected_controller_refuses_that_role(self):
		self.declare()
		self.parent_status("Declared")
		self.store.session_roles = {"Sales User"}
		with self.assertRaises(harness.PermissionError):
			self.controller.withdraw_timesheet_declared_status(
				harness.TIMESHEET, undeclared_details=(harness.DETAIL,)
			)
		self.assertEqual(self.sheet()["status"], "Declared")
		self.assertEqual(self.stored_line_status(), "Declared")


# --- older commits, executed as they shipped --------------------------------


def source_at_commit(commit, path):
	"""Read ``path`` as it was at ``commit``, from the repository itself."""

	result = subprocess.run(
		["git", "-C", REPO_ROOT, "show", f"{commit}:{path}"],
		capture_output=True,
		text=True,
		check=False,
		timeout=60,
	)
	if result.returncode != 0:
		raise unittest.SkipTest(f"cannot read {path} at {commit}: {result.stderr.strip()}")
	return result.stdout


def load_source_module(name, source, path):
	"""Execute ``source`` as the module ``name``, as an import of it would."""

	module = types.ModuleType(name)
	module.__file__ = path
	exec(compile(source, module.__file__, "exec"), module.__dict__)
	return module


class RefusedDraftOnDeclaredSheetTest(LineStatusTestCase):
	"""A draft refused on a ``Declared`` sheet leaves neither row nor line behind.

	The architect probe: a sheet already ``Declared`` whose second line has no
	declaration, an ``HR User`` whose ``Timesheet`` write is refused, and a
	complete draft to insert on that second line. The withdrawal the insert
	needs is a write on the parent sheet, so the roles and the ``write``
	permission are checked in ``validate`` — before anything is persisted — and a
	refusal reaches neither the new row nor a line.
	"""

	def declared_sheet(self):
		"""One ``Declared`` line, one line no declaration covers, aggregate proven."""

		self.declare()
		self.parent_status("Declared")
		self.add_line(SECOND_DETAIL)
		self.line(SECOND_DETAIL)["sales_order"] = harness.SALES_ORDER
		self.assertIsNone(self.stored_line_status(SECOND_DETAIL))
		return SECOND_DETAIL

	def declaration_statuses(self):
		return sorted(
			row.get("status") for row in self.store.tables[harness.DPAE_DOCTYPE].values()
		)

	def test_a_refused_draft_leaves_no_declaration_behind(self):
		detail = self.declared_sheet()
		self.store.session_roles = {"HR User"}
		self.refuse_timesheet_write()

		with self.assertRaises(harness.PermissionError):
			harness.complete_declaration(self.store, detail=detail)

		self.assertEqual(len(self.store.tables[harness.DPAE_DOCTYPE]), 1)
		self.assertEqual(self.declaration_statuses(), ["Déclaré"])
		self.assertEqual(self.sheet()["status"], "Declared")
		self.assertEqual(self.stored_line_status(harness.DETAIL), "Declared")
		self.assertIsNone(self.stored_line_status(detail))

	def test_the_refusal_is_the_parent_write_the_save_lacks(self):
		detail = self.declared_sheet()
		self.store.session_roles = {"HR User"}
		self.refuse_timesheet_write()

		with self.assertRaises(harness.PermissionError) as raised:
			harness.complete_declaration(self.store, detail=detail)
		self.assertIn("Timesheet", str(raised.exception))

	def test_the_draft_lands_once_the_sheet_allows_the_write(self):
		detail = self.declared_sheet()
		self.store.session_roles = {"HR User"}
		self.refuse_timesheet_write()
		with self.assertRaises(harness.PermissionError):
			harness.complete_declaration(self.store, detail=detail)

		sys.modules["frappe"].has_permission = self.store.has_permission
		doc = harness.complete_declaration(self.store, detail=detail)

		self.assertEqual(len(self.store.tables[harness.DPAE_DOCTYPE]), 2)
		self.assertEqual(self.store.tables[harness.DPAE_DOCTYPE][doc.name]["status"], "Brouillon")
		# The draft proves nothing about the second line: the aggregate it no
		# longer covers is withdrawn in the same save.
		self.assertEqual(self.sheet()["status"], "Draft")
		self.assertEqual(self.stored_line_status(detail), "Draft")

	def test_the_gate_only_guards_a_declared_sheet(self):
		"""A draft on a sheet nobody declared needs no aggregate permission."""

		self.store.session_roles = {"HR User"}
		self.refuse_timesheet_write()

		doc = harness.complete_declaration(self.store)

		self.assertEqual(self.store.tables[harness.DPAE_DOCTYPE][doc.name]["status"], "Brouillon")
		self.assertEqual(self.sheet()["status"], "Draft")
		self.assertEqual(self.stored_line_status(), "Draft")

	def test_a_non_hr_role_cannot_write_on_a_declared_sheet(self):
		detail = self.declared_sheet()
		self.store.session_roles = {"Sales User"}

		with self.assertRaises(harness.PermissionError):
			harness.complete_declaration(self.store, detail=detail)

		self.assertEqual(len(self.store.tables[harness.DPAE_DOCTYPE]), 1)
		self.assertEqual(self.sheet()["status"], "Declared")

	def test_a_system_manager_may_write_on_a_declared_sheet(self):
		detail = self.declared_sheet()
		self.store.session_roles = {"System Manager"}

		harness.complete_declaration(self.store, detail=detail)

		self.assertEqual(len(self.store.tables[harness.DPAE_DOCTYPE]), 2)
		self.assertEqual(self.sheet()["status"], "Draft")

	def test_a_gate_left_in_on_update_is_caught(self):
		"""Sensitivity: the very same check after the store leaves the row behind."""

		class LateGate(CONTROLLER.DPAE):
			def validate_declared_timesheet_access(self):
				return None

			def on_update(self):
				self.validate_declared_timesheet_access()
				self.project_line_status()

		self.use_controller(LateGate)
		detail = self.declared_sheet()
		self.store.session_roles = {"HR User"}
		self.refuse_timesheet_write()

		with self.assertRaises(harness.PermissionError):
			harness.complete_declaration(self.store, detail=detail)

		self.assertEqual(len(self.store.tables[harness.DPAE_DOCTYPE]), 2)
		self.assertIsNone(self.stored_line_status(detail))

	def test_an_update_of_a_declared_declaration_is_gated_too(self):
		doc = self.confirmed()
		self.store.session_roles = {"HR User"}
		self.refuse_timesheet_write()
		before = dict(self.store.tables[harness.DPAE_DOCTYPE][doc.name])

		with self.assertRaises(harness.PermissionError):
			doc.save()

		self.assertEqual(self.store.tables[harness.DPAE_DOCTYPE][doc.name], before)
		self.assertEqual(self.stored_line_status(), "Declared")
		self.assertEqual(self.sheet()["status"], "Declared")


class ConfirmationSavepointTest(LineStatusTestCase):
	"""The confirmation cancels any exception and releases its savepoint.

	The savepoint covers ``doc.save()``, the projection that save runs and the
	promotion that follows: a failure of any of them rolls the whole workflow
	back, and only a confirmation that reached its end releases it.
	"""

	def test_an_exception_of_the_projection_rolls_the_confirmation_back(self):
		doc = self.validated()

		def explode():
			raise RuntimeError("projection failure")

		doc.project_line_status = explode
		with self.assertRaises(RuntimeError):
			self.controller.confirm_declaration(doc, self.controller.DECLARATION_CONFIRMATION)

		self.assertEqual(self.store.tables[harness.DPAE_DOCTYPE][doc.name]["status"], "Validé")
		# The in-memory document is put back too: a caller that catches the
		# exception must not read a ``Déclaré`` the database does not hold.
		self.assertEqual(doc.status, "Validé")
		self.assertEqual(self.stored_line_status(), "Draft")
		self.assertEqual(self.sheet()["status"], "Draft")
		self.assertIn(self.controller.CONFIRMATION_SAVEPOINT, self.store.rollbacks)
		self.assertEqual(self.store.savepoints, {})

	def test_an_exception_of_the_save_rolls_the_confirmation_back(self):
		doc = self.validated()

		def failing_save(*args, **kwargs):
			raise RuntimeError("save failure")

		doc.save = failing_save
		with self.assertRaises(RuntimeError):
			self.controller.confirm_declaration(doc, self.controller.DECLARATION_CONFIRMATION)

		self.assertEqual(self.store.tables[harness.DPAE_DOCTYPE][doc.name]["status"], "Validé")
		self.assertEqual(self.stored_line_status(), "Draft")
		self.assertEqual(self.sheet()["status"], "Draft")
		self.assertIn(self.controller.CONFIRMATION_SAVEPOINT, self.store.rollbacks)
		self.assertNotIn(
			self.controller.CONFIRMATION_SAVEPOINT, self.store.released_savepoints
		)

	def test_a_successful_confirmation_releases_its_savepoint(self):
		doc = self.validated()

		self.controller.confirm_declaration(doc, self.controller.DECLARATION_CONFIRMATION)

		self.assertEqual(
			self.store.released_savepoints, [self.controller.CONFIRMATION_SAVEPOINT]
		)
		self.assertEqual(self.store.rollbacks, [])
		self.assertEqual(self.store.savepoints, {})
		self.assertEqual(self.stored_line_status(), "Declared")

	def test_the_released_savepoint_restores_nothing(self):
		"""Release has an effect: a later rollback on that name leaves the tables alone."""

		doc = self.validated()
		self.controller.confirm_declaration(doc, self.controller.DECLARATION_CONFIRMATION)
		before = {
			doctype: {name: dict(row) for name, row in rows.items()}
			for doctype, rows in self.store.tables.items()
		}

		sys.modules["frappe"].db.rollback(save_point=self.controller.CONFIRMATION_SAVEPOINT)

		self.assertEqual(self.store.tables, before)
		self.assertEqual(self.stored_line_status(), "Declared")
		self.assertEqual(self.sheet()["status"], "Declared")

	def test_a_refused_promotion_rolls_back_without_releasing(self):
		doc = self.validated()
		self.refuse_timesheet_write()

		with self.assertRaises(harness.PermissionError):
			self.controller.confirm_declaration(doc, self.controller.DECLARATION_CONFIRMATION)

		self.assertIn(self.controller.CONFIRMATION_SAVEPOINT, self.store.rollbacks)
		self.assertNotIn(
			self.controller.CONFIRMATION_SAVEPOINT, self.store.released_savepoints
		)


class RefusedSaveRedControlTest(LineStatusTestCase):
	"""The pre-persistence gate and the savepoint release are new.

	The ``dpae`` module of ``425bd483`` is executed here, from the commit itself
	and under the same double, so this is the behaviour the architect probe found
	and not a re-reading of the sources: the roles and the ``write`` permission
	were checked from ``on_update``, once the row was stored, so a refused draft
	stayed in the table; and the confirmation neither cancelled a failure of
	``doc.save()`` nor of its projection, nor released its savepoint on success.
	"""

	@classmethod
	def setUpClass(cls):
		source = source_at_commit(PRE_SAVEPOINT_COMMIT, "hrms/hr/doctype/dpae/dpae.py")
		cls.base = load_source_module("dpae_pre_savepoint_under_test", source, CONTROLLER_PATH)

	def use_base(self, doc=None):
		self.use_controller(self.base.DPAE)
		return doc

	def base_declared_sheet(self):
		"""The probe's state, built by the controller of the tested commit."""

		self.use_base()
		self.declare()
		self.parent_status("Declared")
		self.add_line(SECOND_DETAIL)
		self.line(SECOND_DETAIL)["sales_order"] = harness.SALES_ORDER
		return SECOND_DETAIL

	def test_the_base_kept_the_refused_draft(self):
		detail = self.base_declared_sheet()
		self.store.session_roles = {"HR User"}
		self.refuse_timesheet_write()

		with self.assertRaises(harness.PermissionError):
			harness.complete_declaration(self.store, detail=detail)

		rows = self.store.tables[harness.DPAE_DOCTYPE]
		self.assertEqual(len(rows), 2)
		self.assertEqual(
			sorted(row.get("status") for row in rows.values()), ["Brouillon", "Déclaré"]
		)
		self.assertEqual(self.sheet()["status"], "Declared")
		self.assertIsNone(self.stored_line_status(detail))
		self.assertEqual(self.stored_line_status(harness.DETAIL), "Declared")

	def test_the_base_released_no_savepoint(self):
		self.use_base()
		doc = harness.complete_declaration(self.store)
		doc.status = "Validé"
		doc.save()

		self.base.confirm_declaration(doc, self.base.DECLARATION_CONFIRMATION)

		self.assertEqual(self.store.tables[harness.DPAE_DOCTYPE][doc.name]["status"], "Déclaré")
		self.assertEqual(self.store.released_savepoints, [])
		self.assertIn(self.base.CONFIRMATION_SAVEPOINT, self.store.savepoints)

	def test_the_base_left_a_half_state_on_a_failed_projection(self):
		self.use_base()
		doc = harness.complete_declaration(self.store)
		doc.status = "Validé"
		doc.save()

		def explode():
			raise RuntimeError("projection failure")

		doc.project_line_status = explode
		with self.assertRaises(RuntimeError):
			self.base.confirm_declaration(doc, self.base.DECLARATION_CONFIRMATION)

		# The row of the failed save stayed stored: that commit only rolled a
		# refused promotion back, not an exception raised by its own save.
		self.assertEqual(self.store.tables[harness.DPAE_DOCTYPE][doc.name]["status"], "Déclaré")
		self.assertEqual(self.sheet()["status"], "Draft")


class SentCycleTestCase(LineStatusTestCase):
	"""Shared fixtures for the ``Sent`` cycle.

	The validate hook receives a ``Timesheet`` the way Frappe hands it one: a
	mapping whose ``time_logs`` are the grid being saved. :meth:`row` copies a
	stored line so a test can change one column, as the desk would.
	"""

	def sheet_doc(self, status="Sent", rows=None, memo=None, name=harness.TIMESHEET):
		details = [harness.DETAIL] if rows is None else list(rows)
		return harness._dict(
			name=name,
			status=status,
			docstatus=0,
			pre_declared_status=memo,
			time_logs=[self.row(detail) for detail in details],
		)

	def row(self, detail=harness.DETAIL, **overrides):
		row = dict(self.store.tables["Timesheet Detail"][detail])
		row.update(overrides)
		return harness._dict(row)

	def settle(self, doc):
		self.line_status.settle_timesheet_lines(doc)
		return doc

	def promote(self, status="Sent"):
		"""A declared line promoted onto a sheet carrying ``status``."""

		self.sheet()["status"] = status
		self.declare()
		self.assertEqual(
			self.controller.sync_timesheet_declared_status(harness.TIMESHEET), "Declared"
		)
		return self.sheet()

	def withdraw(self, detail=harness.DETAIL):
		return self.controller.withdraw_timesheet_declared_status(
			harness.TIMESHEET, undeclared_details=(detail,)
		)


class PreDeclaredFieldTest(LineStatusTestCase):
	"""The technical field that memorises the status before ``Declared``."""

	def test_the_field_is_a_select_of_the_timesheet_statuses(self):
		field = self.line_status.timesheet_pre_declared_field()
		self.assertEqual(field["fieldname"], "pre_declared_status")
		self.assertEqual(field["fieldtype"], "Select")
		self.assertEqual(field["options"].split("\n"), TIMESHEET_STATUSES)

	def test_the_field_is_server_owned_and_hidden_from_the_desk(self):
		field = self.line_status.timesheet_pre_declared_field()
		self.assertEqual(field["read_only"], 1)
		self.assertEqual(field["no_copy"], 1)
		self.assertEqual(field["hidden"], 1)
		self.assertEqual(field["print_hide"], 1)

	def test_the_field_carries_no_default(self):
		"""Nothing memorised is the normal state: a default would invent one."""

		self.assertNotIn("default", self.line_status.timesheet_pre_declared_field())

	def test_every_call_returns_a_fresh_definition(self):
		first = self.line_status.timesheet_pre_declared_field()
		first["hidden"] = 0
		self.assertEqual(self.line_status.timesheet_pre_declared_field()["hidden"], 1)

	def test_the_installation_creates_it_on_the_timesheet_only(self):
		self.line_status.install_pre_declared_field()
		self.assertEqual(
			list(self.store.custom_fields), [("Timesheet", "pre_declared_status")]
		)
		self.assertTrue(self.store.custom_field_calls[0]["ignore_validate"])

	def test_a_second_installation_adds_nothing(self):
		self.line_status.install_pre_declared_field()
		first = dict(self.store.custom_fields[("Timesheet", "pre_declared_status")])
		self.line_status.install_pre_declared_field()
		second = self.store.custom_fields[("Timesheet", "pre_declared_status")]
		self.assertEqual(len(self.store.custom_fields), 1)
		self.assertEqual(first, second)

	def test_the_installation_makes_no_network_call(self):
		# ``socket`` is closed in setUp: this only passes because nothing opens one.
		self.line_status.install_pre_declared_field()
		self.assertEqual(len(self.store.custom_fields), 1)

	def test_the_patch_is_registered_after_the_model_sync(self):
		patches = source_of(PATCHES_PATH)
		lines = [line.strip() for line in patches.splitlines()]
		self.assertIn("hrms.patches.v16_0.add_pre_declared_status_to_timesheet", lines)
		post_model_sync = patches.split("[post_model_sync]", 1)[1]
		self.assertIn(
			"hrms.patches.v16_0.add_pre_declared_status_to_timesheet", post_model_sync
		)
		self.assertLess(
			post_model_sync.index("add_status_to_timesheet_detail"),
			post_model_sync.index("add_pre_declared_status_to_timesheet"),
		)

	def test_the_patch_installs_the_field_only(self):
		tree = ast.parse(source_of(PRE_DECLARED_PATCH_PATH))
		calls = [
			node.func.id
			for node in ast.walk(tree)
			if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
		]
		self.assertEqual(calls, ["install_pre_declared_field"])

	def test_the_patch_reaches_no_network_and_no_erpnext(self):
		source = source_of(PRE_DECLARED_PATCH_PATH)
		for forbidden_module in ("urllib", "requests", "http", "socket", "erpnext"):
			with self.subTest(module=forbidden_module):
				self.assertNotIn(forbidden_module, source)

	def test_the_patch_drops_no_column_and_deletes_no_row(self):
		lowered = source_of(PRE_DECLARED_PATCH_PATH).lower()
		for destructive in ("drop column", "drop_column", "delete_doc", "truncate", "db.delete"):
			with self.subTest(statement=destructive):
				self.assertNotIn(destructive, lowered)


class SentRestorationTest(SentCycleTestCase):
	"""``Sent`` is restored when nothing invalidated it, ``Draft`` otherwise."""

	def test_the_promotion_memorises_the_sent_status(self):
		sheet = self.promote("Sent")
		self.assertEqual(sheet["status"], "Declared")
		self.assertEqual(sheet["pre_declared_status"], "Sent")

	def test_a_withdrawal_restores_sent(self):
		self.promote("Sent")
		self.assertEqual(self.withdraw(), "Sent")
		self.assertEqual(self.sheet()["status"], "Sent")
		self.assertIsNone(self.sheet()["pre_declared_status"])

	def test_a_withdrawal_restores_draft_for_a_draft_sheet(self):
		self.promote("Draft")
		self.assertEqual(self.withdraw(), "Draft")
		self.assertEqual(self.sheet()["status"], "Draft")
		self.assertIsNone(self.sheet()["pre_declared_status"])

	def test_the_withdrawn_line_can_read_the_restored_status(self):
		self.promote("Sent")
		self.withdraw()
		self.assertEqual(self.line_status.reset_detail_status(harness.DETAIL), "Sent")

	def test_a_re_promotion_does_not_overwrite_the_memorised_status(self):
		self.promote("Sent")
		self.assertEqual(
			self.controller.sync_timesheet_declared_status(harness.TIMESHEET), "Declared"
		)
		self.assertEqual(self.sheet()["pre_declared_status"], "Sent")

	def test_deleting_the_declaration_restores_sent(self):
		self.promote("Sent")
		doc = self.store.get_doc(
			harness.DPAE_DOCTYPE, next(iter(self.store.tables[harness.DPAE_DOCTYPE]))
		)
		self.delete_declaration(doc)
		self.assertEqual(self.sheet()["status"], "Sent")
		self.assertIsNone(self.sheet()["pre_declared_status"])
		self.assertEqual(self.stored_line_status(), "Sent")

	def test_a_moved_declaration_restores_sent(self):
		"""The declaration leaves one line: the sheet's own lines were not edited."""

		self.add_line()
		self.declare(harness.DETAIL)
		moved = self.declare(SECOND_DETAIL)
		self.sheet()["status"] = "Sent"
		self.assertEqual(
			self.controller.sync_timesheet_declared_status(harness.TIMESHEET), "Declared"
		)

		# The declaration now describes another line: it leaves ``SECOND_DETAIL``.
		self.store.tables[harness.DPAE_DOCTYPE][moved.name]["timesheet_detail"] = harness.DETAIL

		self.assertEqual(self.withdraw(SECOND_DETAIL), "Sent")
		self.assertEqual(self.sheet()["status"], "Sent")
		self.assertIsNone(self.sheet()["pre_declared_status"])

	def test_a_status_a_promotion_cannot_have_memorised_is_never_restored(self):
		for prior in (None, "", "Declared", "Billed", "Completed", "Cancelled", "nonsense"):
			with self.subTest(prior=prior):
				self.assertEqual(self.line_status.restorable_status(prior), "Draft")

	def test_every_valid_status_the_promotion_can_memorise_is_restored(self):
		for prior in ("Draft", "Sent", "Submitted", "Payslip"):
			with self.subTest(prior=prior):
				self.assertEqual(self.line_status.restorable_status(prior), prior)


class LineChangeInvalidationTest(SentCycleTestCase):
	"""A business change invalidates ``Sent``; an unchanged re-save does not."""

	def test_a_business_change_invalidates_sent(self):
		doc = self.sheet_doc("Sent", memo="Sent")
		doc.time_logs = [self.row(harness.DETAIL, hours=9.5)]
		self.settle(doc)
		self.assertEqual(doc.status, "Draft")
		self.assertIsNone(doc.pre_declared_status)

	def test_an_added_line_invalidates_declared(self):
		"""A declared line cannot change, so the added row is what invalidates."""

		doc = self.sheet_doc("Declared", memo="Sent")
		doc.time_logs = [self.row(harness.DETAIL), harness._dict(hours=3.0)]
		self.settle(doc)
		self.assertEqual(doc.status, "Draft")
		self.assertIsNone(doc.pre_declared_status)

	def test_an_unchanged_resave_invalidates_nothing(self):
		doc = self.sheet_doc("Sent", memo="Sent")
		self.settle(doc)
		self.assertEqual(doc.status, "Sent")
		self.assertEqual(doc.pre_declared_status, "Sent")

	def test_technical_columns_and_the_derived_status_invalidate_nothing(self):
		"""What a save rewrites on its own — the projection — is not a change."""

		doc = self.sheet_doc("Sent", memo="Sent")
		doc.time_logs[0].status = "Draft"
		doc.time_logs[0].modified = "2026-12-25 00:00:00"
		doc.time_logs[0].modified_by = "desk@example.com"
		doc.time_logs[0].idx = 7
		doc.time_logs[0].docstatus = 2
		self.settle(doc)
		self.assertEqual(doc.status, "Sent")

	def test_adding_a_line_invalidates_sent(self):
		doc = self.sheet_doc("Sent", memo="Sent")
		doc.time_logs.append(harness._dict(hours=1.0))
		self.settle(doc)
		self.assertEqual(doc.status, "Draft")
		self.assertIsNone(doc.pre_declared_status)

	def test_removing_a_line_invalidates_sent(self):
		self.add_line()
		doc = self.sheet_doc("Sent", memo="Sent", rows=[harness.DETAIL])
		self.settle(doc)
		self.assertEqual(doc.status, "Draft")

	def test_a_draft_sheet_keeps_its_status(self):
		doc = self.sheet_doc("Draft")
		doc.time_logs = [self.row(harness.DETAIL, hours=9.5)]
		self.settle(doc)
		self.assertEqual(doc.status, "Draft")

	def test_a_billed_sheet_is_not_downgraded(self):
		"""Only ``Sent`` and ``Declared`` claims are invalidated."""

		doc = self.sheet_doc("Billed")
		doc.time_logs = [self.row(harness.DETAIL, hours=9.5)]
		self.settle(doc)
		self.assertEqual(doc.status, "Billed")

	def test_the_previous_document_frappe_hands_over_wins_over_the_table(self):
		"""``get_doc_before_save()`` is the primary source, the table the fallback."""

		self.line()["hours"] = 9.5  # the table is out of step with the document
		previous = self.sheet_doc("Sent", memo="Sent")
		previous.time_logs = [self.row(harness.DETAIL, hours=2.0)]

		doc = harness._dict(
			name=harness.TIMESHEET, status="Sent", pre_declared_status="Sent"
		)
		doc.time_logs = [self.row(harness.DETAIL, hours=2.0)]
		doc.get_doc_before_save = lambda: previous
		self.settle(doc)

		self.assertEqual(doc.status, "Sent")

	def test_the_table_is_the_fallback_when_no_previous_document_is_offered(self):
		doc = self.sheet_doc("Sent", memo="Sent")
		doc.time_logs = [self.row(harness.DETAIL, hours=9.5)]
		self.settle(doc)
		self.assertEqual(doc.status, "Draft")

	def test_another_sheet_lines_are_not_compared(self):
		"""The fallback reads the rows of this sheet, not of its neighbour."""

		doc = self.sheet_doc(
			"Sent", memo="Sent", name=harness.OTHER_TIMESHEET, rows=[harness.OTHER_DETAIL]
		)
		self.settle(doc)
		self.assertEqual(doc.status, "Sent")


class DeclaredLineEditRefusedTest(SentCycleTestCase):
	"""A line a ``Déclaré`` declaration covers is frozen until a withdrawal."""

	def declared_sheet(self, status="Declared"):
		self.declare()
		self.sheet()["status"] = status
		self.sheet()["pre_declared_status"] = "Sent"
		return status

	def test_a_business_change_is_refused(self):
		self.declared_sheet()
		doc = self.sheet_doc("Declared", memo="Sent")
		doc.time_logs = [self.row(harness.DETAIL, hours=9.5)]

		with self.assertRaises(harness.ValidationError) as raised:
			self.settle(doc)
		self.assertIn(harness.DETAIL, str(raised.exception))

	def test_the_refusal_covers_a_sent_sheet_as_well(self):
		self.declared_sheet("Sent")
		doc = self.sheet_doc("Sent", memo="Sent")
		doc.time_logs = [self.row(harness.DETAIL, hours=9.5)]
		with self.assertRaises(harness.ValidationError):
			self.settle(doc)

	def test_the_refusal_writes_nothing_anywhere(self):
		self.declared_sheet()
		before_sheet = dict(self.sheet())
		before_line = dict(self.line())
		before_declarations = {
			name: dict(row) for name, row in self.store.tables[harness.DPAE_DOCTYPE].items()
		}

		doc = self.sheet_doc("Declared", memo="Sent")
		doc.time_logs = [self.row(harness.DETAIL, hours=9.5)]
		with self.assertRaises(harness.ValidationError):
			self.settle(doc)

		self.assertEqual(self.sheet(), before_sheet)
		self.assertEqual(self.line(), before_line)
		self.assertEqual(self.store.tables[harness.DPAE_DOCTYPE], before_declarations)

	def test_the_declaration_status_is_not_changed_automatically(self):
		self.declared_sheet()
		doc = self.sheet_doc("Declared", memo="Sent")
		doc.time_logs = [self.row(harness.DETAIL, hours=9.5)]
		with self.assertRaises(harness.ValidationError):
			self.settle(doc)
		self.assertEqual(
			[row.get("status") for row in self.store.tables[harness.DPAE_DOCTYPE].values()],
			["Déclaré"],
		)

	def test_the_message_quotes_the_line_but_no_value(self):
		self.declared_sheet()
		doc = self.sheet_doc("Declared", memo="Sent")
		doc.time_logs = [self.row(harness.DETAIL, hours=9876.5)]
		with self.assertRaises(harness.ValidationError) as raised:
			self.settle(doc)
		message = str(raised.exception)
		self.assertIn(harness.DETAIL, message)
		self.assertNotIn("9876.5", message)

	def test_removing_a_declared_line_is_refused(self):
		self.add_line()
		self.declare(SECOND_DETAIL)
		self.sheet()["status"] = "Declared"

		doc = self.sheet_doc("Declared", rows=[harness.DETAIL])
		with self.assertRaises(harness.ValidationError) as raised:
			self.settle(doc)
		self.assertIn(SECOND_DETAIL, str(raised.exception))
		self.assertIn(SECOND_DETAIL, self.store.tables["Timesheet Detail"])

	def test_an_unchanged_resave_of_a_declared_sheet_is_accepted(self):
		self.declared_sheet()
		doc = self.sheet_doc("Declared", memo="Sent")
		self.settle(doc)
		self.assertEqual(doc.status, "Declared")
		self.assertEqual(doc.pre_declared_status, "Sent")

	def test_a_change_to_an_undeclared_line_downgrades_instead(self):
		"""The sheet is not frozen wholesale: only the declared line is."""

		self.add_line()
		self.declare(harness.DETAIL)
		self.sheet()["status"] = "Declared"
		doc = self.sheet_doc(
			"Declared", memo="Sent", rows=[harness.DETAIL, SECOND_DETAIL]
		)
		doc.time_logs[1] = self.row(SECOND_DETAIL, hours=7.0)

		self.settle(doc)
		self.assertEqual(doc.status, "Draft")
		self.assertIsNone(doc.pre_declared_status)


class DirectDetailHookTest(SentCycleTestCase):
	"""A row saved on its own obeys the same rules, through the doc_events.

	``validate`` compares the row with the stored one: an unchanged re-save and a
	technical-column rewrite are accepted and write nothing, a real business
	change of a row a ``Déclaré`` declaration covers is refused, and nothing on
	the sheet is written in either case — the parent waits for the row to be
	stored.
	"""

	def test_the_hooks_are_registered_on_the_detail_doctype(self):
		source = source_of(HOOKS_PATH)
		block = source.split('"Timesheet Detail": {', 1)[1].split("},", 1)[0]
		for event in ("validate", "after_insert", "on_update", "after_delete", "on_trash"):
			with self.subTest(event=event):
				self.assertIn(event, block)
		self.assertIn("line_status.settle_direct_detail_change", block)

	def test_the_sheet_hook_runs_before_the_projection(self):
		source = source_of(HOOKS_PATH)
		timesheet_block = source.split('"Timesheet": {', 1)[1].split("},", 1)[0]
		self.assertLess(
			timesheet_block.index("settle_timesheet_lines"),
			timesheet_block.index("reconcile_timesheet_detail_statuses"),
		)

	def declared_line(self, status="Declared"):
		"""One line a ``Déclaré`` declaration covers, on a sheet claiming ``status``."""

		self.declare()
		self.sheet()["status"] = status
		self.sheet()["pre_declared_status"] = "Sent"
		return status

	def test_an_unchanged_resave_of_a_declared_line_is_accepted(self):
		"""The architect probe: an untouched re-save must not be refused."""

		self.declared_line()
		before_sheet = dict(self.sheet())
		before_line = dict(self.line())
		before_declarations = {
			name: dict(row) for name, row in self.store.tables[harness.DPAE_DOCTYPE].items()
		}

		self.line_status.settle_direct_detail_change(self.row(harness.DETAIL), "validate")

		self.assertEqual(self.sheet(), before_sheet)
		self.assertEqual(self.line(), before_line)
		self.assertEqual(self.store.tables[harness.DPAE_DOCTYPE], before_declarations)

	def test_a_technical_change_alone_is_accepted_without_writing(self):
		self.declared_line()
		before_sheet = dict(self.sheet())
		before_line = dict(self.line())
		row = self.row(
			harness.DETAIL,
			modified="2026-12-25 22:30:00",
			modified_by="desk@example.com",
			idx=4,
			docstatus=1,
			status="Declared",
		)

		self.line_status.settle_direct_detail_change(row, "validate")

		self.assertEqual(self.sheet(), before_sheet)
		self.assertEqual(self.line(), before_line)

	def test_a_business_change_of_a_declared_line_is_refused(self):
		self.declared_line()
		before_sheet = dict(self.sheet())
		before_line = dict(self.line())

		with self.assertRaises(harness.ValidationError) as raised:
			self.line_status.settle_direct_detail_change(
				self.row(harness.DETAIL, hours=9.5), "validate"
			)

		self.assertIn(harness.DETAIL, str(raised.exception))
		self.assertEqual(self.sheet(), before_sheet)
		self.assertEqual(self.line(), before_line)

	def test_the_declaration_status_is_not_changed_by_the_refusal(self):
		self.declared_line()
		with self.assertRaises(harness.ValidationError):
			self.line_status.settle_direct_detail_change(
				self.row(harness.DETAIL, hours=9.5), "validate"
			)
		self.assertEqual(
			[row.get("status") for row in self.store.tables[harness.DPAE_DOCTYPE].values()],
			["Déclaré"],
		)

	def test_a_refused_change_quotes_the_line_but_no_value(self):
		self.declared_line()
		with self.assertRaises(harness.ValidationError) as raised:
			self.line_status.settle_direct_detail_change(
				self.row(harness.DETAIL, hours=9876.5), "validate"
			)
		self.assertNotIn("9876.5", str(raised.exception))

	def test_a_business_change_writes_no_sheet_during_validate(self):
		"""The second architect probe: ``validate`` must not rewrite the parent."""

		self.sheet()["status"] = "Sent"
		self.sheet()["pre_declared_status"] = "Sent"

		self.line_status.settle_direct_detail_change(
			self.row(harness.DETAIL, hours=9.5), "validate"
		)

		self.assertEqual(self.sheet()["status"], "Sent")
		self.assertEqual(self.sheet()["pre_declared_status"], "Sent")

	def direct_doc(self, detail=harness.DETAIL, **changes):
		"""The document Frappe hands the row hooks: stored values plus the edit."""

		return harness._direct_detail_doc(self.store, detail, changes)

	def test_validate_opens_the_transaction_before_the_row_is_written(self):
		"""The savepoint dates from before the write, so it can undo the row.

		Opened after the store it would be a false safety: a rollback could not
		reach a row that was already written, and the probe against ``a2a7786``
		leaves the edited hours behind for exactly that reason.
		"""

		self.sheet()["status"] = "Sent"
		row = self.direct_doc(hours=9.5)

		self.line_status.settle_direct_detail_change(row, "validate")

		self.assertIn(self.line_status.DIRECT_DETAIL_SAVEPOINT, self.store.savepoints)
		self.assertEqual(self.line()["hours"], 2.0)
		self.assertEqual(self.sheet()["status"], "Sent")

	def test_an_unchanged_resave_takes_no_transaction(self):
		"""Accepted without writing: there is nothing a refusal could leave."""

		row = self.direct_doc()

		self.line_status.settle_direct_detail_change(row, "validate")

		self.assertEqual(self.store.savepoints, {})
		self.assertEqual(self.line()["hours"], 2.0)

	def test_a_technical_change_alone_takes_no_transaction(self):
		row = self.direct_doc(modified="2026-12-25 22:30:00", idx=4)

		self.line_status.settle_direct_detail_change(row, "validate")

		self.assertEqual(self.store.savepoints, {})

	def test_on_update_of_a_stored_row_invalidates_the_parent(self):
		"""The third probe: a plain update is an ``on_update``, and it settles."""

		self.sheet()["status"] = "Sent"
		self.sheet()["pre_declared_status"] = "Sent"
		row = self.direct_doc(hours=9.5)

		self.line_status.settle_direct_detail_change(row, "validate")
		self.store.tables["Timesheet Detail"][harness.DETAIL]["hours"] = 9.5
		self.assertEqual(self.line_status.settle_direct_detail_change(row, "on_update"), "Draft")

		self.assertEqual(self.sheet()["status"], "Draft")
		self.assertIsNone(self.sheet()["pre_declared_status"])
		self.assertEqual(self.store.savepoints, {})

	def test_the_deletion_opens_its_transaction_before_the_row_leaves(self):
		self.sheet()["status"] = "Sent"
		row = self.direct_doc()

		self.line_status.settle_direct_detail_change(row, "on_trash")

		self.assertIn(self.line_status.DIRECT_DETAIL_SAVEPOINT, self.store.savepoints)
		self.assertIn(harness.DETAIL, self.store.tables["Timesheet Detail"])
		self.assertEqual(self.sheet()["status"], "Sent")

	def test_the_refusal_answers_the_change_state(self):
		"""The answer is the comparison's, so a caller does not compare twice."""

		self.assertEqual(
			self.line_status.refuse_declared_detail_edit(self.row(harness.DETAIL)),
			"unchanged",
		)
		self.assertEqual(
			self.line_status.refuse_declared_detail_edit(
				self.row(harness.DETAIL, hours=9.5)
			),
			"changed",
		)

		self.declared_line()
		with self.assertRaises(harness.ValidationError):
			self.line_status.refuse_declared_detail_edit(
				self.row(harness.DETAIL, hours=7.5)
			)

	def test_a_fresh_row_is_a_change(self):
		fresh = harness._dict(parent=harness.TIMESHEET, hours=3.0)
		self.assertEqual(self.line_status.detail_change_state(fresh), "added")

	def test_a_row_without_parent_settles_nothing(self):
		self.assertIsNone(self.line_status.settle_stored_detail(harness._dict(name="x")))


class DirectDetailSettlementTest(SentCycleTestCase):
	"""The parent is invalidated after the row moved, never before, and atomically."""

	def test_a_business_change_downgrades_the_sheet_after_the_write(self):
		self.sheet()["status"] = "Sent"
		self.sheet()["pre_declared_status"] = "Sent"

		harness.save_direct_detail(self.store, harness.DETAIL, hours=9.5)

		self.assertEqual(self.line()["hours"], 9.5)
		self.assertEqual(self.sheet()["status"], "Draft")
		self.assertIsNone(self.sheet()["pre_declared_status"])

	def test_the_parent_is_untouched_until_the_row_is_stored(self):
		"""Read on its own, ``validate`` writes the sheet nowhere."""

		self.sheet()["status"] = "Sent"
		self.sheet()["pre_declared_status"] = "Sent"
		before_sheet = dict(self.sheet())

		self.line_status.settle_direct_detail_change(
			self.row(harness.DETAIL, hours=9.5), "validate"
		)

		self.assertEqual(self.sheet(), before_sheet)

	def test_an_unchanged_resave_settles_nothing_after_persistence(self):
		self.sheet()["status"] = "Sent"
		self.sheet()["pre_declared_status"] = "Sent"
		before_sheet = dict(self.sheet())

		harness.save_direct_detail(self.store, harness.DETAIL)

		self.assertEqual(self.sheet(), before_sheet)

	def test_a_declared_sheet_is_downgraded_by_a_row_it_does_not_freeze(self):
		self.add_line()
		self.declare(harness.DETAIL)
		self.sheet()["status"] = "Declared"
		self.sheet()["pre_declared_status"] = "Sent"

		harness.save_direct_detail(self.store, SECOND_DETAIL, hours=7.0)

		self.assertEqual(self.sheet()["status"], "Draft")
		self.assertIsNone(self.sheet()["pre_declared_status"])

	def test_a_refused_parent_write_leaves_no_trace(self):
		"""Atomicity: the settlement is rolled back and the row with it."""

		self.sheet()["status"] = "Sent"
		self.sheet()["pre_declared_status"] = "Sent"
		before_sheet = dict(self.sheet())
		before_line = dict(self.line())
		self.refuse_timesheet_write()

		with self.assertRaises(harness.PermissionError):
			harness.save_direct_detail(self.store, harness.DETAIL, hours=9.5)

		self.assertEqual(self.sheet(), before_sheet)
		self.assertEqual(self.line(), before_line)

	def test_the_settlement_releases_its_savepoint_on_success(self):
		self.sheet()["status"] = "Sent"

		harness.save_direct_detail(self.store, harness.DETAIL, hours=9.5)

		self.assertIn(
			self.line_status.DIRECT_DETAIL_SAVEPOINT, self.store.released_savepoints
		)
		self.assertEqual(self.store.savepoints, {})

	def test_the_settlement_rolls_its_savepoint_back_on_failure(self):
		self.sheet()["status"] = "Sent"
		self.refuse_timesheet_write()

		with self.assertRaises(harness.PermissionError):
			harness.save_direct_detail(self.store, harness.DETAIL, hours=9.5)

		self.assertIn(self.line_status.DIRECT_DETAIL_SAVEPOINT, self.store.rollbacks)
		self.assertNotIn(
			self.line_status.DIRECT_DETAIL_SAVEPOINT, self.store.released_savepoints
		)

	def test_a_half_written_settlement_restores_row_and_sheet_together(self):
		"""The no-net probe: nothing but the controller's own transaction here.

		No harness savepoint surrounds this save — ``save_direct_detail`` is
		deliberately bare — so a rollback that could not reach the row would leave
		the edited hours in the table. The settlement writes the sheet and then
		raises, the worst a failure can do: the row *and* the sheet must come back.
		"""

		frappe_db = sys.modules["frappe"].db
		self.sheet()["status"] = "Sent"
		self.sheet()["pre_declared_status"] = "Sent"
		before_sheet = dict(self.sheet())
		before_line = dict(self.line())
		original = self.line_status.downgrade_timesheet_status

		def exploding(timesheet):
			frappe_db.set_value(
				"Timesheet",
				timesheet,
				{"status": "Draft", "pre_declared_status": None},
			)
			raise harness.PermissionError("no write permission on Timesheet")

		self.line_status.downgrade_timesheet_status = exploding
		self.addCleanup(
			setattr, self.line_status, "downgrade_timesheet_status", original
		)

		with self.assertRaises(harness.PermissionError):
			harness.save_direct_detail(self.store, harness.DETAIL, hours=9.5)

		self.assertEqual(self.line(), before_line)
		self.assertEqual(self.line()["hours"], 2.0)
		self.assertEqual(self.sheet(), before_sheet)
		self.assertEqual(self.store.savepoints, {})

	def test_an_undeclared_row_deletion_downgrades_the_sheet(self):
		self.sheet()["status"] = "Sent"
		self.sheet()["pre_declared_status"] = "Sent"

		harness.delete_direct_detail(self.store, harness.DETAIL)

		self.assertNotIn(harness.DETAIL, self.store.tables["Timesheet Detail"])
		self.assertEqual(self.sheet()["status"], "Draft")
		self.assertIsNone(self.sheet()["pre_declared_status"])

	def test_the_parent_is_untouched_while_the_row_is_still_there(self):
		self.sheet()["status"] = "Sent"
		before_sheet = dict(self.sheet())

		self.line_status.settle_direct_detail_change(self.row(harness.DETAIL), "on_trash")

		self.assertEqual(self.sheet(), before_sheet)

	def test_a_declared_row_cannot_be_deleted(self):
		self.declare()
		self.sheet()["status"] = "Declared"
		before_sheet = dict(self.sheet())
		before_line = dict(self.line())

		with self.assertRaises(harness.ValidationError):
			harness.delete_direct_detail(self.store, harness.DETAIL)

		self.assertIn(harness.DETAIL, self.store.tables["Timesheet Detail"])
		self.assertEqual(self.line(), before_line)
		self.assertEqual(self.sheet(), before_sheet)

	def test_a_failed_deletion_settlement_restores_the_row(self):
		self.sheet()["status"] = "Declared"
		self.sheet()["pre_declared_status"] = "Sent"
		before_sheet = dict(self.sheet())
		before_line = dict(self.line())
		self.refuse_timesheet_write()

		with self.assertRaises(harness.PermissionError):
			harness.delete_direct_detail(self.store, harness.DETAIL)

		self.assertIn(harness.DETAIL, self.store.tables["Timesheet Detail"])
		self.assertEqual(self.line(), before_line)
		self.assertEqual(self.sheet(), before_sheet)

	def test_a_failed_deletion_restores_the_deleted_row_and_the_sheet(self):
		"""No net here either: the deletion transaction brings the row back.

		The settlement writes the sheet and then raises. A savepoint opened once
		the row was gone could not undo the deletion, so the row would stay
		missing with the sheet rewritten; the transaction opened by ``on_trash``
		restores both.
		"""

		frappe_db = sys.modules["frappe"].db
		self.sheet()["status"] = "Sent"
		self.sheet()["pre_declared_status"] = "Sent"
		before_sheet = dict(self.sheet())
		before_line = dict(self.line())
		original = self.line_status.downgrade_timesheet_status

		def exploding(timesheet):
			frappe_db.set_value(
				"Timesheet",
				timesheet,
				{"status": "Draft", "pre_declared_status": None},
			)
			raise harness.PermissionError("no write permission on Timesheet")

		self.line_status.downgrade_timesheet_status = exploding
		self.addCleanup(
			setattr, self.line_status, "downgrade_timesheet_status", original
		)

		with self.assertRaises(harness.PermissionError):
			harness.delete_direct_detail(self.store, harness.DETAIL)

		self.assertIn(harness.DETAIL, self.store.tables["Timesheet Detail"])
		self.assertEqual(self.line(), before_line)
		self.assertEqual(self.sheet(), before_sheet)
		self.assertEqual(self.store.savepoints, {})

	def test_the_harness_replays_the_update_event_on_a_stored_row(self):
		"""A stored line is updated, so the event Frappe fires is ``on_update``."""

		events = []
		original = self.line_status.settle_direct_detail_change

		def recording(doc, method=None):
			events.append(method)
			return original(doc, method)

		self.line_status.settle_direct_detail_change = recording
		self.addCleanup(
			setattr, self.line_status, "settle_direct_detail_change", original
		)

		harness.save_direct_detail(self.store, harness.DETAIL, hours=9.5)

		self.assertEqual(events, ["validate", "on_update"])

	def test_the_settlement_needs_the_aggregate_roles(self):
		self.sheet()["status"] = "Sent"
		before_sheet = dict(self.sheet())
		self.store.session_roles = {"Sales User"}

		with self.assertRaises(harness.PermissionError):
			harness.save_direct_detail(self.store, harness.DETAIL, hours=9.5)

		self.assertEqual(self.sheet(), before_sheet)
		self.assertEqual(self.line()["hours"], 2.0)

	def test_a_structurally_cancelled_sheet_is_left_alone(self):
		self.sheet()["status"] = "Declared"
		self.sheet()["docstatus"] = 2
		self.sheet()["pre_declared_status"] = "Sent"

		harness.save_direct_detail(self.store, harness.DETAIL, hours=9.5)

		self.assertEqual(self.sheet()["status"], "Declared")
		self.assertEqual(self.sheet()["pre_declared_status"], "Sent")
		self.assertEqual(self.sheet()["docstatus"], 2)

	def test_a_row_without_parent_writes_nothing(self):
		self.assertIsNone(self.line_status.downgrade_timesheet_status(None))
		self.assertIsNone(self.line_status.downgrade_timesheet_status(""))


class DirectHookRedControlTest(SentCycleTestCase):
	"""The fixed direct hook is new: at ``7d1539f`` both probes failed.

	The ``line_status`` module of that commit is executed here, from the commit
	itself and under the same double, so this is the behaviour the architect
	probes found and not a re-reading of its sources: an unchanged re-save of a
	line a ``Déclaré`` declaration covers was refused, and a business change
	rewrote the parent from ``validate`` while the row was not stored yet.
	"""

	@classmethod
	def setUpClass(cls):
		cls.base_line_status = load_source_module(
			"line_status_pre_direct_fix_under_test",
			source_at_commit(PRE_DIRECT_FIX_COMMIT, "hrms/hr/doctype/dpae/line_status.py"),
			LINE_STATUS_PATH,
		)

	def declared_line(self):
		self.declare()
		self.sheet()["status"] = "Declared"
		self.sheet()["pre_declared_status"] = "Sent"

	def test_the_base_refused_an_unchanged_resave_of_a_declared_line(self):
		self.declared_line()

		with self.assertRaises(harness.ValidationError):
			self.base_line_status.settle_direct_detail_change(
				self.row(harness.DETAIL), "validate"
			)

		self.line_status.settle_direct_detail_change(self.row(harness.DETAIL), "validate")
		self.assertEqual(self.line()["status"], "Declared")

	def test_the_base_wrote_the_parent_from_validate(self):
		self.sheet()["status"] = "Sent"
		self.sheet()["pre_declared_status"] = "Sent"

		self.base_line_status.settle_direct_detail_change(
			self.row(harness.DETAIL, hours=9.5), "validate"
		)

		self.assertEqual(self.sheet()["status"], "Draft")
		self.assertEqual(self.line()["hours"], 2.0)

	def test_the_corrected_hook_keeps_the_parent_until_the_write(self):
		self.sheet()["status"] = "Sent"
		self.sheet()["pre_declared_status"] = "Sent"

		self.line_status.settle_direct_detail_change(
			self.row(harness.DETAIL, hours=9.5), "validate"
		)

		self.assertEqual(self.sheet()["status"], "Sent")
		harness.save_direct_detail(self.store, harness.DETAIL, hours=9.5)
		self.assertEqual(self.sheet()["status"], "Draft")

	def test_the_base_deferred_nothing_on_deletion(self):
		"""Its ``on_trash`` already wrote the parent before the row left."""

		self.sheet()["status"] = "Sent"
		self.sheet()["pre_declared_status"] = "Sent"

		self.base_line_status.settle_direct_detail_change(
			self.row(harness.DETAIL), "on_trash"
		)

		self.assertEqual(self.sheet()["status"], "Draft")
		self.assertIn(harness.DETAIL, self.store.tables["Timesheet Detail"])


class DirectTransactionRedControlTest(SentCycleTestCase):
	"""The direct transaction is new: at ``a2a7786`` the cycle was not covered.

	That commit registered no ``on_update`` on ``Timesheet Detail``, so a plain
	update of a stored line invalidated nothing, and it opened its savepoint inside
	the post-write hook, so a refused settlement could not undo the row it had
	already written. Its module — and its ``hooks.py`` — are read from the commit
	itself and played through the same bare harness, so this is the shipped
	behaviour and not a re-reading of the sources.
	"""

	@classmethod
	def setUpClass(cls):
		cls.base_line_status = load_source_module(
			"line_status_pre_transaction_under_test",
			source_at_commit(PRE_TRANSACTION_COMMIT, "hrms/hr/doctype/dpae/line_status.py"),
			LINE_STATUS_PATH,
		)
		cls.base_hooks = source_at_commit(PRE_TRANSACTION_COMMIT, "hrms/hooks.py")

	def test_the_base_registered_no_on_update_on_the_row(self):
		base_block = self.base_hooks.split('"Timesheet Detail": {', 1)[1].split("},", 1)[0]
		self.assertNotIn("on_update", base_block)
		self.assertIn("after_insert", base_block)

		current_block = source_of(HOOKS_PATH).split('"Timesheet Detail": {', 1)[1].split(
			"},", 1
		)[0]
		self.assertIn("on_update", current_block)

	def test_the_base_ignored_an_on_update_of_a_stored_line(self):
		"""A plain update fires ``on_update``: nothing invalidated the sheet there."""

		self.sheet()["status"] = "Sent"
		self.sheet()["pre_declared_status"] = "Sent"
		doc = harness._direct_detail_doc(self.store, harness.DETAIL, {"hours": 9.5})

		self.base_line_status.settle_direct_detail_change(doc, "validate")
		self.store.tables["Timesheet Detail"][harness.DETAIL]["hours"] = 9.5

		self.assertIsNone(self.base_line_status.settle_direct_detail_change(doc, "on_update"))
		self.assertEqual(self.sheet()["status"], "Sent")

	def insert_row(self, module):
		"""Insert a fresh line on a ``Sent`` sheet whose write is then refused."""

		self.sheet()["status"] = "Sent"
		self.sheet()["pre_declared_status"] = "Sent"
		self.refuse_timesheet_write()
		with self.assertRaises(harness.PermissionError):
			harness.save_direct_detail(
				self.store,
				THIRD_DETAIL,
				module=module,
				event="after_insert",
				parent=harness.TIMESHEET,
				parenttype="Timesheet",
				parentfield="time_logs",
				sales_order=harness.SALES_ORDER,
				hours=3.0,
			)

	def test_the_base_left_the_inserted_row_behind(self):
		"""Its savepoint was taken once the row existed, so the rollback missed it."""

		self.insert_row(self.base_line_status)

		self.assertIn(THIRD_DETAIL, self.store.tables["Timesheet Detail"])
		self.assertEqual(self.sheet()["status"], "Sent")

	def test_the_corrected_cycle_inserts_no_row_at_all(self):
		"""The savepoint dates from ``validate``: the refused settlement takes it back."""

		self.insert_row(self.line_status)

		self.assertNotIn(THIRD_DETAIL, self.store.tables["Timesheet Detail"])


class SentCycleRedControlTest(SentCycleTestCase):
	"""The ``Sent`` cycle is new: at ``dd535db`` none of it existed.

	The ``line_status`` and ``dpae`` modules of that commit are executed here,
	from the commit itself and under the same double, so this is the behaviour
	the package shipped and not a re-reading of its sources: no memorised status,
	a withdrawal answering ``Draft`` over a sheet that was ``Sent``, and a
	business change accepted on a sheet still claiming ``Sent``.
	"""

	@classmethod
	def setUpClass(cls):
		cls.base_line_status = load_source_module(
			"line_status_pre_sent_under_test",
			source_at_commit(PRE_SENT_COMMIT, "hrms/hr/doctype/dpae/line_status.py"),
			LINE_STATUS_PATH,
		)
		cls.base_controller = load_source_module(
			"dpae_pre_sent_under_test",
			source_at_commit(PRE_SENT_COMMIT, "hrms/hr/doctype/dpae/dpae.py"),
			CONTROLLER_PATH,
		)

	def test_the_base_had_no_memorised_status_at_all(self):
		self.assertFalse(hasattr(self.base_line_status, "timesheet_pre_declared_field"))
		self.assertFalse(hasattr(self.base_line_status, "restorable_status"))
		self.assertTrue(hasattr(self.line_status, "timesheet_pre_declared_field"))
		self.assertTrue(hasattr(self.line_status, "restorable_status"))

	def test_the_base_had_no_line_change_hook(self):
		self.assertFalse(hasattr(self.base_line_status, "settle_timesheet_lines"))
		self.assertFalse(hasattr(self.base_line_status, "settle_direct_detail_change"))
		self.assertTrue(hasattr(self.line_status, "settle_timesheet_lines"))

	def test_the_base_accepted_a_business_change_on_a_sent_sheet(self):
		base_doc = self.sheet_doc("Sent", memo="Sent")
		base_doc.time_logs = [self.row(harness.DETAIL, hours=9.5)]
		self.base_line_status.reconcile_timesheet_detail_statuses(base_doc)
		self.assertEqual(base_doc.status, "Sent")

		doc = self.sheet_doc("Sent", memo="Sent")
		doc.time_logs = [self.row(harness.DETAIL, hours=9.5)]
		self.settle(doc)
		self.assertEqual(doc.status, "Draft")

	def test_the_base_promotion_memorised_nothing(self):
		self.use_controller(self.base_controller.DPAE)
		self.declare()
		self.sheet()["status"] = "Sent"
		self.base_controller.sync_timesheet_declared_status(harness.TIMESHEET)

		self.assertEqual(self.sheet()["status"], "Declared")
		self.assertIsNone(self.sheet().get("pre_declared_status"))

	def test_the_base_withdrawal_answered_draft_for_a_sent_sheet(self):
		self.use_controller(self.base_controller.DPAE)
		self.declare()
		self.sheet()["status"] = "Sent"
		self.base_controller.sync_timesheet_declared_status(harness.TIMESHEET)
		# The state a fixed promotion would leave behind: the memo is set, the
		# base simply never reads it.
		self.sheet()["pre_declared_status"] = "Sent"

		self.assertEqual(
			self.base_controller.withdraw_timesheet_declared_status(
				harness.TIMESHEET, undeclared_details=(harness.DETAIL,)
			),
			"Draft",
		)

	def test_the_corrected_withdrawal_restores_sent_on_the_same_state(self):
		self.declare()
		self.sheet()["status"] = "Sent"
		self.sheet()["pre_declared_status"] = "Sent"

		self.assertEqual(self.withdraw(), "Sent")
		self.assertEqual(self.sheet()["status"], "Sent")

	def test_the_base_allowed_a_declared_line_to_be_edited(self):
		"""No refusal existed: the grid change reached the save unchallenged."""

		self.declare()
		self.sheet()["status"] = "Declared"

		base_doc = self.sheet_doc("Declared")
		base_doc.time_logs = [self.row(harness.DETAIL, hours=9.5)]
		self.base_line_status.reconcile_timesheet_detail_statuses(base_doc)
		self.assertEqual(base_doc.status, "Declared")

		doc = self.sheet_doc("Declared")
		doc.time_logs = [self.row(harness.DETAIL, hours=9.5)]
		with self.assertRaises(harness.ValidationError):
			self.settle(doc)


if __name__ == "__main__":
	unittest.main()
