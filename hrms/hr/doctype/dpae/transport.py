# License: GNU General Public License v3. See license.txt

"""The URSSAF deposit transport: server-side, test-mode only, raw answer only.

This module is the adapter the batch was still missing
(:func:`~hrms.hr.doctype.dpae.bulk.set_deposit_transport` had no real
implementation), and it is deliberately the *smallest* piece that can send: it
opens a socket, hands back what the socket answered, and stops there.

## What it is not

* It is not a validator. :class:`~hrms.hr.doctype.dpae.bulk.DepositResponse`
  carries the status, the headers and the body — no ``accepted`` flag, no
  reference, no proof. A 200 answer is not an acceptance here, and the module
  installs no validator: without a confirmed response contract the batch answers
  ``validation_required`` and nothing is sent.
* It is not a mode switch. The payload is parsed before anything leaves
  (:func:`~hrms.hr.dpae.xml_builder.read_test_indicator`), and only
  ``Test.Indicator = 1`` is sent. A real flow (``120``), a malformed document
  and a document whose indicator cannot be proven are refused before the socket.
  ``DpaeConfig.allow_real_deposit`` is never set by this package, and a
  configuration that arrives with it already ``True`` is refused rather than
  trusted.
* It is not reachable from a browser. Nothing here is whitelisted; the only way
  in is :func:`activate`, called by server-side code (an app hook, a console, a
  test). The establishment is named by the caller of that function, never by a
  request: the browser sends declaration names to
  :func:`~hrms.hr.doctype.dpae.bulk.deposit_dpae_batch` and no identifier, no
  endpoint and no mode.

## What it is

:class:`UrssafDepositTransport` reuses the real client
(:class:`hrms.hr.dpae.client.DpaeClient`) and the establishment's own account:
the configuration comes from
:func:`~hrms.hr.doctype.dpae.dpae.load_config_from_etablissement`, which checks
``HR Manager``/``System Manager`` and reads the password through
``doc.get_password``. The token stays in the client, in memory, and is cleared
in a ``finally`` on every path — a failed deposit, a refused answer, a timeout.

A deposit selection may mix establishments, and each flow goes out on its
**own** establishment's account: :class:`UrssafDepositRegistry` holds one
adapter per establishment, :func:`~hrms.hr.doctype.dpae.bulk.transport_for`
resolves it from the declaration's stored ``etablissement``, and an
establishment without an account here is refused before any flow is built —
nothing is ever sent with another row's credentials or endpoint.
:func:`activate` still installs a single establishment's adapter, and that
mono-establishment adapter answers only for its own name
(:meth:`UrssafDepositTransport.for_etablissement`), so the same refusal covers
it. An adapter that carries neither a resolver nor an establishment name says
nothing about whose account it holds, and is refused rather than used for the
whole batch: no unscoped fallback exists.

The answer is the whole HTTP exchange, whatever its status: the status, the
headers, the raw body and the inflated payload (:class:`DepositResponse`). A
non-2xx answer is therefore as readable as a 2xx one — a validator receives the
headers that say how to read the document, and the document itself, not a
compressed stream.

The three failures are kept apart, because they do not mean the same thing to
the attempt record:

* a refusal *before* any deposit request — a role check, a configuration read,
  a non-test flow, an authentication that failed — raises
  :class:`~hrms.hr.doctype.dpae.bulk.TransportRefusedBeforeSend`: no flow was
  submitted, so the attempt may be re-armed instead of staying unknown. The
  deposit is a separate request from the authentication, which is what makes
  that claim provable;
* a non-2xx answer from the deposit service is a **raw** answer: its status, its
  headers, its body and its inflated payload are returned as they arrived, and
  the validator decides what they mean. A definitive refusal is therefore
  recorded as such instead of leaving an attempt unknown forever;
* anything else — a timeout, a cut connection, a decompression failure — is
  raised untouched. The flow may have been written, so the attempt stays
  ``SentUnknown`` and :mod:`~hrms.hr.doctype.dpae.bulk` answers
  ``reconciliation_required``. No automatic retry exists in this module.
"""

from __future__ import annotations

from collections.abc import Mapping

import frappe

from hrms.hr.doctype.dpae.bulk import (
	DepositResponse,
	TransportRefusedBeforeSend,
	clear_deposit_transport,
	set_deposit_transport,
)
from hrms.hr.doctype.dpae.dpae import CONFIG_ROLES, load_config_from_etablissement
from hrms.hr.dpae.client import DpaeClient
from hrms.hr.dpae.config import DpaeConfig
from hrms.hr.dpae.constants import TEST_INDICATOR, XML_ENCODING
from hrms.hr.dpae.errors import DpaeConfigError, DpaeHttpError, DpaePayloadError
from hrms.hr.dpae.xml_builder import read_test_indicator


