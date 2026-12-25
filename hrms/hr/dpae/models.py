# License: GNU General Public License v3. See license.txt

"""Plain data holders for a DPAE declaration.

The field set mirrors the official ``FR_DUE_Upload`` example shipped with the
guide NAT/5492 (October 2021), plus the two ``NAT/5491`` controls that the
example does not carry by itself. Values are kept as strings exactly as an HR
form would supply them; nothing is computed, defaulted or guessed here. Absent
values are ``None`` and are simply not rendered by the generator.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Employer:
	"""``FR_Employer`` block, flattened for form binding."""

	siret: str | None = None
	ape_code: str | None = None
	urssaf_code: str | None = None
	street_designation: str | None = None
	town: str | None = None
	postal_code: str | None = None
	phone_number: str | None = None


@dataclass
class Employee:
	"""``FR_Employee`` / ``FR_EmployeeIdentity`` block, flattened.

	``nir`` accepts the 13-character base or the full 15 characters with the key
	appended (``NAT/5491``). When it is 13 characters, ``nir_key`` is required;
	when it is 15, the key is read from the value and ``nir_key`` may be omitted.
	Either way the key is *verified*, never trusted: validation recomputes it with
	the INSEE rule (``97 - NIR modulo 97``, ``2A``/``2B`` read as ``19``/``18``) and
	compares ``birth_department_code`` with the department carried by the NIR.
	"""

	surname: str | None = None
	christian_name: str | None = None
	sex_code: str | None = None
	nir: str | None = None
	nir_key: str | None = None
	birth_date: str | None = None
	birth_town: str | None = None
	birth_department_code: str | None = None


@dataclass
class Contract:
	"""``FR_Contract`` block.

	``contract_type`` is the ``NAT/5491`` contract type (``1`` CDD, ``2`` CDI,
	``3`` CTT): it drives the occupational-health exemption for a CTT and is
	validated against those three values. ``nature_code`` is the value written
	into ``FR_Contract.Nature.Code`` — the official example shows the label
	``CDI`` and the full vocabulary is not published, so it is neither derived
	from ``contract_type`` nor invented: it is supplied by the caller and marked
	"à confirmer".
	"""

	start_date: str | None = None
	start_time: str | None = None
	contract_type: str | None = None
	nature_code: str | None = None
	health_service_code: str | None = None
	end_date: str | None = None


@dataclass
class EmployeeGroup:
	"""One hired person: an employee identity plus a contract."""

	employee: Employee = field(default_factory=Employee)
	contract: Contract = field(default_factory=Contract)


@dataclass
class DpaeDues:
	"""``FR_DuesGroup`` payload.

	The Swagger describes a unit deposit, so a flow carries exactly one employee
	group unless the caller explicitly opts into multi-hire.
	"""

	employer: Employer = field(default_factory=Employer)
	employee_groups: list[EmployeeGroup] = field(default_factory=list)
