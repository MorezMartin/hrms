# License: GNU General Public License v3. See license.txt

"""The persisted attempt: stable key, state machine, uniqueness, lock, gate.

``bench`` is not installed on this forge, so this suite replays the offline
harness of the DocType (:mod:`dpae_doctype_harness`) and of the bulk module
(:mod:`dpae_bulk_support`), from the repository root:

    python3 -m unittest discover -s hrms/hr/doctype/dpae/tests -p 'test_*.py'

What it fixes, criterion by criterion:

* the key is the declaration name plus a one-way digest of the business values,
  so a technical change keeps it and a business change produces a new one;
* the six states are exactly the contract's, the legal transitions are the only
  ones the machine accepts, and ``SentUnknown`` never returns to ``Prepared``;
* the unique index on ``attempt_key`` refuses the second row for the same
  content, and the deposit **re-reads** the stored attempt instead of trusting
  its own earlier read: a second caller sends nothing;
* ``SentUnknown`` is stored and committed *before* the outgoing call, and a
  persistence that fails means no call at all;
* the gate of the batch: ``Confirmed`` ignored, ``AcceptedPendingConfirmation``
  resumed without a new flow, ``SentUnknown`` answered
  ``reconciliation_required``, ``Rejected`` never resent;
* no flow, no NIR, no password and no token reach the attempt row or the answer.

Every fixture is fictive and no test opens a socket: the transport and the
validator are local doubles, and the suite replaces ``socket`` with a refusal
while it runs.
"""

from __future__ import annotations

import inspect
import json
import os
import socket
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import dpae_bulk_support as support
import dpae_doctype_harness as harness

STORE = support.STORE
BULK = support.BULK
CONTROLLER = STORE.controller
ATTEMPTS = STORE.attempts

ATTEMPT_DOCTYPE = harness.ATTEMPT_DOCTYPE
DPAE_DOCTYPE = harness.DPAE_DOCTYPE

#: A raw answer of the service, as the socket would deliver it.
RAW_BODY = b"<Retour><idFlux>FLUX-FICTIF-0001</idFlux><statut>accepte</statut></Retour>"

#: The reference the local validator hands back for an accepted answer.
REFERENCE = "RETOUR-FICTIF-0001"


def forbidden(*args, **kwargs):
	raise AssertionError("network access attempted by the deposit attempt suite")


class Transport:
	"""A local transport double: it records the flow, then answers or raises.

	``before`` runs *inside* the call, after the flow was handed over and before
	the answer exists: it is where a test reads what the deposit had already
	stored when the first byte would leave, and where it can play a second
	session or sabotage the local confirmation.
	"""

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
	"""A response-contract double: it decides what the raw answer means."""

	def __init__(self, verdict=None, error=None):
		self.seen = []
		self.verdict = (
			verdict if verdict is not None else BULK.DepositVerdict(accepted=True, reference=REFERENCE)
		)
		self.error = error

	def __call__(self, response, doc):
		self.seen.append((response, doc))
		if self.error:
			raise self.error
		return self.verdict


class IdempotenceTestCase(unittest.TestCase):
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

	# -- fixtures and helpers ------------------------------------------------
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

	def rows(self):
		"""The attempt rows of the double, by name."""

		return self.store.tables.get(ATTEMPT_DOCTYPE, {})

	def only_row(self):
		"""The single attempt row the scenario should have produced."""

		rows = self.rows()
		self.assertEqual(len(rows), 1, rows)
		return next(iter(rows.values()))

	def state(self):
		return self.only_row()["state"]

	def declaration_status(self, name):
		return self.store.tables[DPAE_DOCTYPE][name]["status"]

	def deposit(self, name):
		return self.bulk.deposit_dpae_batch([name])["results"][0]


