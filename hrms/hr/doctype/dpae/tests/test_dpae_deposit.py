# License: GNU General Public License v3. See license.txt

"""The multi-selection deposit: test mode, server-side transport, separate proof.

``bench`` is not installed on this forge, so this suite replays the offline
harness of the DocType (:mod:`dpae_doctype_harness`), from the repository root:

    python3 -m unittest discover -s hrms/hr/doctype/dpae/tests -p 'test_*.py'

The three pieces stay apart here exactly as they do in the module: the transport
answers a raw :class:`~hrms.hr.doctype.dpae.bulk.DepositResponse`, the validator
applies the confirmed response contract, and
:func:`~hrms.hr.doctype.dpae.bulk.validate_deposit_answer` alone builds the proof
and calls the controller's confirmation. So this suite injects them separately,
and every test that installs an adapter alone proves nothing is declared.

Covered, as the contract requires: the confirmation roles, the bounded and
de-duplicated selection, the statuses that are ignored, the absent transport
that writes nothing, an adapter without a validator, a raw answer no validator
accepts, an accepted and a refused verdict, the look-alike verdicts, the
rollback of a failed confirmation, the aggregate promotion of the parent sheet,
the absence of any secret in the answer and in the flow, and the list view
action that asks for a confirmation, sends names only and reloads the list.
"""

from __future__ import annotations

import importlib
import inspect
import json
import os
import socket
import sys
import types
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

#: A raw answer of the service, as the socket would deliver it.
RAW_BODY = b"<Retour><idFlux>FLUX-FICTIF-0001</idFlux><statut>accepte</statut></Retour>"


def forbidden(*args, **kwargs):
	raise AssertionError("network access attempted by the DPAE deposit")


class Transport:
	"""A local transport adapter: it records the flow and returns a raw answer.

	It replaces the URSSAF transport for this process only, through
	:func:`hrms.hr.doctype.dpae.bulk.set_deposit_transport`, and it never opens a
	socket — the suite would fail if it did. It answers a
	:class:`~hrms.hr.doctype.dpae.bulk.DepositResponse` and knows nothing about
	declarations: any acceptance here would be a lie.
	"""

	#: The batch resolves the adapter from the declaration's stored
	#: establishment, so a double declares its own: this one answers for the
	#: fixture establishment and for no other. It is not an unscoped adapter,
	#: which the batch refuses instead of handing it every establishment.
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
	"""A response-contract validator: it reads the raw answer, then decides.

	Installed through
	:func:`hrms.hr.doctype.dpae.bulk.set_deposit_validator`. It is the second,
	independent piece: the transport produces a response, this decides whether
	the confirmed contract accepts it, and only then can a proof exist.
	"""

	def __init__(self, verdict=None, error=None):
		self.seen = []
		self.verdict = (
			verdict
			if verdict is not None
			else BULK.DepositVerdict(accepted=True, reference="RETOUR-FICTIF-0001")
		)
		self.error = error

	def __call__(self, response, doc):
		self.seen.append((response, doc))
		if self.error:
			raise self.error
		return self.verdict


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
		self.bulk.clear_deposit_validator()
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

	def arm(self, transport=None, validator=None):
		"""Install the two server-side pieces separately, as the contract asks."""

		transport = transport if transport is not None else Transport()
		validator = validator if validator is not None else Validator()
		self.bulk.set_deposit_transport(transport)
		self.bulk.set_deposit_validator(validator)
		return transport, validator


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

	def test_no_transport_never_reaches_the_validator(self):
		"""The flow is only rendered once a gate could actually send it."""

		doc = self.valid()
		validator = Validator()
		self.bulk.clear_deposit_transport()
		self.bulk.set_deposit_validator(validator)
		result = self.bulk.deposit_dpae_batch([doc.name])
		self.assertEqual(result["results"][0]["outcome"], "transport_required")
		self.assertEqual(validator.seen, [])


