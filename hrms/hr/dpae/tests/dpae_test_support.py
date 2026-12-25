# License: GNU General Public License v3. See license.txt

"""Offline support for the DPAE test suite.

Three jobs:

* load ``hrms/hr/dpae`` by path, without importing the ``hrms`` package (whose
  ``__init__`` requires Frappe) — this is what proves the socle has no Frappe
  dependency;
* provide a real HTTP server bound to ``127.0.0.1`` so the transport tests use an
  actual socket, real headers and real gzip bytes instead of a tolerant mock;
* build the two fictive fixtures: the ``FR_DUE_Upload`` shape of the official
  example of the guide NAT/5492 (fixed 2015 dates, replayed with an explicit
  reference date) and the same declaration moved into the current hire window.

Every value below is fictive. The SIRET, address and identity values are the ones
of the public ``FR_DUE_Upload`` example of the guide NAT/5492, and the password and
token are obvious placeholders — no real credential, no real employee data.

The public example carries the placeholder NIR ``1000000000000`` (a birth month of
``00``, incoherent with its own 1970-01-01 birth date). Since the socle now
enforces the ``NAT/5491`` coherence between the NIR and the declared identity, the
fixture keeps the same person — male, born 1970-01-01 in Paris, department 75 —
but uses a NIR built from it: ``1700175000000`` with the INSEE key ``40``
(``97 - 1700175000000 mod 97``). The key is recomputed by
:func:`nir_key_for`, which mirrors the INSEE rule locally so the fixtures also
work when the suite is replayed against an older package that has no
``compute_nir_key``.

``DPAE_PACKAGE_DIR`` replays the suite against another copy of the package; it is
used only to prove that the red controls fail on the previous implementation.
"""

from __future__ import annotations

import contextlib
import dataclasses
import datetime
import importlib.util
import os
import socket
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
PACKAGE_DIR = os.environ.get("DPAE_PACKAGE_DIR") or os.path.dirname(TESTS_DIR)
PACKAGE_DIR = os.path.abspath(PACKAGE_DIR)
PACKAGE_NAME = "dpae_under_test"

#: True when the suite is replayed against another implementation (red controls).
REPLAY_MODE = bool(os.environ.get("DPAE_PACKAGE_DIR"))

FAKE_TOKEN = "jeton-fictif-loopback"
FAKE_PASSWORD = "mot-de-passe-fictif-loopback"

#: Path of the authentication resource, which is a full URL (not a base + path).
AUTH_PATH = "/authentifier_dpae"

#: The official example is filed on 2015-07-10 for a hire on 2015-07-17, i.e.
#: well inside the plus-or-minus-one-year window of ``NAT/5491``. Tests reuse this
#: reference date so the window is replayed deterministically instead of depending
#: on ``today``.
OFFICIAL_REFERENCE = datetime.date(2015, 7, 10)
OFFICIAL_START_DATE = "2015-07-17"
OFFICIAL_END_DATE = "2015-09-15"

_loaded_module = None


def load_package():
	"""Import the DPAE package by file path, under a neutral module name."""

	global _loaded_module
	if _loaded_module is not None:
		return _loaded_module

	spec = importlib.util.spec_from_file_location(
		PACKAGE_NAME,
		os.path.join(PACKAGE_DIR, "__init__.py"),
		submodule_search_locations=[PACKAGE_DIR],
	)
	module = importlib.util.module_from_spec(spec)
	sys.modules[PACKAGE_NAME] = module
	spec.loader.exec_module(module)
	_loaded_module = module
	return module


def _construct(cls, **values):
	"""Instantiate ``cls``, dropping fields the loaded implementation lacks.

	Only when ``DPAE_PACKAGE_DIR`` replays the suite against another copy of the
	package: the red controls must fail on behaviour, not crash on a missing
	field. A normal run is strict and raises on an unknown field.
	"""

	if not REPLAY_MODE:
		return cls(**values)
	allowed = {field.name for field in dataclasses.fields(cls)}
	return cls(**{name: value for name, value in values.items() if name in allowed})


def nir_key_for(nir_base: str) -> str:
	"""INSEE key of a 13-character NIR, computed locally.

	``clé = 97 - (NIR modulo 97)``, with ``2A``/``2B`` read as ``19``/``18``. This
	mirror exists so the fixtures carry a *correct* key whichever package the
	suite is replayed against; one test compares it with
	``compute_nir_key`` of the package under test.
	"""

	digits = nir_base.replace("2A", "19").replace("2B", "18")
	return f"{97 - int(digits) % 97:02d}"