class KeyTest(IdempotenceTestCase):
	"""The key names the content: name plus a one-way digest of business values."""

	def test_the_key_is_the_declaration_and_its_content_digest(self):
		doc = self.valid()
		key = self.attempts.attempt_key(doc)
		self.assertEqual(key, f"{doc.name}:{self.attempts.payload_hash(doc)}")
		self.assertLessEqual(len(key), self.attempts.MAX_ATTEMPT_KEY_LENGTH)

	def test_the_digest_is_sha256_hexadecimal(self):
		doc = self.valid()
		digest = self.attempts.payload_hash(doc)
		self.assertEqual(len(digest), 64)
		self.assertTrue(all(character in "0123456789abcdef" for character in digest))

	def test_a_technical_change_keeps_the_key(self):
		"""Status, declaration date and Frappe's own columns are not content."""

		doc = self.valid()
		key = self.attempts.attempt_key(doc)
		doc.declared_on = "2027-01-02"
		doc.status = "Brouillon"
		doc.modified = "2027-01-02 10:00:00"
		doc.owner = "autre@example.com"
		doc.docstatus = 0
		doc.idx = 3
		self.assertEqual(self.attempts.attempt_key(doc), key)

	def test_a_business_change_produces_a_new_key(self):
		doc = self.valid()
		key = self.attempts.attempt_key(doc)
		doc.start_date = "2026-12-02"
		other = self.attempts.attempt_key(doc)
		self.assertNotEqual(other, key)
		self.assertTrue(other.startswith(f"{doc.name}:"))
		self.assertNotEqual(self.attempts.payload_hash(doc), key.split(":", 1)[1])

	def test_a_corrected_identity_produces_a_new_key(self):
		doc = self.valid()
		key = self.attempts.attempt_key(doc)
		doc.surname = "DUPOND"
		self.assertNotEqual(self.attempts.attempt_key(doc), key)

	def test_the_business_values_exclude_the_status_and_the_technical_columns(self):
		doc = self.valid()
		values = self.attempts.business_values(doc)
		for field in ("status", "declared_on", "name", "creation", "modified", "owner", "docstatus"):
			with self.subTest(field=field):
				self.assertNotIn(field, values)
		self.assertIn("start_date", values)
		self.assertIn("employee", values)

	def test_the_digest_carries_no_business_value(self):
		"""A one-way digest names the content without storing any of it."""

		doc = self.valid()
		key = self.attempts.attempt_key(doc)
		self.assertNotIn(harness.FICTIVE_NIR, key)
		self.assertNotIn(harness.FICTIVE_NIR_KEY, key.split(":", 1)[1][:2])
		self.assertNotIn("DUPONT", key)