class AdapterAloneTest(DepositTestCase):
	"""An adapter on its own is not a proof: it can neither send nor declare."""

	def test_an_adapter_alone_answers_validation_required(self):
		doc = self.valid()
		recorder = Transport()
		self.bulk.set_deposit_transport(recorder)
		self.bulk.clear_deposit_validator()
		result = self.bulk.deposit_dpae_batch([doc.name])
		self.assertEqual(result["results"][0]["outcome"], "validation_required")
		self.assertEqual(result["results"][0]["status"], "Validé")
		self.assertIn("validateur", result["results"][0]["reason"])

	def test_an_adapter_alone_writes_nothing(self):
		doc = self.valid()
		self.bulk.set_deposit_transport(Transport())
		self.bulk.clear_deposit_validator()
		self.bulk.deposit_dpae_batch([doc.name])
		self.assertEqual(self.declarations()[doc.name]["status"], "Validé")
		self.assertEqual(self.line()["status"], "Draft")
		self.assertEqual(self.sheet()["status"], "Draft")
		self.assertEqual(self.store.savepoints, {})
		self.assertEqual(self.store.rollbacks, [])

	def test_an_adapter_alone_sends_no_flow(self):
		doc = self.valid()
		recorder = Transport()
		self.bulk.set_deposit_transport(recorder)
		self.bulk.clear_deposit_validator()
		self.bulk.deposit_dpae_batch([doc.name])
		self.assertEqual(recorder.flows, [])

	def test_an_adapter_returning_an_accepted_flag_declares_nothing(self):
		"""The old shape — an adapter carrying ``accepted=True`` — is not a proof."""

		doc = self.valid()
		look_alike = types.SimpleNamespace(accepted=True, reference="FLUX-FICTIF-0001")
		recorder = Transport(response=look_alike)
		self.bulk.set_deposit_transport(recorder)
		self.bulk.clear_deposit_validator()
		result = self.bulk.deposit_dpae_batch([doc.name])
		self.assertNotEqual(result["results"][0]["outcome"], "deposited")
		self.assertEqual(self.declarations()[doc.name]["status"], "Validé")


class ResponseShapeTest(DepositTestCase):
	"""The transport hands back a raw HTTP answer, never an acceptance."""

	def test_the_raw_answer_carries_no_acceptance_and_no_proof(self):
		response = BULK.DepositResponse(200, {"Content-Type": "application/xml"}, RAW_BODY)
		for absent in ("accepted", "reference", "confirmed", "declared", "proof"):
			with self.subTest(absent=absent):
				self.assertFalse(hasattr(response, absent))

	def test_the_raw_answer_keeps_status_headers_and_body(self):
		response = BULK.DepositResponse(200, {"Content-Type": "application/xml"}, RAW_BODY)
		self.assertEqual(response.status_code, 200)
		self.assertEqual(response.headers["Content-Type"], "application/xml")
		self.assertEqual(response.body, RAW_BODY)

	def test_an_answer_that_is_not_a_raw_response_is_refused(self):
		for answer in (object(), {"accepted": True}, "accepted", b"accepted"):
			with self.subTest(answer=type(answer).__name__):
				# Each case starts from its own declaration: an unreadable answer
				# leaves the attempt ``SentUnknown``, so a second deposit on the
				# same one is a reconciliation and not another probe of the shape.
				harness.reset()
				doc = self.valid()
				self.arm(transport=Transport(response=answer))
				result = self.bulk.deposit_dpae_batch([doc.name])
				self.assertEqual(result["results"][0]["outcome"], "refused")
				self.assertEqual(self.declarations()[doc.name]["status"], "Validé")
				self.assertEqual(self.line()["status"], "Draft")

	def test_the_repr_of_a_response_keeps_the_body_out(self):
		response = BULK.DepositResponse(200, {}, RAW_BODY)
		self.assertNotIn("FLUX-FICTIF-0001", repr(response))
		self.assertIn("status_code=200", repr(response))


