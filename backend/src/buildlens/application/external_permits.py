"""Single-use transport permits for governed external sends.

This reuses the reservation discipline of ``application/outbound_gate.py`` (one ticket, one
exact request) through a separate typed external envelope. ``outbound_gate``'s historical
model-request contract is not modified. The guarded transport redeems a permit beneath SDK
redirects, auth challenges and retries; every second physical send is refused before I/O.
"""

from __future__ import annotations

import hashlib
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from threading import Lock
from uuid import UUID, uuid4

from buildlens.domain.external import (
    ExternalError,
    ExternalRequestEnvelope,
    TransportPermit,
)


class PermitRefusedError(Exception):
    """A physical send without a valid unused permit for exactly this request."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class PhysicalRequest:
    """What the guarded transport is about to put on the wire (credential excluded)."""

    method: str
    origin: str
    path: str
    query: tuple[tuple[str, str], ...]
    header_names: tuple[str, ...]
    body_digest: str
    connection: UUID
    credential_generation: int


@dataclass
class _Issued:
    permit: TransportPermit
    used: bool = False


class PermitAuthority:
    """Process-local permit authority. Mutation permits are minted at most once per attempt;
    the durable ``admitted -> dispatching`` compare-and-set fences restarts."""

    def __init__(self, clock: Callable[[], float] = time.time, capacity: int = 4096) -> None:
        self._clock = clock
        self._capacity = capacity
        self._issued: dict[str, _Issued] = {}
        self._attempts: set[UUID] = set()
        self._fenced: dict[UUID, int] = {}
        self._lock = Lock()
        self.minted = 0
        self.redeemed = 0
        self.refused = 0

    def mint(
        self,
        envelope: ExternalRequestEnvelope,
        *,
        attempt: UUID | None,
        credential_generation: int,
        deadline_seconds: float,
        max_response_bytes: int,
    ) -> TransportPermit:
        if envelope.kind == "mutation" and attempt is None:
            raise ExternalError("denial", "EXTERNAL_MUTATION_PERMIT_REQUIRES_ATTEMPT")
        nonce = secrets.token_bytes(32)
        permit = TransportPermit(
            id=uuid4(),
            nonce_digest=hashlib.sha256(nonce).hexdigest(),
            attempt=attempt,
            kind=envelope.kind,
            envelope_digest=envelope.digest,
            method=envelope.method,
            origin=envelope.origin,
            path=envelope.path,
            query=envelope.query,
            header_names=tuple(sorted(name for name, _ in envelope.headers)),
            body_digest=envelope.body_digest,
            resource=envelope.resource,
            connection=envelope.connection,
            credential_generation=credential_generation,
            deadline_epoch=self._clock() + deadline_seconds,
            max_response_bytes=max_response_bytes,
        )
        with self._lock:
            fence = self._fenced.get(envelope.connection)
            if fence is not None and fence >= envelope.grant_generation:
                raise ExternalError("stale_authority", "EXTERNAL_CONNECTION_FENCED")
            if attempt is not None:
                if attempt in self._attempts:
                    raise ExternalError(
                        "delivery_unknown", "EXTERNAL_PERMIT_ALREADY_MINTED", attempt=attempt
                    )
                self._attempts.add(attempt)
            self._prune()
            if len(self._issued) >= self._capacity:
                raise ExternalError("exhausted_budget", "EXTERNAL_PERMIT_CAPACITY")
            self._issued[permit.nonce_digest] = _Issued(permit)
            self.minted += 1
        return permit

    def redeem(self, permit: TransportPermit, physical: PhysicalRequest) -> None:
        with self._lock:
            issued = self._issued.get(permit.nonce_digest)
            code: str | None = None
            if issued is None or issued.permit != permit:
                code = "PERMIT_UNKNOWN"
            elif issued.used:
                code = "PERMIT_ALREADY_USED"
            elif self._clock() > permit.deadline_epoch:
                code = "PERMIT_EXPIRED"
            elif (fence := self._fenced.get(permit.connection)) is not None and (
                fence >= permit.credential_generation
            ):
                code = "PERMIT_CONNECTION_FENCED"
            elif physical.method != permit.method:
                code = "PERMIT_METHOD_MISMATCH"
            elif physical.origin != permit.origin:
                code = "PERMIT_ORIGIN_MISMATCH"
            elif physical.path != permit.path:
                code = "PERMIT_PATH_MISMATCH"
            elif physical.query != permit.query:
                code = "PERMIT_QUERY_MISMATCH"
            elif physical.header_names != permit.header_names:
                code = "PERMIT_HEADER_MISMATCH"
            elif physical.body_digest != permit.body_digest:
                code = "PERMIT_BODY_MISMATCH"
            elif physical.connection != permit.connection:
                code = "PERMIT_CONNECTION_MISMATCH"
            elif physical.credential_generation != permit.credential_generation:
                code = "PERMIT_GENERATION_MISMATCH"
            if code is not None:
                self.refused += 1
                # A refused redemption of a real permit still consumes it: the request it
                # authorized can never be sent later through some other path.
                if issued is not None:
                    issued.used = True
                raise PermitRefusedError(code)
            assert issued is not None
            issued.used = True
            self.redeemed += 1

    def discard(self, permit: TransportPermit) -> None:
        with self._lock:
            issued = self._issued.get(permit.nonce_digest)
            if issued is not None:
                issued.used = True

    def fence(self, connection: UUID, generation: int) -> None:
        """Revocation or scope change: refuse every permit at or below ``generation``."""
        with self._lock:
            self._fenced[connection] = max(generation, self._fenced.get(connection, 0))

    def fenced(self, connection: UUID, generation: int) -> bool:
        with self._lock:
            fence = self._fenced.get(connection)
            return fence is not None and fence >= generation

    def _prune(self) -> None:
        now = self._clock()
        self._issued = {
            key: value
            for key, value in self._issued.items()
            if not value.used and value.permit.deadline_epoch >= now
        }