class AttemptDocTypeTest(IdempotenceTestCase):
	"""The DocType is the record: the declared columns, and nothing secret."""

	def meta(self):
		return self.store.metadata[ATTEMPT_DOCTYPE]

	def field(self, fieldname):
		for field in self.meta()["fields"]:
			if field.get("fieldname") == fieldname:
				return field
		raise AssertionError(f"{ATTEMPT_DOCTYPE} declares no {fieldname}")

	def test_the_contract_fields_are_declared(self):
		self.assertEqual(self.field("dpae")["fieldtype"], "Link")
		self.assertEqual(self.field("dpae")["options"], DPAE_DOCTYPE)
		self.assertEqual(self.field("attempt_key")["fieldtype"], "Data")
		self.assertEqual(self.field("payload_hash")["fieldtype"], "Data")
		self.assertEqual(self.field("state")["fieldtype"], "Select")
		self.assertEqual(self.field("transport_reference")["fieldtype"], "Data")
		self.assertEqual(self.field("response_status")["fieldtype"], "Int")
		self.assertEqual(self.field("error_code")["fieldtype"], "Data")

	def test_the_attempt_key_is_unique(self):
		"""The constraint is what turns the race window into a refused insert."""

		self.assertTrue(self.field("attempt_key").get("unique"))

	def test_the_dpae_and_the_state_are_indexed(self):
		for fieldname in ("dpae", "state", "attempt_key"):
			with self.subTest(field=fieldname):
				self.assertTrue(self.field(fieldname).get("search_index"))
		self.assertEqual(self.meta()["search_fields"], "dpae,attempt_key,state")

	def test_every_field_is_server_written(self):
		for field in self.meta()["fields"]:
			if field["fieldtype"] in ("Section Break", "Column Break"):
				continue
			with self.subTest(field=field["fieldname"]):
				self.assertTrue(field.get("read_only"))

	def test_the_state_whitelist_is_the_contract_sequence(self):
		self.assertEqual(
			self.field("state")["options"].split("\n"),
			list(self.attempts.STATES),
		)
		self.assertEqual(
			list(self.attempts.STATES),
			[
				"Prepared",
				"SentUnknown",
				"AcceptedPendingConfirmation",
				"Confirmed",
				"Rejected",
				"FailedBeforeSend",
			],
		)

	def test_no_column_can_hold_a_flow_or_a_secret(self):
		for forbidden_name in ("xml", "payload", "body", "response_body", "nir", "password", "token"):
			with self.subTest(field=forbidden_name):
				with self.assertRaises(AssertionError):
					self.field(forbidden_name)

	def test_an_unknown_state_is_refused(self):
		doc = self.store.new_doc(ATTEMPT_DOCTYPE, dpae="DPAE-2026-00001", attempt_key="k", payload_hash="h")
		doc.state = "Sent"
		self.attempts.authorise_write(doc)
		with self.assertRaises(harness.ValidationError):
			doc.insert()

	def test_an_unknown_error_code_is_refused(self):
		doc = self.store.new_doc(ATTEMPT_DOCTYPE, dpae="DPAE-2026-00001", attempt_key="k", payload_hash="h")
		doc.error_code = "quelque_chose"
		self.attempts.authorise_write(doc)
		with self.assertRaises(harness.ValidationError):
			doc.insert()

	def test_a_secret_shaped_attribute_is_refused(self):
		for attribute in ("nir", "xml", "password", "token"):
			with self.subTest(attribute=attribute):
				doc = self.store.new_doc(
					ATTEMPT_DOCTYPE, dpae="DPAE-2026-00001", attempt_key=f"k-{attribute}", payload_hash="h"
				)
				setattr(doc, attribute, "valeur-interdite")
				self.attempts.authorise_write(doc)
				with self.assertRaises(harness.ValidationError):
					doc.insert()

	def test_the_controller_exposes_no_whitelisted_writer(self):
		module = self.store.controllers[ATTEMPT_DOCTYPE]
		for name, value in vars(module).items():
			if not callable(value) or inspect.isclass(value):
				continue
			with self.subTest(name=name):
				self.assertFalse(getattr(value, "whitelisted", False))


