# License: GNU General Public License v3. See license.txt

"""Local validation of a DPAE declaration.

The rules cover the values present in the official ``FR_DUE_Upload`` example of
the guide NAT/5492: SIRET, APE/NAF, URSSAF code, employer address, employee
identity with NIR and key, birth, contract, start date and time, health service.
Every rejection names the offending field; nothing is repaired or defaulted.
"""

from __future__ import annotations

import datetime
import re

from .errors import ValidationIssue
from .models import DpaeDues, EmployeeGroup

SIRET_RE = re.compile(r"^\d{14}$")
APE_RE = re.compile(r"^\d{4}[A-Z]$")
URSSAF_CODE_RE = re.compile(r"^\d{3}$")
POSTAL_CODE_RE = re.compile(r"^\d{5}$")
NIR_RE = re.compile(r"^\d{13}$")
NIR_KEY_RE = re.compile(r"^\d{2}$")
DEPARTMENT_RE = re.compile(r"^(\d{2,3}|2[AB])$")
TIME_RE = re.compile(r"^\d{2}:\d{2}(:\d{2})?$")
DIGITS_RE = re.compile(r"^\d+$")

#: DSN sex codes: 1 = male, 2 = female.
SEX_CODES = frozenset({"1", "2"})

#: Guide NAT/5492 retention windows, documented for callers.
CONSULTATION_RETENTION_MONTHS = 13
DOWNLOAD_RETENTION_MONTHS = 3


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


def _check_date(issues: list[ValidationIssue], field: str, value, required: bool) -> None:
	if _blank(value):
		if required:
			_add(issues, field, "missing required date")
		return
	try:
		datetime.date.fromisoformat(str(value))
	except ValueError:
		_add(issues, field, "invalid date (expected YYYY-MM-DD)")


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

	if _check_required(issues, f"{prefix}.employee.nir", employee.nir, "NIR"):
		_check_pattern(issues, f"{prefix}.employee.nir", employee.nir, NIR_RE, "13 digits")
	if _check_required(issues, f"{prefix}.employee.nir_key", employee.nir_key, "NIR key"):
		_check_pattern(issues, f"{prefix}.employee.nir_key", employee.nir_key, NIR_KEY_RE, "2 digits")

	_check_date(issues, f"{prefix}.employee.birth_date", employee.birth_date, required=True)
	_check_required(issues, f"{prefix}.employee.birth_town", employee.birth_town, "birth town")
	if not _blank(employee.birth_department_code):
		_check_pattern(
			issues,
			f"{prefix}.employee.birth_department_code",
			employee.birth_department_code,
			DEPARTMENT_RE,
			"a department code such as 75, 2A or 971",
		)


def _validate_contract(issues: list[ValidationIssue], prefix: str, contract) -> None:
	if contract is None:
		_add(issues, f"{prefix}.contract", "missing required contract block")
		return

	_check_date(issues, f"{prefix}.contract.start_date", contract.start_date, required=True)
	if _check_required(issues, f"{prefix}.contract.start_time", contract.start_time, "contract start time"):
		_check_time(issues, f"{prefix}.contract.start_time", contract.start_time)

	if _check_required(
		issues, f"{prefix}.contract.nature_code", contract.nature_code, "contract nature code"
	):
		if " " in str(contract.nature_code):
			_add(issues, f"{prefix}.contract.nature_code", "contract nature code must not contain spaces")

	if _check_required(
		issues, f"{prefix}.contract.health_service_code", contract.health_service_code, "health service code"
	):
		if not DIGITS_RE.match(str(contract.health_service_code)):
			_add(issues, f"{prefix}.contract.health_service_code", "health service code must be numeric")

	_check_date(issues, f"{prefix}.contract.end_date", contract.end_date, required=False)


def _validate_group(issues: list[ValidationIssue], index: int, group: EmployeeGroup) -> None:
	prefix = f"employee_groups[{index}]"
	if group is None:
		_add(issues, prefix, "missing employee group")
		return
	_validate_employee(issues, prefix, group.employee)
	_validate_contract(issues, prefix, group.contract)


def validate_dues(dues: DpaeDues) -> list[ValidationIssue]:
	"""Return every issue found in ``dues``; an empty list means the flow is renderable."""

	issues: list[ValidationIssue] = []
	if dues is None:
		_add(issues, "dues", "missing declaration payload")
		return issues

	_validate_employer(issues, dues)

	if not dues.employee_groups:
		_add(issues, "employee_groups", "at least one employee group is required")
	else:
		for index, group in enumerate(dues.employee_groups):
			_validate_group(issues, index, group)

	return issues
