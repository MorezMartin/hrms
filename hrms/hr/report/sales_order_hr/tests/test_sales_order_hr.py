# License: GNU General Public License v3. See license.txt

"""Tests of the ``Sales Order HR`` report, replayed offline.

``bench`` is not available on this forge, so this suite installs the in-memory
double of :mod:`sales_order_hr_harness` and exercises the real report module:

    python3 -m unittest discover -s hrms/hr/report/sales_order_hr/tests -p 'test_*.py'

Covered, as the contract requires: the propagation of ``timesheet_detail`` to the
rows, the lines whose parent timesheet is gone, the ``None`` dates, the existing
sort, the generic ``status`` of the line and the declaration status attached to
a linked line as two distinct columns — the latter read from ``DPAE.status``,
never from a line field — the absence of any DPAE state for a line without
detail or for a non-HR session, the absence of a payroll identifier in the rows
and in the report asset, and the HR-only action offered by that asset.
"""

from __future__ import annotations

import json
import os
import re
import socket
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import sales_order_hr_harness as harness

STORE = harness.install()
REPORT = STORE.report

ASSET = os.path.join(harness.REPORT_DIR, "sales_order_hr.js")

NO_SECRET_COLUMNS = ("nir", "nir_key", "password", "token")
NO_SECRET_WORDS = ("nir", "motdepasse", "mot de passe", "password", "token", "jeton")


def forbidden(*args, **kwargs):
	raise AssertionError("network access attempted by the Sales Order HR report")


class ReportTestCase(unittest.TestCase):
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

	def run_report(self, **overrides):
		columns, data, message, chart, summary = REPORT.execute(harness.filters(**overrides))
		return columns, data, message, chart, summary

	def rows_for(self, data, detail):
		return [row for row in data if row.get("timesheet_detail") == detail]

	def asset(self):
		with open(ASSET, encoding="utf-8") as handle:
			return handle.read()


class ReportShapeTest(ReportTestCase):
	def test_the_report_returns_its_five_parts(self):
		columns, data, message, chart, summary = self.run_report()
		self.assertTrue(columns)
		self.assertTrue(data)
		self.assertIsNone(message)
		self.assertTrue(chart["data"]["labels"])
		self.assertTrue(summary)

	def test_the_columns_carry_the_timesheet_detail_and_its_declaration(self):
		columns, *_ = self.run_report()
		by_fieldname = {column["fieldname"]: column for column in columns}
		self.assertEqual(by_fieldname["timesheet_detail"]["options"], "Timesheet Detail")
		self.assertEqual(by_fieldname["dpae"]["options"], "DPAE")
		self.assertIn("line_status", by_fieldname)
		self.assertIn("declaration_status", by_fieldname)

	def test_the_columns_expose_no_payroll_identifier(self):
		columns, *_ = self.run_report()
		fieldnames = {column["fieldname"] for column in columns}
		for forbidden_name in NO_SECRET_COLUMNS:
			with self.subTest(field=forbidden_name):
				self.assertNotIn(forbidden_name, fieldnames)


class TimesheetDetailPropagationTest(ReportTestCase):
	def test_each_timesheet_detail_is_a_row_of_its_own(self):
		_, data, *_ = self.run_report()
		details = [row["timesheet_detail"] for row in data if row.get("timesheet_detail")]
		self.assertIn(harness.DETAIL_ONE, details)
		self.assertIn(harness.DETAIL_TWO, details)
		self.assertIn(harness.DETAIL_ORPHAN, details)
		self.assertIn(harness.DETAIL_NO_DATE, details)

	def test_a_timesheet_line_keeps_its_order_employee_and_bounds(self):
		_, data, *_ = self.run_report()
		(row,) = self.rows_for(data, harness.DETAIL_ONE)
		self.assertEqual(row["sales_order"], harness.SO_ONE)
		self.assertEqual(row["employee"], harness.EMPLOYEE_ONE)
		self.assertEqual(row["employee_name"], "Jean Fictif")
		self.assertEqual(row["activity_type"], "Consulting")
		self.assertEqual(row["from_time"], f"{harness.START} 09:00:00")
		self.assertEqual(row["to_time"], f"{harness.START} 11:00:00")
		self.assertEqual(row["timesheets"], harness.TIMESHEET_ONE)

	def test_the_order_of_the_line_is_the_one_it_carries(self):
		_, data, *_ = self.run_report()
		(row,) = self.rows_for(data, harness.DETAIL_TWO)
		self.assertEqual(row["sales_order"], harness.SO_TWO)
		self.assertEqual(row["employee"], harness.EMPLOYEE_TWO)

	def test_a_line_without_parent_timesheet_stays_visible(self):
		_, data, *_ = self.run_report()
		(row,) = self.rows_for(data, harness.DETAIL_ORPHAN)
		self.assertEqual(row["timesheet_detail"], harness.DETAIL_ORPHAN)
		self.assertEqual(row["sales_order"], harness.SO_ONE)
		self.assertEqual(row["activity_type"], "Maintenance")
		self.assertEqual(row["from_time"], f"{harness.START} 10:00:00")
		self.assertIsNone(row.get("employee"))

	def test_none_dates_are_kept_without_raising(self):
		_, data, *_ = self.run_report()
		(row,) = self.rows_for(data, harness.DETAIL_NO_DATE)
		self.assertIsNone(row["from_time"])
		self.assertIsNone(row["to_time"])

	def test_the_existing_sort_puts_empty_dates_last(self):
		_, data, *_ = self.run_report()
		# The report sorts the lines of one sales order: compare within SO_ONE.
		order = [
			row["timesheet_detail"]
			for row in data
			if row.get("sales_order") == harness.SO_ONE and row.get("timesheet_detail")
		]
		self.assertEqual(order[-1], harness.DETAIL_NO_DATE)
		self.assertLess(
			order.index(harness.DETAIL_ONE),
			order.index(harness.DETAIL_ORPHAN),
		)

	def test_the_sort_key_tolerates_none_and_dates(self):
		self.assertTrue(REPORT._sort_key(None) > REPORT._sort_key("2026-12-01 09:00:00"))
		self.assertEqual(REPORT._sort_key("2026-12-01 09:00:00"), (0, "2026-12-01 09:00:00"))

	def test_a_shift_request_line_is_still_merged_with_its_timesheet_line(self):
		self.store.seed_shift_request()
		_, data, *_ = self.run_report()
		(row,) = self.rows_for(data, harness.DETAIL_ONE)
		self.assertEqual(row["shift_requests"], "SR-SOHR-0001")


