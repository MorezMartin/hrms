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

Two HTTP guards are always on: a redirection is never followed (a 3xx answer is
kept as a :class:`~hrms.hr.dpae.errors.DpaeHttpError`, so a 307 on a deposit can
never re-send the flow elsewhere), and a gzip answer is inflated only within
``DpaeConfig.max_response_bytes``, so a zip bomb is refused rather than expanded
in memory. A compressed stream cut before its final block
(``decompressor.eof`` false) is refused too, so a partial document never reaches
the caller.

A non-2xx answer is kept whole: :class:`~hrms.hr.dpae.errors.DpaeHttpError`
carries the status, the headers, the raw body and the inflated payload, so a
response validator reads a refusal exactly as it reads an acceptance instead of
being handed a bare status.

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
import zlib
from dataclasses import dataclass
from xml.sax.saxutils import escape

from .config import DpaeConfig
from .constants import (
	ACCEPT_ENCODING,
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
	DpaeResponseError,
	DpaeTransportError,
)
from .xml_builder import payload_is_real_mode

TOKEN_ELEMENT_NAMES = ("jeton", "token")

#: Read size of one network chunk; only a memory guard, never a protocol limit.
READ_CHUNK = 64 * 1024


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
	"""Refuse every redirection: a 3xx answer stays an error for the caller.

	The default handler replays the request on the ``Location`` target — a 307 or
	308 would re-send a whole flow to whatever host the answer names. Returning
	``None`` makes ``urllib`` fall through to its default error handler, which
	raises :class:`urllib.error.HTTPError`; the status and the body are then kept
	by :class:`DpaeHttpError` instead of being silently followed.
	"""

	def redirect_request(self, req, fp, code, msg, headers, newurl):
		return None

	def http_error_301(self, req, fp, code, msg, headers):
		return None

	http_error_302 = http_error_303 = http_error_307 = http_error_308 = http_error_301