class ValidatorGateTest(DepositTestCase):
	"""Only a verdict validating the raw answer reaches the confirmation."""

	def test_a_refused_verdict_is_not_declared(self):
		doc = self.valid()
		self.arm(validator=Validator(verdict=BULK.DepositVerdict(accepted=False)))
		result = self.bulk.deposit_dpae_batch([doc.name])
		self.assertEqual(result["results"][0]["outcome"], "refused")
		self.assertEqual(self.declarations()[doc.name]["status"], "Validé")
		self.assertEqual(self.line()["status"], "Draft")
		self.assertEqual(self.sheet()["status"], "Draft")

	def test_a_truthy_verdict_is_not_an_acceptance(self):
		doc = self.valid()
		self.arm(validator=Validator(verdict=BULK.DepositVerdict(accepted="yes")))
		result = self.bulk.deposit_dpae_batch([doc.name])
		self.assertEqual(result["results"][0]["outcome"], "refused")
		self.assertEqual(self.declarations()[doc.name]["status"], "Validé")

	def test_a_look_alike_verdict_is_refused(self):
		for verdict in (types.SimpleNamespace(accepted=True), True, {"accepted": True}, "accepté"):
			with self.subTest(verdict=type(verdict).__name__):
				# A verdict the contract does not recognise leaves the attempt
				# unknown: a second deposit on the same content would be a
				# reconciliation, so each shape gets its own declaration.
				harness.reset()
				doc = self.valid()
				self.arm(validator=Validator(verdict=verdict))
				result = self.bulk.deposit_dpae_batch([doc.name])
				self.assertEqual(result["results"][0]["outcome"], "refused")
				self.assertEqual(self.declarations()[doc.name]["status"], "Validé")

	def test_a_validator_error_leaves_the_previous_status(self):
		doc = self.valid()
		self.arm(validator=Validator(error=RuntimeError("ligne coupée")))
		result = self.bulk.deposit_dpae_batch([doc.name])
		self.assertEqual(result["results"][0]["outcome"], "error")
		self.assertEqual(result["results"][0]["status"], "Validé")
		# The message of a foreign exception is not echoed: it could quote a value.
		self.assertNotIn("ligne coupée", result["results"][0]["reason"])
		self.assertEqual(result["results"][0]["reason"], self.bulk.REASONS["operation_refused"])
		self.assertEqual(self.declarations()[doc.name]["status"], "Validé")

	def test_a_validator_error_quoting_a_secret_is_not_echoed(self):
		doc = self.valid()
		self.arm(
			validator=Validator(
				error=harness.ValidationError(
					f"NIR {harness.FICTIVE_NIR} invalide, mot de passe {harness.FICTIVE_PASSWORD}"
				)
			)
		)
		result = self.bulk.deposit_dpae_batch([doc.name])
		payload = json.dumps(result, ensure_ascii=False)
		for secret in (harness.FICTIVE_NIR, harness.FICTIVE_PASSWORD, "invalide"):
			with self.subTest(secret=secret):
				self.assertNotIn(secret, payload)
		self.assertEqual(result["results"][0]["reason"], self.bulk.REASONS["validation_refused"])
		self.assertEqual(self.declarations()[doc.name]["status"], "Validé")

	def test_a_transport_error_leaves_the_previous_status(self):
		doc = self.valid()
		self.arm(transport=Transport(error=harness.ValidationError("NIR " + harness.FICTIVE_NIR)))
		result = self.bulk.deposit_dpae_batch([doc.name])
		self.assertEqual(result["results"][0]["outcome"], "error")
		self.assertEqual(result["results"][0]["status"], "Validé")
		self.assertNotIn(harness.FICTIVE_NIR, result["results"][0]["reason"])
		self.assertEqual(self.declarations()[doc.name]["status"], "Validé")


class AcceptedAnswerTest(DepositTestCase):
	"""A validated answer reaches the existing confirmation, and only it."""

	def test_a_validated_answer_declares_the_declaration(self):
		doc = self.valid()
		self.arm()
		result = self.bulk.deposit_dpae_batch([doc.name])
		self.assertEqual(result["results"][0]["outcome"], "deposited")
		self.assertEqual(result["results"][0]["status"], "Déclaré")
		self.assertEqual(self.declarations()[doc.name]["status"], "Déclaré")

	def test_a_validated_answer_projects_the_line_and_promotes_the_sheet(self):
		doc = self.valid()
		self.arm()
		self.bulk.deposit_dpae_batch([doc.name])
		self.assertEqual(self.line()["status"], "Declared")
		self.assertEqual(self.sheet()["status"], "Declared")
		self.assertEqual(self.sheet()[self.controller.PRE_DECLARED_STATUS_FIELD], "Draft")

	def test_the_confirmation_releases_its_savepoint(self):
		doc = self.valid()
		self.arm()
		self.bulk.deposit_dpae_batch([doc.name])
		self.assertIn(self.controller.CONFIRMATION_SAVEPOINT, self.store.released_savepoints)
		self.assertEqual(self.store.rollbacks, [])

	def test_the_flow_sent_is_the_test_flow(self):
		doc = self.valid()
		transport, _validator = self.arm()
		self.bulk.deposit_dpae_batch([doc.name])
		self.assertEqual(len(transport.flows), 1)
		self.assertEqual(XML_BUILDER.read_test_indicator(transport.flows[0]), "1")

	def test_the_validator_reads_the_raw_answer_and_the_document(self):
		doc = self.valid()
		_transport, validator = self.arm()
		self.bulk.deposit_dpae_batch([doc.name])
		self.assertEqual(len(validator.seen), 1)
		response, document = validator.seen[0]
		self.assertIsInstance(response, self.bulk.DepositResponse)
		self.assertEqual(response.body, RAW_BODY)
		self.assertEqual(document.name, doc.name)

	def test_the_answer_carries_no_secret_no_flow_and_no_reference(self):
		doc = self.valid()
		self.arm()
		result = self.bulk.deposit_dpae_batch([doc.name])
		payload = json.dumps(result, ensure_ascii=False)
		for secret in (
			harness.FICTIVE_NIR,
			harness.FICTIVE_NIR_KEY,
			harness.FICTIVE_PASSWORD,
			"<FR_DUE_Upload",
			"FLUX-FICTIF-0001",
			"RETOUR-FICTIF-0001",
		):
			with self.subTest(secret=secret):
				self.assertNotIn(secret, payload)
		for word in ("nir", "motdepasse", "password", "token", "jeton"):
			self.assertNotIn(word, payload.lower())


