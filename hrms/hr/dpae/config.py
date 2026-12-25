# License: GNU General Public License v3. See license.txt

"""Configuration of the DPAE client.

Four endpoints are configurable and default to the values of the guide NAT/5492
service table. The concentrator port (``8443``) is configurable but stays
optional: a direct declarant must not be forced to use it.

The password is kept out of ``repr`` so a configuration object can be logged or
echoed without leaking a secret.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit, urlunsplit

from .constants import (
	CONCENTRATOR_PORT,
	CONSULT_PATH,
	DEFAULT_AUTH_URL,
	DEFAULT_CONSULT_URL,
	DEFAULT_DEPOSIT_URL,
	DEFAULT_DOWNLOAD_URL,
	DEPOSIT_PATH,
	DOWNLOAD_PATH,
	SERVICE_CODES,
	SERVICE_DIRECT,
)
from .errors import DpaeConfigError

SIRET_RE = re.compile(r"^\d{14}$")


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
	consult_path: str = CONSULT_PATH
	download_path: str = DOWNLOAD_PATH
	concentrator_port: int | None = None
	timeout: float = 30.0
	allow_real_deposit: bool = False

	def __post_init__(self) -> None:
		if not isinstance(self.siret, str) or not SIRET_RE.match(self.siret.strip()):
			raise DpaeConfigError("siret must be exactly 14 digits")
		self.siret = self.siret.strip()

		for name in ("nom", "prenom", "motdepasse"):
			value = getattr(self, name)
			if not isinstance(value, str) or not value.strip():
				raise DpaeConfigError(f"{name} must be a non-empty string")

		self.service = str(self.service).strip()
		if self.service not in SERVICE_CODES:
			raise DpaeConfigError(
				f"service must be one of {SERVICE_CODES} (25 direct declarant, 98 concentrator)"
			)

		if self.concentrator_port is not None:
			port = self.concentrator_port
			if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
				raise DpaeConfigError(
					f"concentrator_port must be an integer between 1 and 65535 (default {CONCENTRATOR_PORT})"
				)

		if not isinstance(self.timeout, (int, float)) or isinstance(self.timeout, bool) or self.timeout <= 0:
			raise DpaeConfigError("timeout must be a positive number of seconds")

		for name in ("deposit_path", "consult_path", "download_path"):
			if not str(getattr(self, name)).startswith("/"):
				raise DpaeConfigError(f"{name} must start with '/'")

	def auth_endpoint(self) -> str:
		"""Authentication URL. The concentrator port never applies here."""

		return build_endpoint(self.auth_url, "")

	def deposit_endpoint(self) -> str:
		return build_endpoint(self.deposit_url, self.deposit_path, self.concentrator_port)

	def consult_endpoint(self) -> str:
		return build_endpoint(self.consult_url, self.consult_path, self.concentrator_port)

	def download_endpoint(self) -> str:
		return build_endpoint(self.download_url, self.download_path, self.concentrator_port)
