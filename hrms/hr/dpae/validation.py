# License: GNU General Public License v3. See license.txt

"""Local validation of a DPAE declaration.

Two layers:

* the fields of the official ``FR_DUE_Upload`` example of the guide NAT/5492 —
  SIRET, APE/NAF, URSSAF code, employer address, identity, NIR and key, birth,
  contract, start date and time, occupational health service;
* the ``NAT/5491`` controls relayed by the amended contract — NIR of 13 or 15
  characters including the ``2A``/``2B`` cases, mandatory birth department,
  contract types ``1``/``2``/``3``, hire date inside the documented window and
  occupational health service mandatory except for a CTT.

Nothing is repaired, defaulted or invented: every rejection names the offending
field, and validation is a pure function of the payload plus the reference date
it is given (no hidden ``date.today()`` in the middle of a check the caller
cannot reproduce).
"""

from __future__ import annotations

import datetime
import re

from .constants import (
	CONTRACT_TYPE_CTT,
	CONTRACT_TYPE_LABELS,
	CONTRACT_TYPES,
	HIRE_WINDOW_DAYS,
	MAX_EMPLOYEES_PER_FLOW,
	NIR_LENGTHS,
)
from .errors import DpaeConfigError, ValidationIssue
from .models import DpaeDues, EmployeeGroup

SIRET_RE = re.compile(r"^\d{14}$")
APE_RE = re.compile(r"^\d{4}[A-Z]$")
URSSAF_CODE_RE = re.compile(r"^\d{3}$")
POSTAL_CODE_RE = re.compile(r"^\d{5}$")

#: A NIR base is 13 characters: sex (1), year (2), month (2), department (2 or
#: ``2A``/``2B``), commune (3), order (3). With the 2-character key appended it
#: is 15 characters (``NAT/5491``).
NIR_BASE_RE = re.compile(r"^[12]\d{4}(\d{2}|2[AB])\d{6}$")
NIR_KEY_RE = re.compile(r"^\d{2}$")

#: Birth department: ``75``, ``971``, or ``2A``/``2B`` for Corsica.
DEPARTMENT_RE = re.compile(r"^(\d{2,3}|2[AB])$")

#: Strict calendar date: ``date.fromisoformat`` also accepts compact and week
#: forms on recent Pythons, so the shape is pinned here first.
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TIME_RE = re.compile(r"^\d{2}:\d{2}(:\d{2})?$")
DIGITS_RE = re.compile(r"^\d+$")

#: DSN sex codes: 1 = male, 2 = female.
SEX_CODES = frozenset({"1", "2"})


def _blank(value) -> bool:
	return value is None or (isinstance(value, str) and not value.strip())


def _add(issues: list[ValidationIssue], field: str, message: str) -> None:
	issues.append(ValidationIssue(field, message))


def _check_latin1(issues: list[ValidationIssue], field: str, value) -> None:
	if _blank(value):
		return
	try:
		str(value).encode("ISO-8859-1")
	except UnicodeEncodeError:
		_add(issues, field, "value cannot be encoded in ISO-8859-1")


def _check_required(issues: list[ValidationIssue], field: str, value, label: str | None = None) -> bool:
	label = label or field.rsplit(".", 1)[-1]
	if _blank(value):
		_add(issues, field, f"missing required {label}")
		return False
	if not str(value).strip() == str(value):
		_add(issues, field, f"{label} has leading or trailing whitespace")
	_check_latin1(issues, field, value)
	return True


def _check_pattern(
	issues: list[ValidationIssue], field: str, value, pattern: re.Pattern, expected: str
) -> None:
	if _blank(value):
		return
	if not pattern.match(str(value)):
		_add(issues, field, f"invalid {field.rsplit('.', 1)[-1]} (expected {expected})")


def _check_date(issues: list[ValidationIssue], field: str, value, required: bool) -> datetime.date | None:
	if _blank(value):
		if required:
			_add(issues, field, "missing required date")
		return None
	text = str(value)
	if not DATE_RE.match(text):
		_add(issues, field, "invalid date (expected YYYY-MM-DD)")
		return None
	try:
		return datetime.date.fromisoformat(text)
	except ValueError:
		_add(issues, field, "invalid date (not an existing calendar day)")
		return None


def _check_time(issues: list[ValidationIssue], field: str, value) -> None:
	if _blank(value):
		return
	text = str(value)
	if not TIME_RE.match(text):
		_add(issues, field, "invalid time (expected HH:MM or HH:MM:SS)")
		return
	parts = [int(part) for part in text.split(":")]
	if parts[0] > 23 or parts[1] > 59 or (len(parts) == 3 and parts[2] > 59):
		_add(issues, field, "invalid time (out of range)")


