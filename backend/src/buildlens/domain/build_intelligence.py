"""Candidate observations remain separate from published project intelligence."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue

Fingerprint = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class CandidateSymbol(Contract):
    name: str = Field(min_length=1, max_length=300)
    kind: str = Field(max_length=80)
    start: int = Field(ge=0)
    end: int = Field(ge=0)


class CandidateImport(Contract):
    module: str = Field(max_length=1024)
    relative: int = Field(default=0, ge=0, le=64)


class CandidateFacts(Contract):
    contract: Fingerprint
    blob: Fingerprint
    path: str = Field(max_length=1024)
    status: Literal["observed", "partial", "unavailable"]
    symbols: tuple[CandidateSymbol, ...] = Field(default=(), max_length=512)
    imports: tuple[CandidateImport, ...] = Field(default=(), max_length=512)
    gaps: tuple[str, ...] = Field(default=(), max_length=32)
    derived: dict[str, JsonValue] = Field(default_factory=dict)
