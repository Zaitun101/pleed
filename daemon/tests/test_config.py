import tomllib

import pytest
from pydantic import ValidationError

from pleed import config, paths


def test_defaults_roundtrip():
    s = config.load()
    first = config.path().read_text()
    config.save(config.load())
    assert config.path().read_text() == first
    assert tomllib.loads(first)  # valid TOML

    assert s.server.port == 47811
    assert s.platforms["meet"].start == "ask"
    assert set(s.platforms) == {"meet", "telemost", "discord", "zoom"}
    assert [o.type for o in s.outputs] == ["markdown", "json"]
    assert all(o.dir == str(paths.default_output_dir()) for o in s.outputs)
    assert s.recording.keep_audio is True and s.recording.retention_days == 30
    assert s.transcription.engines == ["auto"]
    assert s.general.language == "auto"


def test_load_creates_file_with_defaults():
    assert not config.path().exists()
    config.load()
    assert config.path().exists()
    assert config.path().parent == paths.config_dir()


def test_invalid_start_mode_rejected():
    with pytest.raises(ValidationError) as exc:
        config.Settings.model_validate({"platforms": {"meet": {"start": "sometimes"}}})
    assert "platforms.meet.start" in str(exc.value)


def test_invalid_start_mode_in_file_rejected():
    config.load()
    config.path().write_text('[platforms.meet]\nstart = "sometimes"\n')
    with pytest.raises(ValidationError, match="start"):
        config.load()


def test_partial_platforms_keep_other_defaults():
    config.load()
    config.path().write_text('[platforms.meet]\nstart = "always"\n')
    s = config.load()
    assert s.platforms["meet"].start == "always"
    assert s.platforms["zoom"].start == "ask"


def test_unknown_keys_preserved():
    config.load()
    config.path().write_text(
        '[future]\nflag = true\n[future.nested]\nname = "x"\n\n[server]\nport = 47811\nextra_knob = 3\n'
    )
    config.save(config.load())
    data = tomllib.loads(config.path().read_text())
    assert data["future"] == {"flag": True, "nested": {"name": "x"}}
    assert data["server"]["extra_knob"] == 3


def test_hooks_none_values_omitted():
    config.save(config.load())
    data = tomllib.loads(config.path().read_text())
    assert "run_command" not in data.get("hooks", {})
    assert config.load().hooks.run_command is None


@pytest.mark.parametrize("bad", ["relative/dir", "out", "", "./x"])
def test_output_dir_must_be_absolute_or_home_relative(bad):
    with pytest.raises(ValidationError) as exc:
        config.Settings.model_validate({"outputs": [{"type": "markdown", "dir": bad}]})
    assert "absolute" in str(exc.value)


def test_output_dir_absolute_and_tilde_are_accepted(tmp_path):
    s = config.Settings.model_validate(
        {"outputs": [{"type": "markdown", "dir": str(tmp_path)}, {"type": "json", "dir": "~/notes"}]}
    )
    assert [o.dir for o in s.outputs] == [str(tmp_path), "~/notes"]


@pytest.mark.parametrize("port", [0, -1, 65536, 100000])
def test_server_port_out_of_range_rejected(port):
    with pytest.raises(ValidationError, match="server.port"):
        config.Settings.model_validate({"server": {"port": port}})


@pytest.mark.parametrize("port", [1, 47811, 65535])
def test_server_port_in_range_accepted(port):
    assert config.Settings.model_validate({"server": {"port": port}}).server.port == port


def test_retention_days_zero_is_allowed_negative_is_not():
    """0 = remove the audio as soon as the session is done (see retention.sweep)."""
    assert config.Settings.model_validate({"recording": {"retention_days": 0}}).recording.retention_days == 0
    with pytest.raises(ValidationError, match="retention_days"):
        config.Settings.model_validate({"recording": {"retention_days": -1}})


def test_save_flushes_the_file_to_disk_before_the_rename(monkeypatch):
    """A power cut right after ``save`` must not leave an empty config.toml behind."""
    import os

    calls: list[str] = []
    real_fsync, real_replace = os.fsync, os.replace

    def fsync(fd):
        calls.append("fsync")
        real_fsync(fd)

    def replace(src, dst):
        calls.append("replace")
        real_replace(src, dst)

    monkeypatch.setattr(config.os, "fsync", fsync)
    monkeypatch.setattr(config.os, "replace", replace)
    config.save(config.Settings())
    assert "replace" in calls
    assert calls.index("fsync") < calls.index("replace")  # the data is on disk before the swap
    assert calls.count("fsync") >= 2 or os.name == "nt"  # and the directory entry after it
    assert calls[-1] == "fsync" or os.name == "nt"


