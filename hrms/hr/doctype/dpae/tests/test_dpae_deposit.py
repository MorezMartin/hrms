# License: GNU General Public License v3. See license.txt

"""The multi-selection deposit: test mode, server-side transport, no trust.

``bench`` is not installed on this forge, so this suite replays the offline
harness of the DocType (:mod:`dpae_doctype_harness`), from the repository root:

    python3 -m unittest discover -s hrms/hr/doctype/dpae/tests -p 'test_*.py'

Covered, as the contract requires: the confirmation roles, the bounded and
de-duplicated selection, the statuses that are ignored, the absent transport
that writes nothing, an accepted and a refused answer, the rollback of a failed
confirmation, the aggregate promotion of the parent sheet, the absence of any
secret in the answer and in the flow, and the list view action that asks for a
confirmation, sends names only and reloads the list.
"""

from __future__ import annotations

import importlib
import inspect
import json
import os
import socket
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import dpae_bulk_support as support
import dpae_doctype_harness as harness

STORE = support.STORE
BULK = support.BULK
CONTROLLER = STORE.controller
XML_BUILDER = importlib.import_module("hrms.hr.dpae.xml_builder")

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(TESTS_DIR)))))
LIST_ASSET = os.path.join(REPO_ROOT, "hrms", "hr", "doctype", "dpae", "dpae_list.js")


def forbidden(*args, **kwargs):
	raise AssertionError("network access attempted by the DPAE deposit")


class Recorder:
	"""A local test adapter: it records the flow and answers what it is told.

	It replaces the URSSAF transport for this process only, through
	:func:`hrms.hr.doctype.dpae.bulk.set_deposit_transport`, and it never opens a
	socket — the suite would fail if it did.
	"""

	def __init__(self, answer=None, error=None, before=None):
		self.flows = []
		self.answer = (
			answer if answer is not None else BULK.DepositAnswer(accepted=True, reference="FLUX-FICTIF-0001")
		)
		self.error = error
		self.before = before

	def deposit(self, flow):
		self.flows.append(flow)
		if self.before:
			self.before()
		if self.error:
			raise self.error
		return self.answer


class DepositTestCase(unittest.TestCase):
	"""Common setup: fictive fixtures, no network, HR Manager by default."""

	def setUp(self):
		harness.reset()
		self.store = STORE
		self.bulk = BULK
		self.controller = CONTROLLER
		self._socket = socket.socket
		self._getaddrinfo = socket.getaddrinfo
		socket.socket = forbidden
		socket.getaddrinfo = forbidden

	def tearDown(self):
		socket.socket = self._socket
		socket.getaddrinfo = self._getaddrinfo
		self.bulk.clear_deposit_transport()
		harness.reset()

	def act_as(self, *roles):
		self.store.session_roles = set(roles)

	def sheet(self, name=harness.TIMESHEET):
		return self.store.tables["Timesheet"][name]

	def line(self, name=harness.DETAIL):
		return self.store.tables["Timesheet Detail"][name]

	def declarations(self):
		return self.store.tables[harness.DPAE_DOCTYPE]

	def valid(self, detail=harness.DETAIL):
		"""A complete declaration HR validated: the only status a deposit takes."""

		doc = self.controller.create_from_timesheet_detail(detail)
		for key, value in harness.COMPLETE_DECLARATION.items():
			setattr(doc, key, value)
		doc.status = "Validé"
		doc.save()
		return doc

	def add_line(self, name, parent=harness.TIMESHEET):
		self.store.tables["Timesheet Detail"][name] = {
			"doctype": "Timesheet Detail",
			"name": name,
			"parent": parent,
			"parenttype": "Timesheet",
			"parentfield": "time_logs",
			"sales_order": None,
			"from_time": f"{harness.START_DATE} 13:00:00",
			"to_time": f"{harness.START_DATE} 15:00:00",
			"hours": 2.0,
		}


