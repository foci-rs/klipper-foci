"""Tests for the retired-option filter used by the config migration."""

import importlib.util
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "migrate_config.py"
_spec = importlib.util.spec_from_file_location("migrate_config", SCRIPT)
config_migrate = importlib.util.module_from_spec(_spec)
sys.modules["migrate_config"] = config_migrate
_spec.loader.exec_module(config_migrate)

RETIRED_GLOBAL_ONLY = config_migrate.RETIRED_GLOBAL_ONLY
RETIRED_KEYS = config_migrate.RETIRED_KEYS
MigrationError = config_migrate.MigrationError
Removal = config_migrate.Removal
main = config_migrate.main
migrate = config_migrate.migrate
resolve_config_files = config_migrate.resolve_config_files
strip_retired = config_migrate.strip_retired

MARKER = "#*# <---------------------- SAVE_CONFIG ---------------------->\n"


def test_removes_retired_key_in_foci_section():
    text = "[foci stepper_x]\nrun_current: 2.3\nautotune_status: tuned\n"
    out, removals = strip_retired(text)
    assert out == "[foci stepper_x]\nrun_current: 2.3\n"
    assert removals == [Removal("foci stepper_x", "autotune_status", 3)]


def test_accepts_equals_and_spacing_forms():
    text = "[foci stepper_x]\ncommissioned_velocity_p = 1152\ncommissioned_velocity_i:0\n"
    out, removals = strip_retired(text)
    assert out == "[foci stepper_x]\n"
    assert [r.key for r in removals] == ["commissioned_velocity_p", "commissioned_velocity_i"]


def test_removes_continuation_lines_with_key():
    text = "[foci stepper_x]\nautotune_d_eq_q:\n\t1\n\t2\nrun_current: 2\n"
    out, removals = strip_retired(text)
    assert out == "[foci stepper_x]\nrun_current: 2\n"
    assert removals == [Removal("foci stepper_x", "autotune_d_eq_q", 2)]


def test_keeps_comments_blank_lines_and_other_sections():
    text = (
        "[foci stepper_x]\n"
        "autotune_status: a\n"
        "# note\n"
        "\n"
        "run_current: 2\n"
        "[autotune_tmc stepper_z]\n"
        "autotune_status: x\n"
        "[foci_tune]\n"
        "autotune_status: y\n"
    )
    out, removals = strip_retired(text)
    assert out == text.replace("autotune_status: a\n", "", 1)
    assert removals == [Removal("foci stepper_x", "autotune_status", 2)]


def test_mode_removed_only_in_bare_foci_section():
    text = "[foci]\nmode: x\n[foci stepper_x]\nmode: x\n"
    out, removals = strip_retired(text)
    assert out == "[foci]\n[foci stepper_x]\nmode: x\n"
    assert removals == [Removal("foci", "mode", 2)]
    assert frozenset({"mode"}) == RETIRED_GLOBAL_ONLY
    assert "mode" not in RETIRED_KEYS


def test_exact_names_only():
    text = (
        "[foci stepper_x]\n"
        "autotune_status_x: 1\n"
        "Autotune_Status: 1\n"
        "identified_r_count_milli: 1\n"
        "identified_l_source: 1\n"
        "identified_current_gains_tier: 1\n"
    )
    assert strip_retired(text) == (text, [])


def test_save_config_block_keys_removed_with_prefix_preserved():
    text = (
        "[foci stepper_x]\nrun_current: 1\n\n"
        + MARKER
        + "#*#\n#*# [foci stepper_x]\n"
        + "#*# autotune_status = tuned\n"
        + "#*# pid_flux_p = 256\n"
        + "#*# autotune_d_eq_q = 1\n"
        + "#*#\t2\n"
    )
    out, removals = strip_retired(text)
    assert out == (
        "[foci stepper_x]\nrun_current: 1\n\n"
        + MARKER
        + "#*#\n#*# [foci stepper_x]\n"
        + "#*# pid_flux_p = 256\n"
    )
    assert [r.key for r in removals] == ["autotune_status", "autotune_d_eq_q"]
    assert [r.line for r in removals] == [7, 9]


def test_empty_foci_section_in_block_loses_header_and_spacer():
    text = (
        MARKER
        + "#*#\n#*# [foci stepper_x]\n"
        + "#*# autotune_status = tuned\n"
        + "#*#\n"
        + "#*# [stepper_y]\n"
        + "#*# position_endstop = 1\n"
    )
    out, _ = strip_retired(text)
    assert out == MARKER + "#*#\n#*# [stepper_y]\n#*# position_endstop = 1\n"


def test_block_without_foci_sections_is_untouched():
    text = MARKER + "#*#\n#*# [bed_mesh default]\n" + "#*# points =\n#*#\t0.1, 0.2\n#*#\t0.3, 0.4\n"
    assert strip_retired(text) == (text, [])


def test_crlf_line_endings_preserved():
    text = "[foci stepper_x]\r\nautotune_status: a\r\nrun_current: 2\r\n"
    out, removals = strip_retired(text)
    assert out == "[foci stepper_x]\r\nrun_current: 2\r\n"
    assert removals == [Removal("foci stepper_x", "autotune_status", 2)]


