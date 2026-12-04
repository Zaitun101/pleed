#!/usr/bin/env python3
"""Render the guests' wavs from script_ru.txt with macOS `say` or Windows SAPI (System.Speech).

Usage: uv run make_audio.py [--script PATH] [--out DIR] [--voice-anna NAME] [--voice-boris NAME]
       uv run make_audio.py --cues-only      (rewrite owner_cues.md; works on any OS)

Each guest gets one 48 kHz mono 16-bit WAV (what Chromium's fake audio capture expects) as long as the
whole script: silence everywhere except where that guest speaks. Generated files go to the
gitignored ``audio/`` directory; nothing recorded or synthesized is ever committed.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

from scriptfile import CUES_FILE, DEFAULT_SCRIPT, HERE, Line, ScriptError, guest_names, load_script, render_cues

RATE = 48000
SAMPLE_WIDTH = 2
GUEST_FILES = {"Анна": "anna.wav", "Борис": "boris.wav"}
PREFERRED_VOICES = {"Анна": "Milena", "Борис": "Yuri"}
TAIL_S = 5  # silence after the last phrase, so every wav is the same length
GAP_S = 0.8  # minimum silence between two spoken phrases, whoever speaks


def fail(message: str) -> None:
    print(f"make_audio: {message}", file=sys.stderr)
    raise SystemExit(1)


def russian_voices() -> list[str]:
    if sys.platform == "win32":
        return windows_russian_voices()
    return macos_russian_voices()


# Windows: System.Speech (SAPI) through PowerShell; Irina ships with the Russian language pack.
_PS_VOICES = (
    "Add-Type -AssemblyName System.Speech; "
    "[Console]::OutputEncoding = [Text.Encoding]::UTF8; "
    "(New-Object System.Speech.Synthesis.SpeechSynthesizer).GetInstalledVoices() | "
    "Where-Object { $_.Enabled -and $_.VoiceInfo.Culture.Name -like 'ru-*' } | "
    "ForEach-Object { $_.VoiceInfo.Name }"
)
_PS_SPEAK = (
    "param([string]$Voice, [int]$Rate, [string]$TextFile, [string]$Out) "
    "Add-Type -AssemblyName System.Speech; "
    "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
    "$s.SelectVoice($Voice); $s.Rate = $Rate; "
    "$f = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo({rate}, "
    "[System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono); "
    "$s.SetOutputToWaveFile($Out, $f); "
    "$s.Speak([IO.File]::ReadAllText($TextFile, [Text.Encoding]::UTF8)); $s.Dispose()"
)


def windows_russian_voices() -> list[str]:
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-Command", _PS_VOICES], capture_output=True, check=True
    )
    return [v.strip() for v in result.stdout.decode("utf-8", "replace").splitlines() if v.strip()]


def macos_russian_voices() -> list[str]:
    """Installed macOS voices for ru_RU, from `say -v '?'` (name, language, sample)."""
    result = subprocess.run(["say", "-v", "?"], capture_output=True, text=True, check=True)
    voices = []
    for row in result.stdout.splitlines():
        head = row.split("#", 1)[0].split()
        if len(head) >= 2 and head[-1].lower().startswith("ru_"):
            voices.append(" ".join(head[:-1]))
    return voices


def choose_voices(available: list[str], wanted: dict[str, str | None]) -> dict[str, tuple[str, int]]:
    """Guest -> (voice, words per minute). One voice only: both guests use it, at different speeds."""
    if not available:
        fail("no Russian voice installed: System Settings > Accessibility > Spoken Content > System voice > Manage Voices")
    chosen: dict[str, tuple[str, int]] = {}
    taken: set[str] = set()
    for guest, name in wanted.items():
        voice = name or PREFERRED_VOICES.get(guest)
        if voice not in available:
            voice = next((v for v in available if v not in taken), available[0])
        taken.add(voice)
        chosen[guest] = (voice, 180)
    if len({v for v, _ in chosen.values()}) < len(chosen):
        print("make_audio: only one Russian voice is installed; the guests share it (speeds differ).")
        for offset, guest in enumerate(chosen):
            chosen[guest] = (chosen[guest][0], 180 - 25 * offset)
    return chosen


def synthesize(text: str, voice: str, wpm: int, target: Path) -> None:
    if sys.platform == "win32":
        synthesize_windows(text, voice, wpm, target)
        return
    result = subprocess.run(
        ["say", "-v", voice, "-r", str(wpm), "--file-format=WAVE", f"--data-format=LEI16@{RATE}", "-o", str(target), "-f", "-"],
        input=text.encode("utf-8"),
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        fail(f"say failed for voice {voice}: {result.stderr.decode(errors='replace').strip()}")


def synthesize_windows(text: str, voice: str, wpm: int, target: Path) -> None:
    """SAPI rate is -10..10 around a normal pace. Irina at 0 is slower than macOS voices at 180 words per
    minute and overruns the script's slots, so 180 maps to +4."""
    rate = max(-10, min(10, round((wpm - 180) / 12) + 4))
    text_file = target.with_suffix(".txt")
    text_file.write_text(text, encoding="utf-8")
    script = target.with_suffix(".ps1")
    script.write_text(_PS_SPEAK.replace("{rate}", str(RATE)), encoding="utf-8-sig")
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script),
         "-Voice", voice, f"-Rate:{rate}", "-TextFile", str(text_file), "-Out", str(target)],  # -2 is no switch
        capture_output=True,
        check=False,
    )
    if result.returncode != 0 or not target.is_file():
        fail(f"SAPI failed for voice {voice}: {result.stderr.decode(errors='replace').strip()}")


