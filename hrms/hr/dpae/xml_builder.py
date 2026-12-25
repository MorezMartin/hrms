# License: GNU General Public License v3. See license.txt

"""Build the DPAE XML flow (``FR_DUE_Upload``).

The document reproduces the element names, prefixes, namespace declarations and
nesting order of the official example shipped with the guide NAT/5492 (October
2021) and declares ``ISO-8859-1``. It is written by hand rather than through
:mod:`xml.etree` because the official example declares seven namespace prefixes
while only four are used by elements: ``ElementTree`` would silently drop the
unused declarations and change the document identity.

No value is invented: a missing ``None``/blank field simply produces no element,
and :func:`build_dpae_xml` refuses to render a declaration that local validation
rejects. The only transformation applied to a supplied value is splitting a
15-character NIR into its 13-character base and its 2-character key, so that the
two documented elements receive the parts of the value the caller actually gave.

``Contract.contract_type`` is a ``NAT/5491`` control consumed by validation (it
drives the CTT exemption); it is deliberately not rendered, because the published
example only shows a ``FR_Contract.Nature.Code`` label (``CDI``) and no type
vocabulary — inventing one would be a fabricated vocabulary, not a reproduction.

The mode of an existing document is read back by parsing it
(:func:`read_test_indicator`), never by a substring search, so a namespaced,
reformatted or ambiguous real flow is still recognised — and a document whose
mode cannot be proven is refused rather than assumed to be a test flow.
"""

from __future__ import annotations

import datetime
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from xml.sax.saxutils import escape, quoteattr

from .constants import (
	MODE_INDICATORS,
	MODE_TEST,
	MODES,
	NAMESPACES,
	REAL_INDICATOR,
	ROOT_ELEMENT,
	TEST_INDICATOR,
	TEST_INDICATOR_TAG,
	XML_DECLARATION,
	XML_ENCODING,
)
from .errors import DpaeConfigError, DpaePayloadError, DpaeValidationError, ValidationIssue
from .models import DpaeDues
from .validation import split_nir, validate_dues

INDENT = "   "


def _is_blank(value) -> bool:
	return value is None or (isinstance(value, str) and not value.strip())


class _Writer:
	"""Minimal indented emitter that drops empty blocks instead of emitting them."""

	def __init__(self, depth: int = 0):
		self.depth = depth
		self.lines: list[str] = []

	@contextmanager
	def block(self, name: str):
		sub = _Writer(depth=self.depth + 1)
		yield sub
		if sub.lines:
			self.lines.append(f"{INDENT * self.depth}<{name}>")
			self.lines.extend(sub.lines)
			self.lines.append(f"{INDENT * self.depth}</{name}>")

	def leaf(self, name: str, value) -> None:
		if _is_blank(value):
			return
		self.lines.append(f"{INDENT * self.depth}<{name}>{escape(str(value))}</{name}>")


def indicator_for_mode(mode: str) -> str:
	"""Return the test indicator for ``mode``.

	Only the two literal strings ``"test"`` and ``"real"`` are accepted. Anything
	else — ``"120"``, ``"REAL"``, ``None`` — is rejected so that the real
	indicator can never be reached through a truthy value or a near-miss.
	"""

	if not isinstance(mode, str) or mode not in MODES:
		raise DpaeConfigError(
			f"unknown DPAE mode {mode!r}: expected exactly one of {MODES}; "
			"the real indicator requires the explicit mode 'real'"
		)
	return MODE_INDICATORS[mode]


def _local_name(tag) -> str:
	return str(tag).rsplit("}", 1)[-1]


