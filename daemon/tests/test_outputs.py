"""Markdown and JSON outputs: golden file, templates, aliases, safe names, manifest, errors."""

from __future__ import annotations

import errno
import json
import os
import sys
from datetime import datetime
from pathlib import Path

import pytest

from pleed.config import OutputSettings, Settings
from pleed.model import Segment, Speaker, Transcript
from pleed.outputs import OutputError, write_all
from pleed.outputs.naming import MAX_NAME_CHARS, render_filename

GOLDEN = Path(__file__).parent / "fixtures" / "golden" / "default.md"
STARTED = datetime(2026, 12, 3, 14, 5, 0)  # local time: the outputs use the machine's zone


pytestmark = pytest.mark.usefixtures("utc_zone")


def make_transcript(**changes) -> Transcript:
    fields = {
        "session_id": "s-1",
        "platform": "meet",
        "title": "Weekly sync",
        "meeting_code": "abc-defg-hij",
        "started_at": int(STARTED.timestamp() * 1000),
        "ended_at": int(STARTED.timestamp() * 1000) + 12 * 60_000,
        "language": "en",
        "engine": "fake",
        "model": "tiny",
        "speakers": [
            Speaker(id="me", name="Alex", is_self=True, attribution="stream"),
            Speaker(id="anna", name="Anna", attribution="signal"),
            Speaker(id="x", name="Speaker 1", attribution="unresolved"),
        ],
        "segments": [
            Segment(speaker_id="me", start_ms=1000, end_ms=4000, text="Hello everyone."),
            Segment(speaker_id="me", start_ms=4500, end_ms=6000, text="  Let's start. "),
            Segment(speaker_id="anna", start_ms=7000, end_ms=8000, text="Hi Alex."),
            Segment(speaker_id="x", start_ms=9000, end_ms=10000, text="Can you hear me?"),
            Segment(speaker_id="me", start_ms=11000, end_ms=12000, text="Yes, loud and clear."),
        ],
        "coverage": 0.8472,
    }
    return Transcript(**{**fields, **changes})


def settings(tmp_path: Path, *outputs: dict, aliases: dict | None = None) -> Settings:
    specs = outputs or ({"type": "markdown"},)
    return Settings(
        outputs=[OutputSettings(dir=str(tmp_path / "out"), **spec) for spec in specs],
        aliases=aliases or {},
    )


def test_markdown_default_matches_golden(tmp_path):
    [path] = write_all(make_transcript(), settings(tmp_path))
    assert path.name == "2026-12-03 1405 meet Weekly sync.md"
    assert path.read_text(encoding="utf-8") == GOLDEN.read_text(encoding="utf-8")


def test_write_all_skips_empty_text_segments(tmp_path):
    # a segment the main engine left empty (only a second hypothesis heard it) has nothing to show:
    # the built-in writers skip it already, the JSON output and a custom template would not
    t = make_transcript()
    empty = Segment(speaker_id="x", start_ms=6500, end_ms=6900, text="", hypotheses={"a": "", "b": "Uh"})
    t.segments.insert(2, empty)
    tpl = tmp_path / "t.md.j2"
    tpl.write_text(
        "{% for s in transcript.segments %}[{{ s.speaker_id }}:{{ s.text }}]{% endfor %}", encoding="utf-8"
    )
    md, js, srt = write_all(
        t, settings(tmp_path, {"type": "markdown", "template": str(tpl)}, {"type": "json"}, {"type": "srt"})
    )
    assert md.read_text(encoding="utf-8").count("[") == 5
    assert len(json.loads(js.read_text(encoding="utf-8"))["segments"]) == 5
    assert srt.read_text(encoding="utf-8").count("-->") == 5
    assert len(t.segments) == 6  # the caller's transcript is not changed


def test_json_output_is_the_full_transcript(tmp_path):
    t = make_transcript()
    [path] = write_all(t, settings(tmp_path, {"type": "json"}))
    assert path.suffix == ".json"
    assert Transcript.model_validate_json(path.read_text(encoding="utf-8")) == t


