"""Transcript data model shared by the pipeline, the engines and the outputs."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

__all__ = ["Attribution", "CalendarInfo", "RefineInfo", "Segment", "Speaker", "Transcript"]

# How a speaker was told apart from the others (never from the voice):
#   stream      the speaker has a stream of their own (microphone, per-participant track)
#   signal      the speaker was picked out of a shared stream by the platform's activity signal
#   mixed       the speaker was cut out of a mixed lane (a server mix of several people) by the
#               platform's speaking signal
#   overlap     the speaking signal named several people at once on a mixed lane; the speaker is
#               that group, never split by voice
#   unresolved  an activity source the platform never mapped to a participant, or mixed-lane
#               speech the signal names nobody for
Attribution = Literal["stream", "signal", "mixed", "overlap", "unresolved"]


class Segment(BaseModel):
    speaker_id: str
    start_ms: int
    end_ms: int
    text: str
    # Engine name -> cleaned text of this segment from that engine; the key ``Transcript.engine``
    # holds the main chain's text. Kept so the refine pass can be undone or redone without audio.
    hypotheses: dict[str, str] | None = None
    refined: bool = False  # ``text`` was rewritten by the refine pass


class Speaker(BaseModel):
    id: str
    name: str | None = None
    is_self: bool = False
    attribution: Attribution = "unresolved"
    # An overlap speaker (several people named at once on a mixed lane): the participant ids it lists,
    # in order. Empty for everyone else.
    members: list[str] = Field(default_factory=list)


class CalendarInfo(BaseModel):
    """The calendar event the call was matched to. Invitees are who was invited, never speakers:
    a speaker is named only by the platform, never by the calendar."""

    label: str  # the calendar's label in the settings
    event_title: str
    invitees: list[str] = Field(default_factory=list)
    agenda: str = ""


class RefineInfo(BaseModel):
    """What the refine pass did to this transcript (see ``refine``)."""

    # refined: all chunks done; partial: the time cap hit, the done chunks are kept; fallback: nothing
    # was applied (reason says why); reverted: the owner took the refinement back.
    status: Literal["refined", "partial", "fallback", "reverted"]
    provider: str
    model: str
    edits: int = 0  # segments whose text changed
    guarded: int = 0  # segments where the LLM answer was refused and the recognised text kept
    chunks: int = 0
    chunks_done: int = 0
    reason: str | None = None


class Transcript(BaseModel):
    session_id: str
    platform: str
    title: str
    meeting_code: str
    started_at: int  # epoch ms, client clock
    ended_at: int | None = None
    incomplete: bool = False
    language: str | None = None
    engine: str = ""
    model: str = ""
    second_engine: str = ""  # the engine that produced the second hypothesis, if any
    speakers: list[Speaker] = Field(default_factory=list)
    segments: list[Segment] = Field(default_factory=list)
    # Share of speech time (0..1) that belongs to a speaker with a resolved name.
    coverage: float = 0.0
    stats: dict[str, Any] = Field(default_factory=dict)
    # Set when a calendar event matched the call; ``title`` is then the event's title.
    calendar: CalendarInfo | None = None
    # Set when the refine pass ran (or was tried); None when refine is off or never reached the call.
    refine: RefineInfo | None = None