def test_no_retired_keys_returns_identical_text_and_no_removals():
    text = "[printer]\nkinematics: corexy\n\n[foci stepper_x]\nrun_current: 2\n"
    assert strip_retired(text) == (text, [])


def test_header_with_trailing_comment_is_recognised():
    text = "[foci stepper_x]\n[tmc2209 stepper_x] # c\nstall_distance: 1\n"
    out, removals = strip_retired(text)
    assert out == text
    assert removals == []

    out, removals = strip_retired("[foci] # c\nmode: x\n")
    assert out == "[foci] # c\n"
    assert removals == [Removal("foci", "mode", 2)]


def test_header_with_trailing_comment_in_save_config_block():
    text = MARKER + "#*# [tmc2209 stepper_x] ; c\n#*# stall_distance: 1\n"
    text += "#*# [foci] # c\n#*# mode: x\n"
    out, removals = strip_retired(text)
    assert out == MARKER + "#*# [tmc2209 stepper_x] ; c\n#*# stall_distance: 1\n"
    assert removals == [Removal("foci", "mode", 5)]


def test_only_newlines_split_lines():
    text = "[foci]\n# a\x0c autotune_status: x\n# b\u2028 mode: y\nmode: x\n"
    out, removals = strip_retired(text)
    assert out == "[foci]\n# a\x0c autotune_status: x\n# b\u2028 mode: y\n"
    assert removals == [Removal("foci", "mode", 4)]


NOW = datetime(2026, 12, 8, 12, 0, 0, tzinfo=UTC)
STAMP = "20261208T120000Z"
DIRTY = "[foci stepper_x]\nrun_current: 2.3\nautotune_status: tuned\n"


def test_includes_followed_with_globs_nested_and_cycles(tmp_path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "printer.cfg").write_text(
        "[include a.cfg]\n[include sub/*.cfg]\n[include missing.cfg]\n"
        "#*# <---------------------- SAVE_CONFIG ---------------------->\n"
        "#*#\n#*# [include ignored.cfg]\n"
    )
    (tmp_path / "a.cfg").write_text("[include printer.cfg]\n")
    (tmp_path / "sub" / "b.cfg").write_text("[include c.cfg]\n")
    (tmp_path / "sub" / "c.cfg").write_text("[foci]\n")
    files, warnings = resolve_config_files(tmp_path / "printer.cfg")
    names = [f.name for f in files]
    assert names == ["printer.cfg", "a.cfg", "b.cfg", "c.cfg"]
    assert len(warnings) == 1
    assert "missing.cfg" in warnings[0]


def test_include_resolves_against_symlink_location_not_target(tmp_path):
    (tmp_path / "repo").mkdir()
    (tmp_path / "cfg").mkdir()
    (tmp_path / "repo" / "printer.cfg").write_text("[include foci.cfg]\n")
    (tmp_path / "cfg" / "printer.cfg").symlink_to(tmp_path / "repo" / "printer.cfg")
    (tmp_path / "cfg" / "foci.cfg").write_text(DIRTY)
    files, warnings = resolve_config_files(tmp_path / "cfg" / "printer.cfg")
    assert [f.parent.name for f in files] == ["repo", "cfg"]
    assert warnings == []
    results, _ = migrate(tmp_path / "cfg" / "printer.cfg", now=NOW)
    assert "autotune_status" not in (tmp_path / "cfg" / "foci.cfg").read_text()
    assert results[1].removals


def test_symlinked_directory_includes_siblings_and_visits_each_file_once(tmp_path):
    (tmp_path / "repo" / "config").mkdir(parents=True)
    (tmp_path / "repo" / "config" / "a.cfg").write_text("[include b.cfg]\n")
    (tmp_path / "repo" / "config" / "b.cfg").write_text(DIRTY)
    (tmp_path / "config").symlink_to(tmp_path / "repo" / "config")
    (tmp_path / "printer.cfg").write_text("[include config/a.cfg]\n[include config/b.cfg]\n")
    files, warnings = resolve_config_files(tmp_path / "printer.cfg")
    assert [f.name for f in files] == ["printer.cfg", "a.cfg", "b.cfg"]
    assert warnings == []


def test_symlinked_config_edits_target_and_backs_up_beside_it(tmp_path):
    (tmp_path / "real").mkdir()
    (tmp_path / "cfg").mkdir()
    target = tmp_path / "real" / "printer.cfg"
    target.write_text(DIRTY)
    link = tmp_path / "cfg" / "printer.cfg"
    link.symlink_to(target)
    results, _ = migrate(link, now=NOW)
    assert link.is_symlink()
    assert "autotune_status" not in target.read_text()
    assert results[0].backup == tmp_path / "real" / f"printer.cfg.bak-foci-0.5.0-{STAMP}"
    assert results[0].backup.read_text() == DIRTY
    assert list((tmp_path / "cfg").iterdir()) == [link]


