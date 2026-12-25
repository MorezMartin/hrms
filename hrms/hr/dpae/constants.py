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
  inside plus or minus one year of the declaration, a mandatory occupational
  health service (referenced code or ``MT01``/``MT999``) except for a CTT, and
  the field-width bounds: telephone optional but ten digits, postal code of five
  digits other than ``00000``, identity and address texts of 32 characters at
  most, URSSAF code of one to three digits, APE/NAF code of four or five
  characters, and an end date that cannot precede the start date;
* INSEE, ``https://xml.insee.fr/schema/nir.html`` — the NIR key
  (``97 - NIR modulo 97``, ``2A``/``2B`` read as ``19``/``18``);
* Swagger ``DPAE v1.0.0`` bounds of the five authentication fields and the size
  ceiling applied to a response body.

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

#: Swagger ``DPAE v1.0.0`` bounds of the five authentication fields. They are
#: enforced locally, before any network call, so an unusable identifier is
#: refused by the configuration instead of by the service.
SIRET_LENGTH = 14
NOM_MIN_LENGTH = 1
NOM_MAX_LENGTH = 64
PRENOM_MIN_LENGTH = 1
PRENOM_MAX_LENGTH = 39
MOTDEPASSE_MIN_LENGTH = 8
MOTDEPASSE_MAX_LENGTH = 30

#: Ceiling applied to a response body, compressed then decoded: a gzip answer
#: is inflated only up to this many bytes, so a zip bomb is refused instead of
#: being materialised in memory. Configurable per account on ``DpaeConfig``.
DEFAULT_MAX_RESPONSE_BYTES = 8 * 1024 * 1024

#: Request encoding stated on every call. ``urllib`` adds
#: ``Accept-Encoding: identity`` when the caller sets nothing, which would forbid
#: the gzip answers documented by the guide NAT/5492; the client therefore states
#: ``gzip`` explicitly instead of leaving the default in place.
ACCEPT_ENCODING = "gzip"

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

#: INSEE key: ``clé = 97 - (NIR modulo 97)``, published on
#: ``https://xml.insee.fr/schema/nir.html``. The result is always in 01..97, so
#: ``00`` and ``98``/``99`` are structurally impossible: such a key is never a
#: caller value, it is a wrong value.
NIR_KEY_MODULUS = 97

#: Corsica: the two letters are replaced by two digits before the modulo, as
#: the INSEE notice prescribes (``2A`` -> ``19``, ``2B`` -> ``18``). The
#: substitution keeps the ordering of the departments and changes nothing else.
NIR_CORSICA_DIGITS = {"2A": "19", "2B": "18"}

#: Two-letter Corsican departments, refused as a plain two-digit department.
CORSICA_DEPARTMENTS = ("2A", "2B")

#: Prefixes of the birthplace codes whose department occupies three digits.
#: INSEE (``https://xml.insee.fr/schema/nir.html``, "rangs 6 à 10") describes the
#: five-character birthplace as "les deux chiffres du département suivis des trois
#: chiffres du code commune" in metropolitan France and "les trois chiffres du
#: département suivi des 2 chiffres de la commune" for a birth overseas, with
#: ``99`` followed by three country digits for a birth abroad. A metropolitan
#: department stops at ``95`` (plus ``2A``/``2B``) and ``99`` is the birth-abroad
#: code, so a birthplace starting with ``97`` or ``98`` cannot be read as a
#: two-digit department followed by three commune digits: it is the three-digit
#: department the notice describes.
OVERSEAS_DEPARTMENT_PREFIXES = ("97", "98")

#: Historic Corsican code: a NIR built before the 1976 recoding carries ``20``
#: where a contemporary one carries ``2A``/``2B``.
CORSICA_LEGACY_DEPARTMENT = "20"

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

#: Field-length bounds relayed by ``NAT/5491``:
#:
#: * the telephone number is optional but carries exactly ten digits when it is
#:   supplied;
#: * the postal code is five digits and ``00000`` is not an address;
#: * surname, first name, birth town, employer street and employer town stop at
#:   32 characters;
#: * the APE/NAF code is four or five characters and the URSSAF code one to
#:   three digits — the source states those widths only, so no narrower pattern
#:   is invented here.
PHONE_NUMBER_LENGTH = 10
POSTAL_CODE_LENGTH = 5
POSTAL_CODE_FORBIDDEN = "00000"
MAX_TEXT_FIELD_LENGTH = 32
APE_CODE_LENGTHS = (4, 5)
URSSAF_CODE_MAX_LENGTH = 3

#: The Swagger describes a *unit* deposit: one employee per flow. Multi-hire
#: stays disabled until it is contractually validated.
MAX_EMPLOYEES_PER_FLOW = 1

#: ``NAT/5491`` fields that the published ``FR_DUE_Upload`` example does not
#: represent, so no element name exists for them in the available documents.
#: Only fields whose obligation the amended contract relays from ``NAT/5491`` are
#: listed, and no element is invented for them: the generator writes nothing for
#: these fields, and a real deposit requires a complete raw flow validated by a
#: human against the subscriber account.
NAT5491_FIELDS_WITHOUT_XML_ELEMENT = (
	"raison sociale de l'employeur — obligatoire pour NAT/5491, aucune balise "
	"publiée dans l'exemple FR_DUE_Upload",
	"code du type de contrat NAT/5491 (1=CDD, 2=CDI, 3=CTT) — la validation "
	"l'exige, le XML ne porte que FR_Contract.Nature.Code, dont le vocabulaire "
	"reste à confirmer",
)
