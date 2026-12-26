# License: GNU General Public License v3. See license.txt

"""The bulk creation action: what the buttons ask, and what the server does.

``bench`` is not installed on this forge, so this suite replays the offline
harness of the DocType (:mod:`dpae_doctype_harness`), from the repository root:

    python3 -m unittest discover -s hrms/hr/doctype/dpae/tests -p 'test_*.py'

Covered, as the contract requires: the two selectors and their precedence, the
inclusive ISO bounds of a period, the duplicates and the ineligible lines, a
refused insertion that leaves no declaration behind, the drafts-only rule, the
bounded answer, the HR gate and the two form assets — the Timesheet button and
the ``Sales Order HR`` period button.
"""

from __future__ import annotations

import glob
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

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(TESTS_DIR)))))
FORM_ASSET = os.path.join(REPO_ROOT, "hrms", "public", "js", "erpnext", "timesheet.js")
REPORT_ASSET = os.path.join(REPO_ROOT, "hrms", "hr", "report", "sales_order_hr", "sales_order_hr.js")


def forbidden(*args, **kwargs):
	raise AssertionError("network access attempted by the DPAE bulk endpoints")


class BulkTestCase(unittest.TestCase):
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

	def add_line(self, name, parent=harness.TIMESHEET, from_time=None, sales_order=None):
		self.store.tables["Timesheet Detail"][name] = {
			"doctype": "Timesheet Detail",
			"name": name,
			"parent": parent,
			"parenttype": "Timesheet",
			"parentfield": "time_logs",
			"sales_order": sales_order,
			"from_time": from_time or f"{harness.START_DATE} 09:00:00",
			"to_time": f"{harness.START_DATE} 11:00:00",
			"hours": 2.0,
		}

	def asset(self, path):
		with open(path, encoding="utf-8") as handle:
			return handle.read()


class SelectorTest(BulkTestCase):
	"""At least one selector, and an explicit Timesheet wins over a period."""

	def test_at_least_one_selector_is_required(self):
		with self.assertRaises(harness.ValidationError) as raised:
			self.bulk.create_dpae_batch()
		self.assertIn("start_date", str(raised.exception))
		self.assertEqual(self.declarations(), {})

	def test_an_explicit_timesheet_wins_over_a_period(self):
		self.sheet(harness.OTHER_TIMESHEET)["start_date"] = "2027-03-01"
		result = self.bulk.create_dpae_batch(
			timesheet=harness.TIMESHEET, start_date="2027-03-01", end_date="2027-03-01"
		)
		self.assertEqual([row["timesheet_detail"] for row in result["created"]], [harness.DETAIL])

	def test_an_unknown_timesheet_is_refused(self):
		with self.assertRaises(harness.ValidationError) as raised:
			self.bulk.create_dpae_batch(timesheet="TS-INCONNUE")
		self.assertIn("timesheet", str(raised.exception))

	def test_a_cancelled_timesheet_is_refused_as_a_selector(self):
		self.sheet()["docstatus"] = 2
		with self.assertRaises(harness.ValidationError) as raised:
			self.bulk.create_dpae_batch(timesheet=harness.TIMESHEET)
		self.assertIn("annulée", str(raised.exception))
		self.assertEqual(self.declarations(), {})


