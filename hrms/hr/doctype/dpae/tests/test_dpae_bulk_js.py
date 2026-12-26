# License: GNU General Public License v3. See license.txt

"""The three desk assets, executed — not merely parsed.

``node --check`` proves a script parses; it says nothing about the method it
calls. This suite therefore runs each real asset through
``tests/js/dpae_asset_runner.js``, a Node harness that supplies the handful of
``frappe`` entry points the script uses, triggers the button it registers and
prints what happened as JSON: the method called, its arguments, the messages,
the confirmation and the refresh.

So the endpoints are proven by execution: the two creation actions must call
``hrms.hr.doctype.dpae.bulk.create_dpae_batch`` — never the ``dpae.batch``
module that does not exist — the deposit action must send the checked names and
nothing else, and each button must stay behind its role gate.

Run from the repository root, with ``node`` on the path:

    python3 -m unittest discover -s hrms/hr/doctype/dpae/tests -p 'test_dpae_bulk_js.py'

Nothing here reaches the network: the harness answers every ``frappe.call``
itself. When ``node`` is absent the suite skips with an explicit message
instead of passing silently.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import unittest

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(TESTS_DIR)))))
RUNNER = os.path.join(TESTS_DIR, "js", "dpae_asset_runner.js")

NODE = shutil.which("node")

SHEET_METHOD = "hrms.hr.doctype.dpae.bulk.create_dpae_batch"
DEPOSIT_METHOD = "hrms.hr.doctype.dpae.bulk.deposit_dpae_batch"

TIMESHEET = "TS-DPAE-0001"


class JsAssetTestCase(unittest.TestCase):
	"""Run one asset in Node and assert on what it really did."""

	def run_asset(self, scenario, **config):
		"""Execute ``scenario`` and return the JSON the runner printed."""

		if NODE is None:
			raise unittest.SkipTest("node is not installed: the asset cannot be executed here")
		completed = subprocess.run(
			[NODE, RUNNER, scenario, json.dumps(config)],
			cwd=REPO_ROOT,
			capture_output=True,
			text=True,
			check=False,
			timeout=180,
		)
		self.assertEqual(completed.returncode, 0, (completed.stdout or "") + (completed.stderr or "")[-1500:])
		self.assertTrue(completed.stdout.strip(), "the runner printed nothing")
		return json.loads(completed.stdout)

	def methods(self, run):
		return [call["method"] for call in run["calls"]]


class SheetButtonTest(JsAssetTestCase):
	"""``timesheet.js``: one call, the right module, counters, then a reload."""

	def test_the_sheet_script_calls_the_bulk_endpoint(self):
		run = self.run_asset("sheet", timesheet=TIMESHEET)
		self.assertEqual(self.methods(run), [SHEET_METHOD])
		self.assertEqual(run["calls"][0]["args"], {"timesheet": TIMESHEET})
		self.assertEqual(run["calls"][0]["keys"], ["timesheet"])
		self.assertTrue(run["calls"][0]["freeze"])

	def test_the_sheet_script_never_names_the_batch_module(self):
		run = self.run_asset("sheet")
		self.assertFalse(run["mentions_batch_module"])
		for method in self.methods(run):
			with self.subTest(method=method):
				self.assertNotIn("dpae.batch.", method)

	def test_the_sheet_script_shows_counters_and_motifs_then_reloads(self):
		run = self.run_asset("sheet")
		self.assertEqual(run["result"]["reloads"], 1)
		message = run["msgprints"][0]["message"]
		self.assertIn("Créés : 1 · ignorés : 1 · refusés : 1", message)
		self.assertIn("dpae-line-0002", message)
		self.assertIn("couvre déjà cette ligne", message)

	def test_the_sheet_script_escapes_what_it_prints(self):
		run = self.run_asset("sheet")
		message = run["msgprints"][0]["message"]
		self.assertIn("&lt;script&gt;", message)
		self.assertNotIn("<script>", message)

	def test_the_sheet_script_offers_nothing_on_a_cancelled_sheet(self):
		run = self.run_asset("sheet", docstatus=2)
		self.assertFalse(run["result"]["fired"])
		self.assertEqual(run["calls"], [])

	def test_the_sheet_script_offers_nothing_without_a_line(self):
		run = self.run_asset("sheet", lines=0)
		self.assertFalse(run["result"]["fired"])
		self.assertEqual(run["calls"], [])

	def test_the_sheet_script_is_gated_on_the_hr_roles(self):
		run = self.run_asset("sheet", roles=["Employee"])
		self.assertFalse(run["result"]["fired"])
		self.assertEqual(run["calls"], [])
		self.assertNotIn("Créer les DPAE de la feuille", run["result"]["buttons"])


class ReportButtonTest(JsAssetTestCase):
	"""``sales_order_hr.js``: the report's own filters, the bulk module, a refresh."""

	def test_the_report_script_calls_the_bulk_endpoint_with_its_filters(self):
		run = self.run_asset("report", start="2026-12-01", end="2026-12-31")
		self.assertEqual(self.methods(run), [SHEET_METHOD])
		self.assertEqual(run["calls"][0]["args"], {"start_date": "2026-12-01", "end_date": "2026-12-31"})
		self.assertEqual(run["calls"][0]["keys"], ["end_date", "start_date"])

	def test_the_report_script_never_names_the_batch_module(self):
		run = self.run_asset("report")
		self.assertFalse(run["mentions_batch_module"])
		for method in self.methods(run):
			with self.subTest(method=method):
				self.assertNotIn("dpae.batch.", method)

	def test_the_report_script_refreshes_the_report_after_creation(self):
		run = self.run_asset("report")
		self.assertEqual(run["result"]["refreshes"], 1)
		self.assertEqual(run["msgprints"][0]["title"], "DPAE de la période")

	def test_the_report_script_refuses_an_empty_period(self):
		run = self.run_asset("report", start="", end="")
		self.assertEqual(run["calls"], [])
		self.assertIn("dates", run["msgprints"][0]["message"])

	def test_the_report_script_is_gated_on_the_hr_roles(self):
		run = self.run_asset("report", roles=["Sales User"])
		self.assertFalse(run["result"]["fired"])
		self.assertEqual(run["calls"], [])