class StateMachineTest(IdempotenceTestCase):
	"""Exactly six states, and only the transitions the contract allows."""

	def prepared(self):
		return self.attempts.open_attempt(self.valid())

	def test_the_contract_path_is_accepted(self):
		attempt = self.prepared()
		self.attempts.register_send(attempt)
		self.assertEqual(attempt.state, self.attempts.STATE_SENT_UNKNOWN)
		self.attempts.record_accepted(attempt, response_status=200, reference=REFERENCE)
		self.assertEqual(attempt.state, self.attempts.STATE_ACCEPTED_PENDING_CONFIRMATION)
		self.attempts.record_confirmed(attempt)
		self.assertEqual(attempt.state, self.attempts.STATE_CONFIRMED)
		self.assertEqual(self.state(), "Confirmed")

	def test_the_transitions_table_is_the_contract(self):
		allowed = {
			state: set(self.attempts.TRANSITIONS[state]) for state in self.attempts.STATES
		}
		self.assertEqual(allowed["Prepared"], {"SentUnknown", "FailedBeforeSend"})
		self.assertEqual(
			allowed["SentUnknown"],
			{"AcceptedPendingConfirmation", "Rejected", "FailedBeforeSend"},
		)
		self.assertEqual(allowed["AcceptedPendingConfirmation"], {"Confirmed", "Rejected"})
		self.assertEqual(allowed["FailedBeforeSend"], {"Prepared"})
		self.assertEqual(allowed["Confirmed"], set())
		self.assertEqual(allowed["Rejected"], set())

	def test_confirmed_and_rejected_are_terminal(self):
		attempt = self.prepared()
		self.attempts.register_send(attempt)
		self.attempts.record_rejected(attempt, response_status=400)
		self.assertEqual(attempt.state, "Rejected")
		with self.assertRaises(harness.ValidationError):
			self.attempts.record_confirmed(attempt)

	def test_sent_unknown_never_returns_to_prepared(self):
		"""A return to ``Prepared`` would be a licence to resend blindly."""

		attempt = self.prepared()
		self.attempts.register_send(attempt)
		with self.assertRaises(harness.ValidationError) as raised:
			self.attempts.rearm(attempt)
		self.assertIn("refusée par la machine d'état", str(raised.exception))
		self.assertEqual(self.state(), "SentUnknown")

	def test_failed_before_send_is_the_only_rearm(self):
		attempt = self.prepared()
		self.attempts.register_send(attempt)
		self.attempts.record_failed_before_send(attempt)
		self.assertEqual(attempt.state, "FailedBeforeSend")
		self.attempts.rearm(attempt)
		self.assertEqual(attempt.state, "Prepared")
		self.assertEqual(self.state(), "Prepared")

	def test_rearm_hands_a_prepared_row_back_untouched(self):
		"""``Prepared`` is already the state a send starts from, not a transition."""

		attempt = self.prepared()
		self.attempts.rearm(attempt)
		self.assertEqual(attempt.state, "Prepared")
		self.assertEqual(self.state(), "Prepared")
		self.assertEqual(len(self.rows()), 1)


class UniquenessTest(IdempotenceTestCase):
	"""One attempt per content, and a second caller reloads instead of sending."""

	def test_the_index_refuses_a_second_attempt_for_the_same_content(self):
		doc = self.valid()
		self.attempts.open_attempt(doc)
		with self.assertRaises(harness.DuplicateEntryError) as raised:
			self.attempts.open_attempt(doc)
		self.assertIn("attempt_key", str(raised.exception))
		self.assertEqual(len(self.rows()), 1)

	def test_a_duplicate_in_the_selection_sends_once(self):
		doc = self.valid()
		transport, validator = self.arm()
		result = self.bulk.deposit_dpae_batch([doc.name, doc.name, doc.name])
		self.assertEqual(len(result["results"]), 1)
		self.assertEqual(len(transport.flows), 1)
		self.assertEqual(len(validator.seen), 1)
		self.assertEqual(len(self.rows()), 1)

	def test_a_second_call_after_a_completed_send_sends_nothing(self):
		doc = self.valid()
		transport, _ = self.arm()
		self.assertEqual(self.deposit(doc.name)["outcome"], "deposited")
		self.store.db.set_value(DPAE_DOCTYPE, doc.name, "status", "Validé")
		second = self.deposit(doc.name)
		self.assertEqual(second["outcome"], "already_confirmed")
		self.assertEqual(second["reason"], self.bulk.REASONS["already_confirmed"])
		self.assertEqual(len(transport.flows), 1)
		self.assertEqual(len(self.rows()), 1)

	def test_a_second_session_inside_the_first_send_sends_nothing(self):
		"""The caller that arrives during the send reloads the stored attempt."""

		doc = self.valid()
		outcomes = []

		def second_session():
			self.store.act_as_session("session-2")
			outcomes.append(self.deposit(doc.name))
			self.store.act_as_session("session-1")

		transport = Transport(before=second_session)
		self.arm(transport=transport)
		self.deposit(doc.name)
		self.assertEqual(len(transport.flows), 1)
		self.assertEqual(len(outcomes), 1)
		self.assertEqual(outcomes[0]["outcome"], "reconciliation_required")
		self.assertEqual(len(self.rows()), 1)

	def test_a_held_lock_sends_nothing(self):
		"""A row lock the caller cannot take is an operational refusal, not a send."""

		doc = self.valid()
		self.store.acquire_lock(DPAE_DOCTYPE, doc.name)
		self.store.act_as_session("session-2")
		transport, validator = self.arm()
		result = self.deposit(doc.name)
		self.assertEqual(result["outcome"], "error")
		self.assertEqual(transport.flows, [])
		self.assertEqual(validator.seen, [])
		self.assertEqual(self.rows(), {})
		self.assertIn(result["reason"], self.bulk.REASONS.values())

	def test_the_declaration_and_the_stored_attempt_are_read_under_a_lock(self):
		"""``FOR UPDATE`` on the declaration, then on the row it is compared with."""

		doc = self.valid()
		self.arm()
		self.deposit(doc.name)
		self.assertIn((DPAE_DOCTYPE, doc.name), self.store.lock_reads)

		self.store.db.set_value(DPAE_DOCTYPE, doc.name, "status", "Validé")
		self.store.lock_reads.clear()
		result = self.deposit(doc.name)
		self.assertEqual(result["outcome"], "already_confirmed")
		self.assertIn((DPAE_DOCTYPE, doc.name), self.store.lock_reads)
		self.assertIn((ATTEMPT_DOCTYPE, self.only_row()["name"]), self.store.lock_reads)

	def test_the_attempt_is_read_before_the_transport_is_reached(self):
		source = inspect.getsource(BULK._deposit_one)
		self.assertIn("attempts.find_attempt(", source)
		self.assertLess(source.index("attempts.find_attempt("), source.index("transport.deposit("))
		self.assertLess(source.index("attempts.register_send("), source.index("transport.deposit("))
		self.assertNotIn("frappe.db.exists(attempts.ATTEMPT_DOCTYPE", source)