class PeriodTest(BulkTestCase):
	"""Two inclusive ISO bounds, applied to the dates of the Timesheets."""

	def test_the_period_selects_only_the_sheets_it_covers(self):
		self.sheet(harness.OTHER_TIMESHEET)["start_date"] = "2027-03-01"
		result = self.bulk.create_dpae_batch(start_date="2026-12-01", end_date="2026-12-31")
		self.assertEqual([row["timesheet_detail"] for row in result["created"]], [harness.DETAIL])

	def test_the_start_bound_is_inclusive(self):
		result = self.bulk.create_dpae_batch(start_date=harness.START_DATE, end_date="2026-12-31")
		self.assertIn(harness.DETAIL, [row["timesheet_detail"] for row in result["created"]])

	def test_the_end_bound_is_inclusive(self):
		result = self.bulk.create_dpae_batch(start_date="2026-11-01", end_date=harness.START_DATE)
		self.assertIn(harness.DETAIL, [row["timesheet_detail"] for row in result["created"]])

	def test_a_sheet_without_end_date_counts_as_its_start_day(self):
		self.assertIsNone(self.sheet().get("end_date"))
		result = self.bulk.create_dpae_batch(start_date=harness.START_DATE, end_date=harness.START_DATE)
		self.assertIn(harness.DETAIL, [row["timesheet_detail"] for row in result["created"]])

	def test_the_period_filter_carries_the_null_branch_in_the_canonical_form(self):
		"""The one-day window is a SQL branch, and the group starts on a condition.

		``Timesheet.end_date`` is not required, and the harness evaluates a filter
		the way Frappe parses it and the way SQL compares it: ``NULL >= x`` is
		never true. A query carrying the bare comparison would therefore lose
		those rows before the fallback could see them, which is exactly the defect
		this control pins — and ``["or", [...]]`` would not even parse, because a
		group starts with a condition and not with the operator.
		"""

		self.bulk.create_dpae_batch(start_date=harness.START_DATE, end_date=harness.START_DATE)
		filters = next(filters for doctype, filters in self.store.queries if doctype == "Timesheet")
		self.assertIsInstance(filters, list)
		self.assertEqual(len(filters), 3, filters)
		self.assertEqual(filters[1], "and", filters)
		self.assertNotEqual(str(filters[0]).lower(), "or", filters)

		tree = harness.filter_syntax.parse(filters, fields=harness.FILTER_FIELDS["Timesheet"])
		self.assertEqual(tree[0], "and", tree)
		start_bound, window = tree[1]
		self.assertEqual(start_bound[1:3], ("start_date", "<="), start_bound)
		self.assertEqual(window[0], "or", window)
		self.assertIn(
			("end_date", ">=", harness.START_DATE),
			[clause[1:] for clause in harness.filter_syntax.conditions(window)],
		)
		self.assertIn(
			("end_date", "is", "not set"),
			[clause[1:] for clause in harness.filter_syntax.conditions(window)],
		)

	def test_the_previous_filter_shape_is_refused_by_the_frappe_parser(self):
		"""The rejected form, replayed: it is not a group Frappe knows.

		``["or", [[...], [...]]]`` puts the operator where a condition belongs. No
		branch of ``apply_filters`` detects that as nested, so the clause reaches
		``apply_list_filters`` as ``[field, value]`` and the fieldname ``"or"`` is
		refused — the very failure the previous delivery shipped.
		"""

		start, end = harness.START_DATE, "2026-12-31"
		rejected = [
			["Timesheet", "start_date", "<=", end],
			["or", [["Timesheet", "end_date", ">=", start], ["Timesheet", "end_date", "is", "not set"]]],
		]
		with self.assertRaises(harness.filter_syntax.FrappeFilterError) as raised:
			harness.filter_syntax.parse(rejected, fields=harness.FILTER_FIELDS["Timesheet"])
		self.assertIn("or", str(raised.exception))

		# And the nested parser alone refuses the same leading operator, with the
		# message the server throws for a group that does not start on a condition.
		with self.assertRaises(harness.filter_syntax.FrappeFilterError) as raised:
			harness.filter_syntax.parse_group(
				["or", ["Timesheet", "end_date", ">=", start]],
				fields=harness.FILTER_FIELDS["Timesheet"],
			)
		self.assertIn("Invalid start for filter condition", str(raised.exception))

	def test_an_empty_end_date_is_read_as_missing(self):
		self.sheet()["end_date"] = ""
		result = self.bulk.create_dpae_batch(start_date=harness.START_DATE, end_date=harness.START_DATE)
		self.assertIn(harness.DETAIL, [row["timesheet_detail"] for row in result["created"]])

	def test_a_missing_end_date_window_stays_the_start_day_only(self):
		self.sheet()["start_date"] = "2026-11-01"
		self.sheet(harness.OTHER_TIMESHEET)["start_date"] = "2027-03-01"
		result = self.bulk.create_dpae_batch(start_date=harness.START_DATE, end_date=harness.START_DATE)
		self.assertEqual(result["created"], [])

	def test_a_sheet_whose_window_ends_before_the_period_is_not_selected(self):
		self.sheet()["start_date"] = "2026-11-01"
		self.sheet()["end_date"] = "2026-11-30"
		self.sheet(harness.OTHER_TIMESHEET)["start_date"] = "2027-03-01"
		result = self.bulk.create_dpae_batch(start_date="2026-12-01", end_date="2026-12-31")
		self.assertEqual(result["created"], [])

	def test_a_single_bound_is_refused(self):
		with self.assertRaises(harness.ValidationError) as raised:
			self.bulk.create_dpae_batch(start_date="2026-12-01")
		self.assertIn("start_date", str(raised.exception))

	def test_a_date_that_is_not_iso_is_refused(self):
		with self.assertRaises(harness.ValidationError) as raised:
			self.bulk.create_dpae_batch(start_date="01/12/2026", end_date="2026-12-31")
		self.assertIn("ISO", str(raised.exception))

	def test_an_impossible_date_is_refused(self):
		with self.assertRaises(harness.ValidationError):
			self.bulk.create_dpae_batch(start_date="2026-13-01", end_date="2026-12-31")

	def test_an_inverted_period_is_refused(self):
		with self.assertRaises(harness.ValidationError) as raised:
			self.bulk.create_dpae_batch(start_date="2026-12-31", end_date="2026-12-01")
		self.assertIn("postérieure", str(raised.exception))

	def test_a_period_over_the_bound_is_refused(self):
		with self.assertRaises(harness.ValidationError) as raised:
			self.bulk.create_dpae_batch(start_date="2026-01-01", end_date="2027-01-03")
		self.assertIn("dépasse", str(raised.exception))
		self.assertEqual(self.declarations(), {})

	def test_the_period_reports_the_lines_of_a_cancelled_sheet(self):
		self.sheet()["docstatus"] = 2
		self.sheet(harness.OTHER_TIMESHEET)["start_date"] = "2027-03-01"
		result = self.bulk.create_dpae_batch(start_date=harness.START_DATE, end_date=harness.START_DATE)
		self.assertEqual(result["created"], [])
		self.assertIn(harness.DETAIL, [row["timesheet_detail"] for row in result["skipped"]])
		self.assertIn("annulée", result["skipped"][0]["reason"])