class ListDepositTest(JsAssetTestCase):
	"""``dpae_list.js``: the checked names, a confirmation, one status, a reload."""

	def test_the_list_script_deposits_the_checked_dpae(self):
		run = self.run_asset("list", checked=["DPAE-2026-00001", "DPAE-2026-00002"])
		self.assertEqual(self.methods(run), [DEPOSIT_METHOD])
		self.assertEqual(run["calls"][0]["keys"], ["names"])
		self.assertEqual(
			json.loads(run["calls"][0]["args"]["names"]),
			["DPAE-2026-00001", "DPAE-2026-00002"],
		)

	def test_the_list_script_asks_for_a_confirmation_first(self):
		run = self.run_asset("list", checked=["DPAE-2026-00001", "DPAE-2026-00002"])
		self.assertEqual(len(run["confirms"]), 1)
		self.assertIn("2", run["confirms"][0]["message"])
		self.assertIn("test", run["confirms"][0]["message"])

	def test_the_list_script_sends_no_status_proof_or_secret(self):
		run = self.run_asset("list")
		payload = json.dumps(run["calls"][0]["args"], ensure_ascii=False).lower()
		for forbidden in ("status", "proof", "preuve", "nir", "password", "motdepasse", "token", "jeton"):
			with self.subTest(forbidden=forbidden):
				self.assertNotIn(forbidden, payload)

	def test_the_list_script_shows_one_status_per_dpae_and_reloads(self):
		run = self.run_asset("list", checked=["DPAE-2026-00001", "DPAE-2026-00002"])
		self.assertEqual(run["result"]["refreshes"], 1)
		message = run["msgprints"][0]["message"]
		self.assertIn("DPAE-2026-00001", message)
		self.assertIn("DPAE-2026-00002", message)
		self.assertIn("Déclaré", message)
		self.assertIn("Validé", message)

	def test_the_list_script_shows_each_outcome(self):
		"""``transport_required`` and its siblings are displayed, per DPAE."""

		outcomes = ("transport_required", "validation_required", "reconciliation_required")
		answer = {
			"message": {
				"results": [
					{"dpae": f"DPAE-2026-0000{index}", "outcome": outcome, "status": "Validé"}
					for index, outcome in enumerate(outcomes, start=1)
				]
			}
		}
		run = self.run_asset("list", checked=["DPAE-2026-00001"], answer=answer)
		message = run["msgprints"][0]["message"]
		for outcome in outcomes:
			with self.subTest(outcome=outcome):
				self.assertIn(outcome, message)
		self.assertIn("Validé", message)

	def test_the_list_script_offers_no_retry_for_an_unknown_answer(self):
		"""``reconciliation_required`` stays a human decision: no second button."""

		answer = {
			"message": {
				"results": [
					{
						"dpae": "DPAE-2026-00001",
						"outcome": "reconciliation_required",
						"status": "Validé",
						"reason": "réconciliation obligatoire",
					}
				]
			}
		}
		run = self.run_asset("list", checked=["DPAE-2026-00001"], answer=answer)
		self.assertEqual(run["result"]["buttons"], ["Déposer les DPAE sélectionnés"])
		self.assertEqual(len(run["calls"]), 1)
		message = run["msgprints"][0]["message"]
		for forbidden in ("Relancer", "Réessayer", "retry", "Renvoyer"):
			with self.subTest(forbidden=forbidden):
				self.assertNotIn(forbidden, message)

	def test_the_list_script_refuses_an_empty_selection(self):
		run = self.run_asset("list", checked=[])
		self.assertEqual(run["calls"], [])
		self.assertEqual(run["confirms"], [])
		self.assertIn("Sélectionnez", run["msgprints"][0]["message"])
		self.assertEqual(run["result"]["refreshes"], 0)

	def test_the_list_script_is_gated_on_the_confirmation_roles(self):
		run = self.run_asset("list", roles=["HR User"])
		self.assertEqual(run["result"]["buttons"], [])
		self.assertEqual(run["calls"], [])
		self.assertFalse(run["mentions_batch_module"])


if __name__ == "__main__":
	unittest.main()
