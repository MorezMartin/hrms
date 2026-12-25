# License: GNU General Public License v3. See license.txt

"""HTTP client for the URSSAF DPAE API.

Sequence: authenticate with the five documented XML fields, then send the token
back in ``Authorization: DPAELogin jeton=...`` on deposit, consultation and
download. The deposit body is a gzip flow posted to ``/deposer-dsn/1.0/`` with
``Content-Type: text/plain`` and ``Content-Encoding: gzip``.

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
	AUTH_HEADER_PREFIX,
	REAL_INDICATOR,
	XML_DECLARATION,
	XML_ENCODING,
)
from .errors import DpaeAuthError, DpaeConfigError, DpaeHttpError, DpaeTransportError
from .xml_builder import payload_is_real_mode

DEFAULT_CONTENT_TYPE = "text/plain"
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

	def _request(self, url: str, data: bytes, headers: dict) -> DpaeResponse:
		request = urllib.request.Request(url, data=data, headers=headers, method="POST")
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
			self._log("http-error", url, exc.code, len(error_body))
			raise DpaeHttpError(exc.code, error_body, url) from None
		except urllib.error.URLError as exc:
			self._log("transport-error", url, "-", 0)
			raise DpaeTransportError(f"transport failure for {url}: {exc.reason}") from None

		self._log("ok", url, status, len(body))
		return DpaeResponse(status=status, headers=response_headers, body=body)

	# --- authentication -----------------------------------------------------

	def build_auth_body(self) -> bytes:
		"""XML body with the five documented authentication fields."""

		fields = (
			("siret", self.config.siret),
			("nom", self.config.nom),
			("prenom", self.config.prenom),
			("motdepasse", self.config.motdepasse),
			("service", self.config.service),
		)
		lines = [XML_DECLARATION, "<Authentication>"]
		for name, value in fields:
			lines.append(f"   <{name}>{escape(str(value))}</{name}>")
		lines.append("</Authentication>")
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
			self.build_auth_body(),
			{"Content-Type": DEFAULT_CONTENT_TYPE},
		)
		self._token = self.extract_token(response.body)

	# --- services -----------------------------------------------------------

	def deposit(self, payload: bytes | str) -> DpaeResponse:
		"""Post a gzip flow to ``/deposer-dsn/1.0/``.

		A payload carrying the real indicator is refused unless the configuration
		explicitly sets ``allow_real_deposit=True``.
		"""

		raw = payload.encode(XML_ENCODING) if isinstance(payload, str) else payload
		if not isinstance(raw, (bytes, bytearray)):
			raise DpaeConfigError("payload must be bytes or str")
		raw = bytes(raw)

		if payload_is_real_mode(raw) and not self.config.allow_real_deposit:
			raise DpaeConfigError(
				f"refusing to deposit a real-mode flow (indicator {REAL_INDICATOR}): "
				"set allow_real_deposit=True on DpaeConfig once a human has approved the deposit"
			)

		return self._request(
			self.config.deposit_endpoint(),
			gzip.compress(raw, mtime=0),
			{
				"Content-Type": DEFAULT_CONTENT_TYPE,
				"Content-Encoding": "gzip",
				"Authorization": self._authorization_header(),
			},
		)

	def consult_returns(self, body: bytes | str | None = None) -> DpaeResponse:
		"""Query the return-tracking service (13 months of history)."""

		payload = body.encode(XML_ENCODING) if isinstance(body, str) else (body or b"")
		return self._request(
			self.config.consult_endpoint(),
			payload,
			{
				"Content-Type": DEFAULT_CONTENT_TYPE,
				"Authorization": self._authorization_header(),
			},
		)

	def download_return(self, body: bytes | str | None = None) -> DpaeResponse:
		"""Download a return file (3 months of retention on the DPAE side)."""

		payload = body.encode(XML_ENCODING) if isinstance(body, str) else (body or b"")
		return self._request(
			self.config.download_endpoint(),
			payload,
			{
				"Content-Type": DEFAULT_CONTENT_TYPE,
				"Authorization": self._authorization_header(),
			},
		)
