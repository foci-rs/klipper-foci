#!/usr/bin/env python3
"""Strip options retired in foci 0.5.0 from Klipper config text and config trees.

`strip_retired` is a pure text filter over foci sections. `migrate` and the command-line
entry point apply it in place to a root config and its `[include]` tree, writing a backup
beside each changed file and restoring earlier files if a write fails.

Usage (standard library only; stop Klipper first):

    python3 scripts/migrate_config.py [--config PATH] [--dry-run]
    curl -fsSL <raw-url>/migrate_config.py | python3 - --dry-run
"""

import argparse
import glob
import os
import re
import shutil
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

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

_STALL_DISTANCE = "stall_distance"

RETIRED_KEYS: frozenset[str] = (
    _AUTOTUNE
    | _COMMISSIONED
    | frozenset({_STALL_DISTANCE, "velocity_feedforward_multiplier"})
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


_INCLUDE = re.compile(r"^\[include\s+(\S.*?)\]\s*(?:[#;].*)?$")
_GLOB_CHARS = frozenset("*?[")
_BACKUP_TAG = "bak-foci-0.5.0"
_DEFAULT_CONFIG = "~/printer_data/config/printer.cfg"


class MigrationError(Exception):
    """Raised when the migration cannot read, write or restore a config file.

    `warnings` holds the include warnings gathered before the failure.
    """

    def __init__(self, message: str, warnings: list[str] | None = None) -> None:
        super().__init__(message)
        self.warnings: list[str] = warnings or []


@dataclass
class FileResult:
    """Outcome for one config file: its backup (if changed) and the removed options."""

    path: Path
    backup: Path | None
    removals: list[Removal]


def _read_text(path: Path) -> str:
    """Read a file as UTF-8 without translating line endings."""
    try:
        return path.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError) as err:
        raise MigrationError(f"cannot read {path}: {err}") from err


def _hand_written_part(text: str) -> str:
    """Return the text before the SAVE_CONFIG marker."""
    lines: list[str] = []
    for line in _LINES.findall(text):
        if _BLOCK_MARKER.match(line):
            break
        lines.append(line)
    return "".join(lines)


def resolve_config_files(root: Path) -> tuple[list[Path], list[str]]:
    """Return the root config and its includes in include order, plus warnings.

    Include headers are read from the hand-written part of each file only. Relative
    patterns resolve against the directory of the path through which the including file
    was reached, as Klipper does, and may be globs. Listed paths are symlink-resolved and
    appear once. A non-glob include that does not exist yields a
    warning instead of an error.
    """
    files: list[Path] = []
    warnings: list[str] = []
    seen: set[Path] = set()

    def visit(encountered: Path) -> None:
        resolved = encountered.resolve()
        if resolved in seen:
            return
        seen.add(resolved)
        files.append(resolved)
        base = os.path.dirname(os.path.abspath(encountered))
        text = _hand_written_part(_read_text(resolved))
        for line in _LINES.findall(text):
            match = _INCLUDE.match(line.rstrip("\r\n"))
            if not match:
                continue
            pattern = match.group(1)
            hits = sorted(glob.glob(os.path.join(base, pattern)))
            if not hits and not _GLOB_CHARS & set(pattern):
                warnings.append(f"{resolved}: included file not found: {pattern}")
            for hit in hits:
                visit(Path(hit))

    visit(root)
    return files, warnings


def _restore(replaced: list[tuple[Path, Path]]) -> None:
    """Put each backup back over its original via a temp file beside it."""
    failures: list[str] = []
    for path, backup in replaced:
        tmp = path.with_name(f"{path.name}.{os.getpid()}.restore")
        try:
            shutil.copy2(backup, tmp)
            os.replace(tmp, path)
        except OSError as err:
            tmp.unlink(missing_ok=True)
            failures.append(f"{path} (backup kept at {backup}): {err}")
    if failures:
        raise MigrationError("restore failed for " + "; ".join(failures))


def migrate(
    root: Path, *, dry_run: bool = False, now: datetime | None = None
) -> tuple[list[FileResult], list[str]]:
    """Strip retired options from the config tree rooted at `root`.

    Changed files are backed up beside the (symlink-resolved) file as
    `<name>.bak-foci-0.5.0-<UTC timestamp>`, then rewritten through a temp file and
    an atomic rename. If any write fails, files already replaced are restored from
    their backups, which stay in place.

    Returns per-file results and include warnings.

    Raises:
        MigrationError: a file cannot be read, written or restored.
    """
    if not root.is_file():
        raise MigrationError(f"config file not found: {root}")
    files, warnings = resolve_config_files(root)
    stamp = (now or datetime.now(UTC)).strftime("%Y%m%dT%H%M%SZ")

    results: list[FileResult] = []
    pending: list[tuple[FileResult, str]] = []
    for path in files:
        new_text, removals = strip_retired(_read_text(path))
        if removals:
            backup = path.with_name(f"{path.name}.{_BACKUP_TAG}-{stamp}")
            result = FileResult(path, backup, removals)
            pending.append((result, new_text))
        else:
            result = FileResult(path, None, [])
        results.append(result)

    if dry_run:
        return results, warnings

    replaced: list[tuple[Path, Path]] = []
    failing = root
    try:
        for result, _ in pending:
            failing = result.path
            assert result.backup is not None
            shutil.copy2(result.path, result.backup)
        for result, new_text in pending:
            failing = result.path
            assert result.backup is not None
            tmp = result.path.with_name(f"{result.path.name}.{os.getpid()}.tmp")
            try:
                with tmp.open("wb") as handle:
                    handle.write(new_text.encode("utf-8"))
                    handle.flush()
                    os.fsync(handle.fileno())
                shutil.copymode(result.path, tmp)
                os.replace(tmp, result.path)
            except OSError:
                tmp.unlink(missing_ok=True)
                raise
            replaced.append((result.path, result.backup))
    except OSError as err:
        try:
            _restore(replaced)
        except MigrationError as restore_err:
            raise MigrationError(f"cannot write {failing}: {err}; {restore_err}", warnings) from err
        raise MigrationError(
            f"cannot write {failing}: {err}; earlier files restored", warnings
        ) from err
    return results, warnings


def main(argv: list[str] | None = None) -> int:
    """Command-line entry point; returns the process exit status."""
    parser = argparse.ArgumentParser(
        prog="migrate_config.py",
        description="Remove options retired in foci 0.5.0 from a Klipper config tree.",
    )
    parser.add_argument("--config", default=_DEFAULT_CONFIG, help="root printer.cfg")
    parser.add_argument("--dry-run", action="store_true", help="report without writing")
    args = parser.parse_args(argv)

    print("warning: stop Klipper before migrating the config.", file=sys.stderr)
    try:
        results, warnings = migrate(Path(args.config).expanduser(), dry_run=args.dry_run)
    except MigrationError as err:
        for warning in err.warnings:
            print(f"warning: {warning}", file=sys.stderr)
        print(f"error: {err}", file=sys.stderr)
        return 1

    for warning in warnings:
        print(f"warning: {warning}", file=sys.stderr)
    changed = [r for r in results if r.removals]
    if not changed:
        print("nothing to migrate")
        return 0
    for result in changed:
        label = "would back up to" if args.dry_run else "backup"
        print(f"{result.path}: {label} {result.backup}")
        for removal in result.removals:
            print(f"  removed [{removal.section}] {removal.key}")
    if any(r.key == _STALL_DISTANCE for f in changed for r in f.removals):
        print(
            "note: stall_distance was removed; set stall_ceiling_mm and stall_margin_mm "
            "to configure stall detection."
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
