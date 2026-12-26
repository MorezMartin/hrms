# License: GNU General Public License v3. See license.txt

"""The three protections the review of ``dd8112d`` found missing, probed.

``bench`` is not installed on this forge, so this suite replays the offline
harness (:mod:`dpae_doctype_harness`) and the bulk module of the double
(:mod:`dpae_bulk_support`), from the repository root:

    python3 -m unittest discover -s hrms/hr/doctype/dpae/tests -p 'test_*.py'

Three defects, three families of probes — and each is probed at the layer that
must catch it, not only at the outermost one:

1. **The attempt is not a document.** A desk session cannot create, edit or
   delete one: the DocType grants no ``create``/``write``/``delete`` to any role,
   so the form and the REST API are refused. But ``frappe.permissions`` lets the
   built-in ``Administrator`` through every role check and
   ``Document.has_permission`` short-circuits on ``flags.ignore_permissions``, so
   the suite also plays those two shortcuts and shows the controller refusing
   them: a write without the module's private token, a state change the machine
   does not have, a change of ``dpae``/``attempt_key``/``payload_hash``.
2. **A locking read on an API that supports it.** ``frappe.db.get_all`` ends in
   ``DatabaseQuery.execute``, whose signature has no ``for_update``; the double
   now raises the server's ``TypeError`` for it, the module reads with
   ``frappe.db.get_values(..., for_update=True)``, and the two signatures are
   compared with the Frappe source when this forge holds one.
3. **One savepoint around the whole confirmation.** ``record_confirmed`` used to
   run after ``confirm_declaration`` released its savepoint: a refusal there left
   a ``Déclaré`` declaration beside an ``AcceptedPendingConfirmation`` attempt,
   which no resumption can repair. The suite forces that exact failure, on the
   deposit path and on the resumption path, and checks what is left.

Every fixture is fictive and no test opens a socket.
"""

from __future__ import annotations

import inspect
import os
import re
import socket
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import dpae_bulk_support as support
import dpae_doctype_harness as harness
import frappe_source

STORE = support.STORE
BULK = support.BULK
CONTROLLER = STORE.controller
ATTEMPTS = STORE.attempts
ATTEMPT_CONTROLLER = STORE.controllers[harness.ATTEMPT_DOCTYPE]

ATTEMPT_DOCTYPE = harness.ATTEMPT_DOCTYPE
DPAE_DOCTYPE = harness.DPAE_DOCTYPE

#: A raw answer of the service, as the socket would deliver it.
RAW_BODY = b"<Retour><idFlux>FLUX-FICTIF-0001</idFlux><statut>accepte</statut></Retour>"

#: The reference the local validator hands back for an accepted answer.
REFERENCE = "RETOUR-FICTIF-0001"


def forbidden(*args, **kwargs):
	raise AssertionError("network access attempted by the attempt-protection suite")


class Transport:
	"""A local transport double: it records the flow, then answers or raises."""

	#: The double declares the establishment it serves: the batch resolves the
	#: adapter from the declaration's stored establishment and refuses an
	#: adapter that names none.
	etablissement = harness.ETABLISSEMENT

	def __init__(self, response=None, error=None, before=None):
		self.flows = []
		self.response = response if response is not None else BULK.DepositResponse(200, {}, RAW_BODY)
		self.error = error
		self.before = before

	def deposit(self, flow):
		self.flows.append(flow)
		if self.before:
			self.before()
		if self.error:
			raise self.error
		return self.response


class Validator:
	"""A response-contract validator: the second, independent piece of the gate."""

	def __init__(self, verdict=None, error=None):
		self.seen = []
		self.verdict = (
			verdict
			if verdict is not None
			else BULK.DepositVerdict(accepted=True, reference=REFERENCE)
		)
		self.error = error

	def __call__(self, response, doc):
		self.seen.append((response, doc))
		if self.error:
			raise self.error
		return self.verdict