def test_custom_template_used(tmp_path):
    tpl = tmp_path / "mine.md.j2"
    tpl.write_text(
        "# {{ transcript.title }} / {{ meta.participants | join('+') }}\n"
        "{% for b in blocks %}[{{ b.start }}-{{ b.end }}] {{ b.name }}: {{ b.text }}\n{% endfor %}"
        "{{ speakers['anna'] }}\n",
        encoding="utf-8",
    )
    [path] = write_all(make_transcript(), settings(tmp_path, {"type": "markdown", "template": str(tpl)}))
    lines = path.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "# Weekly sync / Alex+Anna+Speaker 1"
    assert lines[1] == "[00:00:01-00:00:06] Alex: Hello everyone. Let's start."
    assert lines[2] == "[00:00:07-00:00:08] Anna: Hi Alex."
    assert lines[-1] == "Anna"


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("line one\n{{ nope }}\n", "line 2"),  # undefined name: StrictUndefined
        ("ok\n{{ 1 + }}\n", "line 2"),  # syntax error
        ("ok\nok\n{{ ''.__class__.__mro__ }}\n", "line 3"),  # sandbox
    ],
)
def test_broken_template_names_the_file_and_line(tmp_path, source, expected):
    tpl = tmp_path / "bad.j2"
    tpl.write_text(source, encoding="utf-8")
    with pytest.raises(OutputError) as err:
        write_all(make_transcript(), settings(tmp_path, {"type": "markdown", "template": str(tpl)}))
    assert str(tpl) in str(err.value) and expected in str(err.value)


def test_missing_template_file_names_the_path(tmp_path):
    tpl = tmp_path / "missing.j2"
    with pytest.raises(OutputError, match="missing.j2"):
        write_all(make_transcript(), settings(tmp_path, {"type": "markdown", "template": str(tpl)}))


def test_default_template_escapes_markdown_in_names_and_title_only(tmp_path):
    t = make_transcript(
        title="Q&A <draft> #1 [x]",
        speakers=[Speaker(id="me", name="*Bob*_`x`|1. y\\", is_self=True)],
        segments=[Segment(speaker_id="me", start_ms=0, end_ms=1000, text="**keep** <b>")],
    )
    text = write_all(t, settings(tmp_path))[0].read_text(encoding="utf-8")
    assert "# Q&A \\<draft\\> \\#1 \\[x\\]\n" in text
    assert "**\\*Bob\\*\\_\\`x\\`\\|1. y\\\\**\n**keep** <b>\n" in text
    assert "participants: [" in text and "\\*" not in text.split("---")[1]  # frontmatter is not touched
    assert "# 1\\. Plan" in write_all(make_transcript(title="1. Plan"), settings(tmp_path))[0].read_text(
        "utf-8"
    )


def test_custom_template_text_is_not_escaped(tmp_path):
    tpl = tmp_path / "raw.j2"
    tpl.write_text("{{ transcript.title }}\n", encoding="utf-8")
    t = make_transcript(title="Q&A <draft>")
    [path] = write_all(t, settings(tmp_path, {"type": "markdown", "template": str(tpl)}))
    assert path.read_text(encoding="utf-8") == "Q&A <draft>\n"


def test_template_cannot_change_the_transcript(tmp_path):
    tpl = tmp_path / "evil.j2"
    tpl.write_text("ok\n{{ transcript.segments.clear() }}\n", encoding="utf-8")
    t = make_transcript()
    with pytest.raises(OutputError, match="SecurityError"):
        write_all(t, settings(tmp_path, {"type": "markdown", "template": str(tpl)}))
    assert len(t.segments) == 5


def test_alias_applied_casefold(tmp_path):
    t = make_transcript()
    s = settings(
        tmp_path, {"type": "markdown"}, {"type": "json"}, aliases={"ANNA": "Anna K.", "speaker 1": "Guest"}
    )
    md, js = write_all(t, s)
    text = md.read_text(encoding="utf-8")
    assert "**Anna K.**" in text and "**Guest**" in text and "**Anna**" not in text
    assert "participants: [Alex, Anna K., Guest]" in text
    assert [sp["name"] for sp in json.loads(js.read_text(encoding="utf-8"))["speakers"]] == [
        "Alex",
        "Anna K.",
        "Guest",
    ]


