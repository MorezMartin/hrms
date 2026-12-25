# License: GNU General Public License v3. See license.txt

"""Local validation of a DPAE declaration.

Two layers:

* the fields of the official ``FR_DUE_Upload`` example of the guide NAT/5492 —
  SIRET, APE/NAF, URSSAF code, employer address, identity, NIR and key, birth,
  contract, start date and time, occupational health service;
* the ``NAT/5491`` controls relayed by the amended contract — NIR of 13 or 15
  characters including the ``2A``/``2B`` cases, with the sex digit and the
  month/year of the NIR checked against the declared identity, the key recomputed
  with the INSEE rule (``97 - NIR modulo 97``, ``2A``/``2B`` read as ``19``/``18``)
  and compared with the supplied one, and the NIR department compared exactly with
  ``birth_department_code`` — the birthplace field is read along the INSEE
  structure, so an overseas NIR carries its three-digit department (``971``) and
  is never matched against the ``97`` prefix; mandatory birth
  department; contract types ``1=CDD``, ``2=CDI``, ``3=CTT``; hire date inside
  plus or minus one year of the declaration (a past date inside that window is
  accepted); an occupational health service — referenced code or
  ``MT01``/``MT999`` — mandatory except for a CTT; and the field widths of the
  same notice: telephone optional but ten digits, postal code of five digits
  other than ``00000``, surname/first name/birth town/employer street/employer
  town of 32 characters at most, URSSAF code of one to three digits, APE/NAF
  code of four or five characters checked on its length alone, and an end date
  that cannot precede the start date. The historic Corsican code ``20`` faces
  ``2A``/``2B`` symmetrically.

Nothing is repaired, defaulted or invented: every rejection names the offending
field, and validation is a pure function of the payload plus the reference date
it is given (no hidden ``date.today()`` in the middle of a check the caller
cannot reproduce).
"""

from __future__ import annotations

import datetime
import re

from .constants import (
	APE_CODE_LENGTHS,
	CONTRACT_TYPE_CTT,
	CONTRACT_TYPE_LABELS,
	CONTRACT_TYPES,
	CORSICA_DEPARTMENTS,
	CORSICA_LEGACY_DEPARTMENT,
	HEALTH_SERVICE_SPECIAL_CODES,
	HIRE_WINDOW_YEARS,
	MAX_EMPLOYEES_PER_FLOW,
	MAX_TEXT_FIELD_LENGTH,
	NIR_CORSICA_DIGITS,
	NIR_KEY_MODULUS,
	NIR_LENGTHS,
	OVERSEAS_DEPARTMENT_PREFIXES,
	PHONE_NUMBER_LENGTH,
	POSTAL_CODE_FORBIDDEN,
	POSTAL_CODE_LENGTH,
	URSSAF_CODE_MAX_LENGTH,
)
from .errors import DpaeConfigError, ValidationIssue
from .models import DpaeDues, EmployeeGroup

SIRET_RE = re.compile(r"^\d{14}$")

#: Only the widths relayed by ``NAT/5491`` are pinned here. The APE/NAF code is
#: checked on its length alone, so no pattern narrower than the source can
#: refuse a code the reference accepts.
URSSAF_CODE_RE = re.compile(rf"^\d{{1,{URSSAF_CODE_MAX_LENGTH}}}$")
POSTAL_CODE_RE = re.compile(rf"^\d{{{POSTAL_CODE_LENGTH}}}$")
PHONE_RE = re.compile(rf"^\d{{{PHONE_NUMBER_LENGTH}}}$")

#: With the 2-character key appended a NIR is 15 characters (``NAT/5491``).
#: The 13-character base itself is read by :func:`parse_nir_base`, because the
#: width of its birthplace field is not fixed.
NIR_KEY_RE = re.compile(r"^\d{2}$")

#: A referenced occupational-health code is numeric; ``MT01``/``MT999`` are the
#: two generic markers (``NAT/5491``).
HEALTH_SERVICE_RE = re.compile(r"^\d+$")
HEALTH_SERVICE_SPECIAL_RE = re.compile(r"^MT(01|999)$")

#: Birth department: ``75``, ``971``, or ``2A``/``2B`` for Corsica.
DEPARTMENT_RE = re.compile(r"^(\d{2,3}|2[AB])$")

#: Strict calendar date: ``date.fromisoformat`` also accepts compact and week
#: forms on recent Pythons, so the shape is pinned here first.
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TIME_RE = re.compile(r"^\d{2}:\d{2}(:\d{2})?$")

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
) -> bool:
	"""Add an issue when ``value`` is present and does not match ``pattern``.

	Returns ``True`` when the value is blank or accepted, ``False`` when it was
	rejected, so a caller can stop before a check that assumes the shape.
	"""

	if _blank(value):
		return True
	if not pattern.match(str(value)):
		_add(issues, field, f"invalid {field.rsplit('.', 1)[-1]} (expected {expected})")
		return False
	return True