class ProtectionTestCase(unittest.TestCase):
	"""Fictive fixtures, no network, one frappe double shared with the socle."""

	def setUp(self):
		harness.reset()
		self.store = STORE
		self.bulk = BULK
		self.attempts = ATTEMPTS
		self._socket = socket.socket
		self._getaddrinfo = socket.getaddrinfo
		socket.socket = forbidden
		socket.getaddrinfo = forbidden

	def tearDown(self):
		socket.socket = self._socket
		socket.getaddrinfo = self._getaddrinfo
		self.bulk.clear_deposit_transport()
		self.bulk.clear_deposit_validator()
		harness.reset()

	# -- fixtures ------------------------------------------------------------
	def valid(self, detail=harness.DETAIL):
		"""A complete declaration HR validated: the only status a deposit takes."""

		doc = CONTROLLER.create_from_timesheet_detail(detail)
		for key, value in harness.COMPLETE_DECLARATION.items():
			setattr(doc, key, value)
		doc.status = "Validé"
		doc.save()
		return doc

	def arm(self, transport=None, validator=None):
		transport = transport if transport is not None else Transport()
		validator = validator if validator is not None else Validator()
		self.bulk.set_deposit_transport(transport)
		self.bulk.set_deposit_validator(validator)
		return transport, validator

	def deposit(self, name):
		return self.bulk.deposit_dpae_batch([name])["results"][0]

	def rows(self):
		return self.store.tables.get(ATTEMPT_DOCTYPE, {})

	def only_row(self):
		rows = self.rows()
		self.assertEqual(len(rows), 1, rows)
		return next(iter(rows.values()))

	def state(self):
		return self.only_row()["state"]

	def declaration_status(self, name):
		return self.store.tables[DPAE_DOCTYPE][name]["status"]

	def line(self, name=harness.DETAIL):
		return self.store.tables["Timesheet Detail"][name]

	def sheet(self, name=harness.TIMESHEET):
		return self.store.tables["Timesheet"][name]

	def sent_unknown_attempt(self):
		"""An attempt of a stored declaration, committed as ``SentUnknown``.

		The state a lost answer leaves behind: the row exists, it says a flow may
		be at the service, and it is exactly what a hand edit would try to turn
		into ``Confirmed``.
		"""

		doc = self.valid()
		attempt = self.attempts.open_attempt(doc)
		self.attempts.register_send(attempt)
		return doc, self.store.get_doc(ATTEMPT_DOCTYPE, attempt.name)


