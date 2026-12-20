"""Bounded, project-scoped local operator sessions. Restart revokes every session."""

from dataclasses import dataclass
from hashlib import sha256
from hmac import compare_digest
from secrets import token_urlsafe
from threading import Lock
from time import monotonic
from uuid import UUID

from buildlens.application.tools import ToolError


@dataclass(frozen=True)
class Session:
    project: UUID
    csrf: str
    expires: float


class BuildSessions:
    def __init__(
        self, *, capacity: int = 64, pairing_seconds: int = 120, session_seconds: int = 3600
    ) -> None:
        self._capacity = capacity
        self._pairing_seconds = pairing_seconds
        self._session_seconds = session_seconds
        self._pending: dict[str, tuple[UUID, float]] = {}
        self._sessions: dict[str, Session] = {}
        self._lock = Lock()

    def issue(self, project: UUID) -> str:
        with self._lock:
            self._prune()
            if len(self._pending) + len(self._sessions) >= self._capacity:
                raise ToolError("BUILD_SESSION_CAPACITY", "busy")
            code = token_urlsafe(32)
            self._pending[self._digest(code)] = (project, monotonic() + self._pairing_seconds)
            return code

    def activate(self, code: str) -> tuple[str, Session]:
        with self._lock:
            self._prune()
            pending = self._pending.pop(self._digest(code), None)
            if pending is None:
                raise ToolError("BUILD_PAIRING_EXPIRED_OR_USED", "denied")
            token = token_urlsafe(32)
            session = Session(pending[0], token_urlsafe(32), monotonic() + self._session_seconds)
            self._sessions[self._digest(token)] = session
            return token, session

    def authorize(
        self,
        token: str,
        *,
        project: UUID | None = None,
        csrf: str | None = None,
        mutation: bool = False,
    ) -> Session:
        with self._lock:
            self._prune()
            session = self._sessions.get(self._digest(token))
            if session is None or (project is not None and session.project != project):
                raise ToolError("BUILD_OPERATOR_SESSION_REQUIRED", "denied")
            if mutation and not compare_digest(session.csrf.encode(), (csrf or "").encode()):
                raise ToolError("BUILD_CSRF_REQUIRED", "denied")
            return session

    def revoke(self, token: str, csrf: str) -> None:
        self.authorize(token, csrf=csrf, mutation=True)
        with self._lock:
            self._sessions.pop(self._digest(token), None)

    @staticmethod
    def _digest(value: str) -> str:
        return sha256(value.encode()).hexdigest()

    def _prune(self) -> None:
        now = monotonic()
        self._pending = {key: value for key, value in self._pending.items() if value[1] > now}
        self._sessions = {
            key: value for key, value in self._sessions.items() if value.expires > now
        }
