# License: GNU General Public License v3. See license.txt

"""Standalone DPAE socle: XML generator, local validation and HTTP client.

Scope of this first delivery:

* build an ``FR_DUE_Upload`` XML flow from explicit values, test mode by default;
* validate the mandatory fields locally, including the ``NAT/5491`` controls
  (NIR of 13 or 15 characters, birth department, contract types 1/2/3, hire-date
  window, occupational health service except for a CTT) and name every rejected
  field;
* authenticate, deposit (gzip), consult the returns by declarant or by flow and
  download a return — the three return services are GET resources with path
  parameters and an empty body.

Out of scope on purpose: the DocType, any Frappe database access, the flat TXT
record layout (990 characters), multi-hire in a single flow, and any claim of XSD
validation, since the DPAE XSD is not part of the available documentation.

The package imports nothing from Frappe and performs no network call at import
time, so it can be exercised offline with fixtures and a loopback HTTP server.
See ``README.md`` in this directory for sources, configuration and the points
that remain to be confirmed with the subscriber account.
"""

from __future__ import annotations

from .client import DpaeClient, DpaeResponse
from .config import DpaeConfig, build_endpoint, encode_path_date, encode_path_id
from .constants import (
	AUTH_CONTENT_TYPE,
	AUTH_HEADER_PREFIX,
	CONCENTRATOR_PORT,
	CONSULTATION_RETENTION_MONTHS,
	CONTRACT_TYPE_CTT,
	CONTRACT_TYPE_LABELS,
	CONTRACT_TYPES,
	DEFAULT_AUTH_ROOT_ELEMENT,
	DEFAULT_AUTH_URL,
	DEFAULT_CONSULT_URL,
	DEFAULT_DEPOSIT_URL,
	DEFAULT_DOWNLOAD_URL,
	DEPOSIT_CONTENT_TYPE,
	DEPOSIT_PATH,
	DOWNLOAD_PATH,
	DOWNLOAD_RETENTION_MONTHS,
	HIRE_WINDOW_DAYS,
	LIST_DECLARANT_PATH,
	LIST_FLUX_PATH,
	MAX_EMPLOYEES_PER_FLOW,
	MODE_REAL,
	MODE_TEST,
	NIR_LENGTHS,
	REAL_INDICATOR,
	SERVICE_CONCENTRATOR,
	SERVICE_DIRECT,
	TEST_INDICATOR,
	XML_ENCODING,
)
from .errors import (
	DpaeAuthError,
	DpaeConfigError,
	DpaeError,
	DpaeHttpError,
	DpaeRequestError,
	DpaeTransportError,
	DpaeValidationError,
	ValidationIssue,
)
from .models import Contract, DpaeDues, Employee, EmployeeGroup, Employer
from .validation import resolve_reference_date, split_nir, validate_dues
from .xml_builder import build_dpae_xml, indicator_for_mode, payload_is_real_mode

__all__ = [
	"AUTH_CONTENT_TYPE",
	"AUTH_HEADER_PREFIX",
	"CONCENTRATOR_PORT",
	"CONSULTATION_RETENTION_MONTHS",
	"CONTRACT_TYPES",
	"CONTRACT_TYPE_CTT",
	"CONTRACT_TYPE_LABELS",
	"DEFAULT_AUTH_ROOT_ELEMENT",
	"DEFAULT_AUTH_URL",
	"DEFAULT_CONSULT_URL",
	"DEFAULT_DEPOSIT_URL",
	"DEFAULT_DOWNLOAD_URL",
	"DEPOSIT_CONTENT_TYPE",
	"DEPOSIT_PATH",
	"DOWNLOAD_PATH",
	"DOWNLOAD_RETENTION_MONTHS",
	"HIRE_WINDOW_DAYS",
	"LIST_DECLARANT_PATH",
	"LIST_FLUX_PATH",
	"MAX_EMPLOYEES_PER_FLOW",
	"MODE_REAL",
	"MODE_TEST",
	"NIR_LENGTHS",
	"REAL_INDICATOR",
	"SERVICE_CONCENTRATOR",
	"SERVICE_DIRECT",
	"TEST_INDICATOR",
	"XML_ENCODING",
	"Contract",
	"DpaeAuthError",
	"DpaeClient",
	"DpaeConfig",
	"DpaeConfigError",
	"DpaeDues",
	"DpaeError",
	"DpaeHttpError",
	"DpaeRequestError",
	"DpaeResponse",
	"DpaeTransportError",
	"DpaeValidationError",
	"Employee",
	"EmployeeGroup",
	"Employer",
	"ValidationIssue",
	"build_dpae_xml",
	"build_endpoint",
	"encode_path_date",
	"encode_path_id",
	"indicator_for_mode",
	"payload_is_real_mode",
	"resolve_reference_date",
	"split_nir",
	"validate_dues",
]