class DeskCannotWriteTest(ProtectionTestCase):
	"""No role can create, edit or delete an attempt, through the form or the API."""

	def test_no_role_grants_create_write_or_delete(self):
		"""The DocType itself grants nothing but reading: form and API both refuse."""

		for permission in self.store.metadata[ATTEMPT_DOCTYPE]["permissions"]:
			with self.subTest(role=permission["role"]):
				self.assertIsNone(permission.get("create"))
				self.assertIsNone(permission.get("write"))
				self.assertIsNone(permission.get("delete"))
				self.assertTrue(permission.get("read"))

	def test_every_desk_role_is_refused_the_write_and_the_delete(self):
		for role in ("System Manager", "HR Manager", "HR User"):
			with self.subTest(role=role):
				self.store.session_roles = {role}
				self.assertTrue(self.store.has_permission(ATTEMPT_DOCTYPE, "read"))
				for operation in ("create", "write", "delete"):
					self.assertFalse(
						self.store.has_permission(ATTEMPT_DOCTYPE, operation),
						f"{role} should not be able to {operation} an attempt",
					)

	def test_a_desk_edit_of_sent_unknown_to_confirmed_is_refused(self):
		"""The probe the review ran: ``SentUnknown`` → ``Confirmed`` by hand."""

		_doc, attempt = self.sent_unknown_attempt()
		self.assertEqual(attempt.state, "SentUnknown")

		attempt.state = "Confirmed"
		with self.assertRaises(harness.PermissionError):
			attempt.save()

		self.assertEqual(self.state(), "SentUnknown")

	def test_the_administrator_shortcut_does_not_open_the_door(self):
		"""``flags.ignore_permissions`` passes Frappe's role check — not this one."""

		_doc, attempt = self.sent_unknown_attempt()
		attempt.flags.ignore_permissions = True
		attempt.state = "Confirmed"
		with self.assertRaises(harness.ValidationError) as raised:
			attempt.save()
		self.assertIn("côté serveur", str(raised.exception))
		self.assertEqual(self.state(), "SentUnknown")

	def test_a_state_change_outside_the_machine_is_refused_with_the_token(self):
		"""Even the module's own write path cannot jump ``SentUnknown`` → ``Confirmed``."""

		_doc, attempt = self.sent_unknown_attempt()
		self.attempts.authorise_write(attempt)
		attempt.state = "Confirmed"
		with self.assertRaises(harness.ValidationError) as raised:
			attempt.save()
		self.assertIn("transition", str(raised.exception))
		self.assertEqual(self.state(), "SentUnknown")

	def test_a_confirmed_attempt_is_terminal_even_for_the_module(self):
		doc = self.valid()
		attempt = self.attempts.open_attempt(doc)
		self.attempts.register_send(attempt)
		self.attempts.record_accepted(attempt, reference=REFERENCE)
		self.attempts.record_confirmed(attempt)
		self.assertEqual(self.state(), "Confirmed")

		reloaded = self.store.get_doc(ATTEMPT_DOCTYPE, attempt.name)
		self.attempts.authorise_write(reloaded)
		reloaded.state = "SentUnknown"
		with self.assertRaises(harness.ValidationError):
			reloaded.save()
		self.assertEqual(self.state(), "Confirmed")

	def test_the_attempt_key_cannot_be_moved(self):
		_doc, attempt = self.sent_unknown_attempt()
		self.attempts.authorise_write(attempt)
		attempt.attempt_key = "DPAE-2026-00001:cle-forgee"
		with self.assertRaises(harness.ValidationError) as raised:
			attempt.save()
		self.assertIn("attempt_key", str(raised.exception))
		self.assertNotEqual(self.only_row()["attempt_key"], "DPAE-2026-00001:cle-forgee")

	def test_the_payload_hash_cannot_be_moved(self):
		_doc, attempt = self.sent_unknown_attempt()
		before = self.only_row()["payload_hash"]
		self.attempts.authorise_write(attempt)
		attempt.payload_hash = "0" * 64
		with self.assertRaises(harness.ValidationError) as raised:
			attempt.save()
		self.assertIn("payload_hash", str(raised.exception))
		self.assertEqual(self.only_row()["payload_hash"], before)

	def test_the_declaration_a_row_points_at_cannot_be_moved(self):
		_doc, attempt = self.sent_unknown_attempt()
		self.attempts.authorise_write(attempt)
		attempt.dpae = "DPAE-2026-99999"
		with self.assertRaises(harness.ValidationError) as raised:
			attempt.save()
		self.assertIn("dpae", str(raised.exception))

	def test_a_new_row_cannot_be_created_by_the_api(self):
		doc = self.store.new_doc(
			ATTEMPT_DOCTYPE,
			dpae="DPAE-2026-00001",
			attempt_key="cle-forgee:hash",
			payload_hash="h",
			state="Confirmed",
		)
		with self.assertRaises(harness.PermissionError):
			doc.insert()
		self.assertEqual(self.rows(), {})

	def test_a_row_cannot_be_deleted(self):
		_doc, attempt = self.sent_unknown_attempt()
		with self.assertRaises(harness.PermissionError):
			attempt.delete()
		self.assertEqual(len(self.rows()), 1)

	def test_on_trash_refuses_even_with_the_permission_bypassed(self):
		"""The hook is the second line: it refuses the row itself."""

		_doc, attempt = self.sent_unknown_attempt()
		attempt.flags.ignore_permissions = True
		with self.assertRaises(harness.ValidationError) as raised:
			attempt.delete()
		self.assertIn("supprime", str(raised.exception))
		self.assertEqual(len(self.rows()), 1)

	def test_the_controller_refuses_a_write_without_the_token(self):
		doc = self.store.new_doc(
			ATTEMPT_DOCTYPE, dpae="DPAE-2026-00001", attempt_key="k", payload_hash="h"
		)
		doc.state = "Prepared"
		doc.flags.ignore_permissions = True
		with self.assertRaises(harness.ValidationError) as raised:
			doc.insert()
		self.assertIn("côté serveur", str(raised.exception))
		self.assertEqual(self.rows(), {})

	def test_the_module_writes_with_its_token(self):
		"""The gate is usable: the deposit creates, moves and confirms its row."""

		doc = self.valid()
		self.arm()
		result = self.deposit(doc.name)
		self.assertEqual(result["outcome"], "deposited")
		self.assertEqual(self.state(), "Confirmed")
		self.assertEqual(self.declaration_status(doc.name), "Déclaré")

	def test_the_token_is_not_a_name_a_caller_can_reproduce(self):
		"""A truthy look-alike is not the token: the comparison is an identity."""

		_doc, attempt = self.sent_unknown_attempt()
		attempt.flags.ignore_permissions = True
		for value in (True, "attempt_write", object(), ATTEMPTS._ATTEMPT_WRITE.__class__):
			with self.subTest(value=str(value)):
				attempt.flags.attempt_write = value
				attempt.state = "SentUnknown"
				with self.assertRaises(harness.ValidationError):
					attempt.save()
		self.assertEqual(self.state(), "SentUnknown")