class ProofBoundaryTest(DepositTestCase):
	"""The proof is built by the server alone, and only it produces ``Déclaré``."""

	def test_a_proof_cannot_be_assembled_outside_the_module(self):
		for look_alike in (object(), types.SimpleNamespace(validated=True), None, True):
			with self.subTest(look_alike=type(look_alike).__name__):
				self.assertFalse(self.bulk._is_deposit_proof(look_alike))

	def test_the_validation_function_builds_the_proof(self):
		doc = self.valid()
		self.arm()
		response = BULK.DepositResponse(200, {}, RAW_BODY)
		proof = self.bulk.validate_deposit_answer(response, doc)
		self.assertTrue(self.bulk._is_deposit_proof(proof))
		self.assertEqual(self.declarations()[doc.name]["status"], "Déclaré")

	def test_the_validation_function_writes_nothing_without_a_validator(self):
		doc = self.valid()
		self.bulk.set_deposit_validator(None)
		self.bulk.clear_deposit_validator()
		response = BULK.DepositResponse(200, {}, RAW_BODY)
		self.assertIsNone(self.bulk.validate_deposit_answer(response, doc))
		self.assertEqual(self.declarations()[doc.name]["status"], "Validé")
		self.assertEqual(self.line()["status"], "Draft")

	def test_the_validation_function_refuses_a_non_response(self):
		doc = self.valid()
		self.arm()
		self.assertIsNone(self.bulk.validate_deposit_answer(object(), doc))
		self.assertEqual(self.declarations()[doc.name]["status"], "Validé")

	def test_the_proof_built_by_the_validator_is_the_one_the_confirmation_received(self):
		"""Identity, not equality: the object built is the object transmitted.

		The previous delivery built a proof and then called the confirmation with
		the controller's own token, so the proof was constructed and ignored. The
		recorder here sits on :func:`confirm_deposit`, the dedicated server step,
		and holds the argument it was handed: it must be the very object
		:func:`validate_deposit_answer` returns.
		"""

		doc = self.valid()
		self.arm()
		received = []
		original = self.bulk.confirm_deposit

		def recorder(declaration, proof):
			received.append((declaration, proof))
			return original(declaration, proof)

		self.bulk.confirm_deposit = recorder
		try:
			built = self.bulk.validate_deposit_answer(BULK.DepositResponse(200, {}, RAW_BODY), doc)
		finally:
			self.bulk.confirm_deposit = original

		self.assertEqual(len(received), 1)
		declaration, transmitted = received[0]
		self.assertIs(declaration, doc)
		self.assertIs(transmitted, built)
		self.assertTrue(self.bulk._is_deposit_proof(transmitted))
		self.assertEqual(self.declarations()[doc.name]["status"], "Déclaré")

	def test_the_confirmation_returns_the_proof_it_verified(self):
		"""The step answers the same object it received, so the chain is checkable."""

		first = self.valid(harness.DETAIL)
		second = self.valid(harness.OTHER_DETAIL)
		self.arm()

		# Capture a genuine proof without writing: the recorder stands in for the
		# step, so the object it hands back is the one the validator built.
		captured = []
		original = self.bulk.confirm_deposit
		self.bulk.confirm_deposit = lambda declaration, proof: captured.append(proof) or proof
		try:
			proof = self.bulk.validate_deposit_answer(BULK.DepositResponse(200, {}, RAW_BODY), first)
		finally:
			self.bulk.confirm_deposit = original
		self.assertIs(captured[0], proof)
		self.assertEqual(self.declarations()[first.name]["status"], "Validé")

		# The real step verifies that very proof and answers it unchanged.
		self.assertIs(self.bulk.confirm_deposit(second, proof), proof)
		self.assertEqual(self.declarations()[second.name]["status"], "Déclaré")

	def test_a_forged_proof_is_refused_before_any_write(self):
		"""A hand-made proof is never a declaration, and it writes nothing."""

		doc = self.valid()

		class LookAlike:
			__slots__ = ("_token", "reference")

			def __init__(self):
				self._token = object()
				self.reference = "RETOUR-FICTIF-0001"

		forged = {
			"none": None,
			"true": True,
			"object": object(),
			"namespace": types.SimpleNamespace(validated=True),
			"hand-made-token": BULK.DepositProof(object(), "RETOUR-FICTIF-0001"),
			"look-alike": LookAlike(),
		}
		for label, proof in forged.items():
			with self.subTest(proof=label):
				self.assertFalse(self.bulk._is_deposit_proof(proof))
				with self.assertRaises(harness.ValidationError) as raised:
					self.bulk.confirm_deposit(doc, proof)
				self.assertIn("preuve", str(raised.exception))
				self.assertEqual(self.declarations()[doc.name]["status"], "Validé")
				self.assertEqual(self.line()["status"], "Draft")
				self.assertEqual(self.sheet()["status"], "Draft")
				self.assertEqual(self.store.savepoints, {})

	def test_the_deposit_proof_does_not_replace_the_controller_token(self):
		"""The proof is distinct from ``DECLARATION_CONFIRMATION``, not a substitute."""

		doc = self.valid()
		self.arm()
		proof = self.bulk.validate_deposit_answer(BULK.DepositResponse(200, {}, RAW_BODY), doc)
		self.assertTrue(self.bulk._is_deposit_proof(proof))
		self.assertNotEqual(proof, CONTROLLER.DECLARATION_CONFIRMATION)

		fresh = self.valid(harness.OTHER_DETAIL)
		with self.assertRaises(harness.ValidationError):
			# The controller accepts its own token only: a deposit proof passed in
			# its place grants nothing.
			self.controller.confirm_declaration(fresh, proof)
		self.assertEqual(self.declarations()[fresh.name]["status"], "Validé")

	def test_an_adapter_alone_never_produces_a_proof(self):
		"""The adapter cannot manufacture the business proof it is not asked for."""

		doc = self.valid()
		self.bulk.set_deposit_transport(Transport())
		self.bulk.clear_deposit_validator()
		self.assertIsNone(self.bulk.validate_deposit_answer(BULK.DepositResponse(200, {}, RAW_BODY), doc))
		self.assertEqual(self.declarations()[doc.name]["status"], "Validé")

	def test_the_whitelisted_endpoint_never_calls_the_confirmation(self):
		"""A structural control: the nesting of the functions is the proof."""

		endpoint = inspect.getsource(self.bulk.deposit_dpae_batch)
		worker = inspect.getsource(self.bulk._deposit_one)
		validator_function = inspect.getsource(self.bulk.validate_deposit_answer)
		for source in (endpoint, worker, validator_function):
			self.assertNotIn("confirm_declaration(", source)
			self.assertNotIn("DECLARATION_CONFIRMATION", source)
		self.assertIn("confirm_deposit(doc, proof)", validator_function)
		self.assertIn("validate_deposit_answer", worker)

	def test_the_dedicated_step_verifies_the_proof_before_delegating(self):
		step = inspect.getsource(self.bulk.confirm_deposit)
		self.assertIn("_is_deposit_proof(proof)", step)
		self.assertIn("confirm_declaration(doc, DECLARATION_CONFIRMATION)", step)
		# The proof is checked before the controller is reached, so a forged one
		# cannot write on its way to the delegation.
		self.assertLess(step.index("_is_deposit_proof(proof)"), step.index("confirm_declaration("))

	def test_the_module_confirms_from_one_place_only(self):
		source = inspect.getsource(self.bulk)
		self.assertEqual(source.count("confirm_declaration(doc, DECLARATION_CONFIRMATION)"), 1)
		self.assertEqual(source.count("def _is_deposit_proof("), 1)