#: Fictive NIR of the fixture: male, born 1970-01, department 75, commune 000.
FICTIVE_NIR = "1700175000000"
FICTIVE_NIR_KEY = nir_key_for(FICTIVE_NIR)


# --- fictive fixtures --------------------------------------------------------

#: Values of the public example, reused verbatim. ``contract_type`` is the
#: NAT/5491 control (2 CDI) and ``nature_code`` the label shown by the example.
EMPLOYER_VALUES = {
	"siret": "99999999999999",
	"ape_code": "8110Z",
	"urssaf_code": "257",
	"street_designation": "44 rue DES TEST",
	"town": "CAEN",
	"postal_code": "14000",
	"phone_number": "0000000000",
}

EMPLOYEE_VALUES = {
	"surname": "TEST",
	"christian_name": "Alain",
	"sex_code": "1",
	"nir": FICTIVE_NIR,
	"nir_key": FICTIVE_NIR_KEY,
	"birth_date": "1970-01-01",
	"birth_town": "PARIS",
	"birth_department_code": "75",
}

CONTRACT_VALUES = {
	"start_date": OFFICIAL_START_DATE,
	"start_time": "12:30:00",
	"contract_type": "2",
	"nature_code": "CDI",
	"health_service_code": "387",
	"end_date": OFFICIAL_END_DATE,
}


def official_example_dues():
	"""The official ``FR_DUE_Upload`` example: hire on 2015-07-17."""

	dpae = load_package()
	return dpae.DpaeDues(
		employer=_construct(dpae.Employer, **EMPLOYER_VALUES),
		employee_groups=[
			dpae.EmployeeGroup(
				employee=_construct(dpae.Employee, **EMPLOYEE_VALUES),
				contract=_construct(dpae.Contract, **CONTRACT_VALUES),
			)
		],
	)


def fictional_dues(declared_on: datetime.date | None = None):
	"""The same declaration, moved into the hire window of ``declared_on``.

	Used by the tests that exercise the default reference date (``today``)
	instead of replaying the 2015 example.
	"""

	reference = declared_on or datetime.date.today()
	contract = dict(CONTRACT_VALUES)
	contract["start_date"] = (reference + datetime.timedelta(days=1)).isoformat()
	contract["end_date"] = (reference + datetime.timedelta(days=30)).isoformat()

	dpae = load_package()
	return dpae.DpaeDues(
		employer=_construct(dpae.Employer, **EMPLOYER_VALUES),
		employee_groups=[
			dpae.EmployeeGroup(
				employee=_construct(dpae.Employee, **EMPLOYEE_VALUES),
				contract=_construct(dpae.Contract, **contract),
			)
		],
	)


def _accepts_kwarg(function, name: str) -> bool:
	"""Whether ``function`` accepts the keyword ``name``."""

	import inspect

	try:
		parameters = inspect.signature(function).parameters
	except (TypeError, ValueError):
		return False
	if name in parameters:
		return True
	return any(parameter.kind is parameter.VAR_KEYWORD for parameter in parameters.values())


def _replay_kwargs(function, kwargs: dict) -> dict:
	"""Drop keywords the replayed implementation does not accept.

	Only active in ``REPLAY_MODE``: a normal run must fail loudly on a misspelt
	keyword instead of silently ignoring it.
	"""

	if not REPLAY_MODE:
		return kwargs
	return {name: value for name, value in kwargs.items() if _accepts_kwarg(function, name)}


def build_flow(dues=None, **kwargs):
	"""Render a flow, replaying the official reference date by default."""

	dpae = load_package()
	kwargs.setdefault("declared_on", OFFICIAL_REFERENCE)
	payload = dues if dues is not None else official_example_dues()
	return dpae.build_dpae_xml(payload, **_replay_kwargs(dpae.build_dpae_xml, kwargs))


def issues_of(dues, **kwargs):
	"""Validate a declaration, replaying the official reference date by default."""

	dpae = load_package()
	kwargs.setdefault("declared_on", OFFICIAL_REFERENCE)
	return dpae.validate_dues(dues, **_replay_kwargs(dpae.validate_dues, kwargs))


def fictional_config(base_url: str, **overrides):
	"""A configuration pointing every endpoint at ``base_url``."""

	dpae = load_package()
	values = {
		"siret": "99999999999999",
		"nom": "FICTIF",
		"prenom": "Camille",
		"motdepasse": FAKE_PASSWORD,
		"service": dpae.SERVICE_DIRECT,
		"auth_url": f"{base_url}{AUTH_PATH}",
		"deposit_url": base_url,
		"consult_url": base_url,
		"download_url": base_url,
		"timeout": 10.0,
	}
	values.update(overrides)
	return _construct(dpae.DpaeConfig, **values)