class LockingApiTest(ProtectionTestCase):
	"""``for_update`` on an API that supports it, checked with the Frappe source."""

	def test_get_all_refuses_for_update_as_the_server_does(self):
		"""The double is no longer more permissive than ``DatabaseQuery.execute``."""

		with self.assertRaises(TypeError) as raised:
			self.store.db.get_all(ATTEMPT_DOCTYPE, for_update=True)
		self.assertIn("for_update", str(raised.exception))

	def test_get_values_locks_the_rows_it_returns(self):
		_doc, attempt = self.sent_unknown_attempt()
		self.store.lock_reads.clear()
		rows = self.store.db.get_values(
			ATTEMPT_DOCTYPE,
			filters={"state": "SentUnknown"},
			fieldname=["name", "state"],
			as_dict=True,
			for_update=True,
		)
		self.assertEqual([row["name"] for row in rows], [attempt.name])
		self.assertIn((ATTEMPT_DOCTYPE, attempt.name), self.store.lock_reads)

	def test_find_unfinished_reads_with_get_values_and_a_lock(self):
		_doc, attempt = self.sent_unknown_attempt()
		self.store.locked_reads.clear()
		found = self.attempts.find_unfinished(attempt.dpae, for_update=True)
		self.assertEqual(found["name"], attempt.name)
		self.assertTrue(
			any(doctype == ATTEMPT_DOCTYPE for doctype, _filters in self.store.locked_reads),
			self.store.locked_reads,
		)

	def test_no_source_call_passes_for_update_to_get_all(self):
		"""The call that raised on the server cannot come back unnoticed."""

		source = _read(
			os.path.join(
				os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "attempts.py"
			)
		)
		offenders = re.findall(r"get_all\((?:[^()]|\([^()]*\))*for_update", source)
		self.assertEqual(offenders, [])

	def test_the_double_signature_mirrors_the_server_one(self):
		parameters = inspect.signature(self.store.db.get_values).parameters
		self.assertIn("for_update", parameters)
		self.assertIn("fieldname", parameters)
		self.assertIn("as_dict", parameters)
		self.assertNotIn("for_update", inspect.signature(self.store.db.get_all).parameters)

	def test_the_frappe_source_agrees_when_this_forge_holds_it(self):
		"""``get_values`` takes ``for_update``; ``execute`` does not.

		Read from the local ``frappe`` tree, not assumed: the rejection of
		``dd8112d`` was precisely a keyword the server's signature never had.
		When no tree is reachable in this environment the check is skipped and the
		static one above still stands.
		"""

		root = _frappe_root()
		if root is None:
			self.skipTest("no frappe source tree reachable from this environment")

		database = _read(os.path.join(root, "database", "database.py"))
		self.assertIn("for_update", _parameters_of(database, "get_values"))
		query = _read(os.path.join(root, "model", "qb_query.py"))
		self.assertNotIn("for_update", _parameters_of(query, "execute"))