def read_test_indicator(payload: bytes | str) -> str:
	"""Return the test indicator carried by ``payload``, or refuse the document.

	The document is parsed rather than pattern-matched, so a namespace prefix, an
	attribute or stray whitespace cannot hide the real indicator. Four structural
	conditions are enforced, all before any network call:

	* the root element is ``FR_DUE_Upload`` — a flow rooted anywhere else is not a
	  DPAE flow, so its indicator proves nothing;
	* the indicator is a **direct child** of that root — a nested
	  ``FR_DUE_Upload.Test.Indicator`` is refused, since the service reads the one
	  element of the flow and a nested copy could mask the value actually used;
	* exactly one such child exists;
	* its value is ``1`` or ``120``.

	The read fails closed: a malformed document, an absent, nested or repeated
	indicator and an unknown value are all refused instead of being read as
	"test".
	"""

	if isinstance(payload, str):
		try:
			data = payload.encode(XML_ENCODING)
		except UnicodeEncodeError as exc:
			raise DpaePayloadError(
				f"flow payload cannot be encoded in {XML_ENCODING}: {exc.reason}"
			) from None
	else:
		data = payload
	if not isinstance(data, (bytes, bytearray)) or not bytes(data).strip():
		raise DpaePayloadError("flow payload must be a non-empty XML document")

	try:
		root = ET.fromstring(bytes(data))
	except ET.ParseError as exc:
		raise DpaePayloadError(f"flow payload is not parsable XML: {exc}") from None

	root_name = _local_name(root.tag)
	if root_name != ROOT_ELEMENT:
		raise DpaePayloadError(
			f"flow payload is rooted on {root_name!r}, not {ROOT_ELEMENT!r}: "
			"its test indicator cannot be read, refusing"
		)

	parents = {child: parent for parent in root.iter() for child in parent}
	carriers = [element for element in root.iter() if _local_name(element.tag) == TEST_INDICATOR_TAG]

	nested = [element for element in carriers if parents.get(element) is not root]
	if nested:
		raise DpaePayloadError(
			f"flow payload carries a nested {TEST_INDICATOR_TAG}: only a direct child of "
			f"{ROOT_ELEMENT!r} is readable, refusing an ambiguous flow"
		)
	if not carriers:
		raise DpaePayloadError(
			f"flow payload carries no direct {TEST_INDICATOR_TAG}: its mode cannot be proven, "
			"refusing"
		)
	if len(carriers) > 1:
		raise DpaePayloadError(
			f"flow payload carries {len(carriers)} {TEST_INDICATOR_TAG} elements: ambiguous, refusing"
		)

	indicator = "".join((carriers[0].text or "").split())
	if indicator not in (TEST_INDICATOR, REAL_INDICATOR):
		raise DpaePayloadError(
			f"unknown {TEST_INDICATOR_TAG} {indicator!r}: expected {TEST_INDICATOR!r} or {REAL_INDICATOR!r}"
		)
	return indicator


def payload_is_real_mode(payload: bytes | str) -> bool:
	"""True when the parsed flow carries the real indicator (``120``).

	Raises :class:`~hrms.hr.dpae.errors.DpaePayloadError` on a malformed, absent
	or ambiguous indicator rather than answering ``False``: an unreadable document
	must never be mistaken for a test flow.
	"""

	return read_test_indicator(payload) == REAL_INDICATOR


def _root_attributes() -> str:
	return " ".join(f"xmlns:{prefix}={quoteattr(uri)}" for prefix, uri in NAMESPACES)


def _write_employer(writer: _Writer, employer) -> None:
	with writer.block("FR_Employer") as employer_writer:
		with employer_writer.block("FR_EmployerIdentity") as identity:
			identity.leaf("rxorg:FR_Organization.SIRET.Identifier", employer.siret)
			identity.leaf("rxorg:FR_Organization.APE.Code", employer.ape_code)
		employer_writer.leaf("FR_Employer.URSSAF.Code", employer.urssaf_code)
		with employer_writer.block("FR_EmployerAddress") as address:
			address.leaf("rxpadr:FR_PostalAddress.StreetDesignation.Text", employer.street_designation)
			address.leaf("rxpadr:FR_PostalAddress.Town.Text", employer.town)
			address.leaf("rxpadr:FR_PostalAddress.Postal.Code", employer.postal_code)
		with employer_writer.block("FR_EmployerContact") as contact:
			with contact.block("FR_PhoneNumber") as phone:
				phone.leaf("rxphadr:FR_PhoneAddress.PhoneNumber.Text", employer.phone_number)


