"""Stream audio: decode once to a 16 kHz mono PCM cache, then cut by wall-clock time.

MediaRecorder output has no cues and its 2 s chunks are not decodable on their own, so a
range cannot be decoded by seeking. Each stream is decoded once, frame by frame, into
``streams/<stream>.pcm16`` (int16, little endian); ``cut`` reads just the requested range
from that file, so memory stays flat however long the call was. (A memory map would count
every page it ever touched as resident memory, which is the whole file after one sweep.)

Clocks: the browser stamps each chunk with the client time at ``dataavailable``. Audio time
and wall time drift apart over a long call (the audio clock and the system clock tick at
slightly different rates), so ``wall``/``tau`` convert with a drift factor fitted to the
chunk timestamps against the audio time at each chunk's end. That audio time is read from the
WebM packets, not assumed: a chunk holds whole Opus frames, so a 2 s timeslice gives 2040 ms of
audio with Chrome's 60 ms frames (34 frames), and counting 2000 ms per chunk would fit a bogus
2 % drift. The wall clock can also step: the laptop sleeps (audio stops, the clock does not) or
NTP sets the clock. A step splits the mapping into segments, each with its own offset and the
one drift factor.
"""

from __future__ import annotations

import contextlib
import json
import logging
import math
import os
import statistics
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np

from pleed import _fs

__all__ = [
    "CHUNK_MS",
    "SR",
    "DecodeError",
    "StreamAudio",
    "decode_to_pcm16",
    "load_chunks",
    "open_stream",
]

log = logging.getLogger("pleed.decode")

SR = 16_000
CHUNK_MS = 2000
MIN_CHUNKS_FOR_DRIFT = 10
DRIFT_RANGE = (0.97, 1.03)  # a fitted factor outside this is a broken clock, not drift
STEP_MS = 1000  # the wall clock moved this much against the audio between two chunks: a step
STEP_CONFIRM_CHUNKS = 3  # a step must hold over the next chunks (at least 2), else it is one late stamp
OUTLIER_MS = 500  # a chunk this far off the first fit is left out of the second
DEFAULT_PACKET_SAMPLES = SR // 50  # 20 ms: an Opus packet whose duration is unknown
MAX_SKIPPED_S = 3.0  # silence for one undecodable packet is capped: its duration may be garbage
_SUFFIX = ".pcm16"
_META_SUFFIX = ".meta"  # sidecar of the cache: {"v": 2, "warning": str | null, "source": {size, mtime_ns}}
_META_VERSION = 2


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def load_chunks(path: Path) -> list[dict[str, Any]]:
    """Read ``<stream>.chunks.jsonl`` (``{seq, t, offset, len}`` per line), ordered by seq."""
    out: list[dict[str, Any]] = []
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if isinstance(rec, dict) and isinstance(rec.get("seq"), int) and _is_number(rec.get("t")):
                out.append(rec)
    out.sort(key=lambda r: r["seq"])
    return out


class DecodeError(Exception):
    """A stream could not be decoded at all (nothing usable came out of it)."""

    def __init__(self, stream: str, reason: str) -> None:
        super().__init__(f"cannot decode stream {stream}: {reason}")
        self.stream = stream
        self.reason = reason


def _reason(exc: Exception) -> str:
    """Short text of a PyAV error without the file path it carries."""
    return getattr(exc, "strerror", None) or type(exc).__name__


def _skipped_samples(packet: Any) -> int:
    """16 kHz samples of silence that stand in for a packet that could not be decoded."""
    try:
        seconds = float(packet.duration * packet.time_base)
    except (TypeError, ValueError):
        seconds = 0.0
    if not seconds > 0:
        return DEFAULT_PACKET_SAMPLES
    return round(min(seconds, MAX_SKIPPED_S) * SR)


def _packet_start_ms(packet: Any) -> float:
    try:
        return float(packet.pts * packet.time_base) * 1000.0
    except (TypeError, ValueError):
        return 0.0