class TransportGateTest(DepositTestCase):
	"""Without a configured transport, nothing is attempted and nothing is written."""

	def test_no_transport_answers_transport_required(self):
		doc = self.valid()
		result = self.bulk.deposit_dpae_batch(json.dumps([doc.name]))
		self.assertEqual(len(result["results"]), 1)
		self.assertEqual(result["results"][0]["outcome"], "transport_required")
		self.assertEqual(result["results"][0]["status"], "Validé")
		self.assertIn("transport", result["results"][0]["reason"])

	def test_no_transport_writes_nothing(self):
		doc = self.valid()
		self.bulk.deposit_dpae_batch([doc.name])
		self.assertEqual(self.declarations()[doc.name]["status"], "Validé")
		self.assertEqual(self.line()["status"], "Draft")
		self.assertEqual(self.sheet()["status"], "Draft")
		self.assertEqual(self.store.savepoints, {})
		self.assertEqual(self.store.rollbacks, [])
		self.assertEqual(self.store.released_savepoints, [])

	def test_every_selected_declaration_gets_its_own_answer(self):
		first = self.valid(harness.DETAIL)
		second = self.valid(harness.OTHER_DETAIL)
		result = self.bulk.deposit_dpae_batch([first.name, second.name])
		self.assertEqual([row["dpae"] for row in result["results"]], [first.name, second.name])
		for row in result["results"]:
			self.assertEqual(row["outcome"], "transport_required")

	def test_a_truthy_answer_is_not_an_acceptance(self):
		doc = self.valid()
		self.bulk.set_deposit_transport(Recorder(answer=BULK.DepositAnswer(accepted="yes")))
		result = self.bulk.deposit_dpae_batch([doc.name])
		self.assertEqual(result["results"][0]["outcome"], "refused")
		self.assertEqual(self.declarations()[doc.name]["status"], "Validé")

	def test_an_answer_without_an_explicit_flag_is_a_refusal(self):
		doc = self.valid()
		self.bulk.set_deposit_transport(Recorder(answer=object()))
		result = self.bulk.deposit_dpae_batch([doc.name])
		self.assertEqual(result["results"][0]["outcome"], "refused")
		self.assertEqual(self.declarations()[doc.name]["status"], "Validé")

	def test_a_refused_flow_is_not_declared(self):
		doc = self.valid()
		self.bulk.set_deposit_transport(Recorder(answer=BULK.DepositAnswer(accepted=False)))
		result = self.bulk.deposit_dpae_batch([doc.name])
		self.assertEqual(result["results"][0]["outcome"], "refused")
		self.assertEqual(self.declarations()[doc.name]["status"], "Validé")
		self.assertEqual(self.line()["status"], "Draft")

	def test_a_transport_error_leaves_the_previous_status(self):
		doc = self.valid()
		self.bulk.set_deposit_transport(Recorder(error=RuntimeError("ligne coupée")))
		result = self.bulk.deposit_dpae_batch([doc.name])
		self.assertEqual(result["results"][0]["outcome"], "error")
		self.assertEqual(result["results"][0]["status"], "Validé")
		self.assertIn("RuntimeError", result["results"][0]["reason"])
		# The message of a foreign exception is not echoed: it could quote a value.
		self.assertNotIn("ligne coupée", result["results"][0]["reason"])
		self.assertEqual(self.declarations()[doc.name]["status"], "Validé")