def _frappe_query_path():
	"""The real ``frappe/database/query.py``, when this machine has one.

	``DPAE_FRAPPE_QUERY`` names it explicitly; otherwise the bench layout is
	tried — ``apps/hrms`` next to ``apps/frappe``. ``None`` means the parseur is
	not available here and the real-parser control is skipped, never faked.
	"""

	explicit = os.environ.get("DPAE_FRAPPE_QUERY")
	candidates = [explicit] if explicit else []
	candidates.append(os.path.join(os.path.dirname(REPO_ROOT), "frappe", "database", "query.py"))
	# The benches this forge keeps outside the workspace, read-only: a checkout
	# that is present must be used, otherwise the control skips while a parser
	# sits on the same machine and the "not available" message would be a lie.
	for pattern in ("/opt/data/work/*/apps/frappe/database/query.py", "/opt/data/work/*/frappe/database/query.py"):
		candidates.extend(sorted(glob.glob(pattern)))
	for candidate in candidates:
		if candidate and os.path.isfile(candidate):
			return candidate
	return None


class RealFrappeParserTest(unittest.TestCase):
	"""The period clause run through Frappe's own parser, not only the double.

	The transcription in ``frappe_filter_syntax`` is what every harness filter is
	evaluated with, so a shape it refuses fails a test. This class adds the direct
	evidence when a Frappe checkout is present: it extracts
	``_parse_nested_filters`` and ``_condition_to_criterion`` from the real
	``frappe/database/query.py`` and executes that source, with nothing stubbed
	but the pypika criterion builder.
	"""

	@classmethod
	def setUpClass(cls):
		path = _frappe_query_path()
		if not path:
			raise unittest.SkipTest("no frappe/database/query.py on this machine")
		import ast
		import textwrap
		import types

		with open(path, encoding="utf-8") as handle:
			source = handle.read()
		tree = ast.parse(source)
		wanted = ("_parse_nested_filters", "_condition_to_criterion")
		segments = {}
		for node in ast.walk(tree):
			if isinstance(node, ast.FunctionDef) and node.name in wanted:
				segments[node.name] = ast.get_source_segment(source, node)
		if set(segments) != set(wanted):
			raise unittest.SkipTest(f"unexpected parser shape in {path}")

		class Refused(Exception):
			pass

		def throw(message, *args, **kwargs):
			raise Refused(str(message))

		fake = types.ModuleType("frappe")
		fake._ = lambda text, *args, **kwargs: text
		fake.throw = throw
		fake.ValidationError = Refused

		body = "\n\n".join(textwrap.dedent(segments[name]).replace("\t", "    ") for name in wanted)
		module = "class Query:\n" + textwrap.indent(body, "    ")
		namespace = {
			"frappe": fake,
			"_": fake._,
			"OPERATOR_MAP": {
				operator: None
				for operator in (
					"=",
					"!=",
					"<",
					">",
					"<=",
					">=",
					"in",
					"not in",
					"like",
					"not like",
					"between",
					"is",
				)
			},
			"get_additional_filters_from_hooks": lambda: {},
		}
		# The transcribed functions import ``_`` from ``frappe`` inside the body.
		previous = sys.modules.get("frappe")
		sys.modules["frappe"] = fake
		try:
			exec(compile(module, path, "exec"), namespace)
		finally:
			if previous is None:
				sys.modules.pop("frappe", None)
			else:
				sys.modules["frappe"] = previous

		class Node:
			def __init__(self, label):
				self.label = label

			def __and__(self, other):
				return Node(f"AND({self.label}, {other.label})")

			def __or__(self, other):
				return Node(f"OR({self.label}, {other.label})")

		query = namespace["Query"]()
		query._build_criterion_for_simple_filter = lambda field, value, operator="=", doctype=None: Node(
			f"{field} {operator} {value}"
		)
		cls.query = query
		cls.refused = Refused
		cls.path = path

	def test_the_real_parser_accepts_the_canonical_period_clause(self):
		start, end = harness.START_DATE, "2026-12-31"
		tree = self.query._parse_nested_filters(
			[
				["Timesheet", "start_date", "<=", end],
				"and",
				[
					["Timesheet", "end_date", ">=", start],
					"or",
					["Timesheet", "end_date", "is", "not set"],
				],
			]
		)
		self.assertEqual(
			tree.label,
			f"AND(start_date <= {end}, OR(end_date >= {start}, end_date is not set))",
			self.path,
		)

	def test_the_real_parser_refuses_a_group_that_starts_on_the_operator(self):
		with self.assertRaises(self.refused) as raised:
			self.query._parse_nested_filters(
				[
					"or",
					[
						["Timesheet", "end_date", ">=", harness.START_DATE],
						["Timesheet", "end_date", "is", "not set"],
					],
				]
			)
		self.assertIn("Invalid start for filter condition", str(raised.exception))


