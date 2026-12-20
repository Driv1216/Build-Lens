"""Registered guest operations. Repository data never selects a host command."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from buildlens.domain.build_verification import ExecutionReceipt, VerificationScope
from buildlens.domain.build_workspace import Checkpoint, _check_path
from buildlens.domain.runtime_exploration import ServiceJob
from buildlens.domain.source import digest


class GuestProbe(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    port: int = Field(ge=1024, le=65535)
    path: str = Field(min_length=1, max_length=1024, pattern=r"^/[^\r\n]*$")
    method: Literal["GET", "POST", "PUT", "DELETE"] = "GET"
    body: str = Field(default="", max_length=4096)


class GuestJob(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    recipe: Literal[
        "python_script", "node_script", "typescript", "python_syntax", "typescript_strict"
    ]
    target: Annotated[str, Field(min_length=1, max_length=1024)]
    stdin: Annotated[str, Field(max_length=16384)] = ""
    seconds: int = Field(default=60, ge=1, le=1800)
    output_bytes: int = Field(default=65536, ge=2, le=4 * 1024**2)
    probes: tuple[GuestProbe, ...] = Field(default=(), max_length=2)
    restart_between_probes: bool = False
    dependencies: Literal["none", "python_locked", "npm_locked"] = "none"
    lock_path: str = Field(default="", max_length=1024)

    @model_validator(mode="after")
    def target_path(self) -> "GuestJob":
        _check_path(self.target)
        if self.dependencies != "none":
            _check_path(self.lock_path)
        elif self.lock_path:
            raise ValueError("A dependency lock requires a registered provisioner")
        if self.restart_between_probes and len(self.probes) != 2:
            raise ValueError("Restart verification requires two bounded probes")
        if self.recipe in {"typescript", "python_syntax", "typescript_strict"} and self.probes:
            raise ValueError("Typechecking cannot expose a service")
        if self.probes and self.output_bytes < 8192:
            raise ValueError("Probe capture allowance must be at least 8192 bytes")
        return self

    @property
    def fingerprint(self) -> str:
        result: str = digest(self.model_dump(mode="json"))
        return result

    def validate_candidate(self, checkpoint: Checkpoint) -> None:
        if self.target not in checkpoint.files:
            raise ValueError("EXECUTION_TARGET_NOT_IN_CANDIDATE")
        if self.dependencies != "none" and self.lock_path not in checkpoint.files:
            raise ValueError("EXECUTION_DEPENDENCY_LOCK_NOT_IN_CANDIDATE")
        endings = {
            "python_script": (".py",),
            "node_script": (".js", ".mjs", ".cjs"),
            "typescript": (".json",),
            "python_syntax": (".py",),
            "typescript_strict": (".ts", ".tsx"),
        }
        if not self.target.endswith(endings[self.recipe]):
            raise ValueError("EXECUTION_TARGET_RECIPE_MISMATCH")


class PendingExecution(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    id: UUID
    scope: VerificationScope
    job: Annotated[GuestJob | ServiceJob, Field(discriminator="recipe")]
    prior_status: Literal["ready", "ready_for_verification"]


class DiagnosticRecord(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    id: UUID
    job: Annotated[GuestJob | ServiceJob, Field(discriminator="recipe")]
    receipt: ExecutionReceipt
    exit_code: int = Field(ge=0, le=255)
    truncated: bool
    stdout_bytes: int = Field(ge=0)
    stderr_bytes: int = Field(ge=0)