def _check_length(issues: list[ValidationIssue], field: str, value, lengths: tuple, expected: str) -> bool:
	"""Add an issue when ``value`` is present and its length is not in ``lengths``.

	Only the width stated by ``NAT/5491`` is applied: a code whose length is
	allowed is *not* narrowed further by an invented character pattern.
	"""

	if _blank(value):
		return True
	if len(str(value)) not in lengths:
		_add(issues, field, f"invalid {field.rsplit('.', 1)[-1]} (expected {expected})")
		return False
	return True


def _check_max_length(
	issues: list[ValidationIssue], field: str, value, limit: int = MAX_TEXT_FIELD_LENGTH
) -> None:
	"""Add an issue when ``value`` is longer than the ``NAT/5491`` bound."""

	if _blank(value):
		return
	length = len(str(value))
	if length > limit:
		_add(
			issues,
			field,
			f"{field.rsplit('.', 1)[-1]} is {length} characters long "
			f"(maximum {limit} per NAT/5491)",
		)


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


def shift_years(value: datetime.date, years: int) -> datetime.date:
	"""Move ``value`` by whole years, clamping 29 February to 28 February."""

	try:
		return value.replace(year=value.year + years)
	except ValueError:
		return value.replace(year=value.year + years, day=28)


def parse_nir_base(nir_base) -> tuple[str, str, str, str, str, str] | None:
	"""Split a 13-character NIR base along the structure published by INSEE.

	``https://xml.insee.fr/schema/nir.html`` fixes the layout as sex (1), year
	(2), month (2), birthplace (5) and order (3), and describes the birthplace as
	the INSEE geographical code: "les deux chiffres du département suivis des
	trois chiffres du code commune" in metropolitan France, ``2A``/``2B`` for
	Corsica, "les trois chiffres du département suivi des 2 chiffres de la
	commune" for a birth overseas, and ``99`` followed by three country digits for
	a birth abroad. The width of the department therefore depends on the case: an
	overseas NIR carries ``971``, never ``97`` followed by a commune digit.

	Returns ``(sex, year, month, department, commune, order)``, or ``None`` when
	``nir_base`` is not a 13-character NIR base.
	"""

	text = str(nir_base).strip()
	if len(text) != NIR_LENGTHS[0] or not text[:5].isdigit():
		return None
	sex, year, month = text[0], text[1:3], text[3:5]
	if sex not in SEX_CODES:
		return None

	birthplace, order = text[5:10], text[10:]
	if not order.isdigit():
		return None

	head = birthplace[:2]
	if head in NIR_CORSICA_DIGITS:
		department, commune = birthplace[:2], birthplace[2:]
	elif head in OVERSEAS_DEPARTMENT_PREFIXES:
		department, commune = birthplace[:3], birthplace[3:]
	else:
		department, commune = birthplace[:2], birthplace[2:]

	if not commune.isdigit():
		return None
	if not department.isdigit() and department not in CORSICA_DEPARTMENTS:
		return None
	return sex, year, month, department, commune, order


def compute_nir_key(nir_base) -> str:
	"""Return the INSEE key of a 13-character NIR, as two digits.

	The published rule (``https://xml.insee.fr/schema/nir.html``) is
	``clé = 97 - (NIR modulo 97)``. For Corsica, ``2A`` and ``2B`` are replaced by
	``19`` and ``18`` before the modulo, which keeps the numeric ordering of the
	departments and changes nothing else.

	The key is recomputed, never trusted: it is what turns a structurally valid
	NIR into a checked one. It proves nothing about the *attribution* of the NIR to
	the person — only that the number is internally consistent.

	The result is always in ``01..97``; ``00`` and ``98``/``99`` cannot be produced
	by the rule and are therefore always a wrong value.
	"""

	text = str(nir_base).strip()
	if len(text) != NIR_LENGTHS[0]:
		raise DpaeConfigError(
			f"a NIR base is {NIR_LENGTHS[0]} characters long, got {len(text)} in {text!r}"
		)
	for letters, digits in NIR_CORSICA_DIGITS.items():
		text = text.replace(letters, digits)
	if not text.isdigit():
		raise DpaeConfigError(f"NIR base must be numeric once 2A/2B are replaced: {text!r}")
	remainder = int(text) % NIR_KEY_MODULUS
	return f"{NIR_KEY_MODULUS - remainder:02d}"