class DuplicateTest(BulkTestCase):
	"""A covered line is skipped, and its declaration is left as it is."""

	def test_a_covered_line_is_skipped_with_its_declaration(self):
		existing = self.controller.create_from_timesheet_detail(harness.DETAIL)
		result = self.bulk.create_dpae_batch(timesheet=harness.TIMESHEET)
		self.assertEqual(result["created"], [])
		self.assertEqual(len(result["skipped"]), 1)
		self.assertEqual(result["skipped"][0]["dpae"], existing.name)
		self.assertIn(existing.name, result["skipped"][0]["reason"])

	def test_a_covered_line_keeps_the_status_of_its_declaration(self):
		existing = self.controller.create_from_timesheet_detail(harness.DETAIL)
		self.declarations()[existing.name]["status"] = "Test"
		self.bulk.create_dpae_batch(timesheet=harness.TIMESHEET)
		self.assertEqual(self.declarations()[existing.name]["status"], "Test")
		self.assertEqual(len(self.declarations()), 1)

	def test_a_covered_line_does_not_stop_the_others(self):
		self.controller.create_from_timesheet_detail(harness.DETAIL)
		result = self.bulk.create_dpae_batch(start_date=harness.START_DATE, end_date=harness.START_DATE)
		self.assertEqual([row["timesheet_detail"] for row in result["created"]], [harness.OTHER_DETAIL])
		self.assertEqual([row["timesheet_detail"] for row in result["skipped"]], [harness.DETAIL])
		self.assertEqual(result["errors"], [])


