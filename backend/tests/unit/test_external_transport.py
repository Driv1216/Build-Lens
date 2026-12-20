from __future__ import annotations

import asyncio
import gzip
import json
from uuid import uuid4

import httpx2
import pytest
from pydantic import SecretStr

from buildlens.application.external_permits import PermitAuthority, PermitRefusedError
from buildlens.application.external_ports import TransportFailure
from buildlens.domain.external import (
    DEFAULT_LIMITS,
    CredentialRef,
    ExternalLimits,
    ExternalRequestEnvelope,
    SecretMaterial,
)
from buildlens.infrastructure.external_transport import (
    GuardedSender,
    GuardedTransport,
    address_allowed,
    bounded_json,
    parse_sse,
)


class _FixedResolver:
    def __init__(self, addresses: tuple[str, ...]) -> None:
        self._addresses = addresses
        self.calls = 0

    async def resolve(self, host: str, port: int) -> tuple[str, ...]:
        self.calls += 1
        return self._addresses


class _CountingInner(httpx2.AsyncBaseTransport):
    def __init__(self, handler) -> None:  # type: ignore[no-untyped-def]
        self._handler = handler
        self.calls: list[httpx2.Request] = []

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        self.calls.append(request)
        return self._handler(request)


def _env(
    *,
    method: str = "POST",
    origin: str = "https://api.github.com",
    path: str = "/repos/octo/repo/pulls/1/reviews",
    query: tuple[tuple[str, str], ...] = (),
    headers: tuple[tuple[str, str], ...] = (("accept", "application/json"),),
    body: dict[str, object] | None = None,
    credential_header: str | None = "authorization",
) -> ExternalRequestEnvelope:
    return ExternalRequestEnvelope(
        project=uuid4(),
        connection=uuid4(),
        grant_generation=1,
        provider="github",
        operation="github.create_review",
        effect="remote_mutation",
        kind="mutation",
        method=method,  # type: ignore[arg-type]
        origin=origin,
        path=path,
        query=query,
        headers=headers,
        credential_header=credential_header,
        resource="https://api.github.com/repos/octo/repo",
        body=body,
    )


def _cred(env: ExternalRequestEnvelope) -> SecretMaterial:
    return SecretMaterial(
        ref=CredentialRef(store="test", service="github", account="gh-token"),
        value=SecretStr("super-secret-token-value"),
        generation=env.grant_generation,
    )


def test_address_allowed_blocks_private_metadata_loopback_and_mapped() -> None:
    for blocked in (
        "127.0.0.1",
        "::1",
        "10.0.0.1",
        "172.16.0.5",
        "192.168.1.1",
        "169.254.169.254",
        "169.254.170.2",
        "100.100.100.200",
        "fd00:ec2::254",
        "100.64.0.1",
        "198.18.0.1",
        "::ffff:169.254.169.254",
        "::ffff:10.0.0.1",
        "::ffff:127.0.0.1",
        "0.0.0.0",
        "not-an-ip",
    ):
        assert not address_allowed(blocked), blocked
    assert address_allowed("127.0.0.1", loopback_fixture=True)
    assert address_allowed("93.184.216.34")


def test_single_use_permit_pins_dns_and_refuses_second_send() -> None:
    async def run() -> None:
        authority = PermitAuthority()
        resolver = _FixedResolver(("93.184.216.34",))
        inner = _CountingInner(
            lambda req: httpx2.Response(
                200,
                headers={"content-type": "application/json"},
                content=json.dumps({"id": 42}).encode(),
            )
        )
        transport = GuardedTransport(authority, inner=inner, resolver=resolver)
        sender = GuardedSender(transport)
        env = _env(body={"event": "COMMENT", "body": "ok"})
        permit = authority.mint(
            env,
            attempt=uuid4(),
            credential_generation=1,
            deadline_seconds=30.0,
            max_response_bytes=1024 * 1024,
        )
        resp = await sender.send(env, permit, _cred(env), DEFAULT_LIMITS)
        assert resp.status == 200
        assert resp.body == {"id": 42}
        assert transport.physical_sends == 1
        assert len(inner.calls) == 1
        sent = inner.calls[0]
        assert sent.url.host == "93.184.216.34"
        assert sent.headers["host"] == "api.github.com"
        assert sent.extensions["sni_hostname"] == "api.github.com"
        assert sent.headers["authorization"] == "Bearer super-secret-token-value"
        # Second send with same permit MUST be refused before I/O.
        with pytest.raises(PermitRefusedError):
            await sender.send(env, permit, _cred(env), DEFAULT_LIMITS)
        assert transport.physical_sends == 1
        assert len(inner.calls) == 1

    asyncio.run(run())