def _has_duration(packet: Any) -> bool:
    try:
        return float(packet.duration * packet.time_base) > 0
    except (TypeError, ValueError):
        return False


def _chunk_audio_ends(webm: Path, chunks: Sequence[dict[str, Any]]) -> list[float | None]:
    """Audio ms at the end of each chunk, read from the WebM packets (a demux pass, no decode).

    A chunk's end is the end of the last packet whose bytes end within ``offset + len`` of that
    chunk. Audio time is counted on the PCM cache's axis: the durations of the packets so far
    (an undecodable packet becomes silence of its duration), less the Opus pre-skip where the
    muxer marks it as a negative first pts (the decoder drops those samples). A positive first
    pts is no gap in the PCM, so it does not count. That follows the packets' own end
    pts while the pts run without gaps; where Chrome's pts jump (it drops audio and its capture
    clock runs on) the PCM has no gap, and the jump shows up between audio and wall time, where
    the fit treats it like any other clock difference: a step from ``STEP_MS`` on, else drift.

    ``None`` for a chunk that cannot be placed: no ``offset``/``len``, no packet ends inside its
    bytes, its bytes are not all in the file, or the file is missing, unreadable or breaks inside
    or before it (the decode stops there too, and the chunk's later packets are unknown). All
    ``None`` (the caller falls back to the timeslice) when the packets' byte positions or
    durations are unknown: counting a guessed 20 ms for a 60 ms frame would be far worse.
    """
    out: list[float | None] = [None] * len(chunks)
    try:
        size = webm.stat().st_size
    except OSError:
        return out
    spans = sorted(  # by byte end, then start: the order the packets close them in
        (c["offset"] + c["len"], c["offset"], i)
        for i, c in enumerate(chunks)
        if type(c.get("offset")) is int
        and type(c.get("len")) is int
        and c["len"] > 0
        and c["offset"] + c["len"] <= size
    )
    if not spans:
        return out
    import av  # heavy: keep out of import time

    j = 0
    last_end = 0  # byte end of the last packet so far (0: none yet)
    last_ms = 0.0  # audio ms at that packet's end

    def close_until(byte_end: float) -> None:
        """Place every chunk that ends before ``byte_end`` at the last packet seen so far."""
        nonlocal j
        while j < len(spans) and spans[j][0] < byte_end:
            end, start, i = spans[j]
            if start < last_end <= end:
                out[i] = last_ms
            j += 1

    try:
        with av.open(str(webm)) as container:
            audio = next((s for s in container.streams if s.type == "audio"), None)
            if audio is None:
                return out
            samples = 0
            skip_ms: float | None = None
            for packet in container.demux(audio):
                if packet.size == 0:  # the demuxer's flush packet
                    continue
                if packet.pos is None or packet.pos < 0:
                    log.warning("%s: no packet byte positions, clock fitted at 2 s per chunk", webm.stem)
                    return [None] * len(chunks)
                if not _has_duration(packet):
                    log.warning("%s: packets without a duration, clock fitted at 2 s per chunk", webm.stem)
                    return [None] * len(chunks)
                # ``pos`` is where the block's body starts; the frame follows the block header (4
                # bytes in a SimpleBlock) and ends the block, so ``pos + size`` falls short of the
                # block's last byte by at most that header: a bound, exact enough at a recorder's
                # cuts, which never fall inside a block.
                end = packet.pos + packet.size
                if skip_ms is None:
                    skip_ms = min(_packet_start_ms(packet), 0.0)
                close_until(end)
                samples += _skipped_samples(packet)  # decoded or not, a packet fills its duration
                last_end, last_ms = end, skip_ms + samples * 1000.0 / SR
    except av.error.FFmpegError:
        return out  # chunks closed before the break keep their place, like the decoded audio
    close_until(math.inf)
    return out