class EligibilityTest(BulkTestCase):
	"""Lines without an employee or without a company are reported, not declared."""

	def test_a_sheet_without_employee_reports_an_error(self):
		self.sheet()["employee"] = None
		self.sheet(harness.OTHER_TIMESHEET)["start_date"] = "2027-03-01"
		result = self.bulk.create_dpae_batch(start_date=harness.START_DATE, end_date=harness.START_DATE)
		self.assertEqual(result["created"], [])
		self.assertIn("salarié", result["errors"][0]["reason"])
		self.assertEqual(result["errors"][0]["timesheet_detail"], harness.DETAIL)

	def test_a_sheet_without_company_reports_an_error(self):
		self.sheet()["company"] = None
		result = self.bulk.create_dpae_batch(timesheet=harness.TIMESHEET)
		self.assertEqual(result["created"], [])
		self.assertIn("société", result["errors"][0]["reason"])

	def test_an_ineligible_line_does_not_stop_the_others(self):
		self.sheet()["employee"] = None
		result = self.bulk.create_dpae_batch(start_date=harness.START_DATE, end_date=harness.START_DATE)
		self.assertEqual([row["timesheet_detail"] for row in result["created"]], [harness.OTHER_DETAIL])
		self.assertEqual(result["errors"][0]["timesheet_detail"], harness.DETAIL)


class InsertionRefusedTest(BulkTestCase):
	"""One savepoint per line: a refused insertion leaves no declaration behind."""

	def test_a_refused_insertion_is_rolled_back_and_the_others_continue(self):
		real = self.bulk.create_from_timesheet_detail

		def refuse(detail):
			if detail == harness.OTHER_DETAIL:
				# A declaration is written and then refused: the savepoint of the
				# line has to take that row — and the projection it wrote — back.
				real(detail)
				raise harness.ValidationError("Champ « siret » : établissement requis")
			return real(detail)

		self.bulk.create_from_timesheet_detail = refuse
		self.addCleanup(setattr, self.bulk, "create_from_timesheet_detail", real)

		result = self.bulk.create_dpae_batch(start_date=harness.START_DATE, end_date=harness.START_DATE)

		self.assertEqual([row["timesheet_detail"] for row in result["created"]], [harness.DETAIL])
		self.assertEqual(len(result["errors"]), 1)
		self.assertEqual(result["errors"][0]["timesheet_detail"], harness.OTHER_DETAIL)
		self.assertIn("siret", result["errors"][0]["reason"])
		# No residual declaration, no residual projection, one rollback recorded.
		self.assertEqual(len(self.declarations()), 1)
		self.assertNotIn("status", self.line(harness.OTHER_DETAIL))
		self.assertIn(self.bulk.CREATE_SAVEPOINT, self.store.rollbacks)

	def test_a_successful_line_releases_its_savepoint(self):
		self.bulk.create_dpae_batch(timesheet=harness.TIMESHEET)
		self.assertIn(self.bulk.CREATE_SAVEPOINT, self.store.released_savepoints)
		self.assertNotIn(self.bulk.CREATE_SAVEPOINT, self.store.rollbacks)


class DraftOnlyTest(BulkTestCase):
	"""Every declaration created here is a draft, and no status moves."""

	def test_the_created_declarations_are_drafts(self):
		result = self.bulk.create_dpae_batch(start_date=harness.START_DATE, end_date=harness.START_DATE)
		self.assertEqual(len(result["created"]), 2)
		for row in result["created"]:
			self.assertEqual(row["status"], "Brouillon")
			self.assertEqual(self.declarations()[row["dpae"]]["status"], "Brouillon")

	def test_no_other_status_is_ever_written(self):
		self.bulk.create_dpae_batch(start_date=harness.START_DATE, end_date=harness.START_DATE)
		statuses = {row["status"] for row in self.declarations().values()}
		self.assertEqual(statuses, {"Brouillon"})

	def test_the_status_of_the_sheet_is_untouched(self):
		self.sheet()["status"] = "Sent"
		self.bulk.create_dpae_batch(timesheet=harness.TIMESHEET)
		self.assertEqual(self.sheet()["status"], "Sent")

	def test_the_line_status_stays_the_one_of_its_sheet(self):
		self.sheet()["status"] = "Sent"
		self.bulk.create_dpae_batch(timesheet=harness.TIMESHEET)
		self.assertEqual(self.line()["status"], "Sent")
		self.assertNotIn("Declared", json.dumps(list(self.line().values())))