def test_sdk_client_unbound_and_redirect_307_308_blocked() -> None:
    async def run() -> None:
        authority = PermitAuthority()
        resolver = _FixedResolver(("93.184.216.34",))
        inner = _CountingInner(
            lambda req: httpx2.Response(
                307,
                headers={"location": "https://api.github.com/other"},
            )
        )
        transport = GuardedTransport(authority, inner=inner, resolver=resolver)
        sender = GuardedSender(transport)
        # Unbound send directly through SDK client must fail before I/O.
        async with sender.client() as client:
            with pytest.raises(PermitRefusedError, match="PERMIT_MISSING"):
                await client.post("https://api.github.com/x")
        assert transport.physical_sends == 0
        # First send returns 307; a second send simulating following the 307 MUST be refused.
        env = _env(body={"event": "COMMENT", "body": "ok"})
        permit = authority.mint(
            env,
            attempt=uuid4(),
            credential_generation=1,
            deadline_seconds=30.0,
            max_response_bytes=1024 * 1024,
        )
        req1 = httpx2.Request(
            env.method, env.origin + env.path, headers=list(env.headers), content=env.wire_body()
        )
        req2 = httpx2.Request(
            env.method,
            "https://api.github.com/other",
            headers=list(env.headers),
            content=env.wire_body(),
        )
        async with sender.bound(permit, _cred(env), env):
            resp1 = await transport.handle_async_request(req1)
            assert resp1.status_code == 307
            with pytest.raises(PermitRefusedError):
                await transport.handle_async_request(req2)
        assert transport.physical_sends == 1
        assert len(inner.calls) == 1
        # Even AsyncClient(follow_redirects=True) cannot bypass permit checks.
        permit2 = authority.mint(
            env,
            attempt=uuid4(),
            credential_generation=1,
            deadline_seconds=30.0,
            max_response_bytes=1024 * 1024,
        )
        async with sender.bound(permit2, _cred(env), env):
            async with httpx2.AsyncClient(
                transport=transport, follow_redirects=True, trust_env=False
            ) as redirect_client:
                with pytest.raises(PermitRefusedError):
                    await redirect_client.post(
                        env.origin + env.path,
                        headers=list(env.headers),
                        content=env.wire_body(),
                    )
        assert transport.physical_sends == 1

    asyncio.run(run())


@pytest.mark.parametrize("bad_header", ["authorization", "x-api-key"])
def test_caller_supplied_credential_header_refused(bad_header: str) -> None:
    async def run() -> None:
        authority = PermitAuthority()
        resolver = _FixedResolver(("93.184.216.34",))
        inner = _CountingInner(lambda req: httpx2.Response(200))
        transport = GuardedTransport(authority, inner=inner, resolver=resolver)
        sender = GuardedSender(transport)
        env = _env(
            headers=(("accept", "application/json"),),
            credential_header=bad_header,
        )
        permit = authority.mint(
            env,
            attempt=uuid4(),
            credential_generation=1,
            deadline_seconds=30.0,
            max_response_bytes=1024 * 1024,
        )
        async with sender.bound(permit, _cred(env), env):
            async with sender.client() as client:
                with pytest.raises(PermitRefusedError, match="CALLER_CREDENTIAL"):
                    await client.post(
                        env.origin + env.path,
                        headers=[("accept", "application/json"), (bad_header, "Bearer forged")],
                        content=env.wire_body(),
                    )
        assert transport.physical_sends == 0

    asyncio.run(run())