def departments_agree(nir_department: str, declared_department: str) -> bool:
	"""Whether a NIR department and a declared birth department designate the same
	department.

	The two sides are compared exactly, on the department read by
	:func:`parse_nir_base`: an overseas NIR carries the three-digit department
	(``971``) and is never matched against its two-digit prefix. The only
	tolerance is Corsica, where ``2A``/``2B`` match the same letters and the
	historic ``20`` of a NIR recoded before 1976 designates the same island. That
	tolerance is symmetric: ``20`` faces ``2A``/``2B`` whichever side carries it,
	while ``2A`` and ``2B`` remain two distinct departments and never match each
	other.
	"""

	nir = str(nir_department).strip().upper()
	declared = str(declared_department).strip().upper()

	if nir == declared:
		return True
	if CORSICA_LEGACY_DEPARTMENT in (nir, declared):
		other = declared if nir == CORSICA_LEGACY_DEPARTMENT else nir
		return other in CORSICA_DEPARTMENTS
	return False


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
		_check_length(issues, "employer.ape_code", employer.ape_code, APE_CODE_LENGTHS, "4 or 5 characters")
	if _check_required(issues, "employer.urssaf_code", employer.urssaf_code, "URSSAF code"):
		_check_pattern(
			issues,
			"employer.urssaf_code",
			employer.urssaf_code,
			URSSAF_CODE_RE,
			f"1 to {URSSAF_CODE_MAX_LENGTH} digits",
		)

	if _check_required(
		issues, "employer.street_designation", employer.street_designation, "employer street designation"
	):
		_check_max_length(issues, "employer.street_designation", employer.street_designation)
	if _check_required(issues, "employer.town", employer.town, "employer town"):
		_check_max_length(issues, "employer.town", employer.town)
	if _check_required(issues, "employer.postal_code", employer.postal_code, "employer postal code"):
		accepted = _check_pattern(
			issues,
			"employer.postal_code",
			employer.postal_code,
			POSTAL_CODE_RE,
			f"{POSTAL_CODE_LENGTH} digits",
		)
		if accepted and str(employer.postal_code) == POSTAL_CODE_FORBIDDEN:
			_add(issues, "employer.postal_code", "invalid employer postal code (00000 is not an address)")

	if not _blank(employer.phone_number):
		_check_pattern(
			issues,
			"employer.phone_number",
			employer.phone_number,
			PHONE_RE,
			f"{PHONE_NUMBER_LENGTH} digits when it is supplied",
		)


def _parse_date(value) -> datetime.date | None:
	"""Silently read a ``YYYY-MM-DD`` value; ``None`` when absent or unusable."""

	if _blank(value):
		return None
	text = str(value)
	if not DATE_RE.match(text):
		return None
	try:
		return datetime.date.fromisoformat(text)
	except ValueError:
		return None


def _validate_nir_coherence(issues: list[ValidationIssue], prefix: str, employee, structure) -> None:
	"""Check the sex digit, the birth month/year and the department of the NIR."""

	field = f"{prefix}.employee.nir"
	sex_digit, year, month, department = structure[:4]

	sex_code = None if _blank(employee.sex_code) else str(employee.sex_code).strip()
	if sex_code is not None and sex_code != sex_digit:
		_add(
			issues,
			field,
			f"NIR sex digit {sex_digit} does not match the declared sex code {sex_code!r}",
		)

	declared_department = (
		None if _blank(employee.birth_department_code) else str(employee.birth_department_code).strip()
	)
	if declared_department is not None and not departments_agree(department, declared_department):
		_add(
			issues,
			field,
			f"NIR birth department {department} does not match the declared birth department "
			f"{declared_department!r}",
		)

	month_number = int(month)
	if not 1 <= month_number <= 12:
		_add(issues, field, f"invalid NIR birth month {month!r} (expected 01 to 12)")
		return

	birth = _parse_date(employee.birth_date)
	if birth is not None and (birth.year % 100 != int(year) or birth.month != month_number):
		_add(
			issues,
			field,
			f"NIR birth {year}{month} does not match the declared birth date {birth.isoformat()}",
		)


