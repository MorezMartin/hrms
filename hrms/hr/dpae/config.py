# License: GNU General Public License v3. See license.txt

"""Configuration of the DPAE client.

Four service bases are configurable and default to the values of the guide
NAT/5492 addressing table. For a concentrator (``service=98``) the port ``8443``
is applied **by default** to deposit, consultation and download — never to
authentication — and an explicit ``concentrator_port`` replaces it (``443`` to go
back to the standard port). A direct declarant gets no port unless one is set.

The five authentication fields are checked against the Swagger ``DPAE v1.0.0``
bounds at construction (``siret`` 14 digits, ``nom`` 1-64, ``prenom`` 1-39,
``motdepasse`` 8-30), so an identifier the service would reject never reaches the
network. ``max_response_bytes`` bounds both the compressed body and its inflation.

The return services are GET resources with **path** parameters, so this module
validates and percent-encodes every parameter before assembling a URL: a
``yyyyMMddHHmmss`` date-time, a flow id (1-50 characters) or a return id
(1-10 characters) that does not fit raises
:class:`~hrms.hr.dpae.errors.DpaeRequestError` and never reaches the network.

The password is kept out of ``repr`` so a configuration object can be logged or
echoed without leaking a secret.
"""

from __future__ import annotations

import datetime
import re
from dataclasses import dataclass, field
from urllib.parse import quote, urlsplit, urlunsplit

from .constants import (
	CONCENTRATOR_PORT,
	CONSULT_DATETIME_FORMAT,
	DEFAULT_AUTH_ROOT_ELEMENT,
	DEFAULT_AUTH_URL,
	DEFAULT_CONSULT_URL,
	DEFAULT_DEPOSIT_URL,
	DEFAULT_DOWNLOAD_URL,
	DEFAULT_MAX_RESPONSE_BYTES,
	DEPOSIT_PATH,
	DOWNLOAD_PATH,
	ID_FLUX_MAX_LENGTH,
	ID_RETOUR_MAX_LENGTH,
	LIST_DECLARANT_PATH,
	LIST_FLUX_PATH,
	MOTDEPASSE_MAX_LENGTH,
	MOTDEPASSE_MIN_LENGTH,
	NOM_MAX_LENGTH,
	NOM_MIN_LENGTH,
	PRENOM_MAX_LENGTH,
	PRENOM_MIN_LENGTH,
	SERVICE_CODES,
	SERVICE_CONCENTRATOR,
	SERVICE_DIRECT,
	SIRET_LENGTH,
)
from .errors import DpaeConfigError, DpaeRequestError

SIRET_RE = re.compile(r"^\d{14}$")
XML_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9._-]*$")
DATETIME_RE = re.compile(r"^\d{14}$")

#: Swagger bounds of the five authentication fields, enforced here so an
#: unusable identifier is refused locally instead of by the service.
CREDENTIAL_BOUNDS = {
	"nom": (NOM_MIN_LENGTH, NOM_MAX_LENGTH),
	"prenom": (PRENOM_MIN_LENGTH, PRENOM_MAX_LENGTH),
	"motdepasse": (MOTDEPASSE_MIN_LENGTH, MOTDEPASSE_MAX_LENGTH),
}

#: ``.`` and ``..`` are refused because percent-encoding leaves them untouched and
#: they would escape the resource path. Nothing else is filtered: the identifier
#: is bounded by its Swagger length and percent-encoded, not squeezed through a
#: restrictive charset, so a space becomes ``%20`` and a slash ``%2F`` and the
#: value stays one path segment.
TRAVERSAL_TOKENS = frozenset({".", ".."})