def test_backup_equals_original_and_file_rewritten(tmp_path):
    cfg = tmp_path / "printer.cfg"
    original = DIRTY.replace("\n", "\r\n").encode()
    cfg.write_bytes(original)
    results, _ = migrate(cfg, now=NOW)
    backup = tmp_path / f"printer.cfg.bak-foci-0.5.0-{STAMP}"
    assert backup.read_bytes() == original
    assert cfg.read_bytes() == b"[foci stepper_x]\r\nrun_current: 2.3\r\n"
    assert results[0].removals == [Removal("foci stepper_x", "autotune_status", 3)]


def test_clean_file_not_backed_up_or_rewritten(tmp_path):
    cfg = tmp_path / "printer.cfg"
    cfg.write_text("[foci stepper_x]\nrun_current: 2.3\n")
    os.utime(cfg, (1_000_000, 1_000_000))
    results, _ = migrate(cfg, now=NOW)
    assert cfg.stat().st_mtime == 1_000_000
    assert sorted(p.name for p in tmp_path.iterdir()) == ["printer.cfg"]
    assert results[0].backup is None
    assert results[0].removals == []


def test_dry_run_reports_but_writes_nothing(tmp_path):
    cfg = tmp_path / "printer.cfg"
    cfg.write_text(DIRTY)
    results, _ = migrate(cfg, dry_run=True, now=NOW)
    assert cfg.read_text() == DIRTY
    assert sorted(p.name for p in tmp_path.iterdir()) == ["printer.cfg"]
    assert len(results[0].removals) == 1


def test_second_run_finds_nothing(tmp_path):
    cfg = tmp_path / "printer.cfg"
    cfg.write_text(DIRTY)
    migrate(cfg, now=NOW)
    results, _ = migrate(cfg, now=NOW)
    assert all(not r.removals and r.backup is None for r in results)


def test_failed_write_restores_already_replaced_files(tmp_path, monkeypatch):
    first = tmp_path / "printer.cfg"
    second = tmp_path / "extra.cfg"
    first.write_text("[include extra.cfg]\n" + DIRTY)
    second.write_text(DIRTY)
    first_original = first.read_bytes()
    real_replace = os.replace
    calls = []

    def flaky(src, dst):
        calls.append(dst)
        if len(calls) == 2:
            raise OSError("disk full")
        real_replace(src, dst)

    monkeypatch.setattr(config_migrate.os, "replace", flaky)
    with pytest.raises(MigrationError) as exc:
        migrate(first, now=NOW)
    assert "extra.cfg" in str(exc.value)
    assert first.read_bytes() == first_original
    assert second.read_text() == DIRTY
    assert (tmp_path / f"printer.cfg.bak-foci-0.5.0-{STAMP}").exists()
    assert (tmp_path / f"extra.cfg.bak-foci-0.5.0-{STAMP}").exists()


def test_main_reports_removals_and_stall_distance_warning(tmp_path, capsys):
    cfg = tmp_path / "printer.cfg"
    cfg.write_text("[foci stepper_x]\nstall_distance: 5\nautotune_status: tuned\n")
    assert main(["--config", str(cfg)]) == 0
    out = capsys.readouterr().out
    assert ".bak-foci-0.5.0-" in out
    assert "removed [foci stepper_x] stall_distance" in out
    assert "removed [foci stepper_x] autotune_status" in out
    stall_lines = [
        ln for ln in out.splitlines() if "stall_distance" in ln and "stall_ceiling_mm" in ln
    ]
    assert stall_lines and "stall_margin_mm" in stall_lines[0]


def test_main_on_missing_config_fails(tmp_path, capsys):
    assert main(["--config", str(tmp_path / "nope.cfg")]) != 0
    assert capsys.readouterr().err.strip()


def test_restore_failure_reports_write_and_restore_errors_and_leaves_no_temp_files(
    tmp_path, monkeypatch
):
    first = tmp_path / "printer.cfg"
    second = tmp_path / "extra.cfg"
    first.write_text("[include extra.cfg]\n" + DIRTY)
    second.write_text(DIRTY)
    real_replace = os.replace
    calls = []

    def failing_after_first(src, dst):
        calls.append(dst)
        if len(calls) == 1:
            real_replace(src, dst)
        elif len(calls) == 2:
            raise OSError("disk full")
        else:
            raise OSError("restore blocked")

    monkeypatch.setattr(config_migrate.os, "replace", failing_after_first)
    with pytest.raises(MigrationError) as exc:
        migrate(first, now=NOW)
    message = str(exc.value)
    assert f"cannot write {second.resolve()}: disk full" in message
    assert f"restore failed for {first.resolve()}" in message
    assert "restore blocked" in message
    leftovers = [p.name for p in tmp_path.iterdir() if p.suffix in (".restore", ".tmp")]
    assert leftovers == []


def test_main_prints_include_warnings_when_migration_fails(tmp_path, monkeypatch, capsys):
    cfg = tmp_path / "printer.cfg"
    cfg.write_text("[include missing.cfg]\n" + DIRTY)

    def broken(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(config_migrate.os, "replace", broken)
    assert main(["--config", str(cfg)]) == 1
    err = capsys.readouterr().err
    assert "included file not found: missing.cfg" in err
    assert "disk full" in err
