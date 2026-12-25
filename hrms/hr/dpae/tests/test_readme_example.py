# License: GNU General Public License v3. See license.txt

"""The README example must run, not merely look plausible.

The ``python`` block of the "Utilisation" section is extracted from ``README.md``
and executed as written. Only the import machinery is arranged: ``hrms``,
``hrms.hr`` and ``hrms.hr.dpae`` are registered in ``sys.modules`` so the block's
``from hrms.hr.dpae import ...`` resolves to the package under test — the real
``hrms/__init__.py`` requires Frappe, which is exactly what this socle avoids.

The block is the offline one: it builds and validates a flow with dates computed
from today, so it stays inside the ``NAT/5491`` window whenever the suite runs.
The second block of that section reaches the URSSAF service and is deliberately
not executed here.
"""

from __future__ import annotations

import os
import re
import sys
import types
import unittest

import dpae_test_support as support

dpae = support.load_package()

README_PATH = os.path.join(support.PACKAGE_DIR, "README.md")


def _readme() -> str:
	with open(README_PATH, encoding="utf-8") as handle:
		return handle.read()


def _utilisation_block(text: str) -> str:
	"""Return the first ```python block of the "Utilisation" section."""

	start = text.index("## Utilisation")
	end = text.index("## Mode test et mode réel")
	section = text[start:end]
	match = re.search(r"```python\n(.*?)```", section, re.DOTALL)
	if not match:
		raise AssertionError("the Utilisation section carries no python block")
	return match.group(1)


def _install_import_stub() -> None:
	"""Register the package under ``hrms.hr.dpae`` without importing Frappe."""

	for name in ("hrms", "hrms.hr"):
		module = types.ModuleType(name)
		module.__path__ = []
		sys.modules[name] = module
	sys.modules["hrms.hr.dpae"] = dpae


class TestReadmeExample(unittest.TestCase):
	def setUp(self):
		self.text = _readme()

	def test_the_utilisation_section_has_two_blocks(self):
		section = self.text[self.text.index("## Utilisation") : self.text.index("## Mode test")]
		self.assertEqual(section.count("```python"), 2)
		self.assertIn("pas** exécuté par la suite de tests", section)

	def test_the_offline_block_runs_as_written(self):
		_install_import_stub()
		namespace: dict = {"__name__": "readme_example"}
		code = compile(_utilisation_block(self.text), "README.md", "exec")
		exec(code, namespace)

		# The block's own assertions ran; check the outcome it claims as well.
		self.assertEqual(namespace["issues"], [])
		payload = namespace["payload"]
		self.assertIsInstance(payload, bytes)
		self.assertIn(b"<FR_DUE_Upload.Test.Indicator>1</FR_DUE_Upload.Test.Indicator>", payload)
		self.assertTrue(payload.startswith(b'<?xml version="1.0" encoding="ISO-8859-1" ?>'))
		self.assertIn(b"<rxpers:FR_NNI.NIRKey.Text>40</rxpers:FR_NNI.NIRKey.Text>", payload)
		self.assertIn(b"<FR_EmployeeComplement.Birth_Department.Code>75<", payload)

	def test_the_example_dates_stay_inside_the_hire_window(self):
		_install_import_stub()
		namespace: dict = {"__name__": "readme_example"}
		exec(compile(_utilisation_block(self.text), "README.md", "exec"), namespace)
		declared_on = namespace["declared_on"]
		start = namespace["start_date"]
		self.assertLessEqual(abs((start - declared_on).days), 366)

	def test_the_example_uses_no_secret_and_no_real_identity(self):
		block = _utilisation_block(self.text)
		self.assertIn('siret="99999999999999"', block)
		self.assertNotIn("motdepasse", block)
		self.assertNotIn("DPAE_", block)
		# A password appears only in the network block, read from the environment.
		network_block = self.text[self.text.index("import os") :]
		self.assertIn('os.environ["DPAE_MOTDEPASSE"]', network_block)


if __name__ == "__main__":
	unittest.main()