class OutboxTest(IdempotenceTestCase):
	"""``SentUnknown`` is committed before the call; a failed write sends nothing."""

	def test_sent_unknown_is_stored_and_committed_before_the_call(self):
		doc = self.valid()
		seen = {}

		def observe():
			seen["state"] = self.only_row()["state"]
			seen["commits"] = list(self.store.commits)
			seen["declaration"] = self.declaration_status(doc.name)

		self.arm(transport=Transport(before=observe))
		self.deposit(doc.name)
		self.assertEqual(seen["state"], "SentUnknown")
		self.assertEqual(seen["commits"], ["session-1"])
		self.assertEqual(seen["declaration"], "Validé")

	def test_a_send_whose_state_cannot_be_stored_sends_nothing(self):
		"""No durable ``SentUnknown``, no call: that is the contract's gate."""

		doc = self.valid()
		transport, validator = self.arm()

		def refuse(attempt):
			raise RuntimeError("écriture d'outbox perdue")

		with mock.patch.object(self.attempts, "register_send", side_effect=refuse):
			result = self.deposit(doc.name)

		self.assertEqual(result["outcome"], "error")
		self.assertEqual(result["reason"], self.bulk.REASONS["attempt_not_persisted"])
		self.assertEqual(transport.flows, [])
		self.assertEqual(validator.seen, [])
		self.assertEqual(self.state(), "Prepared")
		self.assertEqual(self.declaration_status(doc.name), "Validé")

	def test_a_state_that_could_not_be_stored_is_sendable_on_the_next_run(self):
		"""Nothing left the process, so the same row may carry the next send."""

		doc = self.valid()
		transport, _ = self.arm()
		with mock.patch.object(
			self.attempts, "register_send", side_effect=RuntimeError("écriture perdue")
		):
			self.deposit(doc.name)

		result = self.deposit(doc.name)
		self.assertEqual(result["outcome"], "deposited")
		self.assertEqual(len(transport.flows), 1)
		self.assertEqual(len(self.rows()), 1)
		self.assertEqual(self.state(), "Confirmed")

	def test_a_lost_answer_leaves_the_attempt_unknown(self):
		"""A timeout says nothing about the bytes: the state stays unknown."""

		doc = self.valid()
		transport, _ = self.arm(transport=Transport(error=TimeoutError("pas de réponse")))
		result = self.deposit(doc.name)
		self.assertEqual(result["outcome"], "error")
		self.assertEqual(len(transport.flows), 1)
		self.assertEqual(self.state(), "SentUnknown")
		self.assertEqual(self.declaration_status(doc.name), "Validé")

	def test_a_proven_local_refusal_rearms_the_same_row(self):
		doc = self.valid()
		transport = Transport()
		transport.deposit = mock.Mock(side_effect=BULK.TransportRefusedBeforeSend("refus local"))
		self.arm(transport=transport)
		result = self.deposit(doc.name)
		self.assertEqual(result["outcome"], "error")
		self.assertEqual(result["reason"], self.bulk.REASONS["transport_refused_before_send"])
		self.assertEqual(self.state(), "FailedBeforeSend")

		transport.deposit = Transport().deposit
		second = self.deposit(doc.name)
		self.assertEqual(second["outcome"], "deposited")
		self.assertEqual(len(self.rows()), 1)
		self.assertEqual(self.state(), "Confirmed")