def test_frontmatter_quotes_what_yaml_would_misread(tmp_path):
    t = make_transcript(
        meeting_code="123-456",
        title="a: b",
        speakers=[Speaker(id="me", name="Smith, John: PM", is_self=True)],
        segments=[Segment(speaker_id="me", start_ms=0, end_ms=1000, text="hi")],
    )
    [path] = write_all(t, settings(tmp_path))
    text = path.read_text(encoding="utf-8")
    assert 'meeting_code: "123-456"' in text
    assert 'participants: ["Smith, John: PM"]' in text


def test_filename_placeholders_use_local_time():
    t = make_transcript(title="Standup")
    name = render_filename("{date} {time} {platform} {title} {code} {session}", t, "md")
    assert name == "2026-12-03 1405 meet Standup abc-defg-hij s-1.md"


def test_unknown_filename_placeholder_is_an_error(tmp_path):
    s = Settings(outputs=[OutputSettings(type="markdown", dir=str(tmp_path), filename="{nope}")])
    with pytest.raises(OutputError, match="nope"):
        write_all(make_transcript(), s)


@pytest.mark.parametrize(
    "title", ["a/b:c", "..", "   ", "", "Sync 🎉🚀", "x" * 300, "ж" * 300, "CON", "../../etc/passwd"]
)
def test_filename_sanitized_and_unique(tmp_path, title):
    t = make_transcript(title=title)
    s = Settings(outputs=[OutputSettings(type="markdown", dir=str(tmp_path / "out"), filename="{title}")])
    first = write_all(t, s)[0]
    name = first.name
    assert 0 < len(name) <= MAX_NAME_CHARS and len(name.encode()) <= 255
    assert (
        "/" not in name and "\\" not in name and not name.startswith(".") and first.parent == tmp_path / "out"
    )
    assert first.read_text(encoding="utf-8").startswith("---\n")
    second = write_all(t, s)[0]  # same name again, no manifest: a different file
    assert second != first and second.name.endswith(" (2).md") and len(second.name) <= MAX_NAME_CHARS
    assert first.exists() and second.exists()


def test_specific_sanitized_names():
    t = make_transcript(title="a/b:c")
    assert render_filename("{title}", t, "md") == "a b c.md"
    assert render_filename("{title}", make_transcript(title=".."), "md") == "transcript.md"
    assert render_filename("{date} {title}", make_transcript(title=""), "md") == "2026-12-03.md"


def test_reprocessing_overwrites_its_own_files(tmp_path):
    manifest = tmp_path / "outputs.json"
    s = settings(tmp_path, {"type": "markdown"}, {"type": "json"})
    first = write_all(make_transcript(), s, manifest)
    second = write_all(make_transcript(title="Weekly sync"), s, manifest)
    assert first == second
    assert sorted(p.name for p in (tmp_path / "out").iterdir()) == sorted(p.name for p in first)
    # a foreign file with the same name is still protected from a different session
    other = make_transcript(session_id="s-2")
    third = write_all(other, s, tmp_path / "other-outputs.json")
    assert [p.name.endswith(" (2).md") or p.name.endswith(" (2).json") for p in third] == [True, True]


def test_reprocessing_after_the_file_was_deleted_writes_a_fresh_one(tmp_path):
    manifest = tmp_path / "outputs.json"
    s = settings(tmp_path)
    [first] = write_all(make_transcript(), s, manifest)
    first.unlink()
    assert write_all(make_transcript(), s, manifest) == [first]


def test_two_outputs_with_the_same_name_do_not_clash(tmp_path):
    s = settings(tmp_path, {"type": "markdown"}, {"type": "markdown"})
    a, b = write_all(make_transcript(), s)
    assert a != b and b.name.endswith(" (2).md")


