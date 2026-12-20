"""Bounded authenticated messages for a privately bootstrapped supervisor channel."""

from hashlib import sha256
from hmac import compare_digest
from hmac import digest as mac
from threading import Event, Lock
from typing import Annotated, BinaryIO, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError

_MAX_BODY = 16 * 1024
_TAG_SIZE = sha256().digest_size
_DOMAIN = b"BuildLens/supervisor-channel/v1/"
Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class ChannelError(ValueError):
    pass


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Start(Message):
    kind: Literal["start"] = "start"
    input_manifest: Digest
    environment: Digest
    recipe: Digest


class Cancel(Message):
    kind: Literal["cancel"] = "cancel"


class ChildStarted(Message):
    kind: Literal["child_started"] = "child_started"
    child: Annotated[int, Field(ge=1, le=2**31 - 1)]


class ChildExited(Message):
    kind: Literal["child_exited"] = "child_exited"
    child: Annotated[int, Field(ge=1, le=2**31 - 1)]
    outcome: Literal["exit", "signal", "deadline", "resource_limit", "cancelled"]
    code: Annotated[int, Field(ge=0, le=255)] | None = None


class Capture(Message):
    kind: Literal["capture"] = "capture"
    stream: Literal["stdout", "stderr"]
    captured_bytes: Annotated[int, Field(ge=0, le=2**31 - 1)]
    content: Digest
    truncated: bool


class Probe(Message):
    kind: Literal["probe"] = "probe"
    target: Digest
    value: Annotated[int, Field(ge=-100, le=100, strict=True)]


class ProbeResult(Message):
    kind: Literal["probe_result"] = "probe_result"
    target: Digest
    status: Annotated[int, Field(ge=100, le=599, strict=True)]
    body: Annotated[str, Field(max_length=4096)]


Payload = Annotated[
    Start | Cancel | ChildStarted | ChildExited | Capture | Probe | ProbeResult,
    Field(discriminator="kind"),
]
Role = Literal["host", "supervisor"]


class Frame(Message):
    nonce: UUID
    job: UUID
    request: Digest
    sequence: Annotated[int, Field(ge=0, le=2**63 - 1)]
    payload: Payload


class SupervisorChannel:
    """One job per channel. Bootstrap and transport ownership belong to the runner."""

    def __init__(self, key: bytes, nonce: UUID, job: UUID, request: str, role: Role) -> None:
        if len(key) != _TAG_SIZE:
            raise ValueError("Supervisor session key must be 256 bits")
        self._key = key
        self._nonce = nonce
        self._job = job
        self._request = request
        self._role = role
        self._peer: Role = "supervisor" if role == "host" else "host"
        self._sent = 0
        self._received = 0
        self._failed = Event()
        self._send_lock = Lock()
        self._receive_lock = Lock()

    def encode(self, payload: Payload) -> bytes:
        with self._send_lock:
            self._ensure_usable()
            self._check_direction(self._role, payload)
            frame = Frame(
                nonce=self._nonce,
                job=self._job,
                request=self._request,
                sequence=self._sent,
                payload=payload,
            )
            serialized: str = frame.model_dump_json()
            body = serialized.encode("utf-8")
            if len(body) > _MAX_BODY:
                raise ChannelError("FRAME_TOO_LARGE")
            self._sent += 1
            packet = self._authenticate(self._role, body) + body
            return len(packet).to_bytes(4, "big") + packet

    def receive(self, stream: BinaryIO) -> Frame:
        with self._receive_lock:
            self._ensure_usable()
            try:
                size = int.from_bytes(_read_exact(stream, 4), "big")
                if not _TAG_SIZE < size <= _TAG_SIZE + _MAX_BODY:
                    raise ChannelError("INVALID_FRAME_LENGTH")
                packet = _read_exact(stream, size)
                tag, body = packet[:_TAG_SIZE], packet[_TAG_SIZE:]
                if not compare_digest(tag, self._authenticate(self._peer, body)):
                    raise ChannelError("FRAME_AUTHENTICATION_FAILED")
                try:
                    frame: Frame = Frame.model_validate_json(body, strict=True)
                except ValidationError:
                    raise ChannelError("INVALID_FRAME_SCHEMA") from None
                if (frame.nonce, frame.job, frame.request) != (
                    self._nonce,
                    self._job,
                    self._request,
                ):
                    raise ChannelError("FRAME_SCOPE_MISMATCH")
                if frame.sequence != self._received:
                    raise ChannelError("FRAME_SEQUENCE_MISMATCH")
                self._check_direction(self._peer, frame.payload)
            except (ChannelError, OSError):
                self._failed.set()
                raise
            self._received += 1
            return frame

    def _authenticate(self, sender: Role, body: bytes) -> bytes:
        return mac(self._key, _DOMAIN + sender.encode("ascii") + b":" + body, "sha256")

    def _ensure_usable(self) -> None:
        if self._failed.is_set():
            raise ChannelError("CHANNEL_QUARANTINED")

    @staticmethod
    def _check_direction(sender: Role, payload: Payload) -> None:
        if (sender == "host") != isinstance(payload, (Start, Cancel, Probe)):
            raise ChannelError("INVALID_FRAME_DIRECTION")


def _read_exact(stream: BinaryIO, size: int) -> bytes:
    result = bytearray()
    while len(result) < size:
        data = stream.read(size - len(result))
        if not data:
            raise ChannelError("TRUNCATED_FRAME")
        result.extend(data)
    return bytes(result)