def read_pcm(path: Path) -> bytes:
    with wave.open(str(path), "rb") as w:
        if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != (RATE, 1, SAMPLE_WIDTH):
            got = f"{w.getframerate()} Hz / {w.getnchannels()} ch / {8 * w.getsampwidth()} bit"
            fail(f"{path.name}: say produced {got}, expected {RATE} Hz mono 16 bit")
        return w.readframes(w.getnframes())


def check_timeline(lines: list[Line], durations: dict[int, float]) -> None:
    """No two phrases may overlap. Owner lines use the estimated reading time."""
    spans = [(line.at_s, line.at_s + durations[i], i) for i, line in enumerate(lines)]
    for (_, end, i), (start, _, j) in zip(spans, spans[1:], strict=False):
        if end + GAP_S > start:
            fail(
                f"line at {lines[i].at_s}s ({lines[i].speaker}) runs to {end:.1f}s, "
                f"but the next line ({lines[j].speaker}) starts at {start}s: widen the slot in the script"
            )


def build(lines: list[Line], out_dir: Path, voices: dict[str, tuple[str, int]]) -> dict[str, Path]:
    durations: dict[int, float] = {}
    pcm: dict[int, bytes] = {}
    with tempfile.TemporaryDirectory() as tmp:
        for i, line in enumerate(lines):
            if line.is_owner:
                durations[i] = line.est_seconds
                continue
            voice, wpm = voices[line.speaker]
            target = Path(tmp) / f"{i}.wav"
            synthesize(line.text, voice, wpm, target)
            pcm[i] = read_pcm(target)
            durations[i] = len(pcm[i]) / (RATE * SAMPLE_WIDTH)
    check_timeline(lines, durations)
    total_s = int(max(line.at_s + durations[i] for i, line in enumerate(lines))) + TAIL_S
    out_dir.mkdir(parents=True, exist_ok=True)
    written: dict[str, Path] = {}
    for guest in voices:
        track = bytearray()
        for i, line in enumerate(lines):
            if line.speaker != guest:
                continue
            track += b"\x00" * (line.at_s * RATE * SAMPLE_WIDTH - len(track))
            track += pcm[i]
        track += b"\x00" * (total_s * RATE * SAMPLE_WIDTH - len(track))
        path = out_dir / GUEST_FILES[guest]
        with wave.open(str(path), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(SAMPLE_WIDTH)
            w.setframerate(RATE)
            w.writeframes(bytes(track))
        written[guest] = path
        print(f"{guest}: {path} ({total_s} s, voice {voices[guest][0]}, {sum(1 for ln in lines if ln.speaker == guest)} phrases)")
    return written


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--script", type=Path, default=DEFAULT_SCRIPT)
    ap.add_argument("--out", type=Path, default=HERE / "audio")
    ap.add_argument("--voice-anna")
    ap.add_argument("--voice-boris")
    ap.add_argument("--cues-only", action="store_true", help="only rewrite owner_cues.md (no macOS needed)")
    args = ap.parse_args(argv)
    try:
        lines = load_script(args.script)
    except ScriptError as exc:
        fail(str(exc))
    unknown = [g for g in guest_names(lines) if g not in GUEST_FILES]
    if unknown:
        fail(f"the script has speakers without a guest wav: {', '.join(unknown)}")
    if args.cues_only:
        CUES_FILE.write_text(render_cues(lines), encoding="utf-8")
        print(f"wrote {CUES_FILE}")
        return 0
    if sys.platform not in ("darwin", "win32"):
        fail("rendering needs macOS `say` or Windows SAPI (or use --cues-only here)")
    voices = choose_voices(russian_voices(), {"Анна": args.voice_anna, "Борис": args.voice_boris})
    build(lines, args.out, {g: voices[g] for g in guest_names(lines)})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