class AtomicConfirmationTest(ProtectionTestCase):
	"""A confirmation and its attempt write land together, or not at all."""

	def refuse_record_confirmed(self):
		"""Patch ``record_confirmed`` to fail *after* the declaration was saved."""

		def refuse(_attempt):
			raise harness.FrappeException("écriture finale refusée")

		return mock.patch.object(self.attempts, "record_confirmed", side_effect=refuse)

	def refuse_release(self):
		"""Make ``release_savepoint`` fail for the deposit's own savepoint only.

		``confirm_declaration`` releases an inner savepoint of its own; that one
		still succeeds here, so what the test exercises is precisely the outer
		release — the one the deposit owns and used to call from the ``else``
		branch of a ``try``, where no ``except`` of that ``try`` can see it.
		"""

		target = self.bulk.DEPOSIT_CONFIRMATION_SAVEPOINT
		real = self.store.db.release_savepoint

		def refuse(save_point):
			if save_point == target:
				raise harness.FrappeException("libération du savepoint refusée")
			return real(save_point)

		return mock.patch.object(self.store.db, "release_savepoint", side_effect=refuse)

	def test_a_failed_record_confirmed_restores_the_declaration_and_the_parent(self):
		"""The defect of ``bulk.py:983``: ``Déclaré`` next to a pending attempt."""

		doc = self.valid()
		transport, _validator = self.arm()

		with self.refuse_record_confirmed():
			result = self.deposit(doc.name)

		self.assertEqual(len(transport.flows), 1)
		self.assertEqual(result["outcome"], "error")
		self.assertIn(result["reason"], self.bulk.REASONS.values())

		# The whole act came back: no ``Déclaré`` left beside a pending attempt.
		self.assertEqual(self.declaration_status(doc.name), "Validé")
		self.assertEqual(self.line()["status"], "Draft")
		self.assertEqual(self.sheet()["status"], "Draft")
		self.assertEqual(self.state(), "AcceptedPendingConfirmation")
		self.assertIn(self.bulk.DEPOSIT_CONFIRMATION_SAVEPOINT, self.store.rollbacks)

	def test_a_write_that_fails_mid_save_restores_the_declaration(self):
		"""The failing write is the attempt's own ``save``, not a stub in front.

		``record_confirmed`` reaches the database through ``doc.save()``, so the
		refusal is placed *inside* that write: the row is refused after the
		declaration, its projection and the parent promotion already ran. A
		savepoint that only wrapped a call returning before the write would
		leave the three of them written.
		"""

		doc = self.valid()
		transport, _validator = self.arm()

		real = self.store.insert

		def failing(document):
			if (
				getattr(document, "doctype", None) == ATTEMPT_DOCTYPE
				and getattr(document, "state", None) == "Confirmed"
			):
				raise harness.FrappeException("écriture refusée par la base")
			return real(document)

		with mock.patch.object(self.store, "insert", side_effect=failing):
			result = self.deposit(doc.name)

		self.assertEqual(len(transport.flows), 1)
		self.assertEqual(result["outcome"], "error")
		self.assertEqual(self.declaration_status(doc.name), "Validé")
		self.assertEqual(self.line()["status"], "Draft")
		self.assertEqual(self.sheet()["status"], "Draft")
		self.assertEqual(self.state(), "AcceptedPendingConfirmation")
		self.assertIn(self.bulk.DEPOSIT_CONFIRMATION_SAVEPOINT, self.store.rollbacks)

	def test_the_confirmation_savepoint_is_released_on_success(self):
		doc = self.valid()
		self.arm()
		result = self.deposit(doc.name)

		self.assertEqual(result["outcome"], "deposited")
		self.assertIn(self.bulk.DEPOSIT_CONFIRMATION_SAVEPOINT, self.store.released_savepoints)
		self.assertNotIn(self.bulk.DEPOSIT_CONFIRMATION_SAVEPOINT, self.store.rollbacks)

	def test_the_confirmation_savepoint_survives_the_acceptance_commit(self):
		"""It is opened *after* the acceptance commit, and still rolls back.

		A commit releases the savepoints of the transaction: a savepoint opened
		before ``AcceptedPendingConfirmation`` was committed would be gone, the
		rollback would restore nothing, and the declaration would stay
		``Déclaré``. The failure is forced here to prove it does not.
		"""

		doc = self.valid()
		self.arm()

		with self.refuse_record_confirmed():
			self.deposit(doc.name)

		self.assertEqual(self.declaration_status(doc.name), "Validé")
		self.assertIn(self.bulk.DEPOSIT_CONFIRMATION_SAVEPOINT, self.store.rollbacks)

	def test_a_failure_after_a_lost_answer_still_restores_the_declaration(self):
		"""The same act, reached through the resumption, with no new flow."""

		doc = self.valid()
		establishment = dict(
			self.store.tables[harness.ETABLISSEMENT_DOCTYPE][harness.ETABLISSEMENT]
		)

		def sabotage():
			self.store.tables[harness.ETABLISSEMENT_DOCTYPE].pop(harness.ETABLISSEMENT, None)

		transport = Transport(before=sabotage)
		self.arm(transport=transport)
		first = self.deposit(doc.name)

		# The acceptance was recorded, the local confirmation refused.
		self.assertEqual(first["outcome"], "error")
		self.assertEqual(self.state(), "AcceptedPendingConfirmation")
		self.assertEqual(self.declaration_status(doc.name), "Validé")
		self.assertEqual(len(transport.flows), 1)

		self.store.tables[harness.ETABLISSEMENT_DOCTYPE][harness.ETABLISSEMENT] = establishment
		self.store.rollbacks.clear()

		with self.refuse_record_confirmed():
			second = self.deposit(doc.name)

		# No new flow — the resumption confirms from the stored reference — and
		# the whole act came back again.
		self.assertEqual(len(transport.flows), 1)
		self.assertEqual(second["outcome"], "error")
		self.assertEqual(self.declaration_status(doc.name), "Validé")
		self.assertEqual(self.line()["status"], "Draft")
		self.assertEqual(self.sheet()["status"], "Draft")
		self.assertEqual(self.state(), "AcceptedPendingConfirmation")
		self.assertIn(self.bulk.DEPOSIT_CONFIRMATION_SAVEPOINT, self.store.rollbacks)

	def test_the_resumption_confirms_once_the_write_works_again(self):
		"""The state left by the failure is recoverable, without resending."""

		doc = self.valid()
		establishment = dict(
			self.store.tables[harness.ETABLISSEMENT_DOCTYPE][harness.ETABLISSEMENT]
		)

		def sabotage():
			self.store.tables[harness.ETABLISSEMENT_DOCTYPE].pop(harness.ETABLISSEMENT, None)

		transport = Transport(before=sabotage)
		self.arm(transport=transport)
		self.deposit(doc.name)
		self.store.tables[harness.ETABLISSEMENT_DOCTYPE][harness.ETABLISSEMENT] = establishment

		with self.refuse_record_confirmed():
			self.deposit(doc.name)
		self.assertEqual(self.state(), "AcceptedPendingConfirmation")

		third = self.deposit(doc.name)

		self.assertEqual(len(transport.flows), 1)
		self.assertEqual(third["outcome"], "confirmation_resumed")
		self.assertEqual(self.state(), "Confirmed")
		self.assertEqual(self.declaration_status(doc.name), "Déclaré")
		self.assertEqual(self.line()["status"], "Declared")
		self.assertEqual(self.sheet()["status"], "Declared")

	def test_a_failed_release_rolls_the_whole_act_back(self):
		"""A refused ``release_savepoint`` is a failure of the act, not a footnote.

		``close()`` used to run in the ``else`` branch of the ``try``: an
		exception raised there is not seen by that ``try``'s ``except`` clauses,
		so nothing rolled back and the declaration stayed ``Déclaré`` beside an
		attempt still ``AcceptedPendingConfirmation``.
		"""

		doc = self.valid()
		transport, _validator = self.arm()

		with self.refuse_release():
			result = self.deposit(doc.name)

		self.assertEqual(len(transport.flows), 1)
		self.assertEqual(result["outcome"], "error")
		self.assertIn(result["reason"], self.bulk.REASONS.values())
		# No ``Déclaré`` left, and the parent not promoted either.
		self.assertEqual(self.declaration_status(doc.name), "Validé")
		self.assertEqual(self.line()["status"], "Draft")
		self.assertEqual(self.sheet()["status"], "Draft")
		self.assertEqual(self.state(), "AcceptedPendingConfirmation")
		self.assertIn(self.bulk.DEPOSIT_CONFIRMATION_SAVEPOINT, self.store.rollbacks)

	def test_a_failed_release_on_the_resumption_restores_the_act(self):
		"""The same refusal, reached through the resumption, with no new flow."""

		doc = self.valid()
		establishment = dict(
			self.store.tables[harness.ETABLISSEMENT_DOCTYPE][harness.ETABLISSEMENT]
		)

		def sabotage():
			self.store.tables[harness.ETABLISSEMENT_DOCTYPE].pop(harness.ETABLISSEMENT, None)

		transport = Transport(before=sabotage)
		self.arm(transport=transport)
		first = self.deposit(doc.name)

		self.assertEqual(first["outcome"], "error")
		self.assertEqual(self.state(), "AcceptedPendingConfirmation")

		self.store.tables[harness.ETABLISSEMENT_DOCTYPE][harness.ETABLISSEMENT] = establishment
		self.store.rollbacks.clear()

		with self.refuse_release():
			second = self.deposit(doc.name)

		self.assertEqual(len(transport.flows), 1)
		self.assertEqual(second["outcome"], "error")
		self.assertEqual(self.declaration_status(doc.name), "Validé")
		self.assertEqual(self.line()["status"], "Draft")
		self.assertEqual(self.sheet()["status"], "Draft")
		self.assertEqual(self.state(), "AcceptedPendingConfirmation")
		self.assertIn(self.bulk.DEPOSIT_CONFIRMATION_SAVEPOINT, self.store.rollbacks)

	def test_a_failed_release_leaves_the_deposit_resumable(self):
		"""What the rollback preserves: the acceptance, so no flow is re-sent."""

		doc = self.valid()
		transport, _validator = self.arm()

		with self.refuse_release():
			self.deposit(doc.name)

		self.assertEqual(self.state(), "AcceptedPendingConfirmation")
		self.assertEqual(len(transport.flows), 1)

		# The reference survived the rollback, so the retry confirms locally.
		third = self.deposit(doc.name)

		self.assertEqual(len(transport.flows), 1)
		self.assertEqual(third["outcome"], "confirmation_resumed")
		self.assertEqual(self.state(), "Confirmed")
		self.assertEqual(self.declaration_status(doc.name), "Déclaré")

	def test_the_two_paths_share_one_savepoint_name(self):
		"""The deposit and the resumption cannot drift apart on the transaction."""

		for function in (BULK._deposit_one, BULK._resume_confirmation):
			with self.subTest(function=function.__name__):
				source = inspect.getsource(function)
				self.assertIn("_Confirmation()", source)
				# The savepoint is entered, never closed by hand: only the context
				# manager undoes the act on a refused release as well.
				self.assertIn("with confirmation:", source)
				self.assertNotIn("confirmation.undo()", source)
				self.assertNotIn("confirmation.close()", source)


def _read(path: str) -> str:
	"""One file, read whole and closed again."""

	with open(path, encoding="utf-8") as handle:
		return handle.read()


def _frappe_root():
	"""The ``frappe`` package directory of an authorised checkout, or ``None``.

	Delegated to :mod:`frappe_source`: ``FRAPPE_SOURCE`` first, then a bounded
	search inside the workspace root this repository lives in, with links
	resolved and candidates outside that root dropped. No network call, and no
	tree is required for the suite to mean something — the static check above
	stands on its own.
	"""

	return frappe_source.package_root()


def _parameters_of(source: str, function: str) -> str:
	"""The parameter list of ``def function(`` in ``source``, or an empty string.

	Read by hand rather than with ``ast``: the point is to prove the server's
	*own* signature, so the text of its definition is what gets inspected, and a
	missing definition fails as an empty list instead of passing silently.
	"""

	match = re.search(rf"\n\s*def {function}\(", source)
	if not match:
		return ""
	depth = 0
	start = match.end() - 1
	for index in range(start, len(source)):
		character = source[index]
		if character == "(":
			depth += 1
		elif character == ")":
			depth -= 1
			if depth == 0:
				return source[start : index + 1]
	return ""


if __name__ == "__main__":
	unittest.main()
