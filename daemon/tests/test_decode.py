"""Range cutting, clock drift and bounded memory of the stream decoder."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from fractions import Fraction

import av
import numpy as np
import pytest
from synth import (
    NOW,
    T0,
    SynthStream,
    Tone,
    build_session,
    recorder_cuts,
    start_event,
    tone_frames,
    write_stream,
    write_webm,
)

from pleed.pipeline import decode
from pleed.pipeline.decode import SR, DecodeError, StreamAudio, _drain, decode_to_pcm16, open_stream
from pleed.store import SessionStore


def burst_centre_ms(x: np.ndarray) -> float:
    """Centre of the loud part of ``x`` in ms from its start."""
    loud = np.flatnonzero(np.abs(x) > 0.1 * np.abs(x).max())
    return (loud[0] + loud[-1]) / 2 / SR * 1000


@pytest.fixture
def store():
    return SessionStore()


def test_cut_returns_expected_samples(store, tmp_path):
    spec = SynthStream("lane0", "lane", 10.0, [Tone(centre_s=3.5)])
    d = build_session(store, [spec], workdir=tmp_path)
    audio = open_stream(d, "lane0", start_ms=spec.recorder_start)
    x = audio.cut(T0 + 3000, T0 + 4000)
    assert x.dtype == np.float32
    assert abs(len(x) - SR) <= 160
    assert 0.3 < np.abs(x).max() < 0.7
    assert abs(burst_centre_ms(x) - 500) < 50
    assert np.abs(audio.cut(T0 + 6000, T0 + 7000)).max() < 0.02  # no tone there
    assert abs(audio.duration_s - 10.0) < 0.1


def test_cut_always_covers_exactly_the_window(store, tmp_path):
    """Sample 0 is the sample at w0, even before the stream started or past its end."""
    spec = SynthStream("lane0", "lane", 4.0, [Tone(centre_s=0.1), Tone(centre_s=3.9)])
    d = build_session(store, [spec], workdir=tmp_path)
    audio = open_stream(d, "lane0", start_ms=spec.recorder_start)

    x = audio.cut(T0 - 250, T0 + 750)  # the timeline's first interval starts before the stream
    assert len(x) == SR
    assert not x[: SR // 4 - 40].any()  # the 250 ms head is zeros
    assert abs(burst_centre_ms(x) - (250 + 100)) < 50  # the tone sits where it was recorded

    y = audio.cut(T0 + 3500, T0 + 5500)  # runs past the end of the audio
    assert len(y) == 2 * SR
    assert abs(burst_centre_ms(y) - 400) < 50
    assert not y[-SR // 2 :].any()

    assert len(audio.cut(T0 + 60_000, T0 + 61_000)) == SR  # entirely after: silence, right length
    assert not audio.cut(T0 + 60_000, T0 + 61_000).any()
    assert len(audio.cut(T0 + 1000, T0 + 1000)) == 0


def test_drift_corrected(store, tmp_path):
    spec = SynthStream("lane0", "lane", 70.0, drift=1.005)
    spec.tones = [Tone(centre_s=60_000 / 1.005 / 1000)]  # lands at wall 60 s on the drifting clock
    d = build_session(store, [spec], workdir=tmp_path)
    audio = open_stream(d, "lane0", start_ms=spec.recorder_start)
    assert audio.k == pytest.approx(1.005, abs=0.0005)
    w0 = T0 + 59_000
    x = audio.cut(w0, T0 + 61_000)
    found = w0 + burst_centre_ms(x)
    assert abs(found - (T0 + 60_000)) < 50
    # without the correction the tone would be ~300 ms off
    plain = StreamAudio(audio.path, [], start_ms=spec.recorder_start)
    assert plain.k == 1.0
    assert abs(w0 + burst_centre_ms(plain.cut(w0, T0 + 61_000)) - (T0 + 60_000)) > 200


def test_wall_and_tau_are_inverse(tmp_path):
    chunks = [{"seq": i, "t": T0 + int((i + 1) * 2000 * 1.01)} for i in range(30)]
    audio = StreamAudio(tmp_path / "x.webm", chunks, start_ms=T0)
    assert audio.k == pytest.approx(1.01, abs=1e-6)
    assert audio.wall(10.0) == pytest.approx(T0 + 10_100, abs=1)
    assert audio.tau(audio.wall(37.25)) == pytest.approx(37.25)


def _chunks(n: int, *, step_at: int | None = None, step_ms: float = 0, k: float = 1.0) -> list[dict]:
    """Chunk log of ``n`` 2 s chunks; from chunk ``step_at`` on the wall clock is ``step_ms`` off
    (the laptop slept, or NTP stepped the clock)."""
    out = []
    for i in range(n):
        t = T0 + (i + 1) * 2000 * k + (step_ms if step_at is not None and i >= step_at else 0)
        out.append({"seq": i, "t": round(t)})
    return out


def test_wall_clock_step_forward_splits_the_mapping(tmp_path):
    """The laptop slept 10 min after 60 s of call: audio stopped, the wall clock did not."""
    audio = StreamAudio(tmp_path / "x.webm", _chunks(60, step_at=30, step_ms=600_000), start_ms=T0)
    assert audio.k == pytest.approx(1.0, abs=1e-6)
    assert audio.wall(10.0) == pytest.approx(T0 + 10_000, abs=1)
    assert audio.wall(70.0) == pytest.approx(T0 + 670_000, abs=1)  # after the sleep
    assert audio.tau(T0 + 670_000) == pytest.approx(70.0)
    assert audio.tau(T0 + 30_000) == pytest.approx(30.0)
    assert audio.tau(T0 + 300_000) == pytest.approx(60.0)  # during the sleep: no audio, the boundary


def test_wall_clock_step_back_keeps_the_mapping_monotonic(tmp_path):
    """NTP set the clock 5 s back: times after the step belong to the later audio."""
    audio = StreamAudio(tmp_path / "x.webm", _chunks(60, step_at=30, step_ms=-5000), start_ms=T0)
    assert audio.wall(70.0) == pytest.approx(T0 + 65_000, abs=1)
    assert audio.tau(T0 + 65_000) == pytest.approx(70.0)
    assert audio.tau(T0 + 50_000) == pytest.approx(50.0)
    walls = np.arange(T0, T0 + 130_000, 250.0)
    taus = [audio.tau(w) for w in walls]
    assert all(b >= a for a, b in zip(taus, taus[1:], strict=False))


def test_drift_is_fitted_across_a_step(tmp_path):
    audio = StreamAudio(tmp_path / "x.webm", _chunks(60, step_at=30, step_ms=60_000, k=1.005), start_ms=T0)
    assert audio.k == pytest.approx(1.005, abs=0.0005)
    assert audio.wall(70.0) == pytest.approx(T0 + 60_000 + 70_000 * 1.005, abs=30)
    assert audio.tau(audio.wall(80.0)) == pytest.approx(80.0)


def test_one_late_chunk_or_a_short_last_chunk_is_not_a_step(tmp_path):
    chunks = _chunks(40)
    chunks[20]["t"] += 1800  # the page was busy when this chunk was stamped
    chunks[-1]["t"] -= 1500  # the recorder stopped half way through the last chunk
    audio = StreamAudio(tmp_path / "x.webm", chunks, start_ms=T0)
    assert audio.wall(70.0) == pytest.approx(T0 + 70_000, abs=30)
    assert audio.tau(T0 + 79_000) == pytest.approx(79.0, abs=0.05)


def test_cut_across_a_sleep_covers_the_window_and_places_the_audio_after_it(tmp_path):
    webm = tmp_path / "s.webm"
    write_webm(webm, tone_frames(8.0, [Tone(centre_s=6.0)]))
    chunks = _chunks(4, step_at=2, step_ms=60_000)  # slept after 4 s of audio
    audio = StreamAudio(webm, chunks, start_ms=T0)
    x = audio.cut(T0 + 3000, T0 + 67_000)
    assert abs(len(x) - 64 * SR) <= 2
    assert not x[SR + 160 : 60 * SR].any()  # the sleep is silence
    assert abs(burst_centre_ms(x) - (66_000 - 3000)) < 50  # the tone at audio 6 s = wall 66 s


def test_start_defaults_to_first_chunk_minus_one_chunk(tmp_path):
    audio = StreamAudio(tmp_path / "x.webm", [{"seq": 0, "t": T0 + 2000}])
    assert audio.start == T0
    with pytest.raises(ValueError):
        StreamAudio(tmp_path / "x.webm", [])


def test_pcm_cache_is_reused_and_refreshed_when_stale(store, tmp_path):
    spec = SynthStream("lane0", "lane", 4.0, [Tone(centre_s=1.0)])
    d = build_session(store, [spec], workdir=tmp_path)
    audio = open_stream(d, "lane0", start_ms=T0)
    audio.cut(T0, T0 + 1000)
    cache = audio.pcm_path
    assert cache == d / "streams" / "lane0.pcm16"
    assert cache.exists()
    assert not list((d / "streams").glob("*.tmp"))
    first = cache.stat().st_mtime_ns

    open_stream(d, "lane0", start_ms=T0).cut(T0, T0 + 1000)
    assert cache.stat().st_mtime_ns == first  # reused

    os.utime(audio.path, ns=(first + 10**9, first + 10**9))  # webm newer than the cache
    open_stream(d, "lane0", start_ms=T0).cut(T0, T0 + 1000)
    assert cache.stat().st_mtime_ns > first


def test_truncated_stream_keeps_what_was_decoded(tmp_path):
    webm = tmp_path / "s.webm"
    write_webm(webm, tone_frames(10.0, [Tone(centre_s=c + 0.5) for c in range(10)]))
    data = webm.read_bytes()
    webm.write_bytes(data[: len(data) * 6 // 10])
    audio = StreamAudio(webm, [], start_ms=T0)
    assert 3.0 < audio.duration_s < 9.0
    assert np.abs(audio.cut(T0 + 500, T0 + 1500)).max() > 0.3


def test_missing_or_empty_stream_has_no_audio_and_writes_no_cache(tmp_path):
    """A stream added but never given a chunk (retry/reprocess must not crash on it)."""
    missing = tmp_path / "gone.webm"
    for _ in range(2):  # twice: the second run must not trip over a cache of the first
        audio = StreamAudio(missing, [], start_ms=T0)
        assert len(audio) == 0
        assert audio.duration_s == 0
        assert len(audio.cut(T0, T0 + 500)) == SR // 2
    empty = tmp_path / "empty.webm"
    empty.write_bytes(b"")
    for _ in range(2):
        assert len(StreamAudio(empty, [], start_ms=T0)) == 0
    assert not list(tmp_path.glob("*.pcm16*"))


def test_undecodable_stream_raises_and_is_not_cached(tmp_path):
    webm = tmp_path / "s.webm"
    webm.write_bytes(b"not a webm file at all")
    for _ in range(2):  # a failure is not remembered: it is raised again, not turned into silence
        with pytest.raises(DecodeError) as err:
            StreamAudio(webm, [], start_ms=T0).cut(T0, T0 + 1000)
        assert err.value.stream == "s"
        assert str(tmp_path) not in str(err.value)
    assert not list(tmp_path.glob("*.pcm16*"))
    # once the file is fixed the same stream decodes
    write_webm(webm, tone_frames(2.0, [Tone(centre_s=1.0)]))
    assert StreamAudio(webm, [], start_ms=T0).duration_s > 1.5


def test_stale_tmp_files_of_a_killed_decode_are_removed(tmp_path):
    webm = tmp_path / "s.webm"
    write_webm(webm, tone_frames(2.0))
    stale = tmp_path / "s.pcm16.424242.tmp"
    stale.write_bytes(b"\0" * 100)
    other = tmp_path / "t.pcm16.424242.tmp"  # another stream's file is not touched
    other.write_bytes(b"\0")
    StreamAudio(webm, [], start_ms=T0).cut(T0, T0 + 100)
    assert not stale.exists()
    assert other.exists()


class _Packet:
    """Stand-in for an av.Packet: decodes to ``frames`` or fails like a damaged Opus packet."""

    def __init__(self, frames, *, bad=False, duration=960):
        self._frames, self._bad = frames, bad
        self.duration = duration
        self.time_base = Fraction(1, 48_000)

    def decode(self):
        if self._bad:
            raise av.error.InvalidDataError(1094995529, "Invalid data")
        return self._frames


class _Container:
    def __init__(self, packets):
        self._packets = packets

    def demux(self, _stream):
        return iter(self._packets)


def _frame(value: int, samples: int = 960) -> av.AudioFrame:
    f = av.AudioFrame.from_ndarray(np.full((1, samples), value, np.int16), format="s16", layout="mono")
    f.sample_rate = 48_000
    return f


def test_undecodable_packet_becomes_silence_of_its_length(tmp_path):
    """Skipping a bad packet must not shift the audio after it (20 ms = 320 samples at 16 kHz)."""
    packets = [
        _Packet([_frame(8000)]),
        _Packet([], bad=True),
        _Packet([], bad=True, duration=None),  # unknown length: 20 ms
        _Packet([_frame(8000)]),
    ]
    out = tmp_path / "x.pcm16"
    with open(out, "wb") as fh:
        resampler = av.AudioResampler(format="s16", layout="mono", rate=SR)
        samples, real, error = _drain(_Container(packets), object(), resampler, fh)
    pcm = np.fromfile(out, dtype="<i2")
    assert error and samples == len(pcm) and real < samples
    assert abs(len(pcm) - 4 * 320) < 40  # four 20 ms packets, two of them silent
    quiet = np.flatnonzero(np.abs(pcm) < 100)
    assert quiet.max() - quiet.min() > 600  # the two gaps sit between the loud packets


def test_a_corrupt_packet_with_an_absurd_duration_fills_at_most_a_few_seconds(tmp_path):
    """A damaged header can claim any duration; the gap it leaves is capped, not gigabytes."""
    packets = [_Packet([_frame(8000)]), _Packet([], bad=True, duration=48_000 * 600), _Packet([_frame(8000)])]
    out = tmp_path / "x.pcm16"
    with open(out, "wb") as fh:
        resampler = av.AudioResampler(format="s16", layout="mono", rate=SR)
        samples, _real, error = _drain(_Container(packets), object(), resampler, fh)
    assert error
    assert samples == out.stat().st_size // 2
    assert samples <= decode.MAX_SKIPPED_S * SR + 2 * 320 + 40


def test_all_packets_bad_is_a_decode_error(tmp_path, monkeypatch):
    webm = tmp_path / "s.webm"
    write_webm(webm, tone_frames(2.0))
    monkeypatch.setattr(decode, "_drain", lambda *a: (640, 0, "Invalid data"))
    with pytest.raises(DecodeError):
        decode_to_pcm16(webm, tmp_path / "s.pcm16")
    assert not list(tmp_path.glob("*.pcm16*"))


def test_rejoined_stream_name_is_readable(store, tmp_path):
    """``<stream>~k`` files (a rejoin) open like any other stream."""
    spec = SynthStream("lane0", "lane", 4.0, [Tone(centre_s=1.0)])
    d = build_session(store, [spec], workdir=tmp_path)
    sid2 = "meet-20261203T101730-aaaa"
    rejoin = SynthStream("lane0", "lane", 4.0, [Tone(centre_s=2.0)], recorder_start=T0 + 60_000)
    store.append_events(
        sid2,
        [start_event(sid2, started_at=T0 + 60_000), rejoin.added_event()],
        now_ms=NOW + 30_000,
    )
    write_stream(store, sid2, rejoin, tmp_path)
    assert store.session_dir(sid2) == d
    audio = open_stream(d, "lane0~1", start_ms=rejoin.recorder_start)
    assert np.abs(audio.cut(T0 + 61_500, T0 + 62_500)).max() > 0.3


SWEEP = """
import sys
from pathlib import Path
import numpy as np
from pleed.pipeline.decode import StreamAudio