class GateTest(IdempotenceTestCase):
	"""The batch consults the attempt before any transport, and never twice."""

	def test_an_accepted_answer_is_recorded_before_the_local_confirmation(self):
		"""The acceptance and its reference are stored before ``Déclaré`` exists."""

		doc = self.valid()
		seen = {}

		real = BULK.confirm_declaration

		def observe(document, token):
			seen["rows"] = [dict(row) for row in self.rows().values()]
			seen["status"] = self.declaration_status(doc.name)
			return real(document, token)

		with mock.patch.object(BULK, "confirm_declaration", side_effect=observe):
			self.arm()
			result = self.deposit(doc.name)

		self.assertEqual(result["outcome"], "deposited")
		self.assertEqual(len(seen["rows"]), 1)
		self.assertEqual(seen["rows"][0]["state"], "AcceptedPendingConfirmation")
		self.assertEqual(seen["rows"][0]["transport_reference"], REFERENCE)
		self.assertEqual(seen["rows"][0]["response_status"], 200)
		self.assertEqual(seen["status"], "Validé")
		self.assertEqual(self.state(), "Confirmed")

	def test_an_accepted_answer_is_resumed_without_a_new_flow(self):
		doc = self.valid()
		establishment = dict(self.store.tables[harness.ETABLISSEMENT_DOCTYPE][harness.ETABLISSEMENT])

		def sabotage():
			self.store.tables[harness.ETABLISSEMENT_DOCTYPE].pop(harness.ETABLISSEMENT, None)

		transport = Transport(before=sabotage)
		self.arm(transport=transport)
		first = self.deposit(doc.name)
		self.assertEqual(first["outcome"], "error")
		self.assertEqual(self.state(), "AcceptedPendingConfirmation")
		self.assertEqual(self.declaration_status(doc.name), "Validé")

		self.store.tables[harness.ETABLISSEMENT_DOCTYPE][harness.ETABLISSEMENT] = establishment
		second = self.deposit(doc.name)
		self.assertEqual(second["outcome"], "confirmation_resumed")
		self.assertEqual(second["status"], "Déclaré")
		self.assertEqual(second["reason"], self.bulk.REASONS["confirmation_resumed"])
		self.assertEqual(len(transport.flows), 1)
		self.assertEqual(len(self.rows()), 1)
		self.assertEqual(self.state(), "Confirmed")

	def test_an_unrecorded_acceptance_is_not_confirmed(self):
		"""An acceptance that cannot be stored must not declare the hire."""

		doc = self.valid()
		transport, _ = self.arm()
		with mock.patch.object(
			self.attempts, "record_accepted", side_effect=RuntimeError("écriture perdue")
		):
			result = self.deposit(doc.name)

		self.assertEqual(result["outcome"], "reconciliation_required")
		self.assertEqual(result["reason"], self.bulk.REASONS["answer_not_recorded"])
		self.assertEqual(len(transport.flows), 1)
		self.assertEqual(self.state(), "SentUnknown")
		self.assertEqual(self.declaration_status(doc.name), "Validé")

		second = self.deposit(doc.name)
		self.assertEqual(second["outcome"], "reconciliation_required")
		self.assertEqual(len(transport.flows), 1)

	def test_a_lost_answer_requires_a_reconciliation(self):
		doc = self.valid()
		transport, _ = self.arm(transport=Transport(error=TimeoutError("pas de réponse")))
		self.deposit(doc.name)

		second = self.deposit(doc.name)
		self.assertEqual(second["outcome"], "reconciliation_required")
		self.assertEqual(second["reason"], self.bulk.REASONS["reconciliation_required"])
		self.assertEqual(second["status"], "Validé")
		self.assertEqual(len(transport.flows), 1)
		self.assertEqual(len(self.rows()), 1)

	def test_a_rejected_answer_is_not_resent(self):
		doc = self.valid()
		transport, _ = self.arm(validator=Validator(BULK.DepositVerdict(accepted=False)))
		first = self.deposit(doc.name)
		self.assertEqual(first["outcome"], "refused")
		self.assertEqual(self.state(), "Rejected")

		second = self.deposit(doc.name)
		self.assertEqual(second["outcome"], "previously_rejected")
		self.assertEqual(second["reason"], self.bulk.REASONS["previously_rejected"])
		self.assertEqual(len(transport.flows), 1)
		self.assertEqual(len(self.rows()), 1)

	def test_a_business_change_beside_an_unfinished_attempt_is_refused(self):
		"""A new content is a new key, not a licence to send beside an unknown."""

		doc = self.valid()
		transport, _ = self.arm(transport=Transport(error=TimeoutError("pas de réponse")))
		self.deposit(doc.name)
		first_key = self.only_row()["attempt_key"]

		self.store.db.set_value(DPAE_DOCTYPE, doc.name, "start_date", "2026-12-02")
		second = self.deposit(doc.name)
		self.assertEqual(second["outcome"], "reconciliation_required")
		self.assertEqual(second["reason"], self.bulk.REASONS["content_changed"])
		self.assertEqual(len(transport.flows), 1)
		self.assertEqual(len(self.rows()), 1)
		self.assertEqual(self.only_row()["attempt_key"], first_key)

	def test_a_technical_change_beside_an_unfinished_attempt_keeps_the_key(self):
		doc = self.valid()
		transport, _ = self.arm(transport=Transport(error=TimeoutError("pas de réponse")))
		self.deposit(doc.name)
		key = self.only_row()["attempt_key"]

		self.store.db.set_value(DPAE_DOCTYPE, doc.name, "declared_on", "2026-12-31")
		second = self.deposit(doc.name)
		self.assertEqual(second["outcome"], "reconciliation_required")
		self.assertEqual(second["reason"], self.bulk.REASONS["reconciliation_required"])
		self.assertEqual(len(transport.flows), 1)
		self.assertEqual(self.only_row()["attempt_key"], key)

	def test_a_confirmed_attempt_is_ignored_whatever_the_status(self):
		"""The attempt, not the business status, is what forbids a second send."""

		doc = self.valid()
		transport, _ = self.arm()
		self.deposit(doc.name)
		self.store.db.set_value(DPAE_DOCTYPE, doc.name, "status", "Validé")
		result = self.deposit(doc.name)
		self.assertEqual(result["outcome"], "already_confirmed")
		self.assertEqual(len(transport.flows), 1)

	def test_no_transport_opens_no_attempt(self):
		self.bulk.clear_deposit_transport()
		doc = self.valid()
		result = self.deposit(doc.name)
		self.assertEqual(result["outcome"], "transport_required")
		self.assertEqual(self.rows(), {})
		self.assertEqual(self.store.commits, [])

	def test_no_validator_opens_no_attempt(self):
		doc = self.valid()
		self.bulk.set_deposit_transport(Transport())
		self.bulk.clear_deposit_validator()
		result = self.deposit(doc.name)
		self.assertEqual(result["outcome"], "validation_required")
		self.assertEqual(self.rows(), {})
		self.assertEqual(self.store.commits, [])

	def test_an_empty_selection_writes_nothing(self):
		"""The selection is bounded before any attempt could be opened."""

		with self.assertRaises(harness.ValidationError) as raised:
			self.bulk.deposit_dpae_batch([])
		self.assertIn("names", str(raised.exception))
		self.assertEqual(self.rows(), {})
		self.assertEqual(self.store.commits, [])

	def test_a_permission_refusal_writes_no_attempt(self):
		self.store.session_roles = {"HR User"}
		doc = self.valid()
		self.arm()
		with self.assertRaises(harness.PermissionError):
			self.bulk.deposit_dpae_batch([doc.name])
		self.assertEqual(self.rows(), {})

	def test_two_declarations_keep_their_own_attempts(self):
		first = self.valid(harness.DETAIL)
		second = self.valid(harness.OTHER_DETAIL)
		transport, _ = self.arm()
		result = self.bulk.deposit_dpae_batch([first.name, second.name])
		self.assertEqual([row["outcome"] for row in result["results"]], ["deposited", "deposited"])
		self.assertEqual(len(transport.flows), 2)
		rows = self.rows()
		self.assertEqual(len(rows), 2)
		self.assertEqual({row["dpae"] for row in rows.values()}, {first.name, second.name})
		self.assertEqual({row["state"] for row in rows.values()}, {"Confirmed"})