def _write_employee(writer: _Writer, employee) -> None:
	# A 15-character NIR carries its key; the two documented elements receive the
	# two halves of the supplied value, and nothing is added when there is no key.
	nir_base, nir_key = split_nir(employee.nir, employee.nir_key)

	with writer.block("FR_Employee") as employee_writer:
		with employee_writer.block("FR_EmployeeIdentity") as identity:
			identity.leaf("rxpers:FR_PersonIdentity.Surname.Text", employee.surname)
			identity.leaf("rxpers:FR_PersonIdentity.ChristianName.Text", employee.christian_name)
			identity.leaf("rxpers:FR_PersonIdentity.Sex.Code", employee.sex_code)
			with identity.block("rxpers:FR_NNI") as nni:
				nni.leaf("rxpers:FR_NNI.NIR.Identifier", nir_base)
				nni.leaf("rxpers:FR_NNI.NIRKey.Text", nir_key)
			with identity.block("rxpers:FR_Birth") as birth:
				birth.leaf("rxpers:FR_Birth.Date", employee.birth_date)
				birth.leaf("rxpers:FR_Birth.Town.Text", employee.birth_town)
		with employee_writer.block("FR_EmployeeComplement") as complement:
			complement.leaf("FR_EmployeeComplement.Birth_Department.Code", employee.birth_department_code)


def _write_contract(writer: _Writer, contract) -> None:
	with writer.block("FR_Contract") as contract_writer:
		contract_writer.leaf("FR_Contract.StartContract.Date", contract.start_date)
		contract_writer.leaf("FR_Contract.StartContract.Time", contract.start_time)
		contract_writer.leaf("FR_Contract.EndContract.Date", contract.end_date)
		contract_writer.leaf("FR_Contract.Nature.Code", contract.nature_code)
		contract_writer.leaf("FR_Contract.HealthService.Text", contract.health_service_code)


def build_dpae_xml(
	dues: DpaeDues,
	mode: str = MODE_TEST,
	*,
	declared_on: datetime.date | str | None = None,
	enforce_hire_window: bool = True,
	allow_multiple_employees: bool = False,
) -> bytes:
	"""Render ``dues`` as an ``FR_DUE_Upload`` document encoded in ISO-8859-1.

	``mode`` defaults to ``"test"``. Passing ``"real"`` is the only way to emit
	the real indicator ``120``; any other value raises
	:class:`~hrms.hr.dpae.errors.DpaeConfigError`. A declaration with validation
	issues raises :class:`~hrms.hr.dpae.errors.DpaeValidationError` and renders
	nothing.

	``declared_on``, ``enforce_hire_window`` and ``allow_multiple_employees`` are
	forwarded to :func:`~hrms.hr.dpae.validation.validate_dues`: the hire-date
	window is enforced by default, and a flow carries one employee unless
	multi-hire is explicitly allowed.
	"""

	indicator = indicator_for_mode(mode)

	issues = validate_dues(
		dues,
		declared_on=declared_on,
		enforce_hire_window=enforce_hire_window,
		allow_multiple_employees=allow_multiple_employees,
	)
	if issues:
		raise DpaeValidationError(issues)

	writer = _Writer()
	writer.lines.append(f"<{ROOT_ELEMENT} {_root_attributes()}>")
	writer.depth = 1
	writer.leaf(TEST_INDICATOR_TAG, indicator)
	with writer.block("FR_DuesGroup") as dues_group:
		_write_employer(dues_group, dues.employer)
		for group in dues.employee_groups:
			with dues_group.block("FR_EmployeeGroup") as employee_group:
				_write_employee(employee_group, group.employee)
				_write_contract(employee_group, group.contract)
	writer.depth = 0
	writer.lines.append(f"</{ROOT_ELEMENT}>")

	document = f"{XML_DECLARATION}\n" + "\n".join(writer.lines) + "\n"
	try:
		return document.encode(XML_ENCODING)
	except UnicodeEncodeError as exc:
		raise DpaeValidationError(
			[ValidationIssue("document", f"value cannot be encoded in {XML_ENCODING}: {exc.reason}")]
		) from exc