class MotifWhitelistTest(BulkTestCase):
	"""No motif ever carries the text of an exception, only a whitelisted one."""

	def refuse_with(self, error):
		real = self.bulk.create_from_timesheet_detail

		def refuse(detail):
			raise error

		self.bulk.create_from_timesheet_detail = refuse
		self.addCleanup(setattr, self.bulk, "create_from_timesheet_detail", real)
		return self.bulk.create_dpae_batch(timesheet=harness.TIMESHEET)

	def test_a_validation_error_quoting_a_nir_and_a_password_is_not_echoed(self):
		result = self.refuse_with(
			harness.ValidationError(
				f"NIR {harness.FICTIVE_NIR} invalide, mot de passe {harness.FICTIVE_PASSWORD}"
			)
		)
		payload = json.dumps(result, ensure_ascii=False)
		self.assertEqual(len(result["errors"]), 1)
		self.assertNotIn(harness.FICTIVE_NIR, payload)
		self.assertNotIn(harness.FICTIVE_PASSWORD, payload)
		self.assertNotIn("invalide", payload)
		self.assertEqual(result["errors"][0]["reason"], self.bulk.REASONS["validation_refused"])

	def test_a_known_field_is_quoted_without_the_message(self):
		result = self.refuse_with(
			harness.ValidationError("Champ « siret » : établissement inexistant, NIR " + harness.FICTIVE_NIR)
		)
		reason = result["errors"][0]["reason"]
		self.assertEqual(reason, self.bulk.motif("validation_refused_field", field="siret"))
		self.assertIn("siret", reason)
		self.assertNotIn("établissement inexistant", reason)
		self.assertNotIn(harness.FICTIVE_NIR, reason)

	def test_a_field_outside_the_whitelist_is_dropped(self):
		result = self.refuse_with(
			harness.ValidationError(
				f"Champ « nir_{harness.FICTIVE_NIR} » : {harness.FICTIVE_PASSWORD} refusé"
			)
		)
		reason = result["errors"][0]["reason"]
		self.assertEqual(reason, self.bulk.REASONS["validation_refused"])
		self.assertNotIn(harness.FICTIVE_NIR, reason)

	def test_a_foreign_exception_is_reduced_to_its_whitelisted_motif(self):
		result = self.refuse_with(RuntimeError(f"secret {harness.FICTIVE_PASSWORD}"))
		reason = result["errors"][0]["reason"]
		self.assertEqual(reason, self.bulk.REASONS["operation_refused"])
		self.assertNotIn(harness.FICTIVE_PASSWORD, reason)

	def test_the_whitelist_is_the_only_source_of_a_motif(self):
		self.assertEqual(
			self.bulk.motif("duplicate", dpae="DPAE-2026-00001"), "DPAE-2026-00001 couvre déjà cette ligne"
		)
		for code, text in self.bulk.REASONS.items():
			with self.subTest(code=code):
				self.assertIsInstance(text, str)
				self.assertTrue(text.strip())


class BoundedResultTest(BulkTestCase):
	"""The answer is exactly three bounded lists, with no secret in them."""

	def test_the_answer_carries_the_three_expected_lists(self):
		result = self.bulk.create_dpae_batch(timesheet=harness.TIMESHEET)
		self.assertEqual(set(result), {"created", "skipped", "errors"})
		self.assertIsInstance(result["created"], list)

	def test_the_creation_is_bounded(self):
		for index in range(205):
			self.add_line(f"dpae-line-bulk-{index:04d}")
		result = self.bulk.create_dpae_batch(timesheet=harness.TIMESHEET)
		handled = len(result["created"]) + len(result["skipped"]) + len(result["errors"])
		self.assertEqual(handled, self.bulk.MAX_BATCH_LINES)
		self.assertLessEqual(len(result["created"]), self.bulk.MAX_BATCH_LINES)

	def test_the_answer_carries_no_secret_and_no_flow(self):
		result = self.bulk.create_dpae_batch(start_date=harness.START_DATE, end_date=harness.START_DATE)
		payload = json.dumps(result, ensure_ascii=False)
		for secret in (
			harness.FICTIVE_NIR,
			harness.FICTIVE_NIR_KEY,
			harness.FICTIVE_PASSWORD,
			"<FR_DUE_Upload",
		):
			with self.subTest(secret=secret):
				self.assertNotIn(secret, payload)
		for word in ("nir", "motdepasse", "password", "token", "jeton"):
			self.assertNotIn(word, payload.lower())