class NoSecretTest(IdempotenceTestCase):
	"""The attempt and the answer carry no flow, no NIR, no password, no token."""

	def test_the_attempt_row_carries_no_flow_and_no_nir(self):
		doc = self.valid()
		self.arm()
		self.deposit(doc.name)
		row = self.only_row()
		self.assertTrue(row["payload_hash"])
		for column, value in row.items():
			with self.subTest(column=column):
				text = str(value)
				self.assertNotIn(harness.FICTIVE_NIR, text)
				self.assertNotIn("<Declaration", text)
				self.assertNotIn("motdepasse", text.lower())

	def test_the_attempt_carries_only_the_declared_columns(self):
		doc = self.valid()
		self.arm()
		self.deposit(doc.name)
		meta = self.store.metadata[ATTEMPT_DOCTYPE]
		expected = {field["fieldname"] for field in meta["fields"]}
		expected |= {"name", "doctype", "docstatus", "creation"}
		self.assertTrue(set(self.only_row()) <= expected, set(self.only_row()) - expected)

	def test_the_answer_names_no_secret(self):
		doc = self.valid()
		self.arm()
		result = self.deposit(doc.name)
		text = json.dumps(result)
		for secret in (harness.FICTIVE_NIR, "motdepasse", "password", "token", "jeton", "xml", "<"):
			with self.subTest(secret=secret):
				self.assertNotIn(secret, text)

	def test_the_gate_motifs_name_no_secret(self):
		text = json.dumps(list(self.bulk.REASONS.values()), ensure_ascii=False)
		for secret in (harness.FICTIVE_NIR, "motdepasse", "password", "token", "jeton"):
			with self.subTest(secret=secret):
				self.assertNotIn(secret, text)

	def test_the_source_of_the_attempt_stores_no_flow(self):
		source = inspect.getsource(self.attempts)
		self.assertNotIn("body", source.split("ERROR_CODES")[0].split("ATTEMPT_COLUMNS")[-1])
		for name in ("payload =", "xml =", "nir ="):
			with self.subTest(assignment=name):
				self.assertNotIn(name, source)


if __name__ == "__main__":
	unittest.main()