def _payload(flow) -> bytes:
	"""The bytes to send, proven to be a test flow before they exist.

	The mode is read from the parsed document, never from a substring: a
	reformatted, namespaced or ambiguous flow is refused instead of being assumed
	to be a test. Both refusals happen here, so no byte reaches a socket.
	"""

	if isinstance(flow, str):
		raw = flow.encode(XML_ENCODING)
	else:
		raw = flow
	if not isinstance(raw, (bytes, bytearray)) or not bytes(raw).strip():
		raise TransportRefusedBeforeSend("the flow is not a non-empty XML document")

	raw = bytes(raw)
	try:
		indicator = read_test_indicator(raw)
	except DpaePayloadError as exc:
		raise TransportRefusedBeforeSend(
			f"the mode of the flow cannot be proven, refusing to send it: {type(exc).__name__}"
		) from exc
	if indicator != TEST_INDICATOR:
		raise TransportRefusedBeforeSend(
			f"refusing to send a flow whose indicator is {indicator!r}: this package only deposits "
			f"the test mode ({TEST_INDICATOR!r})"
		)
	return raw


class UrssafDepositTransport:
	"""One establishment's URSSAF account, used to deposit a test flow.

	``etablissement`` names the ``Etablissement`` row whose account is used; it
	is given by server-side code, never by a request. ``config_loader`` defaults
	to :func:`~hrms.hr.doctype.dpae.dpae.load_config_from_etablissement` — the
	production path, roles and ``get_password`` included — and exists so the
	loopback proofs of the suite can aim the *real* client at a local server:
	it is a configuration seam, not a client seam, and it is never reachable
	from a request either.

	No state outlives a call: the client, the token and the configuration are
	locals, and the token is cleared in a ``finally``.
	"""

	__slots__ = ("_config_loader", "etablissement")

	def __init__(self, etablissement, *, config_loader=None):
		name = etablissement.strip() if isinstance(etablissement, str) else ""
		if not name:
			raise DpaeConfigError("an establishment is required to build the URSSAF transport")
		self.etablissement = name
		self._config_loader = config_loader or load_config_from_etablissement

	def __repr__(self) -> str:
		# The account, not its credentials: ``DpaeConfig`` keeps the password out
		# of its own ``repr``, and this object never holds one.
		return f"<UrssafDepositTransport etablissement={self.etablissement} mode=test>"

	def for_etablissement(self, etablissement):
		"""This account for its own establishment, and ``None`` for any other.

		The batch resolves the adapter of each declaration through this call, so
		a mono-establishment install cannot send a flow whose establishment
		differs: it answers ``None``, the declaration is refused before any
		byte is built, and the other establishment's account is never borrowed.
		"""

		name = etablissement.strip() if isinstance(etablissement, str) else ""
		return self if name and name == self.etablissement else None

	def config(self) -> DpaeConfig:
		"""The establishment's configuration, proven not to allow a real deposit.

		The loader is the one of the declaration controller: it re-checks
		``HR Manager``/``System Manager``, refuses an establishment without a
		password and reads the secret through ``doc.get_password``. A
		configuration that already allows a real deposit — from a future hook,
		an operator mistake, a patched loader — is refused here rather than
		handed to the client, so this package cannot be the path that enables a
		real deposit.
		"""

		config = self._config_loader(self.etablissement)
		if not isinstance(config, DpaeConfig):
			raise DpaeConfigError("the configuration loader must answer a DpaeConfig")
		if config.allow_real_deposit:
			raise DpaeConfigError(
				"the configuration allows a real deposit: this transport deposits the test mode only"
			)
		return config

	def deposit(self, flow) -> DepositResponse:
		"""Authenticate, post ``flow``, and answer the raw HTTP response.

		The order is the contract: prove the mode, re-check the roles, read the
		configuration, authenticate, then deposit. Everything up to and including
		the authentication is provably *before* the deposit request, so its
		failure raises :class:`TransportRefusedBeforeSend`; the deposit itself is
		the only call whose failure leaves the outcome unknown.
		"""

		raw = _payload(flow)

		try:
			frappe.only_for(CONFIG_ROLES)
			config = self.config()
		except Exception as exc:
			raise TransportRefusedBeforeSend(
				f"refused before any deposit request: {type(exc).__name__}"
			) from exc

		client = DpaeClient(config)
		try:
			client.authenticate()
		except Exception as exc:
			# Authentication is its own request: a failure there proves the
			# deposit was never submitted, so the attempt can be re-armed.
			client.clear_token()
			raise TransportRefusedBeforeSend(
				f"authentication failed before any deposit request: {type(exc).__name__}"
			) from exc

		try:
			answer = client.deposit(raw)
		except DpaeHttpError as exc:
			# A non-2xx answer is an answer, not a transport failure: its status,
			# its headers, its raw body and its inflated payload are handed back
			# as they arrived, and the validator — a separate server-side piece —
			# decides what they mean. The headers are what says how to read the
			# body, so dropping them would leave a refusal unreadable. The client
			# refuses to follow a redirection, so a 3xx arrives here too instead
			# of being replayed elsewhere.
			return DepositResponse(
				status_code=exc.status,
				headers=exc.headers,
				body=exc.body,
				payload=exc.payload,
			)
		finally:
			# The token lives for one exchange, in memory, and never outlives it.
			client.clear_token()

		return DepositResponse(
			status_code=answer.status,
			headers=answer.headers,
			body=answer.body,
			# ``answer.payload`` is the document, inflated when the answer was
			# gzip: a validator parses XML, never a compressed stream.
			payload=answer.payload,
		)


