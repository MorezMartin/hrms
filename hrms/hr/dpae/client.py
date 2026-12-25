# License: GNU General Public License v3. See license.txt

"""HTTP client for the URSSAF DPAE API.

Sequence: authenticate with the five documented XML fields and
``Content-Type: application/xml``, then send the token back in
``Authorization: DPAELogin jeton=...`` on deposit and on every return service.

Services, as documented:

* deposit — ``POST /deposer-dsn/1.0/`` with a gzip body,
  ``Content-Type: text/plain`` and ``Content-Encoding: gzip``;
* returns by declarant — ``GET /lister-retours-declarant/1.0/{dateDebut}[/{dateFin}]``;
* returns by flow — ``GET /lister-retours-flux/1.0/{idFlux}``;
* download — ``GET /telecharger-retour/1.0/{idFlux}/{idRetour}``.

The three return services are GET requests with **path** parameters and an empty
body: parameters are validated and encoded by :mod:`hrms.hr.dpae.config` before
the URL exists, so an unusable value never reaches the network.

Nothing is sent at import or at construction time: the network is only reached
when an explicit call is made. The password and the token are never logged, never
returned and never included in a ``repr``: log lines only carry the operation,
the URL, the status and the body size.
"""

from __future__ import annotations

import gzip
import logging
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from xml.sax.saxutils import escape

from .config import DpaeConfig
from .constants import (
	AUTH_CONTENT_TYPE,
	AUTH_FIELDS,
	AUTH_HEADER_PREFIX,
	DEPOSIT_CONTENT_TYPE,
	REAL_INDICATOR,
	XML_DECLARATION,
	XML_ENCODING,
)
from .errors import (
	DpaeAuthError,
	DpaeConfigError,
	DpaeHttpError,
	DpaePayloadError,
	DpaeTransportError,
)
from .xml_builder import payload_is_real_mode

TOKEN_ELEMENT_NAMES = ("jeton", "token")


@dataclass
class DpaeResponse:
	"""Raw answer of a DPAE service, kept as received."""

	status: int
	headers: dict
	body: bytes

	@property
	def ok(self) -> bool:
		return 200 <= self.status < 300

	@property
	def text(self) -> str:
		try:
			return self.body.decode("utf-8")
		except UnicodeDecodeError:
			return self.body.decode(XML_ENCODING, "replace")

	def header(self, name: str, default: str | None = None) -> str | None:
		return self.headers.get(name.lower(), default)