def test_unwritable_dir_raises_clear_error(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    s = Settings(outputs=[OutputSettings(type="markdown", dir=str(blocker / "sub"))])
    with pytest.raises(OutputError) as err:
        write_all(make_transcript(), s)
    assert str(blocker / "sub") in str(err.value)


@pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0, reason="needs POSIX permissions and a non-root user"
)
def test_read_only_dir_names_the_path(tmp_path):
    ro = tmp_path / "ro"
    ro.mkdir()
    ro.chmod(0o500)
    try:
        with pytest.raises(OutputError, match=str(ro)):
            write_all(make_transcript(), Settings(outputs=[OutputSettings(type="markdown", dir=str(ro))]))
    finally:
        ro.chmod(0o700)


def test_one_failing_output_does_not_stop_the_others(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    s = Settings(
        outputs=[
            OutputSettings(type="markdown", dir=str(blocker)),
            OutputSettings(type="json", dir=str(tmp_path / "out")),
            OutputSettings(type="pdf", dir=str(tmp_path / "out")),
        ]
    )
    with pytest.raises(OutputError) as err:
        write_all(make_transcript(), s)
    assert [f[0] for f in err.value.failures] == ["markdown", "pdf"]
    assert str(blocker) in str(err.value) and "pdf" in str(err.value)
    assert [p.suffix for p in err.value.written] == [".json"] and err.value.written[0].exists()


def test_missing_dirs_are_created_and_home_expanded(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))  # Windows: what ~ means there
    s = Settings(outputs=[OutputSettings(type="markdown", dir="~/a/b/c")])
    [path] = write_all(make_transcript(), s)
    assert path.parent == tmp_path / "a" / "b" / "c" and path.is_file()


def test_files_are_utf8_lf_and_leave_no_temp_files(tmp_path):
    t = make_transcript(title="Привет мир")
    [path] = write_all(t, settings(tmp_path))
    raw = path.read_bytes()
    assert b"\r" not in raw and "Привет мир".encode() in raw and raw.endswith(b"\n")
    assert [p.name for p in path.parent.iterdir()] == [path.name]


def test_empty_transcript_still_renders(tmp_path):
    t = make_transcript(speakers=[], segments=[], title="", meeting_code="", ended_at=None, coverage=0.0)
    [path] = write_all(t, settings(tmp_path))
    text = path.read_text(encoding="utf-8")
    assert "participants: []" in text and "# Untitled call" in text and 'meeting_code: ""' in text


# ---- fix round 1 -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "title",
    ["NUL.backup", "con.txt", "CON", "nul ", "COM¹", "lpt³.log", "com5.old.v2", "CONIN$", "Aux. x", "prn"],
)
def test_windows_reserved_names_are_neutralized_even_with_an_extension(title):
    name = render_filename("{title}", make_transcript(title=title), "md")
    assert name.startswith("transcript ") and name.endswith(".md")


def test_reserved_word_inside_a_longer_name_is_left_alone():
    assert render_filename("{title}", make_transcript(title="nulled.md"), "md") == "nulled.md.md"
    assert render_filename("{date} {title}", make_transcript(title="NUL"), "md") == "2026-12-03 NUL.md"


def test_format_and_bidi_controls_are_stripped_from_filenames():
    t = make_transcript(title="report‮txt.md‎⁦x﻿")
    name = render_filename("{title}", t, "md")
    assert name == "reporttxt.mdx.md"


def test_maximal_name_keeps_every_file_in_the_dir_within_255_bytes(tmp_path, monkeypatch):
    t = make_transcript(title="🎉" * 300)
    s = Settings(outputs=[OutputSettings(type="markdown", dir=str(tmp_path / "out"), filename="{title}")])
    seen: list[str] = []
    real_link = os.link

    def spy(src, dst, *a, **k):
        seen.extend([Path(src).name, Path(dst).name])
        return real_link(src, dst, *a, **k)

    monkeypatch.setattr("pleed.outputs.base.os.link", spy)
    for _ in range(3):
        write_all(t, s)
    assert seen and all(len(n.encode()) <= 255 for n in seen)
    assert all(len(p.name.encode()) <= 255 for p in (tmp_path / "out").iterdir())
    assert len(list((tmp_path / "out").iterdir())) == 3


