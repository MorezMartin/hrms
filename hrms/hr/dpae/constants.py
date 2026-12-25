# License: GNU General Public License v3. See license.txt

"""Frozen constants for the DPAE socle.

Sources:

* guide ``NAT/5492`` October 2021 — ``POST /deposer-dsn/1.0/``, gzip body,
  ``Content-Type: text/plain``, service/addressing table and the
  ``FR_DUE_Upload`` example;
* guide ``NAT/5493`` (FAQ) — ``service=25`` for a direct declarant or a
  third-party declarant, ``service=98`` for a concentrator, test indicator ``1``
  and real indicator ``120``, no separate DPAE sandbox;
* Swagger ``DPAE v1.0.0`` as relayed by the build plan — authentication with the
  five XML fields and ``Content-Type: application/xml``, token then carried by
  ``Authorization: DPAELogin jeton=...``, unit deposit (one employee per flow),
  and the return services under ``/lister-retours-*`` and
  ``/telecharger-retour``;
* ``NAT/5491`` as relayed by the amended contract — NIR of 13 or 15 characters
  including the ``2A``/``2B`` cases with the sex/month/year controls, mandatory
  birth department, contract types ``1=CDD``, ``2=CDI``, ``3=CTT``, a hire date
  inside plus or minus one year of the declaration, and a mandatory occupational
  health service (referenced code or ``MT01``/``MT999``) except for a CTT.

Values marked "à confirmer" are documented assumptions: the corresponding
vocabulary is not published in the available documents and must be confirmed
with the subscriber account before a real deposit.
"""

from __future__ import annotations

# --- Service table (guide NAT/5492, "Adresse des services") -------------------
DEFAULT_AUTH_URL = "https://mon.urssaf.fr/authentifier_dpae"
DEFAULT_DEPOSIT_URL = "https://depot.dpae-edi.urssaf.fr"
DEFAULT_CONSULT_URL = "https://consultation.dpae-edi.urssaf.fr"
DEFAULT_DOWNLOAD_URL = "https://telechargement.dpae-edi.urssaf.fr"

#: Deposit resource, explicitly named ``/deposer-dsn`` even for DPAE
#: (guide NAT/5492: "Le nom de la ressource est bien /deposer-dsn, même dans le
#: contexte dpae").
DEPOSIT_PATH = "/deposer-dsn/1.0/"

#: Return services. These are GET resources carrying **path** parameters, not
#: POST resources with a body:
#:
#: * ``/lister-retours-declarant/1.0/{dateDebut}[/{dateFin}]``
#: * ``/lister-retours-flux/1.0/{idFlux}``
#: * ``/telecharger-retour/1.0/{idFlux}/{idRetour}``
#:
#: Stored without a trailing slash because a path parameter is appended.
LIST_DECLARANT_PATH = "/lister-retours-declarant/1.0"
LIST_FLUX_PATH = "/lister-retours-flux/1.0"
DOWNLOAD_PATH = "/telecharger-retour/1.0"

#: Path dates of the consultation services use the Swagger format
#: ``yyyyMMddHHmmss`` (14 digits, 24-hour clock) — not an ISO ``YYYY-MM-DD``
#: date, which the services do not accept.
CONSULT_DATETIME_FORMAT = "%Y%m%d%H%M%S"
CONSULT_DATETIME_LENGTH = 14

#: Swagger length bounds of the opaque identifiers carried as path segments.
ID_FLUX_MAX_LENGTH = 50
ID_RETOUR_MAX_LENGTH = 10

#: Concentrators must state this port on deposit, consultation and download
#: (never on authentication). Optional for a direct declarant.
CONCENTRATOR_PORT = 8443

#: Retention of the returns, documented for callers (guide NAT/5492).
CONSULTATION_RETENTION_MONTHS = 13
DOWNLOAD_RETENTION_MONTHS = 3

# --- Authentication ----------------------------------------------------------
#: Guide NAT/5493: 25 = déclarant direct ou tiers déclarant, 98 = concentrateur.
SERVICE_DIRECT = "25"
SERVICE_CONCENTRATOR = "98"
SERVICE_CODES = (SERVICE_DIRECT, SERVICE_CONCENTRATOR)