@dataclass
class DpaeResponse:
	"""Raw answer of a DPAE service, kept as received.

	``body`` is the bytes on the wire; ``content`` is the same body after a
	``Content-Encoding: gzip`` was inflated within the configured bound, and
	stays ``None`` when the answer was not compressed. ``text`` reads ``content``
	so a caller never has to decompress by hand.
	"""

	status: int
	headers: dict
	body: bytes
	content: bytes | None = None

	@property
	def ok(self) -> bool:
		return 200 <= self.status < 300

	@property
	def is_compressed(self) -> bool:
		return "gzip" in (self.header("content-encoding") or "").lower()

	@property
	def payload(self) -> bytes:
		"""Body to read: inflated content when the answer was gzip, else raw."""

		return self.body if self.content is None else self.content

	@property
	def text(self) -> str:
		data = self.payload
		try:
			return data.decode("utf-8")
		except UnicodeDecodeError:
			return data.decode(XML_ENCODING, "replace")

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
		self._opener = urllib.request.build_opener(_NoRedirectHandler())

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

	def _read_bounded(self, stream, limit: int, what: str) -> bytes:
		"""Read ``stream`` up to ``limit`` bytes, refusing anything longer.

		The read is chunked and stops one byte past the bound, so an oversized
		answer costs ``limit + 1`` bytes of memory instead of its full size.
		"""

		chunks: list[bytes] = []
		total = 0
		while True:
			remaining = limit + 1 - total
			if remaining <= 0:
				raise DpaeResponseError(
					f"{what} exceeds the response bound of {limit} bytes "
					"(DpaeConfig.max_response_bytes)"
				)
			chunk = stream.read(min(READ_CHUNK, remaining))
			if not chunk:
				break
			total += len(chunk)
			if total > limit:
				raise DpaeResponseError(
					f"{what} exceeds the response bound of {limit} bytes "
					"(DpaeConfig.max_response_bytes)"
				)
			chunks.append(chunk)
		return b"".join(chunks)

	def _inflate(self, body: bytes, headers: dict) -> bytes | None:
		"""Inflate a ``Content-Encoding: gzip`` body within the configured bound.

		Returns ``None`` when the answer is not compressed. A body that claims
		gzip but does not decode, that inflates past
		``DpaeConfig.max_response_bytes``, or that ends before the end of the
		compressed stream raises
		:class:`~hrms.hr.dpae.errors.DpaeResponseError`: a returned payload is
		never a truncated or half-inflated document. ``zlib`` reports a cut
		stream through ``decompressor.eof`` — not through an exception — and
		still yields the bytes it managed to inflate, so the end-of-stream flag
		is asserted after the flush.
		"""

		encoding = (headers.get("content-encoding") or "").strip().lower()
		if not encoding:
			return None
		if encoding not in ("gzip", "x-gzip"):
			raise DpaeResponseError(
				f"unsupported Content-Encoding {encoding!r}: only gzip is documented for DPAE"
			)

		limit = self.config.max_response_bytes
		decompressor = zlib.decompressobj(16 + zlib.MAX_WBITS)
		chunks: list[bytes] = []
		total = 0
		try:
			for start in range(0, len(body), READ_CHUNK):
				piece = decompressor.decompress(body[start : start + READ_CHUNK], limit + 1 - total)
				total += len(piece)
				chunks.append(piece)
				if total > limit or decompressor.unconsumed_tail:
					raise DpaeResponseError(
						f"inflated response exceeds the bound of {limit} bytes "
						"(DpaeConfig.max_response_bytes)"
					)
			piece = decompressor.flush()
		except zlib.error as exc:
			raise DpaeResponseError(f"response announced as gzip does not decode: {exc}") from None

		total += len(piece)
		if total > limit:
			raise DpaeResponseError(
				f"inflated response exceeds the bound of {limit} bytes "
				"(DpaeConfig.max_response_bytes)"
			)
		chunks.append(piece)
		if not decompressor.eof:
			raise DpaeResponseError(
				"truncated gzip response: the compressed stream ends before its final block, "
				"so the document is incomplete and is refused rather than returned in part"
			)
		return b"".join(chunks)

	def _request(self, url: str, *, headers: dict, method: str = "POST", data: bytes | None = None):
		"""Perform one exchange, keeping the response body and the HTTP errors.

		``data=None`` is what makes a GET body-less: ``urllib`` only sends a body
		when ``data`` is not ``None``, so the return services carry no payload.

		No redirection is followed (see :class:`_NoRedirectHandler`), and both the
		received body and its gzip inflation are bounded by
		``DpaeConfig.max_response_bytes``.

		``Accept-Encoding: gzip`` is stated here, on every call, because
		``urllib`` otherwise adds ``Accept-Encoding: identity`` — which would
		forbid the gzip answers the guide NAT/5492 documents.
		"""

		headers = dict(headers)
		headers["Accept-Encoding"] = ACCEPT_ENCODING
		request = urllib.request.Request(url, data=data, headers=headers, method=method)
		event = method.lower()
		limit = self.config.max_response_bytes
		try:
			with self._opener.open(request, timeout=self.config.timeout) as response:
				response_headers = {key.lower(): value for key, value in response.getheaders()}
				body = self._read_bounded(response, limit, "response body")
				status = response.status
		except urllib.error.HTTPError as exc:
			try:
				error_headers = {
					str(key).lower(): value
					for key, value in (exc.headers.items() if exc.headers else ())
				}
				error_body = self._read_bounded(exc, limit, "error body") if exc.fp else b""
			finally:
				exc.close()
			self._log(f"{event}-http-error", url, exc.code, len(error_body))
			# A non-2xx answer is inflated like any other, under the same bound:
			# the headers say how to read it, and a validator must receive the
			# document, not its compressed form. An error body announced as gzip
			# that does not decode raises ``DpaeResponseError`` — an unreadable
			# answer is not a refusal a caller may act on.
			error_content = self._inflate(error_body, error_headers)
			raise DpaeHttpError(
				exc.code, error_body, url, headers=error_headers, content=error_content
			) from None
		except urllib.error.URLError as exc:
			self._log(f"{event}-transport-error", url, "-", 0)
			raise DpaeTransportError(f"transport failure for {url}: {exc.reason}") from None

		content = self._inflate(body, response_headers)
		self._log(f"{event}-ok", url, status, len(body))
		return DpaeResponse(status=status, headers=response_headers, body=body, content=content)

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
		self._token = self.extract_token(response.payload)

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