def test_a_file_created_between_naming_and_publishing_is_never_clobbered(tmp_path, monkeypatch):
    s = settings(tmp_path)
    out = tmp_path / "out"
    out.mkdir()
    victim = out / "2026-12-03 1405 meet Weekly sync.md"
    real_link = os.link
    calls = []

    def racing(src, dst, *a, **k):
        if not calls:  # the user's sync client drops the file right now
            victim.write_text("precious", encoding="utf-8")
        calls.append(dst)
        return real_link(src, dst, *a, **k)

    monkeypatch.setattr("pleed.outputs.base.os.link", racing)
    [path] = write_all(make_transcript(), s)
    assert victim.read_text(encoding="utf-8") == "precious"
    assert path.name == "2026-12-03 1405 meet Weekly sync (2).md" and path.read_text("utf-8").startswith(
        "---"
    )
    assert [p.name for p in out.iterdir() if p.name.startswith(".")] == []


def test_without_hard_links_it_falls_back_to_a_rename(tmp_path, monkeypatch):
    def no_links(*a, **k):
        raise OSError(errno.EPERM, "Operation not permitted")

    monkeypatch.setattr("pleed.outputs.base.os.link", no_links)
    [path] = write_all(make_transcript(), settings(tmp_path))
    assert path.read_text(encoding="utf-8") == GOLDEN.read_text(encoding="utf-8")
    [second] = write_all(make_transcript(), settings(tmp_path))
    assert second.name.endswith(" (2).md")
    assert [p.name for p in path.parent.iterdir() if p.name.startswith(".")] == []


def test_a_real_link_error_is_reported_not_swallowed(tmp_path, monkeypatch):
    def broken(*a, **k):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr("pleed.outputs.base.os.link", broken)
    with pytest.raises(OutputError, match="No space left"):
        write_all(make_transcript(), settings(tmp_path))
    assert [p.name for p in (tmp_path / "out").iterdir()] == []


def two_sessions(tmp_path):
    """Session A wrote a file; it is deleted; session B (other content) takes the same name."""
    s = settings(tmp_path)
    a = make_transcript()
    b = make_transcript(session_id="s-2", model="other-model")
    [a_file] = write_all(a, s, tmp_path / "a-outputs.json")
    a_file.unlink()
    [b_file] = write_all(b, s, tmp_path / "b-outputs.json")
    assert b_file == a_file
    return s, a, b_file


def test_rerun_after_delete_does_not_overwrite_another_sessions_file(tmp_path):
    s, a, b_file = two_sessions(tmp_path)
    before = b_file.read_bytes()
    [again] = write_all(a, s, tmp_path / "a-outputs.json")
    assert b_file.read_bytes() == before
    assert again != b_file and again.name.endswith(" (2).md")
    # and the next re-run of A reuses its own new file
    assert write_all(a, s, tmp_path / "a-outputs.json") == [again]


def test_a_file_edited_by_the_user_is_not_overwritten_on_rerun(tmp_path):
    s = settings(tmp_path)
    manifest = tmp_path / "outputs.json"
    [first] = write_all(make_transcript(), s, manifest)
    first.write_text("my own notes", encoding="utf-8")
    [second] = write_all(make_transcript(), s, manifest)
    assert first.read_text(encoding="utf-8") == "my own notes" and second != first