def resolve_reference_date(value) -> datetime.date:
	"""Return ``value`` as a date, defaulting to today when it is ``None``."""

	if value is None:
		return datetime.date.today()
	if isinstance(value, datetime.datetime):
		return value.date()
	if isinstance(value, datetime.date):
		return value
	text = str(value).strip()
	if DATE_RE.match(text):
		try:
			return datetime.date.fromisoformat(text)
		except ValueError:
			pass
	raise DpaeConfigError(f"declared_on must be a date or an ISO date (YYYY-MM-DD), got {value!r}")


def split_nir(nir, nir_key=None) -> tuple[str, str | None]:
	"""Split a NIR into its 13-character base and its 2-character key.

	A 15-character NIR carries its own key, which takes precedence; a
	13-character NIR takes ``nir_key``. Nothing is synthesised: when neither
	carries a key the second element is ``None``.
	"""

	text = str(nir).strip()
	if len(text) == NIR_LENGTHS[1]:
		return text[:13], text[13:]
	key = None if _blank(nir_key) else str(nir_key).strip()
	return text, key


def _validate_employer(issues: list[ValidationIssue], dues: DpaeDues) -> None:
	employer = dues.employer
	if employer is None:
		_add(issues, "employer", "missing required employer block")
		return

	if _check_required(issues, "employer.siret", employer.siret, "SIRET"):
		_check_pattern(issues, "employer.siret", employer.siret, SIRET_RE, "14 digits")
	if _check_required(issues, "employer.ape_code", employer.ape_code, "APE/NAF code"):
		_check_pattern(
			issues, "employer.ape_code", employer.ape_code, APE_RE, "4 digits then an uppercase letter"
		)
	if _check_required(issues, "employer.urssaf_code", employer.urssaf_code, "URSSAF code"):
		_check_pattern(issues, "employer.urssaf_code", employer.urssaf_code, URSSAF_CODE_RE, "3 digits")

	_check_required(
		issues, "employer.street_designation", employer.street_designation, "employer street designation"
	)
	_check_required(issues, "employer.town", employer.town, "employer town")
	if _check_required(issues, "employer.postal_code", employer.postal_code, "employer postal code"):
		_check_pattern(issues, "employer.postal_code", employer.postal_code, POSTAL_CODE_RE, "5 digits")

	if not _blank(employer.phone_number):
		_check_latin1(issues, "employer.phone_number", employer.phone_number)


def _validate_nir(issues: list[ValidationIssue], prefix: str, employee) -> None:
	field = f"{prefix}.employee.nir"
	if not _check_required(issues, field, employee.nir, "NIR"):
		return

	text = str(employee.nir).strip()
	if len(text) not in NIR_LENGTHS:
		_add(issues, field, "invalid NIR length (expected 13 characters, or 15 with the key appended)")
		return

	if not NIR_BASE_RE.match(text[:13]):
		_add(
			issues,
			field,
			"invalid NIR structure (sex 1/2, birth date, department including 2A/2B, commune, order)",
		)

	embedded_key = text[13:] if len(text) == NIR_LENGTHS[1] else None
	if embedded_key is not None and not NIR_KEY_RE.match(embedded_key):
		_add(issues, field, "invalid NIR key embedded in the 15-character NIR (expected 2 digits)")

	key_field = f"{prefix}.employee.nir_key"
	if embedded_key is not None:
		if not _blank(employee.nir_key) and str(employee.nir_key).strip() != embedded_key:
			_add(issues, key_field, "NIR key does not match the key embedded in the 15-character NIR")
		return

	if _check_required(issues, key_field, employee.nir_key, "NIR key"):
		_check_pattern(issues, key_field, employee.nir_key, NIR_KEY_RE, "2 digits")


def _validate_employee(issues: list[ValidationIssue], prefix: str, employee) -> None:
	if employee is None:
		_add(issues, f"{prefix}.employee", "missing required employee block")
		return

	_check_required(issues, f"{prefix}.employee.surname", employee.surname, "employee surname")
	_check_required(
		issues, f"{prefix}.employee.christian_name", employee.christian_name, "employee first name"
	)

	if _check_required(issues, f"{prefix}.employee.sex_code", employee.sex_code, "sex code"):
		if str(employee.sex_code) not in SEX_CODES:
			_add(issues, f"{prefix}.employee.sex_code", "invalid sex code (expected 1 or 2)")

	_validate_nir(issues, prefix, employee)

	_check_date(issues, f"{prefix}.employee.birth_date", employee.birth_date, required=True)
	_check_required(issues, f"{prefix}.employee.birth_town", employee.birth_town, "birth town")
	if _check_required(
		issues,
		f"{prefix}.employee.birth_department_code",
		employee.birth_department_code,
		"birth department code",
	):
		_check_pattern(
			issues,
			f"{prefix}.employee.birth_department_code",
			employee.birth_department_code,
			DEPARTMENT_RE,
			"a department code such as 75, 2A or 971",
		)


