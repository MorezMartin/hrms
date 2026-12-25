# License: GNU General Public License v3. See license.txt

"""Frozen constants for the DPAE socle.

Sources:

* guide ``NAT/5492`` October 2021 — ``POST /deposer-dsn/1.0/``, gzip body,
  ``Content-Type: text/plain``, service table and the ``FR_DUE_Upload`` example;
* guide ``NAT/5493`` (FAQ) as reported in the build plan — ``service=25`` for a
  direct declarant or third-party declarant, ``service=98`` for a concentrator,
  test indicator ``1`` and real indicator ``120``.

The two indicator values and the two service codes are the only gates between a
test flow and a real flow: they are defined once, here, and never derived.
"""

from __future__ import annotations

# --- Service table (guide NAT/5492, "Adresse des services") -------------------
DEFAULT_AUTH_URL = "https://mon.urssaf.fr/authentifier_dpae"
DEFAULT_DEPOSIT_URL = "https://depot.dpae-edi.urssaf.fr"
DEFAULT_CONSULT_URL = "https://consultation.dpae-edi.urssaf.fr"
DEFAULT_DOWNLOAD_URL = "https://telechargement.dpae-edi.urssaf.fr"

#: Resource names, identical in the DSN and DPAE contexts (guide NAT/5492).
#: The deposit resource is explicitly named ``/deposer-dsn`` even for DPAE.
DEPOSIT_PATH = "/deposer-dsn/1.0/"
CONSULT_PATH = "/consulter-retours-dsn/1.0/"
DOWNLOAD_PATH = "/telecharger-retour-dsn/1.0/"

#: Concentrators must state this port on deposit, consultation and download
#: (never on authentication). Optional for a direct declarant.
CONCENTRATOR_PORT = 8443

# --- Authentication ----------------------------------------------------------
#: Guide NAT/5493: 25 = déclarant direct ou tiers déclarant, 98 = concentrateur.
SERVICE_DIRECT = "25"
SERVICE_CONCENTRATOR = "98"
SERVICE_CODES = (SERVICE_DIRECT, SERVICE_CONCENTRATOR)

#: Prefix of the header carrying the token on every call after authentication.
AUTH_HEADER_PREFIX = "DPAELogin"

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
