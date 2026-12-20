from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest
from pydantic import SecretStr

from buildlens.application.external_actions import Actor
from buildlens.application.external_catalog import carry_reviews, screen
from buildlens.application.external_ci import (
    deployment_command_reasons,
    profile_reasons,
    run_reasons,
)
from buildlens.application.external_permits import PermitAuthority
from buildlens.application.external_ports import WireResponse
from buildlens.domain.external import (
    DEFAULT_LIMITS,
    MCP_LEGACY_PROTOCOL,
    MCP_PROTOCOL,
    CatalogEntry,
    CIExecutionProfile,
    CILimits,
    ConnectionRecord,
    CredentialRef,
    ExternalError,
    OAuthClientConfig,
    PinnedRef,
)
from buildlens.infrastructure import external_mcp
from buildlens.infrastructure.external_oauth import OAuthFlows, pkce_pair
from buildlens.infrastructure.external_providers import default_adapters, origin_allowed
from buildlens.infrastructure.external_secrets import TestSecretStore


class _ScriptedSender:
    def __init__(self, responses: list[WireResponse]) -> None:
        self._responses = list(responses)
        self.envelopes: list[tuple[object, object]] = []

    async def send(self, envelope, permit, credential, limits):  # type: ignore[no-untyped-def]
        self.envelopes.append((envelope, permit))
        return self._responses.pop(0)

    async def close(self) -> None:
        return None


def _conn(
    *,
    provider: str = "github",
    protocol: str = "mcp",
    origin: str = "https://api.github.com",
    resource: str = "octo/repo",
    audience: str = "https://api.github.com/mcp",
    oauth: OAuthClientConfig | None = None,
    protocol_version: str | None = MCP_PROTOCOL,
    scopes: tuple[str, ...] = ("repo:read",),
) -> ConnectionRecord:
    return ConnectionRecord(
        id=uuid4(),
        project=uuid4(),
        provider=provider,  # type: ignore[arg-type]
        protocol=protocol,  # type: ignore[arg-type]
        origin=origin,
        resource=resource,
        tenant="octo",
        audience=audience,
        scopes=scopes,
        oauth=oauth,
        credential_ref=CredentialRef(store="test", service="github", account="tok"),
        grant_generation=1,
        protocol_version=protocol_version,
        status="pending_authorization" if oauth else "active",
        created_at=datetime.now(UTC),
    )


def test_all_six_provider_profiles_and_safety_boundaries() -> None:
    adapters = default_adapters()
    assert set(adapters) == {
        "github",
        "github_actions",
        "jira",
        "confluence",
        "grafana_cloud",
        "google_cloud",
    }
    for ro in ("grafana_cloud", "google_cloud"):
        assert all(op.effect == "remote_read" for op in adapters[ro].profile.operations)
    assert origin_allowed("https://api.github.com")
    assert not origin_allowed("https://evil.example")


def test_mcp_2026_07_28_framing_downgrade_refusal_and_server_request_refusal() -> None:
    adapters = default_adapters()
    conn = _conn()
    env = external_mcp.envelope(
        conn,
        adapters["github"].profile,
        "tools/call",
        {"name": "get_me", "arguments": {}},
        operation="github.get_me",
        effect="remote_read",
        kind="read",
    )
    headers = dict(env.headers)
    assert headers["mcp-protocol-version"] == MCP_PROTOCOL
    assert headers["mcp-method"] == "tools/call"
    assert headers["mcp-name"] == "get_me"
    assert isinstance(env.body, dict)
    params = env.body["params"]
    assert isinstance(params, dict)
    meta = params["_meta"]
    assert isinstance(meta, dict)
    assert meta[external_mcp.PROTOCOL_KEY] == MCP_PROTOCOL
    assert meta[external_mcp.CAPABILITIES_KEY] == {}

    legacy = conn.model_copy(update={"protocol_version": MCP_LEGACY_PROTOCOL})
    with pytest.raises(ExternalError, match="MCP_PROTOCOL_DOWNGRADE_REFUSED"):
        external_mcp.envelope(
            legacy,
            adapters["github"].profile,
            "tools/list",
            {},
            operation="github.discover",
            effect="discovery",
            kind="discovery",
        )

    resp = WireResponse(
        status=200,
        content_type="text/event-stream",
        body=None,
        events=(
            {"jsonrpc": "2.0", "id": 99, "method": "sampling/createMessage", "params": {}},
            {"jsonrpc": "2.0", "id": 1, "result": {"content": [{"type": "text", "text": "ok"}]}},
        ),
    )
    value, gaps = external_mcp.result(resp)
    assert value["content"] == [{"type": "text", "text": "ok"}]
    assert "SERVER_REQUEST_REFUSED" in gaps

    with pytest.raises(external_mcp.McpWireError, match="INPUT_REQUIRED_UNSUPPORTED"):
        external_mcp.result(
            WireResponse(
                status=200,
                content_type="application/json",
                body={"jsonrpc": "2.0", "id": 1, "result": {"resultType": "input_required"}},
            )
        )