class PermissionTest(BulkTestCase):
	"""The batch creation is HR only, and the endpoint is whitelisted."""

	def test_hr_user_and_hr_manager_may_create(self):
		for role in ("HR User", "HR Manager"):
			with self.subTest(role=role):
				harness.reset()
				self.act_as(role)
				result = self.bulk.create_dpae_batch(timesheet=harness.TIMESHEET)
				self.assertEqual(len(result["created"]), 1)

	def test_other_roles_are_refused(self):
		self.act_as("Employee")
		with self.assertRaises(harness.PermissionError):
			self.bulk.create_dpae_batch(timesheet=harness.TIMESHEET)
		self.assertEqual(self.declarations(), {})

	def test_the_endpoint_is_whitelisted(self):
		self.assertTrue(getattr(self.bulk.create_dpae_batch, "whitelisted", False))


class TimesheetFormAssetTest(BulkTestCase):
	"""The Timesheet button: HR only, one call, counters, then a reload."""

	def test_the_sheet_button_calls_the_batch_endpoint(self):
		source = self.asset(FORM_ASSET)
		self.assertIn("Créer les DPAE de la feuille", source)
		self.assertIn("hrms.hr.doctype.dpae.bulk.create_dpae_batch", source)
		self.assertIn("args: { timesheet: frm.doc.name }", source)
		# The module is ``bulk.py``: a call to ``dpae.batch`` reaches nothing.
		self.assertNotIn("dpae.batch.", source)

	def test_the_sheet_button_stays_behind_the_hr_gate(self):
		source = self.asset(FORM_ASSET)
		self.assertIn("has_dpae_role() && frm.doc.docstatus < 2", source)

	def test_the_sheet_button_shows_counters_and_motifs_then_reloads(self):
		source = self.asset(FORM_ASSET)
		self.assertIn("Créés : {0} · ignorés : {1} · refusés : {2}", source)
		self.assertIn("row.reason", source)
		self.assertIn("frm.reload_doc()", source)

	def test_the_sheet_button_escapes_what_it_prints(self):
		self.assertIn("frappe.utils.escape_html", self.asset(FORM_ASSET))

	def test_the_form_asset_names_no_secret(self):
		source = self.asset(FORM_ASSET).lower()
		for word in ("nir", "password", "mot de passe", "motdepasse", "token", "jeton"):
			with self.subTest(word=word):
				self.assertNotIn(word, source)
		self.assertNotIn("console.log", self.asset(FORM_ASSET))


class ReportAssetTest(BulkTestCase):
	"""The report button: HR only, the report period, counters, then a refresh."""

	def test_the_report_offers_a_period_creation(self):
		source = self.asset(REPORT_ASSET)
		self.assertIn("onload: function (report)", source)
		self.assertIn("add_inner_button", source)
		self.assertIn("Créer les DPAE de la période", source)

	def test_the_report_sends_its_own_date_filters(self):
		source = self.asset(REPORT_ASSET)
		self.assertIn("report.get_values()", source)
		self.assertIn("args: { start_date: start, end_date: end }", source)
		self.assertIn("hrms.hr.doctype.dpae.bulk.create_dpae_batch", source)
		self.assertNotIn("dpae.batch.", source)

	def test_the_report_states_which_dates_the_period_covers(self):
		self.assertIn("dates des feuilles de temps", self.asset(REPORT_ASSET))

	def test_the_report_action_is_gated_on_hr_roles(self):
		source = self.asset(REPORT_ASSET)
		self.assertIn("has_dpae_role()", source)
		self.assertIn("DPAE_ROLES", source)

	def test_the_report_asset_names_no_secret(self):
		source = self.asset(REPORT_ASSET).lower()
		for word in ("nir", "password", "mot de passe", "motdepasse", "token", "jeton"):
			with self.subTest(word=word):
				self.assertNotIn(word, source)


if __name__ == "__main__":
	unittest.main()
