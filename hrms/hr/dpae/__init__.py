# License: GNU General Public License v3. See license.txt

"""Standalone DPAE socle: XML generator, local validation and HTTP client.

Scope of this package, as agreed for the first delivery:

* build an ``FR_DUE_Upload`` XML flow from explicit values, test mode by default;
* validate the mandatory fields locally and name every rejected field;
* authenticate, deposit (gzip), consult the returns and download a return.

Out of scope on purpose: the DocType, any Frappe database access, the flat TXT
record layout (990 characters) and any claim of XSD validation, since the DPAE
XSD is not part of the available documentation.

The package imports nothing from Frappe and performs no network call at import
time, so it can be exercised offline with fixtures and a loopback HTTP server.
See ``README.md`` in this directory for sources, configuration and limits.
"""

from __future__ import annotations

from .client import DpaeClient, DpaeResponse
from .config import DpaeConfig, build_endpoint
from .constants import (
	AUTH_HEADER_PREFIX,
	CONCENTRATOR_PORT,
	CONSULT_PATH,
	DEFAULT_AUTH_URL,
	DEFAULT_CONSULT_URL,
	DEFAULT_DEPOSIT_URL,
	DEFAULT_DOWNLOAD_URL,
	DEPOSIT_PATH,
	DOWNLOAD_PATH,
	MODE_REAL,
	MODE_TEST,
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
	DpaeTransportError,
	DpaeValidationError,
	ValidationIssue,
)
from .models import Contract, DpaeDues, Employee, EmployeeGroup, Employer
from .validation import validate_dues
from .xml_builder import build_dpae_xml, indicator_for_mode, payload_is_real_mode

__all__ = [
	"AUTH_HEADER_PREFIX",
	"CONCENTRATOR_PORT",
	"CONSULT_PATH",
	"DEFAULT_AUTH_URL",
	"DEFAULT_CONSULT_URL",
	"DEFAULT_DEPOSIT_URL",
	"DEFAULT_DOWNLOAD_URL",
	"DEPOSIT_PATH",
	"DOWNLOAD_PATH",
	"MODE_REAL",
	"MODE_TEST",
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
	"DpaeResponse",
	"DpaeTransportError",
	"DpaeValidationError",
	"Employee",
	"EmployeeGroup",
	"Employer",
	"ValidationIssue",
	"build_dpae_xml",
	"build_endpoint",
	"indicator_for_mode",
	"payload_is_real_mode",
	"validate_dues",
]
