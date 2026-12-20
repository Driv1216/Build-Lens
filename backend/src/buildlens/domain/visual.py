"""Frozen visual assertions are independent of a candidate and its execution receipts."""

import builtins
from typing import Literal, Self
from uuid import UUID

from pydantic import Field, model_validator

from buildlens.domain.build_verification import Contract, Digest, VerificationObligation
from buildlens.domain.source import digest

Property = Literal[
    "presence",
    "layout",
    "intersection",
    "containment",
    "painted",
    "occlusion",
    "pointer",
    "keyboard",
    "functional",
    "pixels",
    "width",
    "height",
    "left",
    "top",
]


class Capture(Contract):
    version: Literal["visual-capture.v1"] = "visual-capture.v1"
    width: int = Field(ge=240, le=2048, strict=True)
    height: int = Field(ge=240, le=2048, strict=True)
    dsf: int = Field(ge=1, le=3, strict=True)
    target: str = Field(pattern="^[a-z][a-z0-9_-]{0,39}$")
    state: str = Field(pattern="^[a-z][a-z0-9_-]{0,39}$")
    policy: Literal["native", "reduced", "normalized", "transient"] = "native"
    mask: Literal["sensitive.v1"] = "sensitive.v1"
    interaction: Literal["observe", "pointer_trial", "tab"] = "observe"
    window_ms: int = Field(default=0, ge=0, le=3000)
    event: str | None = Field(default=None, pattern="^[a-z][a-z0-9_-]{0,39}$")

    @model_validator(mode="after")
    def bounds(self) -> Self:
        if (
            self.width * self.height * self.dsf**2 > 3100000
            or max(self.width, self.height) * self.dsf > 4096
            or (self.policy == "transient") != bool(self.window_ms and self.event)
            or (self.policy != "transient" and (self.event or self.window_ms))
        ):
            raise ValueError("Capture extent or transient event")
        return self


class VisualPredicate(Contract):
    version: Literal["visual-measure.v1"] = "visual-measure.v1"
    reference: UUID
    reference_digest: Digest
    scenario: Digest
    requirement: str = Field(default="approved-visual-intent", min_length=1, max_length=160)
    capture: Capture
    property: Property
    expected: int = Field(default=1, ge=-8192, le=3100000, strict=True)
    tolerance: int = Field(default=0, ge=0, le=1000, strict=True)
    region: tuple[int, int, int, int] | None = Field(default=None, exclude_if=lambda v: v is None)
    guards: tuple[Digest, ...] = Field(min_length=1, max_length=8)

    @model_validator(mode="after")
    def exact(self) -> Self:
        if self.capture.policy not in {"native", "reduced"} or len(set(self.guards)) != len(
            self.guards
        ):
            raise ValueError("Verification requires distinct guards and standard evidence")
        if self.region:
            x, y, r, b = self.region
            if (
                self.property != "pixels"
                or not 0 <= x < r <= self.capture.width * self.capture.dsf
                or not 0 <= y < b <= self.capture.height * self.capture.dsf
            ):
                raise ValueError("Invalid physical pixel region")
        if self.property == "pixels" and self.expected != 0:
            raise ValueError("Pixel comparison expects zero changes before tolerance")
        if self.property not in {"width", "height", "left", "top", "pixels"} and (
            self.expected not in (0, 1) or self.tolerance
        ):
            raise ValueError("Boolean predicate requires exact evidence")
        if (
            self.property == "functional"
            or self.property == "keyboard"
            and self.capture.interaction != "tab"
            or self.property == "pointer"
            and self.capture.interaction != "pointer_trial"
        ):
            raise ValueError("Use separate admitted action and outcome checks")
        return self

    @builtins.property
    def identity(self) -> str:
        return "visual-" + digest(self.model_dump(mode="json"))


class Attachment(Contract):
    version: Literal["visual-intent.v1"] = "visual-intent.v1"
    strategy: str = Field(min_length=1, max_length=80)
    mode: Literal["diagnostic", "edit"]
    coverage: Digest
    references: tuple[UUID, ...] = Field(max_length=16)
    obligations: tuple[str, ...] = Field(max_length=16)
    disclosure: Literal["local_only"] = "local_only"

    def compile(self) -> tuple[VerificationObligation, ...]:
        return tuple(
            VerificationObligation(
                id=key,
                origin="plan",
                property_class="behavior",
                property="Approved visual predicate " + key,
                critical=True,
                expected=self.coverage,
            )
            for key in self.obligations
        )