def decode_to_pcm16(webm: Path, out: Path) -> int:
    """Decode ``webm`` to 16 kHz mono int16 in ``out`` (temp file, then rename). Returns samples.

    Frames are written as they are decoded. A packet that cannot be decoded is replaced by
    silence of its length, so later audio keeps its place on the clock. A stream that breaks
    half way keeps the audio decoded before the break; the first error is logged and kept in
    the sidecar ``<out>.meta`` (``warning``, null for a clean decode) so a later run that reuses
    the cache still knows the stream was damaged. The sidecar also records the size and mtime of
    ``webm`` as they were before decoding started: the cache is fresh only while they are equal.
    Nothing usable at all raises :class:`DecodeError` and leaves neither cache nor sidecar behind
    (an older cache is removed too), so a later run tries again.
    """
    import av  # heavy: keep out of import time

    name = Path(webm).stem
    tmp = out.with_name(f"{out.name}.{os.getpid()}.tmp")
    meta = _meta_path(out)
    meta_tmp = out.with_name(f"{meta.name}.{os.getpid()}.tmp")
    meta.unlink(missing_ok=True)  # never pair a new cache with the warning of an older one
    st = Path(webm).stat()  # before reading: a write during the decode makes the cache stale
    try:
        with open(tmp, "wb") as fh:
            try:
                with av.open(str(webm)) as container:
                    audio = next((s for s in container.streams if s.type == "audio"), None)
                    if audio is None:
                        raise DecodeError(name, "no audio stream")
                    resampler = av.AudioResampler(format="s16", layout="mono", rate=SR)
                    samples, real, error = _drain(container, audio, resampler, fh)
            except av.error.FFmpegError as exc:
                raise DecodeError(name, _reason(exc)) from exc
        if real == 0:
            raise DecodeError(name, error or "no audio decoded")
        if error:
            log.warning("%s damaged, kept %.1f s of audio: %s", name, samples / SR, error)
        source = {"size": st.st_size, "mtime_ns": st.st_mtime_ns}
        meta_tmp.write_text(
            json.dumps({"v": _META_VERSION, "warning": error, "source": source}), encoding="utf-8"
        )
        _fs.replace(tmp, out)
        _fs.replace(meta_tmp, meta)  # last: a cache without its sidecar is stale, never wrongly fresh
    except DecodeError:
        out.unlink(missing_ok=True)  # the old cache belongs to content that is gone
        raise
    finally:
        tmp.unlink(missing_ok=True)
        meta_tmp.unlink(missing_ok=True)
    return samples


def _meta_path(cache: Path) -> Path:
    return cache.with_name(cache.name + _META_SUFFIX)