def test_save_works_where_a_directory_cannot_be_synced(monkeypatch):
    import os
    import stat

    real_fsync = os.fsync
    synced: list[int] = []

    def fsync(fd):
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            raise OSError(22, "Invalid argument")  # some filesystems refuse fsync on a directory
        synced.append(fd)
        real_fsync(fd)

    monkeypatch.setattr(config.os, "fsync", fsync)
    config.save(config.Settings())
    assert synced
    assert config.load() == config.Settings()


def test_a_step1_run_command_that_does_not_split_keeps_the_config_loadable(caplog):
    hooks_cfg = config.Hooks.model_validate({"run_command": "notify 'unbalanced"})
    assert hooks_cfg.run_command == ["notify 'unbalanced"]  # runs (and fails) visibly, as one program name
    assert "run_command" in caplog.text


# ---- AI refine and glossary ------------------------------------------------------------


def test_refine_defaults_off():
    s = config.Settings()
    assert s.refine.enabled is False and s.refine.provider == "claude-code" and s.refine.model is None
    assert s.refine.timeout_s == 1800 and s.glossary == [] and s.transcription.keep_reactions is False
    assert s.glossary_dismissed == []


def test_refine_command_string_is_split():
    assert config.Refine(command="llm -m gpt").command == ["llm", "-m", "gpt"]
    assert config.Refine(command=["llm", "-m", "gpt"]).command == ["llm", "-m", "gpt"]
    assert config.Refine(command="").command is None


def test_refine_preset_must_be_a_known_one():
    assert config.Refine(preset=None).preset is None
    for name in config.REFINE_PRESETS:
        assert config.Refine(preset=name).preset == name
    with pytest.raises(ValidationError):
        config.Refine(preset="evil")


def test_refine_endpoint_preset_and_custom():
    assert config.Refine(preset="ollama").endpoint() == "http://localhost:11434/v1"
    assert config.Refine(preset="ollama", base_url="http://x:1/v1").endpoint() == "http://x:1/v1"
    assert config.Refine().endpoint() is None


def test_glossary_terms_unique_case_insensitive():
    with pytest.raises(ValidationError):
        config.Settings(glossary=[{"term": "Fast Sell"}, {"term": "fast sell "}])


def test_glossary_entry_is_cleaned():
    entry = config.GlossaryEntry(term="  Fast Sell ", variants=[" фастсел", "", "фастсел", "  ", "fast cell"])
    assert entry.term == "Fast Sell" and entry.variants == ["фастсел", "fast cell"]
    for bad in ("", "   ", "x" * 81):
        with pytest.raises(ValidationError):
            config.GlossaryEntry(term=bad)


@pytest.mark.parametrize("model", ["haiku; rm -rf /", "", "a b", "x" * 101, "--foo", "-m", ".hidden", "/abs"])
def test_bad_refine_model_rejected(model):
    with pytest.raises(ValidationError):
        config.Refine(model=model)


def test_glossary_variant_limits():
    assert config.GlossaryEntry(term="x", variants=["y" * 80]).variants == ["y" * 80]
    with pytest.raises(ValidationError):
        config.GlossaryEntry(term="x", variants=["y" * 81])
    names = [f"v{i}" for i in range(20)]
    assert config.GlossaryEntry(term="x", variants=names).variants == names
    with pytest.raises(ValidationError):
        config.GlossaryEntry(term="x", variants=[*names, "one more"])


@pytest.mark.parametrize("model", ["haiku", "luna", "gpt-4.1-mini", "anthropic/claude-3.5:free", "opus[1m]"])
def test_refine_model_pattern_accepts_real_names(model):
    assert config.Refine(model=model).model == model


def test_refine_effort_and_timeout_bounds():
    assert config.Refine(effort="low").effort == "low"
    for bad in ({"effort": "high"}, {"timeout_s": 59}, {"provider": "other"}):
        with pytest.raises(ValidationError):
            config.Refine(**bad)


def test_refine_and_glossary_survive_save_and_load():
    s = config.Settings(
        refine={"enabled": True, "provider": "codex", "model": "luna", "effort": "low", "command": "a b"},
        glossary=[{"term": "Fast Sell", "variants": ["фастсел"]}],
        glossary_dismissed=["noise"],
        transcription={"keep_reactions": True},
    )
    config.save(s)
    again = config.load()
    assert again.refine == s.refine and again.glossary == s.glossary
    assert again.glossary_dismissed == ["noise"] and again.transcription.keep_reactions is True
