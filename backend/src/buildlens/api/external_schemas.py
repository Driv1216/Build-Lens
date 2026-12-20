"""Request contracts for Milestone G Stage 35 routes. Unknown fields are rejected."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from buildlens.domain.external import (
    CIInputSpec,
    CILimits,
    CredentialRef,
    OAuthClientConfig,
    PinnedRef,
    Provider,
)

_DIGEST = r"^[0-9a-f]{64}$"


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ConnectionCreate(Body):
    request_id: UUID
    provider: Provider
    origin: str = Field(max_length=300)
    resource: str = Field(max_length=200)
    tenant: str = Field(max_length=200, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/@-]{0,199}$")
    credential_ref: CredentialRef | None = None
    installation_credential_ref: CredentialRef | None = None
    oauth: OAuthClientConfig | None = None
    scopes: list[str] = Field(default_factory=list, max_length=16)


class Revision(Body):
    request_id: UUID
    expected_revision: int = Field(ge=1)


class Authorize(Body):
    expected_revision: int = Field(ge=1)


class CatalogDecisionBody(Body):
    entry: UUID
    entry_digest: str = Field(pattern=_DIGEST)
    decision: Literal["approved", "rejected"]
    note: str | None = Field(default=None, max_length=200)


class CatalogReview(Body):
    request_id: UUID
    expected_revision: int = Field(ge=1)
    decisions: list[CatalogDecisionBody] = Field(min_length=1, max_length=500)


class CIProfileCreate(Body):
    request_id: UUID
    connection: UUID
    repository: str
    workflow_path: str
    workflow_digest: str
    protected_ref: str
    resolved_commit: str
    reusable_workflows: list[PinnedRef] = Field(default_factory=list, max_length=64)
    actions: list[PinnedRef] = Field(default_factory=list, max_length=128)
    runner_class: Literal["github_hosted_isolated", "self_hosted_isolated_ephemeral"]
    job_graph: list[str] = Field(min_length=1, max_length=64)
    effective_identity: str
    token_permissions: dict[str, Literal["none", "read"]]
    allowed_inputs: dict[str, CIInputSpec] = Field(default_factory=dict)
    downstream_events: list[str] = Field(default_factory=list, max_length=32)
    downstream_reviewed: bool
    production_secrets: bool
    cloud_identity: bool
    privileged_followup: bool
    deploy_path: bool
    limits: CILimits
    observed_settings_at: datetime


class CIApprove(Body):
    request_id: UUID
    profile_digest: str = Field(pattern=_DIGEST)
    expected_revision: int = Field(ge=1)


class Approve(Body):
    request_id: UUID
    preview_digest: str = Field(pattern=_DIGEST)
