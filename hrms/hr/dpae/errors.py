# License: GNU General Public License v3. See license.txt

"""Exceptions and issue records for the DPAE socle.

This module has no third-party dependency: it is importable without Frappe so
the XML generator and the HTTP client can be exercised offline.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ValidationIssue:
	"""One rejected field.

	``field`` is the dotted path of the offending value (for example
	``employee.nir`` or ``employee_groups[0].contract.start_date``) so callers
	can map the error back to a form field.
	"""

	field: str
	message: str

	def __str__(self) -> str:
		return f"{self.field}: {self.message}"


class DpaeError(Exception):
	"""Base class for every error raised by :mod:`hrms.hr.dpae`."""


class DpaeValidationError(DpaeError):
	"""Raised when a declaration cannot be rendered as a valid DPAE flow."""

	def __init__(self, issues: list[ValidationIssue]):
		self.issues = list(issues)
		details = "; ".join(str(issue) for issue in self.issues) or "no detail"
		super().__init__(f"DPAE declaration rejected ({len(self.issues)} issue(s)): {details}")


class DpaeConfigError(DpaeError):
	"""Raised for an invalid or unsafe configuration.

	Also used when a caller tries to reach the real mode without asking for it
	explicitly: the real indicator must never be reached by accident.
	"""


class DpaePayloadError(DpaeConfigError):
	"""Raised when a flow payload cannot be proven to be a safe test flow.

	Covers the three refusals that must happen before the network: a real
	indicator without the explicit opt-in, a malformed document, and an ambiguous
	document (no indicator, several of them, or an unknown value).
	"""


class DpaeRequestError(DpaeError):
	"""Raised when a service parameter (date, flow id, return id) is unusable.

	Parameters are validated before the URL is assembled, so an invalid value
	never reaches the network.
	"""


class DpaeAuthError(DpaeError):
	"""Raised when the authentication endpoint yields no usable token."""


class DpaeTransportError(DpaeError):
	"""Raised when the HTTP exchange itself fails (DNS, TLS, timeout, refused)."""


class DpaeResponseError(DpaeError):
	"""Raised when a response cannot be safely handed back as bytes.

	Two cases, both detected before the caller sees anything: a body larger than
	``DpaeConfig.max_response_bytes`` (compressed or once inflated) and a payload
	announced as gzip that does not decode. A body is never inflated without a
	bound, so a zip bomb is refused instead of being materialised in memory.
	"""


class DpaeHttpError(DpaeError):
	"""Raised on a non-2xx answer, keeping the whole answer.

	``status``, ``headers``, ``body`` (the bytes on the wire) and ``content``
	(the same body once a ``Content-Encoding: gzip`` was inflated, ``None`` when
	the answer was not compressed) are what the exchange produced. An error
	answer is an answer: its headers say how to read it, and a response validator
	must receive them, otherwise a refusal and a success cannot be read alike.
	``payload`` is the body to read — inflated when the answer was gzip, raw
	otherwise — so a caller never has to decompress by hand.
	"""

	def __init__(self, status: int, body: bytes, url: str = "", headers=None, content=None):
		self.status = status
		self.body = body
		self.url = url
		self.headers = dict(headers or {})
		self.content = content
		snippet = self.payload[:200].decode("utf-8", "replace") if self.payload else ""
		super().__init__(f"HTTP {status} from {url or 'endpoint'}: {snippet}")

	@property
	def payload(self) -> bytes:
		"""Body to read: inflated content when the answer was gzip, else raw."""

		return self.body if self.content is None else self.content

	def header(self, name: str, default: str | None = None) -> str | None:
		return self.headers.get(name.lower(), default)