def rss_mb():
    if sys.platform == "win32":  # peak working set: the Windows high-water mark
        import ctypes
        class Counters(ctypes.Structure):
            _fields_ = [("cb", ctypes.c_ulong), ("faults", ctypes.c_ulong), ("peak", ctypes.c_size_t),
                        ("rest", ctypes.c_size_t * 7)]
        c = Counters()
        c.cb = ctypes.sizeof(c)
        me = ctypes.windll.kernel32.GetCurrentProcess()
        ctypes.windll.psapi.GetProcessMemoryInfo(me, ctypes.byref(c), c.cb)
        return c.peak / (1024 * 1024)
    import resource
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return rss / (1024 * 1024) if sys.platform == "darwin" else rss / 1024  # bytes vs KiB

webm, t0, duration_s = Path(sys.argv[1]), int(sys.argv[2]), float(sys.argv[3])
chunks = [{"seq": i, "t": t0 + (i + 1) * 2000} for i in range(int(duration_s / 2))]
before = rss_mb()
audio = StreamAudio(webm, chunks, start_ms=t0)
window, loud = 28_000, 0
for w0 in range(0, int(duration_s * 1000), window):
    x = audio.cut(t0 + w0, t0 + w0 + window)
    loud += bool(len(x) and np.abs(x).max() > 0.1)
