"""Pure text filter that strips retired options from foci config sections."""

import re
from dataclasses import dataclass

_AUTOTUNE = frozenset(
    "autotune_" + name
    for name in (
        "status",
        "profile",
        "mode",
        "probed_velocity_mrev_s",
        "d_eq_q",
        "confidence_q",
        "band_lower_percent",
        "band_upper_percent",
        "band_position_q",
        "position_bound_units",
        "position_homing_peak_units",
        "position_motion_cruise_units",
        "position_velocity_ceiling_reached",
        "position_peak_velocity_mrev_s",
    )
)

_COMMISSIONED = frozenset(
    "commissioned_" + name
    for name in (
        "velocity_p",
        "velocity_i",
        "position_p",
        "position_i",
        "velocity_limit",
    )
)

_RESISTANCE = frozenset(
    {
        "identified_r_current_ceiling_count",
        "identified_r_gain_path_count_slope_milli",
        "identified_r_max_abs_steady_mean_current_count",
        "identified_r_peak_abs_current_count",
        "identified_r_selected_mask_axis0",
        "identified_r_selected_mask_axis1",
        "identified_r_status_flags_or",
        "identified_r_warning_flags",
        "identified_r_profile_version",
        "identified_r_int",
    }
    | {
        f"identified_r_axis{axis}_{name}"
        for axis in (0, 1)
        for name in (
            "count_slope_milli",
            "drift_permille",
            "intercept_count",
            "rmse_permille",
            "signed_asymmetry_permille",
            "signed_count_slope_milli",
        )
    }
)

_INDUCTANCE = frozenset(
    {
        "identified_l_count_micro",
        "identified_l_d_reactance_count_ratio_milli",
        "identified_l_drift_permille",
        "identified_l_frequency_millihz",
        "identified_l_iq_mean_milli_count",
        "identified_l_q_reactance_count_ratio_milli",
        "identified_l_r_shift_minus_permille",
        "identified_l_r_shift_plus_permille",
        "identified_l_saliency_permille",
        "identified_l_warning_flags",
        "identified_l_x_mag_vs_quad_permille",
        "identified_l_int",
        "identified_l_old_tau_e_us",
    }
    | {
        f"identified_l_axis{axis}_{name}"
        for axis in (0, 1)
        for name in ("deadtime_ud", "residual_permille", "selected_mask", "tau_us")
    }
)

_CURRENT_LOOP = frozenset(
    {
        "identified_axis_split_source",
        "identified_current_applied_axis_split_permille",
        "identified_current_axis_split_clamped",
        "identified_current_measured_axis_split_permille",
        "identified_current_validation_axes",
    }
    | {
        f"identified_current_{axis}_{name}"
        for axis in ("flux", "torque")
        for name in (
            "encoder_delta_counts",
            "response_min_permille",
            "validation_sample_count",
        )
    }
    | {
        "identified_current_candidate_" + name
        for name in (
            "applied_axis_split_permille",
            "attempt",
            "axis_split_clamped",
            "axis_split_source",
            "flux_i",
            "flux_p",
            "gains_source",
            "gains_tier",
            "measured_axis_split_permille",
            "torque_i",
            "torque_p",
        )
    }
)

_MISC = frozenset(
    {
        "identified_ringing_count",
        "identified_b_eff",
        "identified_j_eff",
        "identified_tau_e_crosscheck_us",
        "identified_tau_residual_permille",
    }
)

RETIRED_KEYS: frozenset[str] = (
    _AUTOTUNE
    | _COMMISSIONED
    | frozenset({"stall_distance", "velocity_feedforward_multiplier"})
    | _RESISTANCE
    | _INDUCTANCE
    | _CURRENT_LOOP
    | _MISC
)
"""Options removed from every foci section (`[foci]` and `[foci <name>]`)."""

RETIRED_GLOBAL_ONLY: frozenset[str] = frozenset({"mode"})
"""Options removed only from the bare `[foci]` section."""

_BLOCK_MARKER = re.compile(r"^#\*# <-+ SAVE_CONFIG -+>")
_LINES = re.compile(r"[^\n]*\n|[^\n]+")
_HEADER = re.compile(r"^\[(\S+)(?:\s+(\S.*?))?\]\s*(?:[#;].*)?$")
_KEY = re.compile(r"^([^\s#;:=\[][^:=]*?)\s*[:=]")


@dataclass(frozen=True)
class Removal:
    """One removed option: its section header text, key, and 1-based input line."""

    section: str
    key: str
    line: int


@dataclass
class _Section:
    """Bookkeeping for the section currently being scanned."""

    label: str
    is_foci: bool
    is_bare_foci: bool
    header_index: int | None
    kept_lines: int = 0
    removed_any: bool = False


def strip_retired(text: str) -> tuple[str, list[Removal]]:
    """Remove retired options from foci sections, including the SAVE_CONFIG block.

    Only exact, case-sensitive key names inside `[foci]` and `[foci <name>]` sections
    are removed, together with their continuation lines. Inside the SAVE_CONFIG block a
    foci section left with no content loses its header and trailing spacer lines.
    Every other byte, including line endings, is preserved.

    Returns the filtered text and the removals, with line numbers from the input.
    """
    out: list[str] = []
    removals: list[Removal] = []
    in_block = False
    section: _Section | None = None
    dropping = False

    def close_section() -> None:
        if (
            in_block
            and section is not None
            and section.header_index is not None
            and section.removed_any
            and section.kept_lines == 0
        ):
            del out[section.header_index :]

    for number, line in enumerate(_LINES.findall(text), start=1):
        if not in_block and _BLOCK_MARKER.match(line):
            close_section()
            in_block = True
            section = None
            dropping = False
            out.append(line)
            continue

        body = line.rstrip("\r\n")
        if in_block and body.startswith("#*#"):
            body = body[3:]
            if body.startswith(" "):
                body = body[1:]

        header = _HEADER.match(body)
        if header:
            close_section()
            name, arg = header.group(1), header.group(2)
            section = _Section(
                label=f"{name} {arg}" if arg else name,
                is_foci=name == "foci",
                is_bare_foci=name == "foci" and not arg,
                header_index=len(out) if in_block else None,
            )
            dropping = False
            out.append(line)
            continue

        if dropping and body[:1] in (" ", "\t"):
            continue
        dropping = False

        key_match = _KEY.match(body)
        if key_match and section is not None and section.is_foci:
            key = key_match.group(1)
            if key in RETIRED_KEYS or (key in RETIRED_GLOBAL_ONLY and section.is_bare_foci):
                removals.append(Removal(section.label, key, number))
                section.removed_any = True
                dropping = True
                continue

        if section is not None and body.strip():
            section.kept_lines += 1
        out.append(line)

    close_section()
    return "".join(out), removals