class DpaeClient:
	"""Thin, explicit client: one method per documented service."""

	def __init__(self, config: DpaeConfig, logger: logging.Logger | None = None):
		if not isinstance(config, DpaeConfig):
			raise DpaeConfigError("config must be a DpaeConfig instance")
		self.config = config
		self._logger = logger or logging.getLogger(__name__)
		self._token: str | None = None
		self._opener = urllib.request.build_opener()

	# --- secrets ------------------------------------------------------------

	def __repr__(self) -> str:
		state = "set" if self._token else "unset"
		return f"<DpaeClient service={self.config.service} siret={self.config.siret} token={state}>"

	@property
	def has_token(self) -> bool:
		"""Whether a token is currently held in memory."""

		return bool(self._token)

	def clear_token(self) -> None:
		self._token = None

	def _authorization_header(self) -> str:
		if not self._token:
			raise DpaeAuthError("no token: call authenticate() first")
		return f"{AUTH_HEADER_PREFIX} jeton={self._token}"

	# --- transport ----------------------------------------------------------

	def _log(self, event: str, url: str, status, size: int) -> None:
		self._logger.info("dpae %s %s -> %s (%d bytes)", event, url, status, size)

	def _request(self, url: str, *, headers: dict, method: str = "POST", data: bytes | None = None):
		"""Perform one exchange, keeping the response body and the HTTP errors.

		``data=None`` is what makes a GET body-less: ``urllib`` only sends a body
		when ``data`` is not ``None``, so the return services carry no payload.
		"""

		request = urllib.request.Request(url, data=data, headers=headers, method=method)
		event = method.lower()
		try:
			with self._opener.open(request, timeout=self.config.timeout) as response:
				body = response.read()
				status = response.status
				response_headers = {key.lower(): value for key, value in response.getheaders()}
		except urllib.error.HTTPError as exc:
			try:
				error_body = exc.read() if exc.fp else b""
			finally:
				exc.close()
			self._log(f"{event}-http-error", url, exc.code, len(error_body))
			raise DpaeHttpError(exc.code, error_body, url) from None
		except urllib.error.URLError as exc:
			self._log(f"{event}-transport-error", url, "-", 0)
			raise DpaeTransportError(f"transport failure for {url}: {exc.reason}") from None

		self._log(f"{event}-ok", url, status, len(body))
		return DpaeResponse(status=status, headers=response_headers, body=body)

	# --- authentication -----------------------------------------------------

	def build_auth_body(self) -> bytes:
		"""XML body with the five documented authentication fields.

		The root element comes from ``config.auth_root_element``; its default is a
		hypothesis to confirm with the subscriber account, not a documented name.
		"""

		values = {
			"siret": self.config.siret,
			"nom": self.config.nom,
			"prenom": self.config.prenom,
			"motdepasse": self.config.motdepasse,
			"service": self.config.service,
		}
		root = self.config.auth_root_element
		lines = [XML_DECLARATION, f"<{root}>"]
		for name in AUTH_FIELDS:
			lines.append(f"   <{name}>{escape(str(values[name]))}</{name}>")
		lines.append(f"</{root}>")
		return ("\n".join(lines) + "\n").encode(XML_ENCODING)

	@staticmethod
	def extract_token(body: bytes) -> str:
		"""Pull the token out of an authentication answer without echoing it."""

		if not body or not body.strip():
			raise DpaeAuthError("empty authentication response")

		text = body.decode("utf-8", "replace").strip()
		if text.startswith("<"):
			try:
				root = ET.fromstring(body)
			except ET.ParseError as exc:
				raise DpaeAuthError(f"authentication response is not parsable XML: {exc}") from None
			for element in root.iter():
				local_name = element.tag.rsplit("}", 1)[-1].lower()
				if local_name in TOKEN_ELEMENT_NAMES and (element.text or "").strip():
					return element.text.strip()
			raise DpaeAuthError("authentication response contains no token element")

		return text.splitlines()[0].strip()

	def authenticate(self) -> None:
		"""Authenticate and keep the token in memory only."""

		response = self._request(
			self.config.auth_endpoint(),
			method="POST",
			data=self.build_auth_body(),
			headers={"Content-Type": AUTH_CONTENT_TYPE},
		)
		self._token = self.extract_token(response.body)

	# --- services -----------------------------------------------------------

	def deposit(self, payload: bytes | str) -> DpaeResponse:
		"""Post a gzip flow to ``/deposer-dsn/1.0/``.

		The payload is parsed before anything is sent. A flow whose indicator is the
		real one (``120``) is refused unless the configuration explicitly sets
		``allow_real_deposit=True``; a malformed document, an absent indicator or
		several indicators are refused unconditionally, because the mode of such a
		document cannot be proven.
		"""

		raw = payload.encode(XML_ENCODING) if isinstance(payload, str) else payload
		if not isinstance(raw, (bytes, bytearray)):
			raise DpaeConfigError("payload must be bytes or str")
		raw = bytes(raw)

		real = payload_is_real_mode(raw)
		if real and not self.config.allow_real_deposit:
			raise DpaePayloadError(
				f"refusing to deposit a real-mode flow (indicator {REAL_INDICATOR}): "
				"set allow_real_deposit=True on DpaeConfig once a human has approved the deposit"
			)

		return self._request(
			self.config.deposit_endpoint(),
			method="POST",
			data=gzip.compress(raw, mtime=0),
			headers={
				"Content-Type": DEPOSIT_CONTENT_TYPE,
				"Content-Encoding": "gzip",
				"Authorization": self._authorization_header(),
			},
		)

	def list_returns_by_declarant(self, date_debut, date_fin=None) -> DpaeResponse:
		"""``GET /lister-retours-declarant/1.0/{dateDebut}[/{dateFin}]``.

		``date_debut`` and ``date_fin`` use the Swagger ``yyyyMMddHHmmss`` format
		(14 digits, 24-hour clock); the window covers 13 months of tracking history.
		"""

		url = self.config.list_returns_declarant_endpoint(date_debut, date_fin)
		return self._request(url, method="GET", headers={"Authorization": self._authorization_header()})

	def list_returns_by_flux(self, id_flux) -> DpaeResponse:
		"""``GET /lister-retours-flux/1.0/{idFlux}``."""

		url = self.config.list_returns_flux_endpoint(id_flux)
		return self._request(url, method="GET", headers={"Authorization": self._authorization_header()})

	def download_return(self, id_flux, id_retour) -> DpaeResponse:
		"""``GET /telecharger-retour/1.0/{idFlux}/{idRetour}``.

		Returns are downloadable for 3 months on the DPAE side, then purged.
		"""

		url = self.config.download_return_endpoint(id_flux, id_retour)
		return self._request(url, method="GET", headers={"Authorization": self._authorization_header()})