class PermissionTest(DepositTestCase):
	"""``CONFIRMATION_ROLES`` only, and the injection points are unreachable."""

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

	def test_the_injection_points_are_not_whitelisted(self):
		for name in (
			"set_deposit_transport",
			"clear_deposit_transport",
			"set_deposit_validator",
			"clear_deposit_validator",
			"validate_deposit_answer",
			"confirm_deposit",
		):
			with self.subTest(name=name):
				self.assertFalse(getattr(getattr(self.bulk, name), "whitelisted", False))

	def test_the_confirmation_proof_is_not_whitelisted(self):
		self.assertFalse(getattr(self.controller.confirm_declaration, "whitelisted", False))


class StatusEligibilityTest(DepositTestCase):
	"""Only ``Validé`` is deposited; the other statuses are ignored with a motif."""

	def test_the_other_statuses_are_skipped(self):
		recorder = Transport()
		self.arm(transport=recorder)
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
		self.assertEqual(result["results"][0]["reason"], self.bulk.REASONS["unknown_dpae"])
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
		transport, validator = self.arm()
		result = self.bulk.deposit_dpae_batch([doc.name, doc.name, doc.name])
		self.assertEqual(len(result["results"]), 1)
		self.assertEqual(len(transport.flows), 1)
		self.assertEqual(len(validator.seen), 1)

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
		self.arm()
		result = self.bulk.deposit_dpae_batch(json.dumps([doc.name]))
		self.assertEqual(result["results"][0]["dpae"], doc.name)

	def test_the_endpoint_accepts_names_only(self):
		self.assertEqual(list(inspect.signature(self.bulk.deposit_dpae_batch).parameters), ["names"])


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

		self.arm()
		result = self.bulk.deposit_dpae_batch([doc.name])
		self.assertEqual(result["results"][0]["outcome"], "error")
		self.assertEqual(result["results"][0]["status"], "Validé")
		self.assertEqual(result["results"][0]["reason"], self.bulk.REASONS["permission_refused"])
		self.assertNotIn("écriture refusée", result["results"][0]["reason"])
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

		self.arm(transport=Transport(before=sabotage))
		result = self.bulk.deposit_dpae_batch([doc.name])
		self.assertEqual(result["results"][0]["outcome"], "error")
		self.assertEqual(result["results"][0]["status"], "Validé")
		self.assertIn("etablissement", result["results"][0]["reason"])
		self.assertNotIn("n'existe pas", result["results"][0]["reason"])
		self.assertEqual(self.declarations()[doc.name]["status"], "Validé")
		self.assertEqual(self.line()["status"], "Draft")
		self.assertEqual(self.sheet()["status"], "Draft")

	def test_a_failure_does_not_stop_the_others(self):
		first = self.valid(harness.DETAIL)
		second = self.valid(harness.OTHER_DETAIL)

		class Flaky(Transport):
			def deposit(self, flow):
				self.flows.append(flow)
				if len(self.flows) == 1:
					raise RuntimeError("premier flux perdu")
				return self.response

		self.arm(transport=Flaky())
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

		self.arm()
		self.bulk.deposit_dpae_batch([first.name])
		self.assertEqual(self.sheet()["status"], "Draft")
		self.assertEqual(self.line(harness.DETAIL)["status"], "Declared")

		self.bulk.deposit_dpae_batch([second.name])
		self.assertEqual(self.sheet()["status"], "Declared")
		self.assertEqual(self.line("dpae-line-0003")["status"], "Declared")

	def test_a_sheet_with_an_uncovered_line_is_not_promoted(self):
		self.add_line("dpae-line-0003")
		first = self.valid(harness.DETAIL)
		self.arm()
		self.bulk.deposit_dpae_batch([first.name])
		self.assertEqual(self.sheet()["status"], "Draft")
		self.assertEqual(self.line("dpae-line-0003").get("status", "Draft"), "Draft")


class ListAssetTest(DepositTestCase):
	"""The DPAE list: settings, one action, a confirmation, then a reload."""

	def test_the_list_carries_its_settings(self):
		source = self.asset()
		self.assertIn('frappe.listview_settings["DPAE"]', source)
		self.assertIn("get_indicator", source)

	def test_the_list_offers_the_multi_selection_deposit(self):
		source = self.asset()
		self.assertIn("add_action_item", source)
		self.assertIn("hrms.hr.doctype.dpae.bulk.deposit_dpae_batch", source)
		self.assertIn("listview.get_checked_items()", source)
		self.assertNotIn("dpae.batch.", source)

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