def _check_hire_window(
	issues: list[ValidationIssue], field: str, start: datetime.date, declared_on: datetime.date
) -> None:
	delta = (start - declared_on).days
	if delta < 0:
		_add(
			issues,
			field,
			f"start date is {abs(delta)} day(s) before the declaration date "
			f"({declared_on.isoformat()}): a DPAE is filed before the hire or on the day itself",
		)
	elif delta > HIRE_WINDOW_DAYS:
		_add(
			issues,
			field,
			f"start date is {delta} day(s) after the declaration date ({declared_on.isoformat()}), "
			f"beyond the {HIRE_WINDOW_DAYS}-day registration window",
		)


def _validate_contract(
	issues: list[ValidationIssue],
	prefix: str,
	contract,
	declared_on: datetime.date,
	enforce_hire_window: bool,
) -> None:
	if contract is None:
		_add(issues, f"{prefix}.contract", "missing required contract block")
		return

	start_field = f"{prefix}.contract.start_date"
	start = _check_date(issues, start_field, contract.start_date, required=True)
	if start is not None and enforce_hire_window:
		_check_hire_window(issues, start_field, start, declared_on)

	if _check_required(issues, f"{prefix}.contract.start_time", contract.start_time, "contract start time"):
		_check_time(issues, f"{prefix}.contract.start_time", contract.start_time)

	type_field = f"{prefix}.contract.contract_type"
	if _check_required(issues, type_field, contract.contract_type, "contract type"):
		text = str(contract.contract_type).strip()
		if text not in CONTRACT_TYPES:
			labels = ", ".join(f"{code} {label}" for code, label in CONTRACT_TYPE_LABELS.items())
			_add(issues, type_field, f"invalid contract type (expected one of {labels})")

	_check_required(issues, f"{prefix}.contract.nature_code", contract.nature_code, "contract nature code")
	if not _blank(contract.nature_code) and " " in str(contract.nature_code):
		_add(issues, f"{prefix}.contract.nature_code", "contract nature code must not contain spaces")

	health_field = f"{prefix}.contract.health_service_code"
	is_ctt = str(contract.contract_type).strip() == CONTRACT_TYPE_CTT
	if _blank(contract.health_service_code):
		if not is_ctt:
			_add(
				issues,
				health_field,
				"missing required health service code (mandatory except for a CTT contract)",
			)
	elif _check_required(issues, health_field, contract.health_service_code, "health service code"):
		if not DIGITS_RE.match(str(contract.health_service_code)):
			_add(issues, health_field, "health service code must be numeric")

	_check_date(issues, f"{prefix}.contract.end_date", contract.end_date, required=False)


def _validate_group(
	issues: list[ValidationIssue],
	index: int,
	group: EmployeeGroup,
	declared_on: datetime.date,
	enforce_hire_window: bool,
) -> None:
	prefix = f"employee_groups[{index}]"
	if group is None:
		_add(issues, prefix, "missing employee group")
		return
	_validate_employee(issues, prefix, group.employee)
	_validate_contract(issues, prefix, group.contract, declared_on, enforce_hire_window)


def _validate_employee_count(
	issues: list[ValidationIssue], dues: DpaeDues, allow_multiple_employees: bool
) -> None:
	groups = dues.employee_groups or []
	if not groups:
		_add(issues, "employee_groups", "at least one employee group is required")
		return
	if len(groups) > MAX_EMPLOYEES_PER_FLOW and not allow_multiple_employees:
		_add(
			issues,
			"employee_groups",
			f"{len(groups)} employee groups: a DPAE flow carries {MAX_EMPLOYEES_PER_FLOW} employee "
			"(unit deposit); multi-hire needs allow_multiple_employees=True once it is "
			"contractually validated",
		)


def validate_dues(
	dues: DpaeDues,
	*,
	declared_on: datetime.date | str | None = None,
	enforce_hire_window: bool = True,
	allow_multiple_employees: bool = False,
) -> list[ValidationIssue]:
	"""Return every issue found in ``dues``; an empty list means the flow is renderable.

	``declared_on`` is the date the declaration is filed; it defaults to today and
	is injectable so a caller — and the test suite — can replay the hire-date
	window deterministically. ``enforce_hire_window`` keeps the window check on by
	default; turning it off is an explicit decision by the caller, never a silent
	fallback.
	"""

	issues: list[ValidationIssue] = []
	if dues is None:
		_add(issues, "dues", "missing declaration payload")
		return issues

	reference = resolve_reference_date(declared_on)
	_validate_employer(issues, dues)
	_validate_employee_count(issues, dues, allow_multiple_employees)

	for index, group in enumerate(dues.employee_groups or []):
		_validate_group(issues, index, group, reference, enforce_hire_window)

	return issues
