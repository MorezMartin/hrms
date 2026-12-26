# License: GNU General Public License v3. See license.txt

"""Locate a Frappe checkout this machine already carries, without leaving the workspace.

``bench`` is not installed on this forge, so two controls read the real Frappe
source directly: the period parser of :mod:`test_dpae_bulk`, and the locking-read
signature of :mod:`test_dpae_attempt_protection`. Both must read a tree the
contract allows, and a tree that is absent must mean "skip" — never a guess, and
never a path outside the sandbox.

Two sources, in this order:

* ``DPAE_FRAPPE_QUERY`` — the path of ``frappe/database/query.py``;
* ``FRAPPE_SOURCE`` — the path of the ``frappe`` package, or of a bench that
  holds ``apps/frappe/frappe``.

Then a bounded search of the sibling checkouts under the workspace root this
repository itself lives in. A candidate is kept only when its *real* path is
still inside that root: a symlink pointing elsewhere is dropped, so a control
cannot be steered out of the workspace by a link. Nothing is fetched, no network
call is made, and ``None`` means "not on this machine".

The workspace root is derived from this file's own location, so no absolute
sandbox path is written down here — a checkout that moves keeps working, and the
module cannot smuggle in a tree the contract forbids.
"""

from __future__ import annotations

import glob
import os

#: The test directory, and the repository root it sits in:
#: ``<workspaces>/hephaistos/worktrees/dpae-idempotence/hrms/hr/doctype/dpae/tests``.
TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(
	os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(TESTS_DIR))))
)

#: ``<workspaces>``: ``worktrees`` → ``hephaistos`` → the workspace root.
WORKSPACES_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(REPO_ROOT)))

#: Depths a sibling checkout can sit at, relative to the workspace root, bounded
#: on purpose: the bench shape (``x/apps/frappe``) and the plain checkout
#: (``x/y/frappe``) are the two layouts this forge uses.
_PATTERNS = (
	os.path.join("*", "frappe"),
	os.path.join("*", "apps", "frappe"),
	os.path.join("*", "*", "frappe"),
	os.path.join("*", "*", "apps", "frappe"),
	os.path.join("*", "*", "*", "frappe"),
)


def inside_workspace(path: str) -> bool:
	"""Whether ``path`` really lives under the workspace root, links resolved."""

	root = os.path.realpath(WORKSPACES_ROOT)
	real = os.path.realpath(path)
	return real == root or real.startswith(root + os.sep)


def _package_of(candidate: str):
	"""The ``frappe`` package directory inside ``candidate``, if there is one."""

	for package in (os.path.join(candidate, "frappe"), candidate):
		if os.path.isfile(os.path.join(package, "database", "database.py")):
			return package
	return None


def package_root():
	"""The ``frappe`` package directory of an authorised checkout, or ``None``.

	``FRAPPE_SOURCE`` is honoured as given — an operator naming a tree is the
	explicit entry point. Every searched candidate is filtered through
	:func:`inside_workspace`.
	"""

	explicit = os.environ.get("FRAPPE_SOURCE")
	if explicit:
		package = _package_of(explicit)
		if package:
			return package

	candidates = []
	for pattern in _PATTERNS:
		candidates.extend(sorted(glob.glob(os.path.join(WORKSPACES_ROOT, pattern))))
	for candidate in candidates:
		if not inside_workspace(candidate):
			continue
		package = _package_of(candidate)
		if package:
			return package
	return None


def query_path():
	"""The ``frappe/database/query.py`` of an authorised checkout, or ``None``."""

	explicit = os.environ.get("DPAE_FRAPPE_QUERY")
	if explicit and os.path.isfile(explicit):
		return explicit

	package = package_root()
	if package:
		candidate = os.path.join(package, "database", "query.py")
		if os.path.isfile(candidate):
			return candidate
	return None