def encode_path_datetime(value, label: str) -> str:
	"""Validate a Swagger ``yyyyMMddHHmmss`` path date and percent-encode it.

	The consultation services take ``yyyyMMddHHmmss`` (14 digits, 24-hour clock),
	not an ISO ``YYYY-MM-DD`` date.
	"""

	text = value.strip() if isinstance(value, str) else None
	if not text or not DATETIME_RE.match(text):
		raise DpaeRequestError(
			f"{label} must be a Swagger date-time (yyyyMMddHHmmss, 14 digits), got {value!r}"
		)
	try:
		datetime.datetime.strptime(text, CONSULT_DATETIME_FORMAT)
	except ValueError:
		raise DpaeRequestError(f"{label} is not an existing date-time: {text!r}") from None
	return quote(text, safe="")


def encode_path_id(value, label: str, max_length: int) -> str:
	"""Validate an opaque flow/return identifier and percent-encode it."""

	text = value if isinstance(value, str) else None
	if text is None or not text.strip():
		raise DpaeRequestError(f"{label} must be a non-empty identifier, got {value!r}")
	if len(text) > max_length:
		raise DpaeRequestError(
			f"{label} is {len(text)} characters long, beyond the Swagger bound of {max_length}"
		)
	if text in TRAVERSAL_TOKENS:
		raise DpaeRequestError(f"{label} must not be a path traversal token: {text!r}")
	return quote(text, safe="")


def build_endpoint(base: str, path: str, port: int | None = None) -> str:
	"""Join ``base`` and ``path``, replacing the port when ``port`` is given."""

	if not isinstance(base, str) or not base.strip():
		raise DpaeConfigError("endpoint base URL must be a non-empty string")

	parts = urlsplit(base.strip())
	if parts.scheme not in ("http", "https") or not parts.hostname:
		raise DpaeConfigError(f"endpoint base URL must be an absolute http(s) URL: {base!r}")

	host = parts.hostname
	host_part = f"[{host}]" if ":" in host else host
	effective_port = port if port is not None else parts.port
	netloc = f"{host_part}:{effective_port}" if effective_port else host_part

	base_path = parts.path.rstrip("/")
	return urlunsplit((parts.scheme, netloc, f"{base_path}{path}", "", ""))