@pytest.mark.parametrize(
    "mutate",
    [
        lambda entry, tmp: {**entry, "path": str(tmp / "out" / "other.md")},  # someone else's file
        lambda entry, tmp: {**entry, "path": str(tmp / "elsewhere" / "x.md")},  # outside the dir
        lambda entry, tmp: {**entry, "path": str(tmp / "out" / ".hidden.md")},
        lambda entry, tmp: {**entry, "path": str(tmp / "out" / "notes.txt")},  # wrong extension
        lambda entry, tmp: {**entry, "path": str(tmp / "out" / ".." / "out" / "other.md")},
        lambda entry, tmp: {"path": entry["path"]},  # no hash at all
        lambda entry, tmp: "garbage",
    ],
)
def test_tampered_manifest_entries_never_make_a_foreign_file_overwritable(tmp_path, mutate):
    s = settings(tmp_path)
    out = tmp_path / "out"
    out.mkdir()
    for name in ("other.md", ".hidden.md", "notes.txt"):
        (out / name).write_text("foreign", encoding="utf-8")
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "elsewhere" / "x.md").write_text("foreign", encoding="utf-8")
    manifest = tmp_path / "outputs.json"
    [first] = write_all(make_transcript(), s, manifest)
    data = json.loads(manifest.read_text(encoding="utf-8"))
    data["0:markdown"] = mutate(data["0:markdown"], tmp_path)
    manifest.write_text(json.dumps(data), encoding="utf-8")
    [second] = write_all(make_transcript(), s, manifest)
    for name in ("other.md", ".hidden.md", "notes.txt"):
        assert (out / name).read_text(encoding="utf-8") == "foreign"
    assert (tmp_path / "elsewhere" / "x.md").read_text(encoding="utf-8") == "foreign"
    assert second.parent == out and second != first  # a fresh file, the first stays


def test_a_manifest_that_is_not_json_is_ignored(tmp_path):
    manifest = tmp_path / "outputs.json"
    manifest.write_text("{not json", encoding="utf-8")
    [path] = write_all(make_transcript(), settings(tmp_path), manifest)
    assert path.is_file() and "sha256" in json.loads(manifest.read_text(encoding="utf-8"))["0:markdown"]


def test_lone_surrogates_are_replaced_not_fatal(tmp_path):
    t = make_transcript(
        title="bad \ud800 title",
        segments=[Segment(speaker_id="me", start_ms=0, end_ms=1000, text="oops \udc80 text")],
    )
    md, js = write_all(t, settings(tmp_path, {"type": "markdown"}, {"type": "json"}))
    assert "bad � title" in md.name or "bad title" in md.name
    assert "oops � text" in md.read_text(encoding="utf-8")
    assert "oops � text" in js.read_text(encoding="utf-8")


def test_an_unexpected_error_in_one_output_is_reported_and_the_rest_still_written(tmp_path):
    t = make_transcript(started_at=10**20)  # no such date
    manifest = tmp_path / "outputs.json"
    s = settings(tmp_path, {"type": "markdown"}, {"type": "json", "filename": "plain"})
    with pytest.raises(OutputError) as err:
        write_all(t, s, manifest)
    assert [f[0] for f in err.value.failures] == ["markdown"]  # the JSON name has no date in it
    # the date overflows: OverflowError on POSIX, OSError (EINVAL) from the Windows C runtime
    assert any(word in err.value.failures[0][2] for word in ("too large", "Invalid argument"))
    assert [p.name for p in err.value.written] == ["plain.json"]
    assert "1:json" in json.loads(manifest.read_text(encoding="utf-8"))


def test_a_non_os_exception_is_reported_with_its_name(tmp_path, monkeypatch):
    def boom(self, transcript, settings, aliases):
        raise RuntimeError("boom")

    monkeypatch.setattr("pleed.outputs.markdown.MarkdownWriter.render", boom)
    manifest = tmp_path / "outputs.json"
    s = settings(tmp_path, {"type": "markdown"}, {"type": "json"})
    with pytest.raises(OutputError) as err:
        write_all(make_transcript(), s, manifest)
    assert err.value.failures == [("markdown", str(tmp_path / "out"), "RuntimeError: boom")]
    assert len(err.value.written) == 1 and manifest.exists()


def test_yaml_escapes_del_and_c1_controls(tmp_path):
    t = make_transcript(meeting_code="a\x7f\x80\x9fb")
    text = write_all(t, settings(tmp_path))[0].read_text(encoding="utf-8")
    assert 'meeting_code: "a\\u007f\\u0080\\u009fb"' in text
    assert not any(ch in text for ch in "\x7f\x80\x9f")


# ---- overlap and unattributed speakers ----