#: Prefix of the header carrying the token on every call after authentication.
AUTH_HEADER_PREFIX = "DPAELogin"

#: Swagger: the authentication request is an XML document. The deposit stays
#: ``text/plain`` (guide NAT/5492) — the two content types are deliberately
#: distinct constants so neither can be reused for the other.
AUTH_CONTENT_TYPE = "application/xml"
DEPOSIT_CONTENT_TYPE = "text/plain"

#: Root element of the authentication body.
#:
#: HYPOTHESIS "à confirmer contractuellement": the guide NAT/5492 does not show
#: the authentication payload, and the Swagger could not be read from the forge
#: workshop. ``identifiants`` is the work hypothesis carried by the amended
#: contract; it is NOT presented as a confirmed element name and ``Authentication``
#: is deliberately not used as a default. The caller may override it through
#: ``DpaeConfig.auth_root_element``.
DEFAULT_AUTH_ROOT_ELEMENT = "identifiants"
AUTH_FIELDS = ("siret", "nom", "prenom", "motdepasse", "service")

# --- Test / real mode --------------------------------------------------------
#: Explicit mode names accepted by the XML generator.
MODE_TEST = "test"
MODE_REAL = "real"
MODES = (MODE_TEST, MODE_REAL)

#: ``FR_DUE_Upload.Test.Indicator`` values. ``1`` is the test marker, ``120``
#: the real marker (guide NAT/5493).
TEST_INDICATOR = "1"
REAL_INDICATOR = "120"
MODE_INDICATORS = {MODE_TEST: TEST_INDICATOR, MODE_REAL: REAL_INDICATOR}

TEST_INDICATOR_TAG = "FR_DUE_Upload.Test.Indicator"

# --- Document shape (official FR_DUE_Upload example) -------------------------
XML_DECLARATION = '<?xml version="1.0" encoding="ISO-8859-1" ?>'
XML_ENCODING = "ISO-8859-1"
ROOT_ELEMENT = "FR_DUE_Upload"

#: Namespace prefixes in the declaration order of the official example.
NAMESPACES = (
	("cct", "urn:oasis:names:tc:ubl:corecomponentTypes:1.0:0.70"),
	("rxdt", "http://www.repxml.org/DataTypes"),
	("rxorg", "http://www.repxml.org/Organization"),
	("rxpadr", "http://www.repxml.org/PostalAddress"),
	("rxpers", "http://www.repxml.org/Person_Identity"),
	("rxphadr", "http://www.repxml.org/PhoneAddress"),
	("xsi", "http://www.w3.org/2001/XMLSchema-instance"),
)

# --- NAT/5491 declaration rules ----------------------------------------------
#: A NIR is 13 characters, or 15 when the 2-character key is appended.
NIR_LENGTHS = (13, 15)

#: Contract types, ``NAT/5491`` as relayed by the amended contract:
#: ``1=CDD``, ``2=CDI``, ``3=CTT``.
#: "à confirmer": the XML value vocabulary (``FR_Contract.Nature.Code``) is not
#: published beyond the ``CDI`` label of the official example, so ``Nature.Code``
#: stays a caller value and is never derived from these type codes.
CONTRACT_TYPES = ("1", "2", "3")
CONTRACT_TYPE_LABELS = {"1": "CDD", "2": "CDI", "3": "CTT"}
CONTRACT_TYPE_CTT = "3"

#: Hire-date window, ``NAT/5491``: the hire date must not be more than one year
#: before nor more than one year after the declaration date. A date in the past
#: inside that window is accepted — the DSN-specific 8-day rule does not apply.
HIRE_WINDOW_YEARS = 1

#: Occupational health service: a referenced code, or one of the two generic
#: markers ``MT01``/``MT999`` (``NAT/5491``). Mandatory except for a CTT.
HEALTH_SERVICE_SPECIAL_CODES = ("MT01", "MT999")

#: The Swagger describes a *unit* deposit: one employee per flow. Multi-hire
#: stays disabled until it is contractually validated.
MAX_EMPLOYEES_PER_FLOW = 1
