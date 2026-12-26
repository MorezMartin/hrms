# License: GNU General Public License v3. See license.txt

"""No delivered file may name a tree outside the sandbox the contract allows.

The contract bounds writes to ``workspaces/hephaistos/**`` and
``workspaces/shared-code/**``, and forbids the delivered tests from referencing
— or reading — anything outside them. The other trees this forge carries are not
part of the package, are not portable, and a test that reaches into one passes
on a machine that happens to have it and fails on one that does not.

``bench`` is not installed and no Frappe double is needed: this module reads the
files the package touched, and nothing else. From the repository root:

    python3 -m unittest discover -s hrms/hr/doctype/dpae/tests -p 'test_*.py'

The list comes from the local object store — ``git diff --name-only`` against the
base commit, plus the untracked files — so it is exactly the diff the gate
reviews. Each file is read and refused if it names a forbidden root, or an
absolute ``opt``-side path that is not under the workspace root.

The markers are assembled from fragments on purpose: this module is one of the
files it scans, so it must never contain the strings it forbids, or it would
flag itself and the scan would be circular.
"""

from __future__ import annotations

import os
import re
import subprocess
import unittest

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(
	os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(TESTS_DIR))))
)
WORKSPACES_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(REPO_ROOT)))

#: The base the package is built on: the diff against it is what the gate reads.
BASE_COMMIT = "0f43d63b6bf899f49bd4f06ed8b46095db846bcc"

_DATA = os.sep + "opt" + os.sep + "data"
_SYSTEM_TEMP = os.sep + "tmp"

#: Roots the contract forbids, each built rather than written.
FORBIDDEN_ROOTS = (
	_DATA + os.sep + "work",
	_DATA + "-fuse",
	_DATA + "-state",
	_DATA + os.sep + "profiles",
	_SYSTEM_TEMP + os.sep,
)

#: Any absolute path under the data root: everything but the workspace is out.
_DATA_PATH = re.compile(re.escape(_DATA) + r"(?:/[A-Za-z0-9_.-]+)*")


def _inside_workspace(path: str) -> bool:
	root = os.path.realpath(WORKSPACES_ROOT)
	return path == root or path.startswith(root + os.sep)


def _names(text: str, token: str) -> bool:
	"""Whether ``text`` carries ``token`` as a path of its own.

	A bare substring test is not enough: a forbidden sibling is a *prefix* of the
	workspace root this repository lives in, so a plain ``in`` would flag every
	delivered path. The match has to end on a separator or on the end of the text
	— unless the token already ends on one.
	"""

	if token.endswith(os.sep):
		return token in text
	return re.search(re.escape(token) + r"(?![A-Za-z0-9_.-])", text) is not None


def violations_of(text: str) -> list[str]:
	"""Every forbidden reference ``text`` carries, in the order they appear."""

	found = [root for root in FORBIDDEN_ROOTS if _names(text, root)]
	for match in _DATA_PATH.finditer(text):
		path = match.group(0)
		if not _inside_workspace(path):
			found.append(path)
	return found


def _git(*args) -> str:
	result = subprocess.run(
		["git", "-C", REPO_ROOT, *args],
		capture_output=True,
		text=True,
		check=False,
		timeout=120,
	)
	if result.returncode != 0:
		raise AssertionError(f"git {' '.join(args)} failed: {result.stderr.strip()}")
	return result.stdout


def changed_files() -> list[str]:
	"""The files of this package's diff against the base commit, existing ones."""

	tracked = _git("diff", "--name-only", BASE_COMMIT).split()
	untracked = _git("ls-files", "--others", "--exclude-standard").split()
	seen = []
	for relative in dict.fromkeys(tracked + untracked):
		absolute = os.path.join(REPO_ROOT, relative)
		if os.path.isfile(absolute):
			seen.append(relative)
	return seen


def read_text(relative: str):
	"""The file's text, or ``None`` when it is not UTF-8 (a compiled artifact)."""

	with open(os.path.join(REPO_ROOT, relative), "rb") as handle:
		raw = handle.read()
	try:
		return raw.decode("utf-8")
	except UnicodeDecodeError:
		return None


class ScopeHygieneTest(unittest.TestCase):
	"""The delivered diff names no tree the contract puts out of bounds."""

	@classmethod
	def setUpClass(cls):
		cls.files = changed_files()

	def test_the_scan_sees_the_package_it_guards(self):
		"""A scan over nothing would pass and prove nothing."""

		self.assertIn("hrms/hr/doctype/dpae/bulk.py", self.files)
		self.assertIn("hrms/hr/doctype/dpae/tests/test_dpae_scope_hygiene.py", self.files)
		self.assertGreater(len(self.files), 5)

	def test_no_file_names_a_forbidden_root(self):
		offenders = {}
		for relative in self.files:
			text = read_text(relative)
			if text is None:
				continue
			found = violations_of(text)
			if found:
				offenders[relative] = found
		self.assertEqual(
			offenders,
			{},
			"forbidden path references in the delivered diff: "
			+ ", ".join(f"{name} → {paths}" for name, paths in offenders.items()),
		)

	def test_the_assets_and_the_docs_are_scanned_too(self):
		"""The scan is not limited to Python: JSON, markdown and JS are read."""

		for relative in self.files:
			if relative.endswith((".py", ".json", ".md", ".js")):
				self.assertIsNotNone(
					read_text(relative), f"{relative} should be readable as text"
				)

	def test_the_detector_catches_a_forbidden_root(self):
		"""The marker is not vacuous: a sample naming one is refused."""

		sample = "path = " + _DATA + os.sep + "work" + os.sep + "bench"
		self.assertIn(_DATA + os.sep + "work", violations_of(sample))

	def test_the_detector_accepts_the_workspace(self):
		"""The repository's own location is not a violation."""

		self.assertEqual(violations_of("path = " + os.path.join(REPO_ROOT, "hrms")), [])

	def test_the_detector_catches_a_data_path_outside_the_workspace(self):
		"""Any other child of the data root is refused, not only the listed ones."""

		sample = "root = " + _DATA + os.sep + "elsewhere" + os.sep + "tree"
		found = violations_of(sample)
		self.assertTrue(
			any(path.startswith(_DATA + os.sep + "elsewhere") for path in found), found
		)

	def test_the_forbidden_root_is_not_confused_with_the_workspace(self):
		"""A forbidden sibling is a prefix of the workspace root: prove it separates."""

		workspace = os.path.join(WORKSPACES_ROOT, "hephaistos", "worktrees")
		self.assertEqual(violations_of("path = " + workspace), [])
		self.assertTrue(violations_of("path = " + _DATA + os.sep + "work" + os.sep + "x"))


if __name__ == "__main__":
	unittest.main()
