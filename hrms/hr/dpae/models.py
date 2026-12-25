# License: GNU General Public License v3. See license.txt

"""Plain data holders for a DPAE declaration.

The field set mirrors the official ``FR_DUE_Upload`` example shipped with the
guide NAT/5492 (October 2021). Values are kept as strings exactly as an HR form
would supply them; nothing is computed, defaulted or guessed here. Absent values
are ``None`` and are simply not rendered by the generator.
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
	"""``FR_Employee`` / ``FR_EmployeeIdentity`` block, flattened."""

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
	"""``FR_Contract`` block."""

	start_date: str | None = None
	start_time: str | None = None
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
	"""``FR_DuesGroup`` payload: one employer and at least one employee group."""

	employer: Employer = field(default_factory=Employer)
	employee_groups: list[EmployeeGroup] = field(default_factory=list)