def mixed_transcript(**changes) -> Transcript:
    return make_transcript(
        **{
            "speakers": [
                Speaker(id="anna", name="Anna", attribution="mixed"),
                Speaker(
                    id="overlap:anna+boris",
                    name="Anna + Boris",
                    attribution="overlap",
                    members=["anna", "boris"],
                ),
                Speaker(id="boris", name="Boris", attribution="mixed"),
                Speaker(id="unattributed", name="Unattributed", attribution="unresolved"),
            ],
            "segments": [
                Segment(speaker_id="anna", start_ms=1000, end_ms=3000, text="Hello."),
                Segment(speaker_id="overlap:anna+boris", start_ms=4000, end_ms=5000, text="Both at once."),
                Segment(speaker_id="boris", start_ms=6000, end_ms=7000, text="Right."),
                Segment(speaker_id="unattributed", start_ms=8000, end_ms=9000, text="Who was that?"),
            ],
            **changes,
        }
    )


def test_pseudo_speakers_are_not_participants(tmp_path):
    md, txt = write_all(mixed_transcript(), settings(tmp_path, {"type": "markdown"}, {"type": "txt"}))
    assert "participants: [Anna, Boris]" in md.read_text(encoding="utf-8")
    assert "Participants: Anna, Boris\n" in txt.read_text(encoding="utf-8")
    assert "**Anna + Boris**\nBoth at once." in md.read_text(encoding="utf-8")
    assert "[00:00:08] Unattributed: Who was that?" in txt.read_text(encoding="utf-8")


def test_aliases_apply_to_overlap_members(tmp_path):
    s = settings(
        tmp_path,
        {"type": "markdown"},
        {"type": "srt"},
        {"type": "json"},
        aliases={"anna": "Анна Петрова"},
    )
    md, srt, js = write_all(mixed_transcript(), s)
    assert "**Анна Петрова + Boris**" in md.read_text(encoding="utf-8")
    assert "Анна Петрова + Boris: Both at once." in srt.read_text(encoding="utf-8")
    speakers = json.loads(js.read_text(encoding="utf-8"))["speakers"]
    group = next(sp for sp in speakers if sp["id"] == "overlap:anna+boris")
    assert group["name"] == "Анна Петрова + Boris" and group["members"] == ["anna", "boris"]


def test_a_member_missing_from_the_speakers_is_shown_by_its_id(tmp_path):
    t = mixed_transcript(speakers=[mixed_transcript().speakers[1]])
    assert write_all(t, settings(tmp_path))[0].read_text(encoding="utf-8").count("**anna + boris**") == 1


def test_json_round_trips_the_members(tmp_path):
    t = mixed_transcript()
    [path] = write_all(t, settings(tmp_path, {"type": "json"}))
    assert Transcript.model_validate_json(path.read_text(encoding="utf-8")) == t


# ---- the refine header line -------------------------------------------------------------------


def refined(status: str, language: str = "ru", **info) -> Transcript:
    from pleed.model import RefineInfo

    fields = {"provider": "Claude Code", "model": "haiku", "edits": 14, "chunks": 9, "chunks_done": 9}
    return make_transcript(language=language, refine=RefineInfo(status=status, **{**fields, **info}))


def header(t: Transcript, tmp_path: Path) -> list[str]:
    [path] = write_all(t, settings(tmp_path))
    lines = path.read_text(encoding="utf-8").split("\n")
    at = lines.index("# Weekly sync")
    assert lines[at + 1] == ""
    return lines[: at - 1], lines[at + 2]


