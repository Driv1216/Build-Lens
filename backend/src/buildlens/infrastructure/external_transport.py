"""Guarded HTTPX2 transport: physical-send enforcement for every external request.

Every physical request redeems a single-use ``TransportPermit`` beneath redirects, auth
challenges and retries (MCP SDK transport documentation confirms same-origin 307/308 handling can
bypass a client redirect setting). A second send for the same permit, an unapproved control
request, embedded credentials, unapproved ports, and private, link-local, metadata or loopback
destinations are refused before network I/O. The validated address is pinned for the connection
(TLS still verifies the hostname through SNI), so DNS changes between validation and connection
cannot redirect traffic. Response bytes are bounded (compressed and decoded), JSON nesting and
item counts are bounded, SSE events are counted and the wall-time deadline is enforced before
any parser sees the data.

``httpx2`` is a core transitive dependency (via LangSmith) and is declared directly in the
``integrations`` extra. Loopback fixtures are reachable only through ``loopback_fixture=True``,
which is a separate explicit test hook.
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import socket
import time
import zlib
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Final, NoReturn, Protocol
from urllib.parse import parse_qsl, quote, urlencode

import httpx2

from buildlens.application.external_permits import (
    PermitAuthority,
    PermitRefusedError,
    PhysicalRequest,
)
from buildlens.application.external_ports import TransportFailure, WireResponse
from buildlens.domain.external import (
    EXTERNAL_VERSION,
    ExternalLimits,
    ExternalRequestEnvelope,
    SecretMaterial,
    TransportPermit,
)

USER_AGENT: Final = f"BuildLens/{EXTERNAL_VERSION}"
TRANSPORT_HEADERS: Final[frozenset[str]] = frozenset(
    {"host", "content-length", "user-agent", "accept-encoding"}
)
KEPT_RESPONSE_HEADERS: Final[frozenset[str]] = frozenset(
    {
        "content-type",
        "retry-after",
        "etag",
        "x-ratelimit-remaining",
        "x-ratelimit-reset",
        "x-github-request-id",
        "x-request-id",
        "mcp-protocol-version",
    }
)
_METADATA_ADDRESSES: Final[frozenset[str]] = frozenset(
    {"169.254.169.254", "169.254.170.2", "100.100.100.200", "fd00:ec2::254"}
)
_CGNAT: Final = ipaddress.ip_network("100.64.0.0/10")
_BENCHMARK: Final = ipaddress.ip_network("198.18.0.0/15")


class Resolver(Protocol):
    async def resolve(self, host: str, port: int) -> tuple[str, ...]: ...


class SystemResolver:
    async def resolve(self, host: str, port: int) -> tuple[str, ...]:
        loop = asyncio.get_running_loop()
        try:
            infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except OSError:
            raise TransportFailure("before_send", "DNS_RESOLUTION_FAILED") from None
        addresses = []
        for info in infos:
            address = info[4][0]
            if isinstance(address, str):
                addresses.append(address)
        return tuple(sorted(set(addresses)))


def address_allowed(value: str, *, loopback_fixture: bool = False) -> bool:
    try:
        address = ipaddress.ip_address(value.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    if loopback_fixture and address.is_loopback:
        return True
    return not (
        str(address) in _METADATA_ADDRESSES
        or address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_multicast
        or address.is_reserved
        or address.is_unspecified
        or (
            isinstance(address, ipaddress.IPv4Address)
            and (address in _CGNAT or address in _BENCHMARK)
        )
        or (
            isinstance(address, ipaddress.IPv6Address)
            and (
                address.is_site_local or address.sixtofour is not None or address.teredo is not None
            )
        )
        or not address.is_global
    )


@dataclass(frozen=True, slots=True)
class _Binding:
    permit: TransportPermit
    credential: SecretMaterial | None
    credential_header: str | None
    credential_scheme: str


_BINDING: ContextVar[_Binding | None] = ContextVar("buildlens_external_permit", default=None)


class GuardedTransport(httpx2.AsyncBaseTransport):
    """Mount beneath any httpx2 client (including an SDK's). Without a bound permit, or after
    the bound permit is used once, every request is refused before I/O."""

    def __init__(
        self,
        authority: PermitAuthority,
        *,
        inner: httpx2.AsyncBaseTransport | None = None,
        resolver: Resolver | None = None,
        allowed_ports: tuple[int, ...] = (443,),
        origin_allowed: Callable[[str], bool] | None = None,
        loopback_fixture: bool = False,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._authority = authority
        self._inner = inner or httpx2.AsyncHTTPTransport(retries=0, http2=False)
        self._resolver: Resolver = resolver or SystemResolver()
        self._ports = allowed_ports
        self._origin_allowed = origin_allowed or (lambda origin: True)
        self._loopback = loopback_fixture
        self._clock = clock
        self.physical_sends = 0
        self.refused = 0

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        binding = _BINDING.get()
        if binding is None:
            self.refused += 1
            raise PermitRefusedError("PERMIT_MISSING")
        permit = binding.permit
        url = request.url
        scheme = url.scheme
        host = (url.host or "").lower()
        port = url.port or (443 if scheme == "https" else 80)
        if url.userinfo:
            self._refuse(permit, "EMBEDDED_CREDENTIALS")
        if scheme != "https" and not (self._loopback and scheme == "http"):
            self._refuse(permit, "SCHEME_NOT_HTTPS")
        if port not in self._ports and not self._loopback:
            self._refuse(permit, "PORT_NOT_APPROVED")
        default_port = 443 if scheme == "https" else 80
        origin = f"{scheme}://{host}" + ("" if port == default_port else f":{port}")
        if not self._loopback and not self._origin_allowed(origin):
            self._refuse(permit, "ORIGIN_NOT_APPROVED")
        raw_path = url.raw_path.decode("ascii", "replace")
        path, _, query = raw_path.partition("?")
        try:
            body = await request.aread()
        except Exception:
            self._refuse(permit, "BODY_UNREADABLE")
        names = tuple(
            sorted(
                name
                for name in {key.lower() for key in request.headers}
                if name not in TRANSPORT_HEADERS
                and name != (binding.credential_header or "authorization")
            )
        )
        lowered_headers = {key.lower() for key in request.headers}
        if "authorization" in lowered_headers or (
            binding.credential_header is not None
            and binding.credential_header.lower() in lowered_headers
        ):
            # Credentials are injected here, beneath the check; a caller-supplied one (for
            # example from an SDK auth flow replaying a 401 challenge) is control traffic.
            self._refuse(permit, "CALLER_CREDENTIAL")
        physical = PhysicalRequest(
            method=request.method,
            origin=origin,
            path=path,
            query=tuple(parse_qsl(query, keep_blank_values=True)),
            header_names=names,
            body_digest=hashlib.sha256(body).hexdigest(),
            connection=permit.connection,
            credential_generation=binding.credential.generation
            if binding.credential
            else permit.credential_generation,
        )
        try:
            self._authority.redeem(permit, physical)
        except PermitRefusedError:
            self.refused += 1
            raise
        addresses = await self._resolver.resolve(host, port)
        allowed = [
            item for item in addresses if address_allowed(item, loopback_fixture=self._loopback)
        ]
        if not addresses or len(allowed) != len(addresses):
            self.refused += 1
            raise TransportFailure("before_send", "DESTINATION_NOT_PUBLIC")
        pinned = allowed[0]
        headers = [(key, value) for key, value in request.headers.raw if key.lower() != b"host"]
        headers.append((b"host", host.encode("ascii")))
        if binding.credential is not None:
            header = (binding.credential_header or "authorization").encode("ascii")
            secret = binding.credential.value.get_secret_value()
            value = (
                "Basic " + _basic(secret)
                if binding.credential_scheme == "basic"
                else "Bearer " + secret
            )
            headers.append((header, value.encode("latin-1")))
        remaining = max(0.05, permit.deadline_epoch - self._clock())
        extensions: dict[str, Any] = dict(request.extensions)
        extensions["timeout"] = {
            "connect": min(remaining, 10.0),
            "read": remaining,
            "write": remaining,
            "pool": min(remaining, 5.0),
        }
        if scheme == "https":
            extensions["sni_hostname"] = host
        physical_request = httpx2.Request(
            request.method,
            url.copy_with(host=pinned),
            headers=headers,
            content=body,
            extensions=extensions,
        )
        self.physical_sends += 1
        try:
            response = await self._inner.handle_async_request(physical_request)
        except (
            httpx2.ConnectError,
            httpx2.ConnectTimeout,
            httpx2.PoolTimeout,
            httpx2.UnsupportedProtocol,
            httpx2.ProxyError,
        ):
            raise TransportFailure("before_send", "CONNECT_FAILED") from None
        except (httpx2.WriteError, httpx2.WriteTimeout):
            raise TransportFailure("after_send", "WRITE_INTERRUPTED") from None
        except (
            httpx2.ReadError,
            httpx2.ReadTimeout,
            httpx2.RemoteProtocolError,
            httpx2.LocalProtocolError,
            httpx2.TransportError,
        ):
            raise TransportFailure("after_send", "RESPONSE_INTERRUPTED") from None
        assert isinstance(response, httpx2.Response)
        return response

    def _refuse(self, permit: TransportPermit, code: str) -> NoReturn:
        self.refused += 1
        self._authority.discard(permit)
        raise PermitRefusedError(code)

    async def aclose(self) -> None:
        await self._inner.aclose()


def _basic(secret: str) -> str:
    import base64

    return base64.b64encode(secret.encode("utf-8")).decode("ascii")


class _Limits:
    def __init__(self, limits: ExternalLimits, permit: TransportPermit) -> None:
        self.compressed = limits.compressed_bytes
        self.decoded = min(limits.response_metadata_bytes, permit.max_response_bytes)
        self.depth = limits.json_depth
        self.items = limits.json_items
        self.events = limits.sse_events


def bounded_json(data: bytes, depth: int, items: int) -> Any:
    """Parse JSON after structural pre-checks (nesting depth, container items)."""
    level = 0
    count = 0
    in_string = False
    escaped = False
    for byte in data:
        if in_string:
            if escaped:
                escaped = False
            elif byte == 0x5C:
                escaped = True
            elif byte == 0x22:
                in_string = False
            continue
        if byte == 0x22:
            in_string = True
        elif byte in (0x5B, 0x7B):
            level += 1
            count += 1
            if level > depth:
                raise TransportFailure("after_send", "RESPONSE_JSON_TOO_DEEP")
        elif byte in (0x5D, 0x7D):
            level -= 1
        elif byte == 0x2C:
            count += 1
        if count > items:
            raise TransportFailure("after_send", "RESPONSE_JSON_TOO_MANY_ITEMS")
    try:
        return json.loads(data.decode("utf-8"), parse_constant=_reject_constant)
    except (ValueError, UnicodeDecodeError, RecursionError):
        raise TransportFailure("after_send", "RESPONSE_JSON_MALFORMED") from None


def _reject_constant(value: str) -> None:
    raise ValueError("Non-finite JSON number")


def parse_sse(data: bytes, limits: _Limits) -> tuple[Any, ...]:
    """Bounded Server-Sent Events: only ``data`` fields of ``message`` events are kept."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise TransportFailure("after_send", "RESPONSE_SSE_MALFORMED") from None
    events: list[Any] = []
    buffer: list[str] = []
    event_type = "message"
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n") + [""]:
        if line == "":
            if buffer and event_type == "message":
                if len(events) >= limits.events:
                    raise TransportFailure("after_send", "RESPONSE_SSE_EVENT_LIMIT")
                events.append(bounded_json("\n".join(buffer).encode(), limits.depth, limits.items))
            buffer, event_type = [], "message"
            continue
        if line.startswith(":"):
            continue
        name, _, value = line.partition(":")
        value = value[1:] if value.startswith(" ") else value
        if name == "data":
            buffer.append(value)
        elif name == "event":
            event_type = value
    return tuple(events)


async def _bounded_body(
    response: httpx2.Response, limits: _Limits, deadline: float, clock: Callable[[], float]
) -> bytes:
    declared = response.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > limits.compressed:
        raise TransportFailure("after_send", "RESPONSE_TOO_LARGE")
    if response.is_stream_consumed:
        # A pre-buffered response (in-process transports and test doubles) is still bounded.
        buffered = bytes(response.content)
        if len(buffered) > min(limits.compressed, limits.decoded):
            raise TransportFailure("after_send", "RESPONSE_DECODED_TOO_LARGE")
        return buffered
    encoding = response.headers.get("content-encoding", "identity").strip().lower()
    if encoding not in {"identity", "gzip", "deflate", ""}:
        raise TransportFailure("after_send", "RESPONSE_ENCODING_UNSUPPORTED")
    decoder = (
        zlib.decompressobj(16 + zlib.MAX_WBITS)
        if encoding == "gzip"
        else zlib.decompressobj()
        if encoding == "deflate"
        else None
    )
    compressed = 0
    output = bytearray()
    remaining = deadline - clock()
    if remaining <= 0:
        raise TransportFailure("after_send", "RESPONSE_DEADLINE")
    try:
        async with asyncio.timeout(remaining):
            async for chunk in response.aiter_raw():
                compressed += len(chunk)
                if compressed > limits.compressed:
                    raise TransportFailure("after_send", "RESPONSE_TOO_LARGE")
                if decoder is None:
                    output.extend(chunk)
                else:
                    budget = limits.decoded - len(output) + 1
                    output.extend(decoder.decompress(chunk, budget))
                    if decoder.unconsumed_tail:
                        raise TransportFailure("after_send", "RESPONSE_DECODED_TOO_LARGE")
                if len(output) > limits.decoded:
                    raise TransportFailure("after_send", "RESPONSE_DECODED_TOO_LARGE")
            if decoder is not None:
                output.extend(decoder.flush(limits.decoded - len(output) + 1))
                if len(output) > limits.decoded:
                    raise TransportFailure("after_send", "RESPONSE_DECODED_TOO_LARGE")
    except TimeoutError:
        raise TransportFailure("after_send", "RESPONSE_DEADLINE") from None
    except zlib.error:
        raise TransportFailure("after_send", "RESPONSE_DECODING_FAILED") from None
    except (
        httpx2.ReadError,
        httpx2.ReadTimeout,
        httpx2.RemoteProtocolError,
        httpx2.StreamError,
        httpx2.TransportError,
    ):
        raise TransportFailure("after_send", "RESPONSE_INTERRUPTED") from None
    return bytes(output)


class GuardedSender:
    """Implements ``application.external_ports.GuardedSender`` without any client-level
    redirects, auth flows, retries or environment proxies."""

    def __init__(self, transport: GuardedTransport, clock: Callable[[], float] = time.time):
        self._transport = transport
        self._clock = clock

    @asynccontextmanager
    async def bound(
        self,
        permit: TransportPermit,
        credential: SecretMaterial | None,
        envelope: ExternalRequestEnvelope,
    ) -> AsyncIterator[None]:
        """Bind a permit for an SDK client mounted over the same guarded transport."""
        token = _BINDING.set(
            _Binding(permit, credential, envelope.credential_header, envelope.credential_scheme)
        )
        try:
            yield
        finally:
            _BINDING.reset(token)

    def client(self) -> httpx2.AsyncClient:
        """An httpx2 client for SDK use: every physical send still redeems the bound permit."""
        return httpx2.AsyncClient(
            transport=self._transport, follow_redirects=False, trust_env=False, timeout=30.0
        )

    async def send(
        self,
        envelope: ExternalRequestEnvelope,
        permit: TransportPermit,
        credential: SecretMaterial | None,
        limits: ExternalLimits,
    ) -> WireResponse:
        if permit.envelope_digest != envelope.digest:
            raise PermitRefusedError("PERMIT_ENVELOPE_MISMATCH")
        if credential is not None and envelope.credential_header is None:
            raise PermitRefusedError("PERMIT_CREDENTIAL_SLOT_MISSING")
        query = urlencode(list(envelope.query), quote_via=quote, safe="")
        url = envelope.origin + envelope.path + ("?" + query if query else "")
        headers = [(name, value) for name, value in envelope.headers]
        headers.append(("user-agent", USER_AGENT))
        headers.append(("accept-encoding", "gzip, deflate"))
        body = envelope.wire_body()
        request = httpx2.Request(envelope.method, url, headers=headers, content=body)
        bounds = _Limits(limits, permit)
        token = _BINDING.set(
            _Binding(permit, credential, envelope.credential_header, envelope.credential_scheme)
        )
        response: httpx2.Response | None = None
        try:
            remaining = permit.deadline_epoch - self._clock()
            if remaining <= 0:
                raise TransportFailure("before_send", "PERMIT_DEADLINE")
            response = await self._transport.handle_async_request(request)
            data = await _bounded_body(response, bounds, permit.deadline_epoch, self._clock)
        finally:
            _BINDING.reset(token)
            if response is not None:
                await response.aclose()
        content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        body_value: Any = None
        events: tuple[Any, ...] = ()
        if data:
            if content_type == "application/json" or content_type.endswith("+json"):
                body_value = bounded_json(data, bounds.depth, bounds.items)
            elif content_type == "text/event-stream":
                events = parse_sse(data, bounds)
            else:
                body_value = None
        kept = tuple(
            sorted(
                (key.lower(), value[:256])
                for key, value in response.headers.items()
                if key.lower() in KEPT_RESPONSE_HEADERS
            )
        )
        return WireResponse(
            status=response.status_code,
            content_type=content_type,
            body=body_value,
            events=events,
            headers=kept,
            bytes_read=len(data),
        )

    async def close(self) -> None:
        await self._transport.aclose()