def test_dns_rebinding_mixed_public_and_private_refused() -> None:
    async def run() -> None:
        authority = PermitAuthority()
        resolver = _FixedResolver(("93.184.216.34", "169.254.169.254"))
        inner = _CountingInner(lambda req: httpx2.Response(200))
        transport = GuardedTransport(authority, inner=inner, resolver=resolver)
        sender = GuardedSender(transport)
        env = _env()
        permit = authority.mint(
            env,
            attempt=uuid4(),
            credential_generation=1,
            deadline_seconds=30.0,
            max_response_bytes=1024 * 1024,
        )
        with pytest.raises(TransportFailure, match="DESTINATION_NOT_PUBLIC"):
            await sender.send(env, permit, _cred(env), DEFAULT_LIMITS)
        assert transport.physical_sends == 0

    asyncio.run(run())


def test_embedded_credentials_and_unapproved_port_refused() -> None:
    async def run() -> None:
        authority = PermitAuthority()
        resolver = _FixedResolver(("93.184.216.34",))
        inner = _CountingInner(lambda req: httpx2.Response(200))
        transport = GuardedTransport(authority, inner=inner, resolver=resolver)
        sender = GuardedSender(transport)
        env = _env()
        for url, code in (
            (
                "https://user:pass@api.github.com/repos/octo/repo/pulls/1/reviews",
                "EMBEDDED_CREDENTIALS",
            ),
            ("https://api.github.com:8443/repos/octo/repo/pulls/1/reviews", "PORT_NOT_APPROVED"),
            ("http://api.github.com/repos/octo/repo/pulls/1/reviews", "SCHEME_NOT_HTTPS"),
        ):
            permit = authority.mint(
                env,
                attempt=uuid4(),
                credential_generation=1,
                deadline_seconds=30.0,
                max_response_bytes=1024 * 1024,
            )
            async with sender.bound(permit, _cred(env), env):
                async with sender.client() as client:
                    with pytest.raises(PermitRefusedError, match=code):
                        await client.post(url, headers=list(env.headers), content=env.wire_body())
        assert transport.physical_sends == 0

    asyncio.run(run())


def test_bounded_json_depth_items_and_nonfinite() -> None:
    with pytest.raises(TransportFailure, match="RESPONSE_JSON_TOO_DEEP"):
        bounded_json(b"[[[[[]]]]]", depth=3, items=100)
    with pytest.raises(TransportFailure, match="RESPONSE_JSON_TOO_MANY_ITEMS"):
        bounded_json(b"[1,2,3,4,5,6]", depth=5, items=4)
    with pytest.raises(TransportFailure, match="RESPONSE_JSON_MALFORMED"):
        bounded_json(b'{"x": NaN}', depth=5, items=10)
    assert bounded_json(b'{"ok": true, "s": "[[[[[[]]]]]"}', depth=2, items=10) == {
        "ok": True,
        "s": "[[[[[[]]]]]",
    }


def test_gzip_bomb_and_sse_event_limits() -> None:
    class _Stream(httpx2.AsyncByteStream):
        def __init__(self, data: bytes) -> None:
            self._data = data

        async def __aiter__(self):  # type: ignore[no-untyped-def]
            yield self._data

    async def run() -> None:
        authority = PermitAuthority()
        resolver = _FixedResolver(("93.184.216.34",))
        bomb = gzip.compress(b"a" * 100_000)
        inner = _CountingInner(
            lambda req: httpx2.Response(
                200,
                headers={"content-type": "application/json", "content-encoding": "gzip"},
                stream=_Stream(bomb),
            )
        )
        transport = GuardedTransport(authority, inner=inner, resolver=resolver)
        sender = GuardedSender(transport)
        env = _env(method="GET", headers=(("accept", "application/json"),))
        limits = ExternalLimits(response_metadata_bytes=1024, compressed_bytes=64 * 1024)
        permit = authority.mint(
            env,
            attempt=uuid4(),
            credential_generation=1,
            deadline_seconds=30.0,
            max_response_bytes=1024,
        )
        with pytest.raises(TransportFailure, match="RESPONSE_DECODED_TOO_LARGE"):
            await sender.send(env, permit, _cred(env), limits)

        sse = "".join(f'data: {{"i": {i}}}\n\n' for i in range(5)).encode()
        from buildlens.infrastructure.external_transport import _Limits

        with pytest.raises(TransportFailure, match="RESPONSE_SSE_EVENT_LIMIT"):
            parse_sse(sse, _Limits(ExternalLimits(sse_events=3), permit))

    asyncio.run(run())