class AcceptedAnswerTest(DepositTestCase):
	"""An explicit accepted answer reaches the existing confirmation, and only it."""

	def test_an_accepted_flow_declares_the_declaration(self):
		doc = self.valid()
		self.bulk.set_deposit_transport(Recorder())
		result = self.bulk.deposit_dpae_batch([doc.name])
		self.assertEqual(result["results"][0]["outcome"], "deposited")
		self.assertEqual(result["results"][0]["status"], "Déclaré")
		self.assertEqual(self.declarations()[doc.name]["status"], "Déclaré")

	def test_an_accepted_flow_projects_the_line_and_promotes_the_sheet(self):
		doc = self.valid()
		self.bulk.set_deposit_transport(Recorder())
		self.bulk.deposit_dpae_batch([doc.name])
		self.assertEqual(self.line()["status"], "Declared")
		self.assertEqual(self.sheet()["status"], "Declared")
		self.assertEqual(self.sheet()[self.controller.PRE_DECLARED_STATUS_FIELD], "Draft")

	def test_the_confirmation_releases_its_savepoint(self):
		doc = self.valid()
		self.bulk.set_deposit_transport(Recorder())
		self.bulk.deposit_dpae_batch([doc.name])
		self.assertIn(self.controller.CONFIRMATION_SAVEPOINT, self.store.released_savepoints)
		self.assertEqual(self.store.rollbacks, [])

	def test_the_flow_sent_is_the_test_flow(self):
		doc = self.valid()
		recorder = Recorder()
		self.bulk.set_deposit_transport(recorder)
		self.bulk.deposit_dpae_batch([doc.name])
		self.assertEqual(len(recorder.flows), 1)
		self.assertEqual(XML_BUILDER.read_test_indicator(recorder.flows[0]), "1")

	def test_the_answer_carries_no_secret_and_no_flow(self):
		doc = self.valid()
		self.bulk.set_deposit_transport(Recorder())
		result = self.bulk.deposit_dpae_batch([doc.name])
		payload = json.dumps(result, ensure_ascii=False)
		for secret in (
			harness.FICTIVE_NIR,
			harness.FICTIVE_NIR_KEY,
			harness.FICTIVE_PASSWORD,
			"<FR_DUE_Upload",
			"FLUX-FICTIF-0001",
		):
			with self.subTest(secret=secret):
				self.assertNotIn(secret, payload)
		for word in ("nir", "motdepasse", "password", "token", "jeton"):
			self.assertNotIn(word, payload.lower())


class StatusEligibilityTest(DepositTestCase):
	"""Only ``Validé`` is deposited; the other statuses are ignored with a motif."""

	def test_the_other_statuses_are_skipped(self):
		doc = self.controller.create_from_timesheet_detail(harness.DETAIL)
		recorder = Recorder()
		self.bulk.set_deposit_transport(recorder)
		for status in ("Brouillon", "Test", "Déclaré"):
			with self.subTest(status=status):
				harness.reset()
				doc = self.controller.create_from_timesheet_detail(harness.DETAIL)
				self.declarations()[doc.name]["status"] = status
				result = self.bulk.deposit_dpae_batch([doc.name])
				self.assertEqual(result["results"][0]["outcome"], "skipped")
				self.assertIn(status, result["results"][0]["reason"])
				self.assertEqual(self.declarations()[doc.name]["status"], status)
		self.assertEqual(recorder.flows, [])

	def test_an_unknown_declaration_is_reported_without_raising(self):
		doc = self.valid()
		result = self.bulk.deposit_dpae_batch(["DPAE-INCONNU", doc.name])
		self.assertEqual(result["results"][0]["outcome"], "error")
		self.assertIn("n'existe pas", result["results"][0]["reason"])
		self.assertEqual(result["results"][1]["outcome"], "transport_required")

	def test_the_stored_status_wins_over_the_document(self):
		"""A document whose in-memory status was forced is not trusted."""

		doc = self.valid()
		stored = self.declarations()[doc.name]
		stored["status"] = "Déclaré"
		result = self.bulk.deposit_dpae_batch([doc.name])
		self.assertEqual(result["results"][0]["outcome"], "skipped")
		self.assertEqual(result["results"][0]["status"], "Déclaré")


class SelectionTest(DepositTestCase):
	"""A bounded, de-duplicated, non-empty selection of names and nothing else."""

	def test_duplicates_are_deposited_once(self):
		doc = self.valid()
		recorder = Recorder()
		self.bulk.set_deposit_transport(recorder)
		result = self.bulk.deposit_dpae_batch([doc.name, doc.name, doc.name])
		self.assertEqual(len(result["results"]), 1)
		self.assertEqual(len(recorder.flows), 1)

	def test_an_empty_selection_is_refused(self):
		for value in ([], "", "[]"):
			with self.subTest(value=value):
				with self.assertRaises(harness.ValidationError) as raised:
					self.bulk.deposit_dpae_batch(value)
				self.assertIn("names", str(raised.exception))

	def test_a_malformed_selection_is_refused(self):
		with self.assertRaises(harness.ValidationError) as raised:
			self.bulk.deposit_dpae_batch("{pas du json")
		self.assertIn("names", str(raised.exception))

	def test_a_selection_that_is_not_a_list_is_refused(self):
		with self.assertRaises(harness.ValidationError):
			self.bulk.deposit_dpae_batch({"name": harness.DETAIL})

	def test_a_selection_over_the_bound_is_refused(self):
		names = [f"DPAE-2026-{index:05d}" for index in range(self.bulk.MAX_BATCH_NAMES + 1)]
		with self.assertRaises(harness.ValidationError) as raised:
			self.bulk.deposit_dpae_batch(names)
		self.assertIn(str(self.bulk.MAX_BATCH_NAMES), str(raised.exception))

	def test_a_json_string_list_is_accepted(self):
		doc = self.valid()
		result = self.bulk.deposit_dpae_batch(json.dumps([doc.name]))
		self.assertEqual(result["results"][0]["dpae"], doc.name)

	def test_the_endpoint_accepts_names_only(self):
		self.assertEqual(list(inspect.signature(self.bulk.deposit_dpae_batch).parameters), ["names"])


