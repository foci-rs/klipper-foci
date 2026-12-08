"""Tests for the retired-option filter used by the config migration."""

from klipper_foci.config_migrate import (
    RETIRED_GLOBAL_ONLY,
    RETIRED_KEYS,
    Removal,
    strip_retired,
)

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