class UrssafDepositRegistry:
	"""One URSSAF account per establishment, resolved by the declaration's own.

	A deposit selection may mix establishments, so the installable object is a
	registry rather than one account: the batch asks it for the adapter of each
	declaration's *stored* ``etablissement`` (:func:`~hrms.hr.doctype.dpae.bulk.transport_for`)
	and gets ``None`` when that establishment has no account here. Nothing is
	ever borrowed from another row: an establishment is registered once, its
	adapter answers for that name only, and :meth:`add` refuses a transport
	whose own establishment differs from the name requested.

	It is not a transport itself — no ``deposit``, no ``config`` — so it can
	never be used as a fallback that sends with whichever account is at hand.
	"""

	__slots__ = ("_transports",)

	def __init__(self, transports=()):
		self._transports = {}
		for transport in transports:
			self.add(transport.etablissement, transport=transport)

	def add(self, etablissement, *, transport=None, config_loader=None) -> UrssafDepositTransport:
		"""Register the account of ``etablissement``; each name is registered once.

		The requested name and the account's own establishment must be the same:
		registering an adapter under another name would let the resolver of that
		name answer with a foreign account, which is exactly the cross-account
		deposit the batch must never perform. A mismatch is refused here rather
		than discovered at the socket.
		"""

		name = etablissement.strip() if isinstance(etablissement, str) else ""
		if not name:
			raise DpaeConfigError("an account is registered under an establishment name")
		if transport is None:
			transport = UrssafDepositTransport(name, config_loader=config_loader)
		elif config_loader is not None:
			raise DpaeConfigError("an existing transport already carries its configuration loader")
		elif getattr(transport, "etablissement", None) != name:
			raise DpaeConfigError(
				f"this transport holds {getattr(transport, 'etablissement', None)!r}, "
				f"not {name!r}: an account is registered under its own establishment"
			)
		if transport.etablissement in self._transports:
			raise DpaeConfigError(
				f"the establishment {transport.etablissement} is already registered"
			)
		self._transports[transport.etablissement] = transport
		return transport

	def for_etablissement(self, etablissement):
		"""The account of ``etablissement``, or ``None`` when it has none here."""

		name = etablissement.strip() if isinstance(etablissement, str) else ""
		return self._transports.get(name)

	@property
	def etablissements(self) -> tuple:
		return tuple(self._transports)

	def __len__(self) -> int:
		return len(self._transports)

	def __repr__(self) -> str:
		return f"<UrssafDepositRegistry etablissements={list(self._transports)} mode=test>"


def activate(etablissement, *, config_loader=None) -> UrssafDepositTransport:
	"""Install this transport for ``etablissement``. Server-side code only.

	The registry of :mod:`~hrms.hr.doctype.dpae.bulk` is empty by default and
	stays empty until this function is called: importing this module sends
	nothing, installs nothing and declares nothing. The call is not whitelisted,
	so a browser cannot reach it, and the establishment it names is the caller's
	— never a value from a request.
	"""

	transport = UrssafDepositTransport(etablissement, config_loader=config_loader)
	set_deposit_transport(transport)
	return transport


def activate_registry(establishments, *, config_loader=None) -> UrssafDepositRegistry:
	"""Install one account per establishment. Server-side code only.

	The multi-establishment form of :func:`activate`: ``establishments`` is a
	collection of ``Etablissement`` names and ``config_loader`` is either one
	loader for all of them or a mapping name → loader, which is how a bench
	aims each establishment at its own local server. A string is refused
	rather than read as a collection of characters, and a repeated name is
	refused by the registry itself.

	Like :func:`activate`, the call is not whitelisted, importing the module
	installs nothing, and the names are the caller's — never a value from a
	request.
	"""

	if isinstance(establishments, (str, bytes)) or not establishments:
		raise DpaeConfigError(
			"activate_registry takes a collection of establishment names, not a single one"
		)
	loaders = config_loader if isinstance(config_loader, Mapping) else None
	registry = UrssafDepositRegistry()
	for etablissement in establishments:
		registry.add(
			etablissement,
			config_loader=loaders.get(etablissement) if loaders is not None else config_loader,
		)
	set_deposit_transport(registry)
	return registry


def deactivate() -> None:
	"""Remove the installed transport, putting the process back to its default."""

	clear_deposit_transport()