def test_oauth_pkce_rfc9207_issuer_check_and_single_use_state() -> None:
    async def run() -> None:
        v, c = pkce_pair()
        assert len(v) >= 43 and "=" not in c
        oauth_cfg = OAuthClientConfig(
            client_id="client-1",
            issuer="https://github.com",
            redirect_uri="http://127.0.0.1:8000/api/v1/integrations/oauth/callback",
            issuer_identification=True,
        )
        conn = _conn(
            origin="https://github.com",
            audience="https://github.com/mcp",
            oauth=oauth_cfg,
        )
        meta_responses = [
            WireResponse(
                status=200,
                content_type="application/json",
                body={
                    "resource": conn.audience,
                    "authorization_servers": ["https://github.com"],
                },
            ),
            WireResponse(
                status=200,
                content_type="application/json",
                body={
                    "issuer": "https://github.com",
                    "authorization_endpoint": "https://github.com/login/oauth/authorize",
                    "token_endpoint": "https://github.com/login/oauth/access_token",
                    "code_challenge_methods_supported": ["S256"],
                    "authorization_response_iss_parameter_supported": True,
                },
            ),
            WireResponse(
                status=200,
                content_type="application/json",
                body={"access_token": "tok-123", "token_type": "Bearer", "scope": "repo:read"},
            ),
        ]
        sender = _ScriptedSender(meta_responses)
        flows = OAuthFlows(sender, PermitAuthority(), TestSecretStore(), DEFAULT_LIMITS)
        start = await flows.begin(conn, "session-hash")
        params = parse_qs(urlsplit(start.authorization_url).query)
        assert params["code_challenge_method"] == ["S256"]
        assert params["resource"] == [conn.audience]
        state = params["state"][0]

        with pytest.raises(ExternalError, match="OAUTH_ISSUER_MISMATCH"):
            await flows.complete(state, "auth-code", "https://evil.example", "standard")
        assert len(sender.envelopes) == 2

        with pytest.raises(ExternalError, match="OAUTH_STATE_INVALID_OR_USED"):
            await flows.complete(state, "auth-code", "https://github.com", "standard")

        sender2 = _ScriptedSender(meta_responses)
        flows2 = OAuthFlows(sender2, PermitAuthority(), TestSecretStore(), DEFAULT_LIMITS)
        start2 = await flows2.begin(conn, "session-hash")
        state2 = parse_qs(urlsplit(start2.authorization_url).query)["state"][0]
        grant = await flows2.complete(state2, "auth-code", "https://github.com", "standard")
        assert grant.access_token.get_secret_value() == "tok-123"
        token_env = sender2.envelopes[-1][0]
        assert token_env.body["resource"] == conn.audience  # type: ignore[attr-defined]
        flows2.forget(conn.id)
        with pytest.raises(ExternalError, match="EXTERNAL_OAUTH_REFRESH_DISABLED"):
            await flows2.refresh(conn, SecretStr("rt"))

    asyncio.run(run())


def test_ci_profile_validation_and_drift_detection() -> None:
    conn = _conn(provider="github_actions", protocol="rest", resource="octo/repo")
    sha = "a" * 40
    now = datetime.now(UTC)
    good = CIExecutionProfile(
        id=uuid4(),
        project=conn.project,
        connection=conn.id,
        repository="octo/repo",
        workflow_path=".github/workflows/ci-test.yml",
        workflow_digest="b" * 40,
        protected_ref="refs/tags/ci-v1",
        resolved_commit=sha,
        actions=(PinnedRef(uses="actions/checkout", sha=sha),),
        runner_class="github_hosted_isolated",
        job_graph=("test",),
        effective_identity="github-actions-readonly",
        token_permissions={"contents": "read"},
        downstream_reviewed=True,
        production_secrets=False,
        cloud_identity=False,
        privileged_followup=False,
        deploy_path=False,
        limits=CILimits(max_minutes=5, max_jobs=1, max_cost_cents=100),
        review_status="proposed",
        observed_settings_at=now,
        created_at=now,
    )
    assert profile_reasons(good, conn) == []
    assert (
        run_reasons(good, {"head_sha": sha, "workflow_path": good.workflow_path, "run_attempt": 1})
        == []
    )
    assert run_reasons(
        good, {"head_sha": "c" * 40, "workflow_path": good.workflow_path, "run_attempt": 1}
    )
    assert deployment_command_reasons("/deploy prod")
    assert deployment_command_reasons("atlantis apply")

    bad = good.model_copy(update={"production_secrets": True, "cloud_identity": True})
    assert len(profile_reasons(bad, conn)) >= 2


def test_catalog_quarantine_and_carry_reviews() -> None:
    conn = _conn()
    now = datetime.now(UTC)
    entry = CatalogEntry(
        id=uuid4(),
        project=conn.project,
        connection=conn.id,
        grant_generation=1,
        namespace=conn.namespace,
        protocol="mcp",
        protocol_version=MCP_PROTOCOL,
        kind="tool",
        name="get_me",
        capability_digest="1" * 64,
        schema_digest="2" * 64,
        routing_digest="3" * 64,
        entry_digest="4" * 64,
        normalized={"name": "get_me", "description": "Get current user"},
        review_status="approved",
        observed_at=now,
        expires_at=now + timedelta(minutes=5),
    )
    verified_conn = conn.model_copy(update={"subject": "octocat"})
    same_new = entry.model_copy(
        update={
            "id": uuid4(),
            "namespace": verified_conn.namespace,
            "review_status": "quarantined",
        }
    )
    carried, _diff = carry_reviews((entry,), (same_new,), verified_from=conn.namespace)
    assert carried[0].review_status == "approved"

    changed_new = same_new.model_copy(update={"entry_digest": "5" * 64})
    carried2, _diff2 = carry_reviews((entry,), (changed_new,), verified_from=conn.namespace)
    assert carried2[0].review_status == "quarantined"

    screened_reasons = screen(
        "tool", {"name": "x", "inputSchema": {"$ref": "https://evil.example/s.json"}}, None
    )
    assert screened_reasons
    assert Actor(channel="terminal", session_digest="t").terminal
