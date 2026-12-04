"""Protocol v1 event models (see docs/protocol.md).

Events are plain JSON objects with a ``type`` field. Known types are validated; extra
fields are accepted and kept so newer extensions keep working against an older daemon.
Unknown types parse to :class:`UnknownEvent` instead of failing.
"""

from __future__ import annotations

import re
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictFloat,
    StrictInt,
    StrictStr,
    StringConstraints,
    TypeAdapter,
    field_validator,
    model_validator,
)

from pleed import PROTOCOL_VERSION

__all__ = [
    "PROTOCOL_VERSION",
    "SESSION_ID_RE",
    "STREAM_PATTERN",
    "STREAM_RE",
    "Event",
    "ProtocolMismatch",
    "UnknownEvent",
    "parse_event",
]

# <platform>-<YYYYMMDDTHHMMSS>-<4 lowercase base32 chars>; generated in the page.
# ASCII only: the id becomes a directory name.
SESSION_ID_RE = re.compile(r"[a-z][a-z0-9]*-[0-9]{8}T[0-9]{6}-[a-z2-7]{4}")

# Stream names are chosen by the page and become file names. Use ``STREAM_RE.fullmatch``
# (``$`` also matches before a trailing newline in Python). The store adds its own ``~k``
# suffix for rejoined streams; clients never send ``~``.
STREAM_PATTERN = r"^[a-z][a-z0-9_]{0,31}$"
STREAM_RE = re.compile(STREAM_PATTERN)
StreamName = Annotated[StrictStr, StringConstraints(pattern=STREAM_PATTERN)]

# Epoch milliseconds (or a JS number for recorder_start): finite, not negative; bool is not
# a number here.
Millis = Annotated[StrictInt, Field(ge=0)] | Annotated[StrictFloat, Field(ge=0, allow_inf_nan=False)]


class ProtocolMismatch(ValueError):
    """``session_start`` declared a protocol version this daemon does not speak (HTTP 426)."""

    def __init__(self, got: int, expected: int) -> None:
        super().__init__(f"protocol version {got} not supported, expected {expected}")
        self.got = got
        self.expected = expected


class _Base(BaseModel):
    model_config = ConfigDict(extra="allow")


class SessionStart(_Base):
    type: Literal["session_start"]
    protocol: StrictInt
    session: StrictStr
    platform: StrictStr
    meeting_code: StrictStr
    title: StrictStr
    url: StrictStr
    started_at: Millis
    ext_version: StrictStr
    browser: StrictStr
    recording_role: Literal["personal", "guest"] | None = None
    recording_attempt: Annotated[StrictStr, Field(pattern=r"^[a-f0-9]{32}$")] | None = None

    @model_validator(mode="after")
    def _recording_identity(self) -> SessionStart:
        if (self.recording_role is None) != (self.recording_attempt is None):
            raise ValueError("recording_role and recording_attempt must be supplied together")
        return self

    @field_validator("session")
    @classmethod
    def _session_id(cls, value: str) -> str:
        if not SESSION_ID_RE.fullmatch(value):
            raise ValueError("session id must be <platform>-<YYYYMMDDTHHMMSS>-<4 base32 chars>")
        return value


# A lag of the activity signal: finite, 0..10 s.
LagMs = (
    Annotated[StrictInt, Field(ge=0, le=10000)]
    | Annotated[StrictFloat, Field(ge=0, le=10000, allow_inf_nan=False)]
)


class MixedSpec(_Base):
    """How the activity signal behaves on a lane that mixes several people (``stream_added.mixed``).

    ``multi``: the activity sets may hold several people at once (Telemost server VAD).
    ``single``: at most one name at a time (Zoom active-speaker flag). The lags say how late the
    signal turns on / off after the speech does.
    """

    signal: Literal["multi", "single"]
    on_lag_ms: LagMs
    off_lag_ms: LagMs


class StreamAdded(_Base):
    type: Literal["stream_added"]
    t: Millis
    stream: StreamName
    kind: Literal["lane", "participant", "mic"]
    participant: StrictStr | None = None
    recorder_start: Millis
    # Optional, additive: only on a lane that is a mix of several people. Daemons that predate it
    # keep it as an extra field.
    mixed: MixedSpec | None = None

    @model_validator(mode="after")
    def _mixed_only_on_lanes(self) -> StreamAdded:
        if self.mixed is not None and self.kind != "lane":
            raise ValueError("mixed is only for lanes")
        return self


class StreamRemoved(_Base):
    type: Literal["stream_removed"]
    t: Millis
    stream: StreamName


class ActivityChange(_Base):
    stream: StreamName
    sources: list[StrictStr]


class Activity(_Base):
    type: Literal["activity"]
    t: Millis
    changes: list[ActivityChange]


class DirectoryEntry(_Base):
    participant: StrictStr
    name: StrictStr | None = None
    is_self: StrictBool | None = None
    sources: list[StrictStr] | None = None


class Directory(_Base):
    type: Literal["directory"]
    t: Millis
    entries: list[DirectoryEntry]


class Title(_Base):
    type: Literal["title"]
    t: Millis
    title: StrictStr
    # Optional, additive: the meeting code once it is known (a call started from a "new meeting"
    # page has none at session_start). Daemons that predate it keep it as an extra field.
    meeting_code: StrictStr | None = None


class Raw(_Base):
    type: Literal["raw"]
    t: Millis
    kind: StrictStr
    data: Any


class Consent(_Base):
    type: Literal["consent"]
    t: Millis
    mode: StrictStr
    decision: Literal["yes", "no", "timeout"]
    buffered_from: Millis


class SessionEnd(_Base):
    type: Literal["session_end"]
    t: Millis
    reason: Literal["left", "page_closed", "no_media", "user_stop"]


class UnknownEvent(_Base):
    """An event type this daemon does not know; kept verbatim for forward compatibility."""

    type: StrictStr


KnownEvent = Annotated[
    SessionStart | StreamAdded | StreamRemoved | Activity | Directory | Title | Raw | Consent | SessionEnd,
    Field(discriminator="type"),
]
Event = (
    SessionStart
    | StreamAdded
    | StreamRemoved
    | Activity
    | Directory
    | Title
    | Raw
    | Consent
    | SessionEnd
    | UnknownEvent
)

_KNOWN_TYPES = frozenset(
    {
        "session_start",
        "stream_added",
        "stream_removed",
        "activity",
        "directory",
        "title",
        "raw",
        "consent",
        "session_end",
    }
)
_known_adapter: TypeAdapter[Any] = TypeAdapter(KnownEvent)


def parse_event(d: dict[str, Any]) -> Event:
    """Parse one event dict.

    Raises ``ProtocolMismatch`` for a ``session_start`` with another protocol version and
    ``pydantic.ValidationError`` for anything else malformed. Unknown types do not raise.
    """
    event_type = d.get("type") if isinstance(d, dict) else None
    if not isinstance(event_type, str) or event_type not in _KNOWN_TYPES:
        return UnknownEvent.model_validate(d)
    if event_type == "session_start":
        declared = d.get("protocol")
        if type(declared) is int and declared != PROTOCOL_VERSION:
            raise ProtocolMismatch(declared, PROTOCOL_VERSION)
    return _known_adapter.validate_python(d)