class PermissionTest(DepositTestCase):
	"""``CONFIRMATION_ROLES`` only, and the transport is not reachable from a request."""

	def test_hr_manager_and_system_manager_may_deposit(self):
		for role in ("HR Manager", "System Manager"):
			with self.subTest(role=role):
				harness.reset()
				doc = self.valid()
				self.act_as(role)
				result = self.bulk.deposit_dpae_batch([doc.name])
				self.assertEqual(result["results"][0]["outcome"], "transport_required")

	def test_hr_user_cannot_deposit(self):
		doc = self.valid()
		self.act_as("HR User")
		with self.assertRaises(harness.PermissionError):
			self.bulk.deposit_dpae_batch([doc.name])
		self.assertEqual(self.declarations()[doc.name]["status"], "Validé")

	def test_the_endpoint_is_whitelisted(self):
		self.assertTrue(getattr(self.bulk.deposit_dpae_batch, "whitelisted", False))

	def test_the_transport_injection_is_not_whitelisted(self):
		self.assertFalse(getattr(self.bulk.set_deposit_transport, "whitelisted", False))
		self.assertFalse(getattr(self.bulk.clear_deposit_transport, "whitelisted", False))

	def test_the_confirmation_proof_is_not_whitelisted(self):
		self.assertFalse(getattr(self.controller.confirm_declaration, "whitelisted", False))


class RollbackTest(DepositTestCase):
	"""A failure annuls that declaration, leaves its status, and the others run."""

	def test_a_promotion_failure_rolls_the_confirmation_back(self):
		doc = self.valid()

		def refuse(timesheet):
			raise harness.PermissionError("écriture refusée sur la feuille")

		# The promotion is the last step of the confirmation: its refusal has to
		# take the stored ``Déclaré`` back through the confirmation savepoint.
		real = self.controller.sync_timesheet_declared_status
		self.controller.sync_timesheet_declared_status = refuse
		self.addCleanup(setattr, self.controller, "sync_timesheet_declared_status", real)

		self.bulk.set_deposit_transport(Recorder())
		result = self.bulk.deposit_dpae_batch([doc.name])
		self.assertEqual(result["results"][0]["outcome"], "error")
		self.assertEqual(result["results"][0]["status"], "Validé")
		self.assertEqual(self.declarations()[doc.name]["status"], "Validé")
		self.assertEqual(self.line()["status"], "Draft")
		self.assertEqual(self.sheet()["status"], "Draft")
		self.assertIn(self.controller.CONFIRMATION_SAVEPOINT, self.store.rollbacks)

	def test_a_refused_validation_writes_nothing(self):
		doc = self.valid()

		def sabotage():
			# The declaration the confirmation is about to re-validate loses its
			# establishment: ``confirm_declaration`` refuses before writing.
			self.store.tables[harness.ETABLISSEMENT_DOCTYPE].pop(harness.ETABLISSEMENT, None)

		self.bulk.set_deposit_transport(Recorder(before=sabotage))
		result = self.bulk.deposit_dpae_batch([doc.name])
		self.assertEqual(result["results"][0]["outcome"], "error")
		self.assertEqual(result["results"][0]["status"], "Validé")
		self.assertIn("etablissement", result["results"][0]["reason"])
		self.assertEqual(self.declarations()[doc.name]["status"], "Validé")
		self.assertEqual(self.line()["status"], "Draft")
		self.assertEqual(self.sheet()["status"], "Draft")

	def test_a_failure_does_not_stop_the_others(self):
		first = self.valid(harness.DETAIL)
		second = self.valid(harness.OTHER_DETAIL)

		class Flaky(Recorder):
			def deposit(self, flow):
				self.flows.append(flow)
				if len(self.flows) == 1:
					raise RuntimeError("premier flux perdu")
				return BULK.DepositAnswer(accepted=True)

		self.bulk.set_deposit_transport(Flaky())
		result = self.bulk.deposit_dpae_batch([first.name, second.name])
		self.assertEqual(result["results"][0]["outcome"], "error")
		self.assertEqual(result["results"][0]["status"], "Validé")
		self.assertEqual(result["results"][1]["outcome"], "deposited")
		self.assertEqual(self.declarations()[first.name]["status"], "Validé")
		self.assertEqual(self.declarations()[second.name]["status"], "Déclaré")