print(rss_mb() - before, audio.duration_s, loud)
"""


@pytest.mark.slow
def test_long_session_memory_bounded(tmp_path):
    """3 h, mostly silence: decode once and sweep it in 28 s windows without growing memory.

    Measured in a child process so that building the test file does not hide the growth
    (``ru_maxrss`` is a high-water mark).
    """
    duration = 3 * 3600.0
    webm = tmp_path / "long.webm"
    write_webm(webm, tone_frames(duration, [Tone(centre_s=s) for s in range(30, int(duration), 60)]))

    out = subprocess.run(
        [sys.executable, "-c", SWEEP, str(webm), str(T0), str(duration)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    growth, decoded_s, loud = float(out[0]), float(out[1]), int(out[2])

    assert abs(decoded_s - duration) < 1.0
    assert loud > 100  # tones are there: the sweep really read the audio
    assert growth < 300, f"peak RSS grew by {growth:.0f} MB"


def _with_warning(monkeypatch, text="Invalid data"):
    real = decode._drain
    monkeypatch.setattr(decode, "_drain", lambda *a: (*real(*a)[:2], text))


def test_partial_decode_warning_is_persisted_next_to_the_cache(tmp_path, monkeypatch):
    webm = tmp_path / "s.webm"
    write_webm(webm, tone_frames(2.0))
    meta = tmp_path / "s.pcm16.meta"

    _with_warning(monkeypatch)
    audio = StreamAudio(webm, [], start_ms=T0)
    assert audio.decode_warning == "Invalid data"
    st = webm.stat()
    assert json.loads(meta.read_text()) == {
        "v": 2,
        "warning": "Invalid data",
        "source": {"size": st.st_size, "mtime_ns": st.st_mtime_ns},
    }
    assert not list(tmp_path.glob("*.tmp"))

    monkeypatch.undo()  # a later run reuses the cache and still knows it was damaged
    assert StreamAudio(webm, [], start_ms=T0).decode_warning == "Invalid data"

    newer = (tmp_path / "s.pcm16").stat().st_mtime_ns + 10**9
    os.utime(webm, ns=(newer, newer))  # stale cache: decoded again, now cleanly
    assert StreamAudio(webm, [], start_ms=T0).decode_warning is None
    assert json.loads(meta.read_text())["warning"] is None


def test_no_warning_without_a_sidecar_or_a_stream(tmp_path):
    webm = tmp_path / "s.webm"
    write_webm(webm, tone_frames(2.0))
    StreamAudio(webm, [], start_ms=T0).cut(T0, T0 + 100)
    (tmp_path / "s.pcm16.meta").unlink()  # a cache from before the sidecar existed
    assert StreamAudio(webm, [], start_ms=T0).decode_warning is None
    assert StreamAudio(tmp_path / "gone.webm", [], start_ms=T0).decode_warning is None


def test_failed_decode_leaves_no_sidecar(tmp_path, monkeypatch):
    webm = tmp_path / "s.webm"
    write_webm(webm, tone_frames(2.0))
    _with_warning(monkeypatch)
    StreamAudio(webm, [], start_ms=T0).cut(T0, T0 + 100)
    assert (tmp_path / "s.pcm16.meta").exists()
    monkeypatch.undo()
    webm.write_bytes(b"not a webm file at all")  # newer than the cache: it is decoded again
    with pytest.raises(DecodeError):
        StreamAudio(webm, [], start_ms=T0).cut(T0, T0 + 100)
    assert not (tmp_path / "s.pcm16.meta").exists()  # no stale warning for the next run to pair with
    assert not (tmp_path / "s.pcm16").exists()  # nor a cache of the old content


def test_samples_by_index_match_cut(store, tmp_path):
    spec = SynthStream("lane0", "lane", 4.0, [Tone(centre_s=1.0)])
    audio = open_stream(build_session(store, [spec], workdir=tmp_path), "lane0", start_ms=T0)
    a = audio.index(T0 + 500)
    assert a == SR // 2
    x = audio.samples(a, a + SR)
    assert np.array_equal(x, audio.cut(T0 + 500, T0 + 1500))
    assert len(audio.samples(-100, 50)) == 150 and not audio.samples(-100, 0).any()
    assert len(audio.samples(10, 10)) == 0


def _decodes(monkeypatch) -> list:
    calls: list = []
    real = decode.decode_to_pcm16

    def counting(webm, out):
        calls.append(webm)
        return real(webm, out)

    monkeypatch.setattr(decode, "decode_to_pcm16", counting)
    return calls


def test_cache_is_reused_while_the_source_is_unchanged(tmp_path, monkeypatch):
    webm = tmp_path / "s.webm"
    write_webm(webm, tone_frames(2.0))
    calls = _decodes(monkeypatch)
    StreamAudio(webm, [], start_ms=T0).cut(T0, T0 + 100)
    StreamAudio(webm, [], start_ms=T0).cut(T0, T0 + 100)
    assert len(calls) == 1


def test_a_changed_source_with_the_same_mtime_is_decoded_again(tmp_path, monkeypatch):
    """Coarse file-system timestamps (or a copy that kept them): size and mtime are compared for
    equality with what the cache was decoded from, never ordered."""
    webm = tmp_path / "s.webm"
    write_webm(webm, tone_frames(2.0))
    StreamAudio(webm, [], start_ms=T0).cut(T0, T0 + 100)
    cache = tmp_path / "s.pcm16"
    stamp = cache.stat().st_mtime_ns
    write_webm(webm, tone_frames(4.0))  # longer: another size
    os.utime(webm, ns=(stamp, stamp))  # exactly the cache's mtime
    calls = _decodes(monkeypatch)
    audio = StreamAudio(webm, [], start_ms=T0)
    assert abs(audio.duration_s - 4.0) < 0.1
    assert len(calls) == 1


@pytest.mark.parametrize("sidecar", ['{"warning": null}', "{torn", None])
def test_an_old_missing_or_unreadable_sidecar_means_decode_again(tmp_path, monkeypatch, sidecar):
    webm = tmp_path / "s.webm"
    write_webm(webm, tone_frames(2.0))
    StreamAudio(webm, [], start_ms=T0).cut(T0, T0 + 100)
    meta = tmp_path / "s.pcm16.meta"
    if sidecar is None:
        meta.unlink()
    else:
        meta.write_text(sidecar)
    calls = _decodes(monkeypatch)
    StreamAudio(webm, [], start_ms=T0).cut(T0, T0 + 100)
    assert len(calls) == 1
    assert json.loads(meta.read_text())["v"] == 2


# -- clock from packet time -------------------------------------------------------------------


def _stamp_steps(chunks: list[dict]) -> float:
    return float(np.median(np.diff([c["t"] for c in chunks])))


def _without_offsets(chunks: list[dict]) -> list[dict]:
    return [{"seq": c["seq"], "t": c["t"]} for c in chunks]


def test_chrome_60ms_frames_fit_no_drift(store, tmp_path):
    """A 2 s timeslice of 60 ms frames gives 34 frames = 2040 ms per chunk, stamped every 2040 ms:
    no drift, and audio near the end of a long call stays where it was recorded."""
    spec = SynthStream("lane0", "lane", 170.0, [Tone(centre_s=160.0)], frame_ms=60)
    d = build_session(store, [spec], workdir=tmp_path)
    audio = open_stream(d, "lane0", start_ms=T0)
    assert _stamp_steps(audio.chunks) == 2040
    assert audio.k == pytest.approx(1.0, abs=0.001)
    assert audio.tau(T0 + 160_000) == pytest.approx(160.0, abs=0.02)
    assert audio.tau(audio.chunks[-1]["t"]) == pytest.approx(audio.duration_s, abs=0.06)
    w0 = T0 + 159_000
    assert abs(w0 + burst_centre_ms(audio.cut(w0, T0 + 161_000)) - (T0 + 160_000)) < 50
    # 2000 ms per chunk (the fallback without byte offsets) reads the 2040 ms cadence as 2 % drift
    assert StreamAudio(audio.path, _without_offsets(audio.chunks), start_ms=T0).k == pytest.approx(
        1.02, abs=0.001
    )


@pytest.mark.parametrize(("frame_ms", "cadence"), [(20, 2000), (60, 2040)])
def test_real_drift_is_fitted_from_packet_time(store, tmp_path, frame_ms, cadence):
    """Stamps 1 % slower than the audio: the drift is real and is fitted whatever the frame size."""
    spec = SynthStream("lane0", "lane", 120.0, [Tone(centre_s=100.0)], drift=1.01, frame_ms=frame_ms)
    audio = open_stream(build_session(store, [spec], workdir=tmp_path), "lane0", start_ms=T0)
    assert _stamp_steps(audio.chunks) == pytest.approx(cadence * 1.01, abs=1)
    assert audio.k == pytest.approx(1.01, abs=0.001)
    assert audio.tau(T0 + 101_000) == pytest.approx(100.0, abs=0.02)
    w0 = T0 + 100_000
    assert abs(w0 + burst_centre_ms(audio.cut(w0, T0 + 102_000)) - (T0 + 101_000)) < 50


def test_chunks_past_a_break_in_the_file_are_left_out_of_the_fit(store, tmp_path):
    """The file breaks off but the chunk log goes on: only chunks with packets place the clock."""
    spec = SynthStream("lane0", "lane", 60.0, [Tone(centre_s=20.0)], frame_ms=60)
    d = build_session(store, [spec], workdir=tmp_path)
    webm = d / "streams" / "lane0.webm"
    webm.write_bytes(webm.read_bytes()[: webm.stat().st_size // 2])
    audio = open_stream(d, "lane0", start_ms=T0)
    assert audio.k == pytest.approx(1.0, abs=0.001)
    assert audio.tau(T0 + 20_000) == pytest.approx(20.0, abs=0.02)


def test_missing_or_empty_file_falls_back_to_the_timeslice(store, tmp_path):
    spec = SynthStream("lane0", "lane", 30.0, frame_ms=60)
    d = build_session(store, [spec], workdir=tmp_path)
    chunks = open_stream(d, "lane0", start_ms=T0).chunks
    (tmp_path / "empty.webm").write_bytes(b"")
    fallback = StreamAudio(tmp_path / "x.webm", _without_offsets(chunks), start_ms=T0).k
    assert fallback > 1.01  # (seq + 1) * 2000 ms against 2040 ms stamps
    for path in (tmp_path / "gone.webm", tmp_path / "empty.webm"):
        audio = StreamAudio(path, chunks, start_ms=T0)
        assert audio.k == fallback
        assert len(audio) == 0
        assert not audio.cut(T0, T0 + 500).any()


def test_start_defaults_to_the_first_chunk_minus_its_audio(store, tmp_path):
    spec = SynthStream("lane0", "lane", 10.0, frame_ms=60)
    audio = open_stream(build_session(store, [spec], workdir=tmp_path), "lane0")
    assert audio.start == pytest.approx(T0, abs=2)


def test_chunk_end_is_pcm_time_across_a_pts_gap(tmp_path):
    """Chrome's pts jump when it drops audio; the decoded PCM has no gap, so a chunk's end is
    counted in PCM time (first pts plus durations), not read from its pts."""
    webm = tmp_path / "gap.webm"
    with av.open(str(webm), "w", format="webm") as out:
        stream = out.add_stream("libopus", rate=48_000)
        stream.layout = "mono"
        pts = 0
        for i, x in enumerate(tone_frames(10.0)):
            pts += 24_000 if i == 5 else 0  # 500 ms of pts with no audio before the 6th second
            frame = av.AudioFrame.from_ndarray(x[None, :], format="s16", layout="mono")
            frame.sample_rate, frame.pts = 48_000, pts
            pts += x.shape[0]
            out.mux(stream.encode(frame))
        out.mux(stream.encode(None))
    chunk = {"seq": 0, "t": T0, "offset": 0, "len": webm.stat().st_size}
    (end,) = decode._chunk_audio_ends(webm, [chunk])
    assert end == pytest.approx(StreamAudio(webm, [], start_ms=T0).duration_s * 1000, abs=10)


# -- clock steps through the packet path -------------------------------------------------------


def _session_with_step(store, tmp_path, frame_ms: int, step_ms: int, *, after_seq: int = 30):
    """A 120 s stream (tones at audio 20 s and 100 s) whose chunk log carries real byte offsets;
    from chunk ``after_seq`` on its stamps are ``step_ms`` off (the laptop slept, NTP stepped)."""
    spec = SynthStream("lane0", "lane", 120.0, [Tone(centre_s=20.0), Tone(centre_s=100.0)], frame_ms=frame_ms)
    d = build_session(store, [spec], workdir=tmp_path)
    log_path = d / "streams" / "lane0.chunks.jsonl"
    chunks = [json.loads(line) for line in log_path.read_text().splitlines()]
    assert all("offset" in c and "len" in c for c in chunks)
    for c in chunks:
        c["t"] += step_ms if c["seq"] >= after_seq else 0
    log_path.write_text("".join(json.dumps(c) + "\n" for c in chunks))
    audio = open_stream(d, "lane0", start_ms=T0)
    break_ms = decode._chunk_audio_ends(audio.path, audio.chunks)[after_seq - 1]
    return audio, break_ms


def _tone_wall(audio: StreamAudio, near_ms: float) -> float:
    w0 = near_ms - 1000
    return w0 + burst_centre_ms(audio.cut(w0, near_ms + 1000))


@pytest.mark.parametrize("frame_ms", [20, 60])
def test_sleep_splits_the_mapping_on_the_packet_path(store, tmp_path, frame_ms):
    audio, break_ms = _session_with_step(store, tmp_path, frame_ms, 600_000)
    assert break_ms == pytest.approx(30 * (2000 if frame_ms == 20 else 2040), abs=40)
    assert len(audio._offsets) == 2
    assert audio._breaks == [pytest.approx(break_ms)]
    assert audio.k == pytest.approx(1.0, abs=0.001)
    assert audio.tau(T0 + 20_000) == pytest.approx(20.0, abs=0.02)
    assert audio.tau(T0 + 700_000) == pytest.approx(100.0, abs=0.02)  # after the sleep
    assert audio.tau(T0 + 300_000) == pytest.approx(break_ms / 1000, abs=0.02)  # in it: held
    assert abs(_tone_wall(audio, T0 + 20_000) - (T0 + 20_000)) < 50
    assert abs(_tone_wall(audio, T0 + 700_000) - (T0 + 700_000)) < 50
    inside = audio.cut(T0 + 100_000, T0 + 600_000)
    assert len(inside) == pytest.approx(500 * SR, abs=2)
    assert not inside.any()  # the sleep is silence


@pytest.mark.parametrize("frame_ms", [20, 60])
def test_ntp_step_back_keeps_the_mapping_monotonic_on_the_packet_path(store, tmp_path, frame_ms):
    audio, break_ms = _session_with_step(store, tmp_path, frame_ms, -5000)
    assert len(audio._offsets) == 2
    assert audio._breaks == [pytest.approx(break_ms)]
    assert audio.tau(T0 + 95_000) == pytest.approx(100.0, abs=0.02)
    assert audio.tau(T0 + 20_000) == pytest.approx(20.0, abs=0.02)
    assert abs(_tone_wall(audio, T0 + 95_000) - (T0 + 95_000)) < 50
    taus = [audio.tau(w) for w in np.arange(T0, T0 + 125_000, 250.0)]
    assert all(b >= a for a, b in zip(taus, taus[1:], strict=False))


def test_a_pts_jump_with_the_stamps_is_still_a_step(tmp_path):
    """Chrome drops 3 s of audio and its pts run on with the wall clock: the PCM has no gap, so the
    stamps step against the audio and the audio after the drop is placed after it."""
    webm = tmp_path / "jump.webm"
    with av.open(str(webm), "w", format="webm") as out:
        stream = out.add_stream("libopus", rate=48_000)
        stream.layout = "mono"
        stream.options = {"frame_duration": "60"}
        pts = 0
        for i, x in enumerate(tone_frames(120.0, [Tone(centre_s=100.0)])):
            pts += 3 * 48_000 if i == 60 else 0  # no audio for 3 s before audio 60 s
            frame = av.AudioFrame.from_ndarray(x[None, :], format="s16", layout="mono")
            frame.sample_rate, frame.pts = 48_000, pts
            pts += x.shape[0]
            out.mux(stream.encode(frame))
        out.mux(stream.encode(None))
    chunks, a = [], 0
    for seq, (b, pts_end_ms) in enumerate(recorder_cuts(webm)):  # stamps follow the pts
        chunks.append({"seq": seq, "t": int(T0 + pts_end_ms), "offset": a, "len": b - a})
        a = b
    audio = StreamAudio(webm, chunks, start_ms=T0)
    assert len(audio._offsets) == 2
    assert audio._offsets[1] == pytest.approx(3000, abs=60)
    assert audio.tau(T0 + 103_000) == pytest.approx(100.0, abs=0.03)
    assert abs(_tone_wall(audio, T0 + 103_000) - (T0 + 103_000)) < 60


class _NoDurationPacket:
    def __init__(self, pos: int, duration):
        self.pos, self.size, self.pts = pos, 10, pos
        self.duration, self.time_base = duration, Fraction(1, 1000)


class _FakeDemux:
    def __init__(self, packets):
        self.packets = packets
        self.streams = [type("S", (), {"type": "audio"})()]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def demux(self, _stream):
        return iter(self.packets)


@pytest.mark.parametrize("duration", [0, None])
def test_packets_without_a_duration_fall_back_to_the_timeslice(tmp_path, monkeypatch, caplog, duration):
    """A demuxer that gives no durations must not count a guessed 20 ms per 60 ms frame."""
    webm = tmp_path / "s.webm"
    webm.write_bytes(bytes(1000))
    chunks = [{"seq": i, "t": T0 + (i + 1) * 2040, "offset": i * 40, "len": 40} for i in range(20)]
    packets = [_NoDurationPacket(i * 20, 60 if i % 2 else duration) for i in range(40)]
    monkeypatch.setattr(av, "open", lambda *_a, **_k: _FakeDemux(packets))
    with caplog.at_level("WARNING", logger="pleed.decode"):
        assert decode._chunk_audio_ends(webm, chunks) == [None] * 20
        audio = StreamAudio(webm, chunks, start_ms=T0)
    assert audio.k == StreamAudio(tmp_path / "gone.webm", chunks, start_ms=T0).k  # the 2000 ms rule
    assert len([r for r in caplog.records if "without a duration" in r.message]) == 2  # once per pass