def _validate_nir(issues: list[ValidationIssue], prefix: str, employee) -> None:
	field = f"{prefix}.employee.nir"
	if not _check_required(issues, field, employee.nir, "NIR"):
		return

	text = str(employee.nir).strip()
	if len(text) not in NIR_LENGTHS:
		_add(issues, field, "invalid NIR length (expected 13 characters, or 15 with the key appended)")
		return

	structure = parse_nir_base(text[:13])
	if structure is None:
		_add(
			issues,
			field,
			"invalid NIR structure (sex 1/2, birth year and month, birthplace — "
			"metropolitan, 2A/2B or a three-digit overseas department — and order)",
		)
	else:
		_validate_nir_coherence(issues, prefix, employee, structure)

	key_field = f"{prefix}.employee.nir_key"
	embedded_key = text[13:] if len(text) == NIR_LENGTHS[1] else None

	if embedded_key is not None:
		if not NIR_KEY_RE.match(embedded_key):
			_add(issues, field, "invalid NIR key embedded in the 15-character NIR (expected 2 digits)")
			return
		if not _blank(employee.nir_key) and str(employee.nir_key).strip() != embedded_key:
			_add(issues, key_field, "NIR key does not match the key embedded in the 15-character NIR")
			return
		_check_nir_key(issues, field, text[:13], embedded_key)
		return

	if not _check_required(issues, key_field, employee.nir_key, "NIR key"):
		return
	if not _check_pattern(issues, key_field, employee.nir_key, NIR_KEY_RE, "2 digits"):
		return
	_check_nir_key(issues, key_field, text, str(employee.nir_key).strip())


def _check_nir_key(issues: list[ValidationIssue], field: str, nir_base: str, supplied: str) -> None:
	"""Compare the supplied key with the one the INSEE rule produces.

	The key is never accepted on trust: an arbitrary ``00``, ``01`` or ``99`` is
	refused as soon as it differs from the recomputed value, which is always in
	``01..97``.
	"""

	if parse_nir_base(nir_base) is None:
		return
	expected = compute_nir_key(nir_base)
	if supplied != expected:
		_add(
			issues,
			field,
			f"NIR key {supplied!r} does not match the INSEE key {expected!r} computed from the "
			"NIR (97 - NIR modulo 97, with 2A/2B read as 19/18)",
		)


def _validate_employee(issues: list[ValidationIssue], prefix: str, employee) -> None:
	if employee is None:
		_add(issues, f"{prefix}.employee", "missing required employee block")
		return

	if _check_required(issues, f"{prefix}.employee.surname", employee.surname, "employee surname"):
		_check_max_length(issues, f"{prefix}.employee.surname", employee.surname)
	if _check_required(
		issues, f"{prefix}.employee.christian_name", employee.christian_name, "employee first name"
	):
		_check_max_length(issues, f"{prefix}.employee.christian_name", employee.christian_name)

	if _check_required(issues, f"{prefix}.employee.sex_code", employee.sex_code, "sex code"):
		if str(employee.sex_code) not in SEX_CODES:
			_add(issues, f"{prefix}.employee.sex_code", "invalid sex code (expected 1 or 2)")

	_validate_nir(issues, prefix, employee)

	_check_date(issues, f"{prefix}.employee.birth_date", employee.birth_date, required=True)
	if _check_required(issues, f"{prefix}.employee.birth_town", employee.birth_town, "birth town"):
		_check_max_length(issues, f"{prefix}.employee.birth_town", employee.birth_town)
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
	"""``NAT/5491``: the hire date sits within plus or minus one year.

	A hire date in the past is legitimate as long as it stays inside that window;
	the DSN-specific 8-day rule is deliberately not imported here. Both bounds are
	inclusive.
	"""

	earliest = shift_years(declared_on, -HIRE_WINDOW_YEARS)
	latest = shift_years(declared_on, HIRE_WINDOW_YEARS)
	if start < earliest:
		_add(
			issues,
			field,
			f"start date {start.isoformat()} is more than {HIRE_WINDOW_YEARS} year(s) before the "
			f"declaration date ({declared_on.isoformat()}): the window opens on {earliest.isoformat()}",
		)
	elif start > latest:
		_add(
			issues,
			field,
			f"start date {start.isoformat()} is more than {HIRE_WINDOW_YEARS} year(s) after the "
			f"declaration date ({declared_on.isoformat()}): the window closes on {latest.isoformat()}",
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
	special = ", ".join(HEALTH_SERVICE_SPECIAL_CODES)
	if _blank(contract.health_service_code):
		if not is_ctt:
			_add(
				issues,
				health_field,
				"missing required health service code (mandatory except for a CTT contract)",
			)
	elif _check_required(issues, health_field, contract.health_service_code, "health service code"):
		text = str(contract.health_service_code)
		if not HEALTH_SERVICE_RE.match(text) and not HEALTH_SERVICE_SPECIAL_RE.match(text):
			_add(
				issues,
				health_field,
				f"health service code must be a referenced code (digits) or one of {special}",
			)

	end_field = f"{prefix}.contract.end_date"
	end = _check_date(issues, end_field, contract.end_date, required=False)
	if start is not None and end is not None and end < start:
		_add(
			issues,
			end_field,
			f"end date {end.isoformat()} precedes the start date {start.isoformat()} "
			"(NAT/5491: the end of the contract cannot come before its start)",
		)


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