@dataclass
class DpaeConfig:
	"""Credentials and endpoints for one URSSAF DPAE account."""

	siret: str
	nom: str
	prenom: str
	motdepasse: str = field(repr=False)
	service: str = SERVICE_DIRECT

	auth_url: str = DEFAULT_AUTH_URL
	deposit_url: str = DEFAULT_DEPOSIT_URL
	consult_url: str = DEFAULT_CONSULT_URL
	download_url: str = DEFAULT_DOWNLOAD_URL

	deposit_path: str = DEPOSIT_PATH
	list_declarant_path: str = LIST_DECLARANT_PATH
	list_flux_path: str = LIST_FLUX_PATH
	download_path: str = DOWNLOAD_PATH

	#: Root element of the authentication payload.
	#:
	#: The default is a hypothesis "à confirmer contractuellement": neither the
	#: guide NAT/5492 nor a readable Swagger confirms the element name, so it is
	#: configurable and the caller is expected to confirm it with the subscriber
	#: account before a real deposit.
	auth_root_element: str = DEFAULT_AUTH_ROOT_ELEMENT

	concentrator_port: int | None = None
	timeout: float = 30.0
	max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES
	allow_real_deposit: bool = False

	def __post_init__(self) -> None:
		if not isinstance(self.siret, str) or not SIRET_RE.match(self.siret.strip()):
			raise DpaeConfigError(
				f"siret must be exactly {SIRET_LENGTH} digits (Swagger bound)"
			)
		self.siret = self.siret.strip()

		for name in ("nom", "prenom", "motdepasse"):
			value = getattr(self, name)
			if not isinstance(value, str) or not value.strip():
				raise DpaeConfigError(f"{name} must be a non-empty string")
			lower, upper = CREDENTIAL_BOUNDS[name]
			if not lower <= len(value) <= upper:
				raise DpaeConfigError(
					f"{name} must be between {lower} and {upper} characters (Swagger bound), "
					f"got {len(value)}"
				)

		self.service = str(self.service).strip()
		if self.service not in SERVICE_CODES:
			raise DpaeConfigError(
				f"service must be one of {SERVICE_CODES} (25 direct declarant, 98 concentrator)"
			)

		if not isinstance(self.auth_root_element, str) or not XML_NAME_RE.match(
			self.auth_root_element.strip()
		):
			raise DpaeConfigError(
				"auth_root_element must be a valid XML element name "
				f"(default {DEFAULT_AUTH_ROOT_ELEMENT!r} is a hypothesis to confirm)"
			)
		self.auth_root_element = self.auth_root_element.strip()

		if self.concentrator_port is not None:
			port = self.concentrator_port
			if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
				raise DpaeConfigError(
					f"concentrator_port must be an integer between 1 and 65535 (default {CONCENTRATOR_PORT})"
				)

		if not isinstance(self.timeout, (int, float)) or isinstance(self.timeout, bool) or self.timeout <= 0:
			raise DpaeConfigError("timeout must be a positive number of seconds")

		if (
			not isinstance(self.max_response_bytes, int)
			or isinstance(self.max_response_bytes, bool)
			or self.max_response_bytes <= 0
		):
			raise DpaeConfigError(
				"max_response_bytes must be a positive integer "
				f"(default {DEFAULT_MAX_RESPONSE_BYTES}, used as the gzip inflation bound)"
			)

		if not str(self.deposit_path).startswith("/"):
			raise DpaeConfigError("deposit_path must start with '/'")

		for name in ("list_declarant_path", "list_flux_path", "download_path"):
			path = str(getattr(self, name))
			if not path.startswith("/") or path.endswith("/"):
				raise DpaeConfigError(
					f"{name} must start with '/' and must not end with '/' (a path parameter is appended)"
				)

	def effective_concentrator_port(self) -> int | None:
		"""Port applied to deposit, consultation and download.

		``service=98`` (concentrator) uses ``8443`` by default, as the guide
		NAT/5492 states; an explicit ``concentrator_port`` replaces that default —
		including with ``443`` when the account listens on the standard port. A
		direct declarant (``service=25``) gets no port at all unless one is set
		explicitly. Authentication never uses this port.
		"""

		if self.concentrator_port is not None:
			return self.concentrator_port
		if self.service == SERVICE_CONCENTRATOR:
			return CONCENTRATOR_PORT
		return None

	def auth_endpoint(self) -> str:
		"""Authentication URL. The concentrator port never applies here."""

		return build_endpoint(self.auth_url, "")

	def deposit_endpoint(self) -> str:
		return build_endpoint(self.deposit_url, self.deposit_path, self.effective_concentrator_port())

	def list_returns_declarant_endpoint(self, date_debut, date_fin=None) -> str:
		"""``GET {consult}/lister-retours-declarant/1.0/{dateDebut}[/{dateFin}]``.

		Both bounds use the Swagger ``yyyyMMddHHmmss`` format.
		"""

		url = build_endpoint(
			self.consult_url, self.list_declarant_path, self.effective_concentrator_port()
		)
		url = f"{url}/{encode_path_datetime(date_debut, 'date_debut')}"
		if date_fin is not None:
			url = f"{url}/{encode_path_datetime(date_fin, 'date_fin')}"
		return url

	def list_returns_flux_endpoint(self, id_flux) -> str:
		"""``GET {consult}/lister-retours-flux/1.0/{idFlux}``."""

		url = build_endpoint(self.consult_url, self.list_flux_path, self.effective_concentrator_port())
		return f"{url}/{encode_path_id(id_flux, 'id_flux', ID_FLUX_MAX_LENGTH)}"

	def download_return_endpoint(self, id_flux, id_retour) -> str:
		"""``GET {download}/telecharger-retour/1.0/{idFlux}/{idRetour}``."""

		url = build_endpoint(
			self.download_url, self.download_path, self.effective_concentrator_port()
		)
		flux = encode_path_id(id_flux, "id_flux", ID_FLUX_MAX_LENGTH)
		retour = encode_path_id(id_retour, "id_retour", ID_RETOUR_MAX_LENGTH)
		return f"{url}/{flux}/{retour}"