@pytest.mark.parametrize(
    ("t", "line"),
    [
        (refined("refined"), "Улучшено ИИ (haiku через Claude Code), 14 правок"),
        (refined("refined", edits=1), "Улучшено ИИ (haiku через Claude Code), 1 правка"),
        (refined("refined", edits=22), "Улучшено ИИ (haiku через Claude Code), 22 правки"),
        (refined("refined", edits=11), "Улучшено ИИ (haiku через Claude Code), 11 правок"),
        (refined("refined", model=""), "Улучшено ИИ (через Claude Code), 14 правок"),
        (
            refined("partial", chunks_done=6, reason="лимит времени"),
            "Улучшено ИИ частично (haiku через Claude Code), 14 правок; 3 из 9 частей без ИИ (лимит времени)",
        ),
        (
            refined("partial", chunks=21, chunks_done=20, reason=None),
            "Улучшено ИИ частично (haiku через Claude Code), 14 правок; 1 из 21 части без ИИ",
        ),
        (refined("fallback", edits=0, reason="ключ отклонён"), "Без ИИ: ключ отклонён"),
        (refined("fallback", edits=0, reason=None), "Без ИИ"),
        (refined("reverted"), "Без ИИ: правки ИИ отменены"),
        (refined("refined", "en", edits=1), "Refined by AI (haiku via Claude Code), 1 edit"),
        (refined("refined", None), "Refined by AI (haiku via Claude Code), 14 edits"),
        (
            refined("partial", "en", chunks_done=8, reason="time limit"),
            "Partly refined by AI (haiku via Claude Code), 14 edits; 1 of 9 parts without AI (time limit)",
        ),
        (refined("fallback", "en", reason="Codex was not found"), "Without AI: Codex was not found"),
        (refined("reverted", "en"), "Without AI: AI edits reverted"),
    ],
)
def test_refine_header_line_per_status(tmp_path, t, line):
    _, shown = header(t, tmp_path)
    assert shown == line


def test_refine_in_the_frontmatter(tmp_path):
    front, _ = header(refined("partial", provider="Codex", model="gpt-6-luna (low)", edits=3), tmp_path)
    at = front.index("refine:")
    assert front[at + 1 : at + 5] == [
        "  status: partial",
        "  provider: Codex",
        "  model: gpt-6-luna (low)",
        "  edits: 3",
    ]


def test_refine_line_is_escaped(tmp_path):
    _, shown = header(refined("fallback", reason="run `claude` once *now*"), tmp_path)
    assert shown == "Без ИИ: run \\`claude\\` once \\*now\\*"


def test_no_refine_line_or_frontmatter_without_refine(tmp_path):
    [path] = write_all(make_transcript(), settings(tmp_path))
    text = path.read_text(encoding="utf-8")
    assert "refine" not in text and "ИИ" not in text and "AI" not in text


# --- what the transcript lacks ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("language", "expected"),
    [
        (
            "ru",
            [
                "> Внимание: 2 мин 34 с речи без имени, площадка не сообщила, кто говорит "
                "(подписано 84% речи). В тексте это «Не определён». "
                "Обрывки короче секунды в текст не вошли: 14 с",
                "> Внимание: с 00:11:00 до 00:15:00 запись прерывалась, 4 мин разговора нет",
                "> Внимание: запись оборвалась на 00:20:00, разговор мог продолжаться дальше",
            ],
        ),
        (
            "en",
            [
                "> Warning: 2 min 34 s of speech has no name, the platform did not say who spoke "
                '(84% of the speech is named). It is marked "Unattributed" in the text. '
                "Scraps shorter than a second were left out: 14 s",
                "> Warning: the recording broke off from 00:11:00 to 00:15:00, 4 min is missing",
                "> Warning: the recording broke off at 00:20:00, the call may have gone on",
            ],
        ),
    ],
)
def test_markdown_warns_about_unnamed_speech_and_holes(tmp_path, language, expected):
    stats = {
        "unattributed_s": 140.0,
        "unattributed_dropped_s": 14.0,
        "recording_gaps": [[660_000, 900_000]],
        "cut_off_ms": 1_200_000,
    }
    (path,) = write_all(make_transcript(language=language, stats=stats), settings(tmp_path), None)
    text = path.read_text(encoding="utf-8")
    assert [line for line in text.splitlines() if line.startswith(">")] == expected
    assert text.index("# Weekly sync") < text.index(expected[0]) < text.index("**Alex**")


def test_markdown_does_not_warn_about_a_few_seconds(tmp_path):
    stats = {"unattributed_s": 2.0, "unattributed_dropped_s": 1.5, "recording_gaps": "damaged"}
    (path,) = write_all(make_transcript(stats=stats), settings(tmp_path), None)
    assert "Warning" not in path.read_text(encoding="utf-8")