# --- loopback HTTP server ----------------------------------------------------


class LoopbackServer:
	"""A real HTTP server on 127.0.0.1 that records every request it receives.

	Queued answers are consumed in order; once the queue is empty the server
	answers ``200`` with an empty body.
	"""

	def __init__(self):
		self.requests: list[dict] = []
		self._responses: list[tuple[int, dict, bytes]] = []
		owner = self

		class Handler(BaseHTTPRequestHandler):
			protocol_version = "HTTP/1.1"

			def do_POST(self):
				owner._handle(self)

			def do_GET(self):
				owner._handle(self)

			def log_message(self, *args):
				pass

		self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
		self.port = self._httpd.server_address[1]
		self._thread = threading.Thread(
			target=self._httpd.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
		)

	def __enter__(self):
		self._thread.start()
		return self

	def __exit__(self, *exc_info):
		self.stop()
		return False

	@property
	def base_url(self) -> str:
		return f"http://127.0.0.1:{self.port}"

	@property
	def last_request(self) -> dict:
		return self.requests[-1]

	def queue(self, status: int = 200, body: bytes = b"", headers: dict | None = None) -> None:
		self._responses.append((status, headers or {}, body))

	def stop(self) -> None:
		self._httpd.shutdown()
		self._httpd.server_close()
		self._thread.join(timeout=5)

	def _handle(self, handler: BaseHTTPRequestHandler) -> None:
		length = int(handler.headers.get("Content-Length") or 0)
		body = handler.rfile.read(length) if length else b""
		self.requests.append(
			{
				"method": handler.command,
				"path": handler.path,
				"headers": {key.lower(): value for key, value in handler.headers.items()},
				"body": body,
			}
		)
		status, headers, payload = self._responses.pop(0) if self._responses else (200, {}, b"")
		handler.send_response(status)
		for key, value in headers.items():
			handler.send_header(key, value)
		handler.send_header("Content-Length", str(len(payload)))
		handler.end_headers()
		handler.wfile.write(payload)


# --- external network guard --------------------------------------------------

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost", ""})

#: Hosts for which a connection was attempted and refused by the guard.
BLOCKED_ATTEMPTS: list[str] = []

_guard_installed = False


def install_external_network_guard() -> list[str]:
	"""Refuse every non-loopback connection for the rest of the process.

	Used to prove the whole suite stays offline: tests that would reach
	``urssaf.fr`` or any other host fail loudly instead of silently succeeding.
	Returns the list that collects blocked hosts.
	"""

	global _guard_installed
	if _guard_installed:
		return BLOCKED_ATTEMPTS
	_guard_installed = True

	real_connect = socket.socket.connect
	real_getaddrinfo = socket.getaddrinfo
	real_create_connection = socket.create_connection

	def _allowed(host) -> bool:
		return not isinstance(host, str) or host in LOOPBACK_HOSTS

	def guarded_connect(self, address):
		host = address[0] if isinstance(address, tuple) else address
		if not _allowed(host):
			BLOCKED_ATTEMPTS.append(str(host))
			raise AssertionError(f"external network access refused during tests: {host}")
		return real_connect(self, address)

	def guarded_getaddrinfo(host, port, *args, **kwargs):
		if not _allowed(host):
			BLOCKED_ATTEMPTS.append(str(host))
			raise AssertionError(f"external DNS resolution refused during tests: {host}")
		return real_getaddrinfo(host, port, *args, **kwargs)

	def guarded_create_connection(address, *args, **kwargs):
		host = address[0] if isinstance(address, tuple) else address
		if not _allowed(host):
			BLOCKED_ATTEMPTS.append(str(host))
			raise AssertionError(f"external network access refused during tests: {host}")
		return real_create_connection(address, *args, **kwargs)

	socket.socket.connect = guarded_connect
	socket.getaddrinfo = guarded_getaddrinfo
	socket.create_connection = guarded_create_connection
	return BLOCKED_ATTEMPTS


@contextlib.contextmanager
def capture_logs(logger_name: str = "hrms.hr.dpae"):
	"""Collect formatted log lines emitted while the block runs."""

	import logging

	records: list[str] = []

	class Collector(logging.Handler):
		def emit(self, record):
			records.append(record.getMessage())

	logger = logging.getLogger(logger_name)
	handler = Collector()
	logger.addHandler(handler)
	logger.setLevel(logging.DEBUG)
	try:
		yield records
	finally:
		logger.removeHandler(handler)