class AggregatePromotionTest(DepositTestCase):
	"""The parent sheet is promoted only once every one of its lines is covered."""

	def test_the_parent_waits_for_the_last_line(self):
		self.add_line("dpae-line-0003")
		first = self.valid(harness.DETAIL)
		second = self.valid("dpae-line-0003")

		self.bulk.set_deposit_transport(Recorder())
		self.bulk.deposit_dpae_batch([first.name])
		self.assertEqual(self.sheet()["status"], "Draft")
		self.assertEqual(self.line(harness.DETAIL)["status"], "Declared")

		self.bulk.deposit_dpae_batch([second.name])
		self.assertEqual(self.sheet()["status"], "Declared")
		self.assertEqual(self.line("dpae-line-0003")["status"], "Declared")

	def test_a_sheet_with_an_uncovered_line_is_not_promoted(self):
		self.add_line("dpae-line-0003")
		first = self.valid(harness.DETAIL)
		self.bulk.set_deposit_transport(Recorder())
		self.bulk.deposit_dpae_batch([first.name])
		self.assertEqual(self.sheet()["status"], "Draft")
		self.assertEqual(self.line("dpae-line-0003").get("status", "Draft"), "Draft")


class ListAssetTest(DepositTestCase):
	"""The DPAE list: settings, one action, a confirmation, then a reload."""

	def test_the_list_carries_its_settings(self):
		with open(LIST_ASSET, encoding="utf-8") as handle:
			source = handle.read()
		self.assertIn('frappe.listview_settings["DPAE"]', source)
		self.assertIn("get_indicator", source)

	def test_the_list_offers_the_multi_selection_deposit(self):
		source = self.asset()
		self.assertIn("add_action_item", source)
		self.assertIn("hrms.hr.doctype.dpae.bulk.deposit_dpae_batch", source)
		self.assertIn("listview.get_checked_items()", source)

	def test_the_action_asks_for_a_confirmation_first(self):
		self.assertIn("frappe.confirm(", self.asset())

	def test_the_action_sends_only_the_selected_names(self):
		source = self.asset()
		self.assertIn("args: { names: JSON.stringify(names) }", source)

	def test_the_action_shows_one_status_per_dpae_and_reloads(self):
		source = self.asset()
		self.assertIn("row.status", source)
		self.assertIn("row.reason", source)
		self.assertIn("listview.refresh()", source)

	def test_the_action_is_gated_on_the_confirmation_roles(self):
		source = self.asset()
		self.assertIn('"HR Manager"', source)
		self.assertIn('"System Manager"', source)
		self.assertIn("can_confirm_dpae()", source)

	def test_the_list_asset_names_no_secret(self):
		source = self.asset().lower()
		for word in ("nir", "password", "mot de passe", "motdepasse", "token", "jeton"):
			with self.subTest(word=word):
				self.assertNotIn(word, source)
		self.assertNotIn("console.log", self.asset())

	def asset(self):
		with open(LIST_ASSET, encoding="utf-8") as handle:
			return handle.read()


if __name__ == "__main__":
	unittest.main()