class DpaeStateTest(ReportTestCase):
	def test_the_declaration_of_a_line_is_attached(self):
		_, data, *_ = self.run_report()
		(row,) = self.rows_for(data, harness.DETAIL_ONE)
		self.assertEqual(row["dpae"], harness.DPAE_NAME)
		self.assertEqual(row["declaration_status"], "Brouillon")

	def test_every_status_of_the_vocabulary_is_displayed_as_is(self):
		for status in ("Brouillon", "Validé", "Test", "Déclaré"):
			with self.subTest(status=status):
				harness.reset()
				self.store.tables["DPAE"][harness.DPAE_NAME]["status"] = status
				_, data, *_ = self.run_report()
				(row,) = self.rows_for(data, harness.DETAIL_ONE)
				self.assertEqual(row["declaration_status"], status)

	def test_the_generic_status_of_the_line_is_its_own_column(self):
		_, data, *_ = self.run_report()
		(row,) = self.rows_for(data, harness.DETAIL_ONE)
		self.assertEqual(row["line_status"], "Submitted")
		self.assertEqual(row["declaration_status"], "Brouillon")
		self.assertNotEqual(row["line_status"], row["declaration_status"])

	def test_a_declared_line_without_declaration_keeps_its_generic_status(self):
		_, data, *_ = self.run_report()
		(row,) = self.rows_for(data, harness.DETAIL_TWO)
		self.assertEqual(row["line_status"], "Declared")
		self.assertNotIn("dpae", row)
		self.assertNotIn("declaration_status", row)

	def test_the_declaration_status_is_read_from_the_declaration(self):
		"""The line says ``Declared``, the DPAE says ``Validé``: the DPAE wins.

		The declaration column must never be derived from the generic status of
		the line, which is what the retired ``dpae_status`` field used to be.
		"""

		self.store.tables["Timesheet Detail"][harness.DETAIL_ONE]["status"] = "Declared"
		self.store.tables["DPAE"][harness.DPAE_NAME]["status"] = "Validé"
		_, data, *_ = self.run_report()
		(row,) = self.rows_for(data, harness.DETAIL_ONE)
		self.assertEqual(row["line_status"], "Declared")
		self.assertEqual(row["declaration_status"], "Validé")

	def test_a_row_without_timesheet_detail_carries_no_dpae_key(self):
		_, data, *_ = self.run_report()
		without_detail = [row for row in data if not row.get("timesheet_detail")]
		self.assertTrue(without_detail)
		for row in without_detail:
			self.assertNotIn("dpae", row)
			self.assertNotIn("declaration_status", row)

	def test_a_non_hr_session_receives_no_dpae_state(self):
		self.store.set_roles("Sales User")
		_, data, *_ = self.run_report()
		self.assertTrue(data)
		for row in data:
			self.assertNotIn("dpae", row)
			self.assertNotIn("declaration_status", row)

	def test_the_report_rows_never_carry_a_payroll_identifier(self):
		_, data, *_ = self.run_report()
		for row in data:
			for forbidden_name in NO_SECRET_COLUMNS:
				with self.subTest(field=forbidden_name):
					self.assertNotIn(forbidden_name, row)
		payload = json.dumps([dict(row) for row in data])
		self.assertNotIn(harness.FICTIVE_NIR, payload)
		self.assertNotIn(harness.FICTIVE_NIR_KEY + '"', payload)


class ReportAssetTest(ReportTestCase):
	"""The report asset: HR-only action, no action without a detail, no secret."""

	def test_the_dpae_action_is_gated_on_hr_roles(self):
		source = self.asset()
		self.assertIn('"HR User"', source)
		self.assertIn('"HR Manager"', source)
		self.assertIn("has_dpae_role()", source)

	def test_the_action_requires_a_timesheet_detail_on_the_row(self):
		source = self.asset()
		self.assertIn("data && data.timesheet_detail", source)
		self.assertIn("if (!timesheet_detail || !has_dpae_role())", source)

	def test_the_action_opens_the_draft_or_calls_the_existing_creation(self):
		source = self.asset()
		self.assertIn('frappe.set_route("Form", "DPAE"', source)
		self.assertIn("create_from_timesheet_detail", source)

	def test_the_status_column_is_the_declaration_one(self):
		source = self.asset()
		self.assertIn("column.id == 'declaration_status'", source)
		self.assertIn("data.declaration_status", source)
		self.assertNotIn("dpae_status", source)

	def test_the_status_column_shows_every_vocabulary_value(self):
		source = self.asset()
		for status in ("Brouillon", "Validé", "Test", "Déclaré"):
			with self.subTest(status=status):
				self.assertIn(status, source)

	def test_the_asset_names_no_payroll_identifier(self):
		source = self.asset().lower()
		for word in NO_SECRET_WORDS:
			with self.subTest(word=word):
				self.assertIsNone(
					re.search(rf"\b{re.escape(word)}\b", source),
					f"{word} should not appear in the report asset",
				)


if __name__ == "__main__":
	unittest.main()