def _read_sidecar(cache: Path) -> dict[str, Any] | None:
    """The cache's sidecar of the current version; None when missing, unreadable or older."""
    try:
        meta = json.loads(_meta_path(cache).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if (
        not isinstance(meta, dict)
        or meta.get("v") != _META_VERSION
        or not isinstance(meta.get("source"), dict)
    ):
        return None
    return meta


def _is_fresh(cache: Path, webm_stat: os.stat_result) -> bool:
    """The cache was decoded from exactly this file: same size and mtime (equality, not order:
    timestamps may be coarse or copied)."""
    meta = _read_sidecar(cache)
    return (
        meta is not None
        and cache.exists()
        and meta["source"] == {"size": webm_stat.st_size, "mtime_ns": webm_stat.st_mtime_ns}
    )


def _read_warning(cache: Path) -> str | None:
    """Warning stored next to a cache; none when the sidecar is missing or unreadable."""
    meta = _read_sidecar(cache)
    warning = meta.get("warning") if meta else None
    return warning if isinstance(warning, str) and warning else None


def _drain(container: Any, audio: Any, resampler: Any, fh: Any) -> tuple[int, int, str | None]:
    """Write the decoded audio to ``fh``: (samples written, of which decoded, first error)."""
    import av

    samples = real = 0
    error: str | None = None

    def write(frames: list[Any]) -> int:
        n = 0
        for f in frames:
            arr = f.to_ndarray()
            fh.write(arr.tobytes())
            n += arr.shape[-1]
        return n

    try:
        for packet in container.demux(audio):
            try:
                frames = packet.decode()
            except av.error.FFmpegError as exc:
                error = error or _reason(exc)
                gap = _skipped_samples(packet)  # the decoder resyncs on the next packet
                fh.write(bytes(2 * gap))
                samples += gap
                continue
            for frame in frames:
                n = write(resampler.resample(frame))
                samples += n
                real += n
    except av.error.FFmpegError as exc:
        error = error or _reason(exc)
    with contextlib.suppress(av.error.FFmpegError):
        n = write(resampler.resample(None))
        samples += n
        real += n
    return samples, real, error


def _steps(offset: np.ndarray) -> list[int]:
    """Indices of chunks where the wall clock stepped: the chunk's offset (stamp minus audio
    time) jumps by ``STEP_MS`` from the one before and the next chunks stay there. One late
    stamp, or a short last chunk, jumps alone and is not a step."""
    cuts: list[int] = []
    for i in range(1, len(offset)):
        if abs(offset[i] - offset[i - 1]) <= STEP_MS:
            continue
        after = offset[i : i + STEP_CONFIRM_CHUNKS]
        before = offset[max(cuts[-1] if cuts else 0, i - STEP_CONFIRM_CHUNKS) : i]
        if len(after) >= 2 and abs(statistics.median(after) - statistics.median(before)) > STEP_MS:
            cuts.append(i)
    return cuts


def _pooled_slope(x: np.ndarray, y: np.ndarray, segments: list[tuple[int, int]]) -> float | None:
    """One slope for all segments, each with its own intercept; fitted twice, the second time
    without chunks far off the first fit. None with too few chunks."""
    keep = np.ones(len(x), bool)
    slope = None
    for _ in range(2):
        num = den = 0.0
        used = 0
        for a, b in segments:
            xs, ys = x[a:b][keep[a:b]], y[a:b][keep[a:b]]
            if len(xs) < 2:
                continue
            dx = xs - xs.mean()
            num += float((dx * (ys - ys.mean())).sum())
            den += float((dx * dx).sum())
            used += len(xs)
        if used < MIN_CHUNKS_FOR_DRIFT or den == 0:
            return slope
        slope = num / den
        for a, b in segments:
            r = y[a:b] - slope * x[a:b]
            keep[a:b] = np.abs(r - np.median(r)) <= OUTLIER_MS
    return slope


def _robust_mean(values: np.ndarray) -> float:
    """Mean of the values near their median (a late stamp or a short last chunk left out)."""
    if len(values) == 0:
        return 0.0
    near = values[np.abs(values - np.median(values)) <= OUTLIER_MS]
    return float(near.mean()) if len(near) else float(np.median(values))


class StreamAudio:
    """One recorded stream: audio at 16 kHz plus the wall-clock <-> audio-time mapping.

    ``start_ms`` is the wall time (client epoch ms) of audio t=0: the stream's
    ``recorder_start``. Without it the first chunk's timestamp minus one chunk is used.
    Decoding is lazy (first ``cut`` or length query).
    """

    def __init__(
        self, path: Path, chunks: Sequence[dict[str, Any]], *, start_ms: float | None = None
    ) -> None:
        self.path = Path(path)
        self.chunks = list(chunks)
        ends = self._audio_ends()
        if start_ms is None:
            if not self.chunks:
                raise ValueError(f"{self.path.name}: no start time (recorder_start) and no chunks")
            first = next(i for i, x in enumerate(ends) if x is not None)
            start_ms = self.chunks[first]["t"] - ends[first]
        self.start = float(start_ms)
        self.k, self._breaks, self._offsets = self._fit(ends)
        self._n: int | None = None
        self._warning: str | None = None

    # -- clock -----------------------------------------------------------------------------
    #
    # Segment j covers audio from ``_breaks[j - 1]`` (ms; segment 0 from the start) and maps it as
    # ``wall = start + _offsets[j] + audio_ms * k``. Segment 0 is anchored at ``start`` (offset 0).

    def _audio_ends(self) -> list[float | None]:
        """Audio ms at the end of each chunk, from the packets. Without any (no file yet, no byte
        offsets in the chunk log, positions unknown) every chunk is taken to hold ``CHUNK_MS`` of
        audio, the recorder's timeslice: right for 20 ms frames, 2 % short for 60 ms ones."""
        ends = _chunk_audio_ends(self.path, self.chunks)
        if any(x is not None for x in ends):
            return ends
        return [float((c["seq"] + 1) * CHUNK_MS) for c in self.chunks]

    def _fit(self, ends: Sequence[float | None]) -> tuple[float, list[float], list[float]]:
        """(drift factor, segment breaks in audio ms, segment offsets in ms) from the chunk log;
        ``ends``: audio ms at each chunk's end (a chunk without one is left out)."""
        placed = [(x, c["t"]) for x, c in zip(ends, self.chunks, strict=True) if x is not None]
        if not placed:
            return 1.0, [], [0.0]
        x = np.array([p[0] for p in placed], float)  # audio ms at chunk end
        y = np.array([p[1] - self.start for p in placed], float)
        cuts = _steps(y - x)
        segments = [(a, b) for a, b in zip([0, *cuts], [*cuts, len(x)], strict=True)]
        k = _pooled_slope(x, y, segments)
        if k is None or not DRIFT_RANGE[0] < k < DRIFT_RANGE[1]:
            k = 1.0
        # A later segment's offset keeps the latency of the stamps that segment 0 shows against
        # its anchor out of it: both segments then place audio the same way.
        bias0 = _robust_mean(y[: segments[0][1]] - k * x[: segments[0][1]])
        offsets = [0.0] + [_robust_mean(y[a:b] - k * x[a:b]) - bias0 for a, b in segments[1:]]
        breaks = [float(x[a - 1]) for a, _ in segments[1:]]  # the step fell after this chunk's end
        return k, breaks, offsets

    def _segment_of_audio(self, audio_ms: float) -> int:
        return sum(1 for b in self._breaks if audio_ms >= b)

    def _segment_start_wall(self, j: int) -> float:
        """Wall ms where segment ``j`` starts (minus infinity for segment 0)."""
        if j == 0:
            return -math.inf
        return self.start + self._offsets[j] + self._breaks[j - 1] * self.k

    def _segment_end_wall(self, j: int) -> float:
        """Wall ms where segment ``j``'s audio ends on its own line (infinity for the last)."""
        if j == len(self._breaks):
            return math.inf
        return self.start + self._offsets[j] + self._breaks[j] * self.k

    def _segment_of_wall(self, wall_ms: float) -> int:
        """The last segment that starts at or before ``wall_ms``: after a step back the clock
        shows times it showed before, and they belong to the later audio."""
        return max(j for j in range(len(self._offsets)) if self._segment_start_wall(j) <= wall_ms)

    def _audio_ms(self, j: int, wall_ms: float) -> float:
        """Audio ms at ``wall_ms`` on segment ``j``'s line, held at its end: a time inside a
        sleep has no audio and maps to where the audio resumes."""
        ms = (wall_ms - self.start - self._offsets[j]) / self.k
        return min(ms, self._breaks[j]) if j < len(self._breaks) else ms

    def wall(self, tau_s: float) -> float:
        """Wall-clock ms of audio time ``tau_s`` seconds."""
        ms = tau_s * 1000.0
        return self.start + self._offsets[self._segment_of_audio(ms)] + ms * self.k

    def tau(self, wall_ms: float) -> float:
        """Audio time in seconds at wall-clock ``wall_ms`` (never decreasing as ``wall_ms`` grows)."""
        return self._audio_ms(self._segment_of_wall(wall_ms), wall_ms) / 1000.0

    # -- audio -----------------------------------------------------------------------------

    @property
    def pcm_path(self) -> Path:
        return self.path.with_suffix(_SUFFIX)

    def _ensure(self) -> int:
        """Decode if there is no fresh cache; return the number of cached samples.

        A stream without a file, or with an empty one (it was added but no chunk ever
        arrived) has no audio: 0 samples, nothing is written. Raises :class:`DecodeError`
        when the file has data but none of it decodes (nothing is cached then either).
        """
        if self._n is None:
            cache = self.pcm_path
            for stale in cache.parent.glob(f"{cache.name}.*.tmp"):
                stale.unlink(missing_ok=True)  # left by a decode that was killed
            try:
                webm_stat = self.path.stat()
            except FileNotFoundError:
                self._n = 0
                return 0
            if webm_stat.st_size == 0:
                self._n = 0
                return 0
            if not _is_fresh(cache, webm_stat):
                decode_to_pcm16(self.path, cache)
            self._warning = _read_warning(cache)
            self._n = cache.stat().st_size // 2
        return self._n

    @property
    def decode_warning(self) -> str | None:
        """First error of a partial decode (the audio is kept up to and around it), else None."""
        self._ensure()
        return self._warning

    def __len__(self) -> int:
        return self._ensure()

    @property
    def duration_s(self) -> float:
        return len(self) / SR

    @property
    def end_wall(self) -> float:
        """Wall-clock ms at the end of the decoded audio."""
        return self.wall(self.duration_s)

    def index(self, wall_ms: float) -> int:
        """Index of the sample at wall-clock ``wall_ms`` (negative before the stream started)."""
        return math.floor(self.tau(wall_ms) * SR)

    def cut(self, w0_ms: float, w1_ms: float) -> np.ndarray:
        """Audio between two wall-clock times as float32 in [-1, 1].

        The result always covers exactly ``[w0, w1)`` at 16 kHz: sample 0 is the sample at
        ``w0`` even when that is before the stream started, and anything before the start or
        after the end of the audio, or inside a sleep, is zeros. (Empty only when ``w1 <= w0``.)
        """
        parts: list[np.ndarray] = []
        cur = w0_ms
        while cur < w1_ms:
            j = self._segment_of_wall(cur)
            later = [self._segment_start_wall(i) for i in range(j + 1, len(self._offsets))]
            nxt = min(later, default=math.inf)  # where a later segment takes over
            hi = min(w1_ms, self._segment_end_wall(j), nxt)
            if hi > cur:
                a = math.floor(self._audio_ms(j, cur) / 1000.0 * SR)
                parts.append(self.samples(a, math.floor(self._audio_ms(j, hi) / 1000.0 * SR)))
                cur = hi
            gap_end = min(w1_ms, nxt)
            if gap_end > cur:  # the clock ran on while no audio was recorded
                parts.append(np.zeros(round((gap_end - cur) / 1000.0 * SR), np.float32))
                cur = gap_end
        return np.concatenate(parts) if parts else np.zeros(0, np.float32)

    def samples(self, a: int, b: int) -> np.ndarray:
        """Samples ``[a, b)`` by index, zero-padded outside the audio (``cut`` without the clock)."""
        n = self._ensure()
        out = np.zeros(max(0, b - a), np.float32)
        lo, hi = max(a, 0), min(b, n)
        if hi > lo:
            raw = np.fromfile(self.pcm_path, dtype="<i2", count=hi - lo, offset=lo * 2)
            out[lo - a : lo - a + len(raw)] = raw.astype(np.float32) / 32768.0
        return out


def open_stream(session_dir: Path, stream: str, *, start_ms: float | None = None) -> StreamAudio:
    """Open ``<session_dir>/streams/<stream>.webm`` with its chunk log (``stream`` may be ``name~k``)."""
    streams = Path(session_dir) / "streams"
    chunks = load_chunks(streams / f"{stream}.chunks.jsonl")
    return StreamAudio(streams / f"{stream}.webm", chunks, start_ms=start_ms)
