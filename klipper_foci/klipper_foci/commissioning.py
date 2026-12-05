"""Commissioning workflow for FOCI host commands."""

from __future__ import annotations

import logging
from collections.abc import Sequence

from ._vocabulary_generated import (
    COMMISSION_REASON_NAMES,
    DETAIL_CLOSED_LOOP_ENTRY,
    DETAIL_COIL_A_RESISTANCE,
    DETAIL_COIL_A_SAMPLE,
    DETAIL_COIL_B_RESISTANCE,
    DETAIL_COIL_B_SAMPLE,
    DETAIL_DELAY_CAPTURE_TIMING,
    DETAIL_DELAY_CAPTURE_TIMING_CONT,
    DETAIL_ENCODER_ALIGN_MOVEMENT,
    DETAIL_ENCODER_ALIGN_READ_UNSTABLE,
    DETAIL_ENCODER_CHECK_READ_UNSTABLE,
    DETAIL_ENCODER_DIRECTION_BOUNDS,
    DETAIL_ENCODER_DIRECTION_EXPECTED,
    DETAIL_ENCODER_DIRECTION_SWEEP,
    DETAIL_EXCITATION,
    DETAIL_INDUCTANCE_CAPTURE_REJECTED,
    DETAIL_INDUCTANCE_CAPTURE_TIMING,
    DETAIL_INDUCTANCE_CAPTURE_TIMING_CONT,
    DETAIL_INDUCTANCE_FREQUENCY_OUT_OF_RANGE,
    DETAIL_INDUCTANCE_OPEN_LOOP_DRIVE,
    DETAIL_INDUCTANCE_OPEN_LOOP_SETUP,
    DETAIL_INDUCTANCE_RAMP,
    DETAIL_INDUCTANCE_STATUS_REJECTED,
    DETAIL_MODEL_SCALE_ZERO,
    DETAIL_NAMES,
    DETAIL_RESISTANCE_CAPTURE_TIMING,
    DETAIL_RESISTANCE_CAPTURE_TIMING_CONT,
    DETAIL_RESISTANCE_CURRENT,
    DETAIL_TRANSPORT_DELAY_TOO_LARGE,
    FAILURE_PHRASES,
    PHASE_NAMES,
)
from .constants import (
    COMMISSION_CANCEL_GRACE_PERIOD_S,
    ELECTRICAL_ID_WAIT_TIMEOUT_S,
    ELECTRICAL_MODEL_RESISTANCE_SCALE,
    FIRMWARE_DEFAULT_VELOCITY_LIMIT,
)
from .report import report_detail, report_summary

log = logging.getLogger(__name__)

NO_DROPPED_SLOT = 255


def operator_failure_phrase(code: int) -> str:
    """Console-safe FAILED phrase for a COMMISSION_REASON_NAMES code."""
    if code in FAILURE_PHRASES:
        return FAILURE_PHRASES[code]
    return COMMISSION_REASON_NAMES.get(code, f"unknown error {int(code)}")


TROUBLESHOOTING_DOC_LINKS: dict[int, str] = dict.fromkeys(
    [*range(19, 32), 73, 122], "https://foci.rs/troubleshooting/"
)

# Failure codes for which a repeat run has been observed to pass: thermal drift (24), inductance
# velocity timeout (32), resistance timing rejection (48), gain-floor coverage (113) and axis not
# at rest (125).
TRANSIENT_FAILURE_CODES: frozenset[int] = frozenset({24, 32, 48, 113, 125})

TRANSIENT_FAILURE_ADVICE = "Send M84, wait at least 45 seconds, then run FOCI_SETUP again."

RESISTANCE_MEASUREMENT_UNSUPPORTED_CODES: frozenset[int] = frozenset({23, 28, 31})

INNER_WARNING_FLAG_NAMES: list[tuple[int, str]] = [
    (1 << 0, "coil R mismatch"),
    (1 << 1, "coil control-model tau mismatch"),
    (1 << 3, "theta/tau ratio"),
    (1 << 5, "current gains fell back to defaults"),
    (1 << 6, "host-default confidence (no fresh measurement)"),
]

PROFILE_MAP: dict[str, int] = {
    "conservative": 0,
    "balanced": 1,
    "stiff": 2,
}

TIMING_METHOD_NAMES: dict[int, str] = {
    0: "resistance",
    1: "inductance",
    2: "delay",
}

# Capture-timing detail -> timing method (an index into TIMING_METHOD_NAMES).
TIMING_SUMMARY_DETAILS: dict[tuple[int, int], int] = {
    DETAIL_RESISTANCE_CAPTURE_TIMING: 0,
    DETAIL_INDUCTANCE_CAPTURE_TIMING: 1,
    DETAIL_DELAY_CAPTURE_TIMING: 2,
}
TIMING_CONTINUATION_DETAILS: dict[tuple[int, int], int] = {
    DETAIL_RESISTANCE_CAPTURE_TIMING_CONT: 0,
    DETAIL_INDUCTANCE_CAPTURE_TIMING_CONT: 1,
    DETAIL_DELAY_CAPTURE_TIMING_CONT: 2,
}

# Register names of the open-loop readback details, in value order. Status bit n marks a failed
# read of value n.
OPEN_LOOP_READBACK_FIELDS: dict[tuple[int, int], tuple[str, str, str]] = {
    DETAIL_INDUCTANCE_OPEN_LOOP_SETUP: ("acceleration", "velocity_target", "mode"),
    DETAIL_INDUCTANCE_OPEN_LOOP_DRIVE: ("phi_e_selection", "motion_mode", "pwm_chop"),
}

TIMING_STATUS_NAMES: dict[int, str] = {
    0: "not-run",
    1: "accepted",
    2: "rejected",
}

TIMING_REJECTION_ERROR_CODES: dict[int, int] = {
    0: 48,
    1: 50,
    2: 51,
}

INDUCTANCE_CAPTURE_REJECT_REASON_NAMES: dict[int, str] = {
    1: "phi interval invalid",
    2: "zero phi delta",
    3: "frame accumulator",
    4: "saliency accumulator",
    5: "first-half accumulator",
    6: "second-half accumulator",
    7: "elapsed interpolation",
}

CURRENT_LOOP_FAILURE_REASON_NAMES: dict[int, str] = {
    0: "none",
    1: "resistance_invalid",
    2: "impedance_invalid",
    3: "gain_synthesis",
    4: "flux_validation",
    5: "torque_validation",
    6: "saturation",
    7: "motion",
    8: "status_flags",
    9: "retry_exhausted",
    10: "spi",
    11: "hold_position_span",
    12: "hold_status_flags",
    13: "hold_sample_error",
    14: "response_magnitude",
    15: "cross_axis_coupling",
    16: "wrong_sign",
    17: "closed_loop_activation",
}

CURRENT_AXIS_STATUS_NAMES: dict[int, str] = {
    0: "pass",
    1: "wrong sign",
    2: "low response",
    3: "high response",
    4: "cross-axis coupling",
    5: "saturation",
    6: "motion",
    7: "status flags",
    8: "zero target",
}


def _signed_u32(value: int) -> int:
    return value if value < 0x8000_0000 else value - 0x1_0000_0000


def _signed_u16(value: int) -> int:
    value &= 0xFFFF
    return value if value < 0x8000 else value - 0x1_0000


def _decode_u16_pair(packed: int) -> tuple[int, int]:
    return (packed >> 16) & 0xFFFF, packed & 0xFFFF


def _decode_i16_pair(packed: int) -> tuple[int, int]:
    high, low = _decode_u16_pair(packed)
    return _signed_u16(high), _signed_u16(low)


def _detail_key(detail: dict) -> tuple[int, int]:
    return detail["phase"], detail["code"]


def _format_phase_scoped_detail(detail: dict, phase_name: str) -> str | None:
    """Format a detail whose values have a known layout; None to fall back to the generic one."""
    key = _detail_key(detail)
    value0 = detail["value0"]
    value1 = detail["value1"]
    value2 = detail["value2"]
    status = "FAIL" if detail["status"] else "PASS"
    name = DETAIL_NAMES.get(key, "")
    if key in (DETAIL_COIL_A_SAMPLE, DETAIL_COIL_B_SAMPLE):
        coil = "A" if key == DETAIL_COIL_A_SAMPLE else "B"
        return (
            f"{phase_name}: coil {coil} sample {status} (expected={int(_signed_u16(value0))} "
            f"counts, other={int(_signed_u16(value1))} counts, raw=0x{value2:08x})"
        )
    if key in (DETAIL_ENCODER_CHECK_READ_UNSTABLE, DETAIL_ENCODER_ALIGN_READ_UNSTABLE):
        return f"{phase_name}: {name} (samples={int(value0)}/{int(value1)}/{int(value2)})"
    if key == DETAIL_ENCODER_DIRECTION_SWEEP:
        return (
            f"{phase_name}: {name} {status} (start={int(value0)}, end={int(value1)}, "
            f"delta={int(value2)})"
        )
    if key == DETAIL_ENCODER_DIRECTION_EXPECTED:
        expected = _signed_u32(value1)
        observed = _signed_u32(value2)
        wrong_direction = ", wrong direction" if expected * observed < 0 else ""
        return (
            f"{phase_name}: {name} FAIL (commanded={int(value0)} PHI_E, "
            f"expected={int(expected)} counts, observed={int(observed)} counts"
            f"{wrong_direction})"
        )
    if key == DETAIL_ENCODER_DIRECTION_BOUNDS:
        return (
            f"{phase_name}: {name} (accepted={int(_signed_u32(value0))}.."
            f"{int(_signed_u32(value1))} counts, pole_pairs={int(value2)})"
        )
    if key == DETAIL_ENCODER_ALIGN_MOVEMENT:
        return (
            f"{phase_name}: {name} {status} (movement={int(value0)}, min={int(value1)}"
            f", stability={int(value2)})"
        )
    if key == DETAIL_CLOSED_LOOP_ENTRY:
        kind = "runaway" if detail["status"] == 2 else "drift"
        return (
            f"{phase_name}: {kind} FAIL (position_1={int(_signed_u32(value0))}, "
            f"position_2={int(_signed_u32(value1))}, drift={int(value2)})"
        )
    return _format_electrical_id_detail(detail, phase_name, name)


def _format_electrical_id_detail(detail: dict, phase_name: str, name: str) -> str | None:
    """Format an Electrical ID detail with a known layout; None for any other detail."""
    key = _detail_key(detail)
    value0 = detail["value0"]
    value1 = detail["value1"]
    value2 = detail["value2"]
    if key == DETAIL_EXCITATION:
        return (
            f"{phase_name}: {name} (voltage_count={int(value0)}, ud_count={int(value1)}, "
            f"openloop_rpm={int(value2)})"
        )
    if key in (DETAIL_COIL_A_RESISTANCE, DETAIL_COIL_B_RESISTANCE):
        return (
            f"{phase_name}: {name} (avg_current={int(value0)} counts, r_count_milli={int(value1)}, "
            f"samples={int(value2)})"
        )
    if key == DETAIL_MODEL_SCALE_ZERO:
        return f"{phase_name}: {name} (l_count_micro={int(value0)})"
    if key == DETAIL_TRANSPORT_DELAY_TOO_LARGE:
        return f"{phase_name}: {name} (theta_us={int(value0)}, tau_us={int(value1)})"
    if key == DETAIL_INDUCTANCE_FREQUENCY_OUT_OF_RANGE:
        return (
            f"{phase_name}: {name} (realized_frequency_millihz={int(value0)}, elapsed_us="
            f"{int(value1)}, samples={int(value2)})"
        )
    if key == DETAIL_INDUCTANCE_CAPTURE_REJECTED:
        return _format_inductance_reject_detail(phase_name, name, value0, value1, value2)
    if key in TIMING_SUMMARY_DETAILS or key in TIMING_CONTINUATION_DETAILS:
        return _format_timing_detail(key, phase_name, value0, value1, value2)
    if key == DETAIL_RESISTANCE_CURRENT:
        tripped = ", power stage tripped" if detail["status"] else ""
        return (
            f"{phase_name}: {name} (peak={int(value0)}, steady_mean={int(value1)}, "
            f"ceiling={int(value2)} counts{tripped})"
        )
    if key == DETAIL_INDUCTANCE_STATUS_REJECTED:
        return (
            f"{phase_name}: {name} (status_flags_or=0x{int(value0):08x}, "
            f"entry_mask=0x{int(value1):02x})"
        )
    if key in OPEN_LOOP_READBACK_FIELDS:
        values = (value0, value1, value2)
        names = OPEN_LOOP_READBACK_FIELDS[key]
        fields = ", ".join(
            f"{field}=read failed" if detail["status"] >> index & 1 else f"{field}={int(value)}"
            for index, (field, value) in enumerate(zip(names, values, strict=True))
        )
        return f"{phase_name}: {name} ({fields})"
    if key == DETAIL_INDUCTANCE_RAMP:
        return (
            f"{phase_name}: {name} (wait_us={int(value0)}, polls={int(detail['status'])}, "
            f"entry_velocity={int(_signed_u32(value1))}, "
            f"last_velocity={int(_signed_u32(value2))})"
        )
    return None


def _format_inductance_reject_detail(
    phase_name: str, name: str, value0: int, value1: int, value2: int
) -> str:
    """Format a rejected inductance AC capture, decoding value2 by reject reason."""
    reason = INDUCTANCE_CAPTURE_REJECT_REASON_NAMES.get(value0, f"reason {int(value0)}")
    if value0 in (1, 2):
        previous_phi, current_phi = _decode_u16_pair(value2)
        return (
            f"{phase_name}: {name} (reason={reason}, samples={int(value1)}, previous_phi="
            f"{int(previous_phi)}, current_phi={int(current_phi)})"
        )
    if value0 in (3, 4, 5, 6):
        id_count, iq_count = _decode_i16_pair(value2)
        return (
            f"{phase_name}: {name} (reason={reason}, samples={int(value1)}, id={int(id_count)}"
            f", iq={int(iq_count)})"
        )
    if value0 == 7:
        previous_elapsed_us, current_elapsed_us = _decode_u16_pair(value2)
        return (
            f"{phase_name}: {name} (reason={reason}, samples={int(value1)}, "
            f"previous_elapsed_us={int(previous_elapsed_us)}, current_elapsed_us="
            f"{int(current_elapsed_us)})"
        )
    return f"{phase_name}: {name} (reason={reason}, samples={int(value1)}, aux={int(value2)})"


def _format_timing_detail(
    key: tuple[int, int], phase_name: str, value0: int, value1: int, value2: int
) -> str:
    """Format a capture-timing summary or its continuation line."""
    if key in TIMING_CONTINUATION_DETAILS:
        method_name = TIMING_METHOD_NAMES[TIMING_CONTINUATION_DETAILS[key]]
        return (
            f"{phase_name}: {method_name} capture timing (cont.): max_interval_us={int(value0)} "
            f"max_poll_wall_us={int(value1)} max_spi_wall_us={int(value2)}"
        )
    method_name = TIMING_METHOD_NAMES[TIMING_SUMMARY_DETAILS[key]]
    valid_samples, requested_period_us = _decode_u16_pair(value0)
    missed_samples = value1 & 0xFFFF
    max_consecutive_misses = (value1 >> 16) & 0xFF
    status_code = (value1 >> 24) & 0x7F
    status_name = TIMING_STATUS_NAMES.get(status_code, f"unknown({int(status_code)})")
    overflowed = ", overflowed" if (value1 >> 31) & 0x1 else ""
    return (
        f"{phase_name}: {method_name} capture timing: status={status_name} "
        f"period_us={int(requested_period_us)} valid={int(valid_samples)} "
        f"missed={int(missed_samples)} max_consecutive_misses={int(max_consecutive_misses)} "
        f"max_lateness_us={int(value2)}{overflowed}"
    )


def _format_generic_detail(
    phase_name: str, name: str, value0: int, value1: int, value2: int
) -> str:
    if value0 or value1 or value2:
        return (
            f"{phase_name}: {name} (value0={int(value0)}, value1={int(value1)}, value2="
            f"{int(value2)})"
        )
    return f"{phase_name}: {name}"


def format_commission_detail(detail: dict) -> str:
    """Format one structured commissioning diagnostic detail."""
    phase_name = PHASE_NAMES.get(detail["phase"], f"Phase {int(detail['phase'])}")
    formatted = _format_phase_scoped_detail(detail, phase_name)
    if formatted is not None:
        return formatted
    name = DETAIL_NAMES.get(_detail_key(detail), f"diagnostic {int(detail['code'])}")
    return _format_generic_detail(
        phase_name, name, detail["value0"], detail["value1"], detail["value2"]
    )


def _encoder_direction_sweep_failed(details: list[dict]) -> bool:
    """True when the collected details include a failed direction-sweep result."""
    return any(
        _detail_key(detail) == DETAIL_ENCODER_DIRECTION_SWEEP and detail["status"] != 0
        for detail in details
    )


def format_encoder_direction_failure(details: list[dict]) -> str:
    """Build the FAILED summary phrase for a failed direction-sweep phase."""
    generic = "encoder direction sweep didn't move as expected"
    expected_detail = next(
        (d for d in details if _detail_key(d) == DETAIL_ENCODER_DIRECTION_EXPECTED), None
    )
    if expected_detail is None:
        return generic
    expected = _signed_u32(expected_detail["value1"])
    observed = _signed_u32(expected_detail["value2"])
    if expected * observed < 0:
        return "encoder_direction looks inverted"
    return generic


def coil_resistance_difference_permille(slope_a: int, slope_b: int) -> int:
    """Difference of two per-coil resistance slopes against their mean, in permille.

    Matches the firmware's `permille_diff`, so the figure is the one the mismatch warning tested.
    """
    mean = (slope_a + slope_b) // 2
    if mean == 0:
        return 0
    return abs(slope_a - slope_b) * 1000 // mean


def format_inner_warning_flags(
    flags: int,
    r_diff_permille: int | None = None,
    theta_tau_ratio: float | None = None,
) -> str:
    """Decode an inner_warning_flags bitfield into warning names.

    A figure is appended to the warnings it explains when it is known.
    """
    details = {
        1 << 0: f" {r_diff_permille / 10:.1f}%" if r_diff_permille is not None else "",
        1 << 3: f" {theta_tau_ratio:.2f}" if theta_tau_ratio is not None else "",
    }
    names = [name + details.get(bit, "") for bit, name in INNER_WARNING_FLAG_NAMES if flags & bit]
    return ", ".join(names) if names else "none"


def decode_timing_summary(packed: int) -> dict:
    """Decode the terminal timing bitfield emitted by commissioning."""
    return {
        "statuses": {method: (packed >> (method * 2)) & 0x03 for method in range(3)},
        "rejected": bool(packed & (1 << 6)),
        "overflowed": bool(packed & (1 << 7)),
        "missed_samples": (packed >> 8) & 0xFF,
        "max_lateness_us": (packed >> 16) & 0xFFFF,
    }


def format_gain_floor_timing(stepper_name: str, entry: dict) -> str:
    """Format one gain-floor capture timing reply as an operator line."""
    first = (
        "none" if entry["first_dropped_slot"] == NO_DROPPED_SLOT else entry["first_dropped_slot"]
    )
    return (
        f"FOCI {stepper_name} gain_floor_timing: capture={entry['capture']} "
        f"result={entry['result']} dropped={entry['dropped_slots']} "
        f"valid={entry['valid_samples']} first_dropped={first} "
        f"max_lateness_us={entry['max_lateness_us']} max_service_us={entry['max_service_us']} "
        f"max_spi_wall_us={entry['max_spi_wall_us']} analog_spans={entry['analog_spans']} "
        f"analog_busy_us={entry['analog_busy_us']} usb_spans={entry['usb_spans']} "
        f"usb_busy_us={entry['usb_busy_us']}"
    )


def format_timing_evidence(method_name: str, evidence: dict) -> str:
    """Format one detailed timing reply without changing microsecond units."""
    status = evidence["status"]
    status_name = TIMING_STATUS_NAMES.get(status, f"unknown({int(status)})")
    return (
        f"timing {method_name}: status={status_name} period_us="
        f"{int(evidence['requested_period_us'])} valid={int(evidence['valid_samples'])} missed="
        f"{int(evidence['missed_samples'])} max_lateness_us={int(evidence['max_lateness_us'])} "
        f"max_interval_us={int(evidence['max_interval_us'])} max_poll_wall_us="
        f"{int(evidence['max_poll_wall_us'])} max_spi_wall_us={int(evidence['max_spi_wall_us'])}"
    )


def format_commission_error_name(code: int) -> str:
    """Render a commission status code's name, with a doc link if one exists."""
    detail_name = format_commission_error_detail_name(code)
    if code in RESISTANCE_MEASUREMENT_UNSUPPORTED_CODES:
        error_name = (
            f"resistance measurement unsupported by current firmware (detail: {detail_name})"
        )
    else:
        error_name = detail_name
    doc_link = TROUBLESHOOTING_DOC_LINKS.get(code)
    if doc_link is not None:
        return f"{error_name} (see {doc_link})"
    return error_name


def format_commission_error_detail_name(code: int) -> str:
    """Render the precise firmware status code name without operator grouping."""
    return COMMISSION_REASON_NAMES.get(code, f"UNKNOWN({int(code)})")


def _format_current_axis_sample(sample: dict) -> str:
    status = sample.get("status")
    status_name = CURRENT_AXIS_STATUS_NAMES.get(status, f"status {status}")
    return (
        f"{status_name} at delay={sample.get('sample_delay_ms')}ms response="
        f"{sample.get('positive_response_permille')}/{sample.get('negative_response_permille')} "
        f"permille cross={sample.get('cross_axis_permille')} permille cross_peak="
        f"{sample.get('cross_axis_peak_permille', sample.get('cross_axis_permille'))} permille "
        f"voltage={sample.get('voltage_output_permille')} permille encoder_delta="
        f"{sample.get('encoder_delta_counts')} status_flags_or=0x"
        f"{sample.get('status_flags_or', 0):08x}"
    )


def _first_current_gate_failure(samples: Sequence[dict]) -> dict | None:
    for sample in samples:
        if sample.get("gate_role") == "gate" and sample.get("status", 0) != 0:
            return sample
    for sample in samples:
        if sample.get("status", 0) != 0:
            return sample
    return None


def format_current_loop_failure_summary(
    run: dict | None, samples: dict[str, list[dict]] | None = None
) -> str | None:
    """Format subordinate current-loop failure evidence for live errors."""
    if not run:
        return None
    reason = run.get("failure_reason")
    if reason in (None, 0):
        return None
    reason_name = CURRENT_LOOP_FAILURE_REASON_NAMES.get(reason, f"reason {reason}")
    parts = [reason_name]
    axis_key = "flux" if reason == 4 else "torque" if reason == 5 else None
    if samples is not None and axis_key is not None:
        sample = _first_current_gate_failure(samples.get(axis_key, []))
        if sample is not None:
            parts.append(_format_current_axis_sample(sample))
    if run.get("retry_budget_exhausted"):
        parts.append("retry budget exhausted")
    parts.append(
        f"candidate_attempt={run.get('candidate_attempt')} candidate_flux="
        f"{run.get('candidate_flux_p')}/{run.get('candidate_flux_i')} candidate_torque="
        f"{run.get('candidate_torque_p')}/{run.get('candidate_torque_i')}"
    )
    return "; ".join(parts)


class CommissioningWorkflow:
    """Run commissioning and track commissioning responses."""

    def __init__(self, driver) -> None:
        self.driver = driver
        self.last_phase_id: int | None = None
        self.result: dict | None = None
        self.done = False
        self.error_code = 0
        self.details: list[dict] = []
        self.timing_by_method: dict[int, dict] = {}
        self.gain_floor_timing: list[dict] = []
        self.plant_gain_milli: int | None = None

    def clear_details(self) -> None:
        """Clear structured commissioning diagnostic details."""
        self.details = []

    def handle_commission_phase(self, params: dict) -> None:
        """Handle foci_commission_phase messages from firmware."""
        phase_id = params.get("phase", 0)
        status = params.get("status", 0)
        if phase_id > 0 and status == 0:
            self.last_phase_id = phase_id
            phase_name = PHASE_NAMES.get(phase_id, f"Phase {int(phase_id)}")
            gcode = self.driver.printer.lookup_object("gcode")
            active_label = self.driver.state.active_label or "commissioning"
            message = f"FOCI {self.driver.stepper_name} {active_label}: {phase_name}"
            if active_label in ("homing", "selftest"):
                report_detail(log, self.driver.global_config.debug, message)
            else:
                report_summary(gcode, message)
        elif phase_id == 0 and status != 0:
            self.error_code = status

    def handle_commission_done(self, params: dict) -> None:
        """Handle foci_commission_done from firmware."""
        self.result = params
        self.done = True

    def handle_commission_plant_gain(self, params: dict) -> None:
        """Cache the plant gain sent just before foci_commission_done."""
        self.plant_gain_milli = int(params["plant_gain_milli"])

    def handle_commission_detail(self, params: dict) -> None:
        """Collect structured commissioning diagnostic detail."""
        self.details.append(
            {
                "phase": params["phase"],
                "code": params["code"],
                "status": params["status"],
                "value0": params["value0"],
                "value1": params["value1"],
                "value2": params["value2"],
            }
        )

    def handle_commission_timing(self, params: dict) -> None:
        """Cache detailed timing quality for one electrical method."""
        method = params["method"]
        if method in TIMING_METHOD_NAMES:
            self.timing_by_method[method] = dict(params)

    def clear_timing_evidence(self) -> None:
        """Clear detailed timing replies from the current or prior run."""
        self.timing_by_method = {}

    def handle_gain_floor_timing(self, params: dict) -> None:
        self.gain_floor_timing.append(dict(params))

    def _report_gain_floor_timing(self, gcmd) -> None:
        if not self.gain_floor_timing:
            return
        name = self.driver.stepper_name
        debug = self.driver.global_config.debug
        for entry in self.gain_floor_timing:
            report_detail(log, debug, format_gain_floor_timing(name, entry))
        worst = max(self.gain_floor_timing, key=lambda entry: entry["dropped_slots"])
        report_detail(
            log,
            debug,
            f"FOCI {name} gain_floor_timing worst: capture={worst['capture']} "
            f"dropped={worst['dropped_slots']}",
        )

    def consume_timing_evidence(self, packed: int) -> dict[int, dict]:
        """Validate detailed replies against a terminal summary and consume them."""
        summary = decode_timing_summary(packed)
        details = self.timing_by_method
        self.clear_timing_evidence()
        rejected = False
        accepted = {}
        for method, method_name in TIMING_METHOD_NAMES.items():
            summary_status = summary["statuses"][method]
            if summary_status not in TIMING_STATUS_NAMES:
                raise ValueError(
                    f"{method_name} timing summary has reserved status {int(summary_status)}"
                )
            detail = details.get(method)
            if summary_status == 0 and detail is None:
                continue
            if detail is None:
                raise ValueError(f"{method_name} timing detail is missing")
            detail_status = detail["status"]
            if detail_status != summary_status:
                detail_status_name = TIMING_STATUS_NAMES.get(
                    detail_status, f"unknown({int(detail_status)})"
                )
                raise ValueError(
                    f"{method_name} timing status mismatch: "
                    f"detail={detail_status_name} summary={TIMING_STATUS_NAMES[summary_status]}"
                )
            if detail_status == 2:
                rejected = True
                continue
            if detail_status == 1:
                accepted[method] = detail
        if summary["rejected"] != rejected:
            raise ValueError("timing rejection flag does not match method statuses")
        if rejected:
            method = next(method for method in details if details[method]["status"] == 2)
            raise ValueError(COMMISSION_REASON_NAMES[TIMING_REJECTION_ERROR_CODES[method]])
        return accepted

    def cancel_and_await_quiescence(self, reactor, wait_predicate, eventtime: float) -> float:
        """Send foci_commission_cancel and poll until wait_predicate() is true or
        COMMISSION_CANCEL_GRACE_PERIOD_S elapses, whichever comes first.
        """
        self.driver.protocol.run_commission_cancel()
        deadline = eventtime + COMMISSION_CANCEL_GRACE_PERIOD_S
        while not wait_predicate() and eventtime < deadline:
            eventtime = reactor.pause(min(eventtime + 0.1, deadline))
        return eventtime

    def commission(self, gcmd) -> None:
        """Commission motor for safe printer motion."""
        profile_name = gcmd.get("PROFILE", "balanced").lower()
        if profile_name not in PROFILE_MAP:
            raise gcmd.error(
                f"Unknown profile '{profile_name}'. Options: {', '.join(PROFILE_MAP.keys())}"
            )
        profile_code = PROFILE_MAP[profile_name]

        if not self.driver.state.try_acquire("setup"):
            raise gcmd.error(f"FOCI {self.driver.name}: another FOCI operation is in progress")
        try:
            toolhead, enable_line = self._prepare_for_commission()
            self.driver.protocol.run_commission(profile_code)

            reactor = self.driver.printer.get_reactor()
            self._await_commission_done(gcmd, reactor)

            result = self._fold_commission_result(gcmd, enable_line, toolhead)
            status = result.get("status", 255)
            if status > 1:
                error_name = self.format_commission_failure(status)
                raised_name = self.format_commission_failure(status, timing_evidence=False)
                self._report_commission_diagnostics()
                self._report_gain_floor_timing(gcmd)
                if status == 18:
                    self.handle_chip_reset_detected()
                else:
                    self.on_commission_failure(error_name)
                report_summary(
                    gcmd,
                    f"FOCI_SETUP {self.driver.stepper_name}: FAILED, "
                    f"{operator_failure_phrase(status)}.",
                )
                self._report_rerun_advice(gcmd, status)
                raise self._commission_failed(gcmd, status, raised_name, error_name, None)

            self._apply_commissioned_gains(result)
            enable_line.motor_enable(toolhead.get_last_move_time())

            self.persist_commission_results(result, profile_name)
            self._report_commission_success(gcmd, result, status)
        finally:
            self.clear_timing_evidence()
            self.gain_floor_timing = []
            self.plant_gain_milli = None
            self.driver.state.release()

    def _clear_reply_caches(self) -> None:
        self.plant_gain_milli = None
        self.driver.diagnostics.clear_resistance_cache(self.driver.oid)
        self.driver.diagnostics.active.clear_inductance_cache(self.driver.oid)
        self.driver.diagnostics.active.clear_current_loop_cache(self.driver.oid)

    def _prepare_for_commission(self):
        toolhead = self.driver.printer.lookup_object("toolhead")
        toolhead.wait_moves()

        stepper_enable = self.driver.printer.lookup_object("stepper_enable")
        enable_line = stepper_enable.lookup_enable(self.driver.stepper_name)
        if enable_line.is_motor_enabled():
            enable_line.motor_disable(toolhead.get_last_move_time())
            toolhead.wait_moves()

        self.driver.state.is_calibrated = False
        self.driver.homing.invalidate_homing()

        self.done = False
        self.result = None
        self.error_code = 0
        self.last_phase_id = None
        self.clear_details()
        self.clear_timing_evidence()
        self.gain_floor_timing = []
        self.plant_gain_milli = None

        # Clear any resistance-reply cache left over from a standalone
        # FOCI_RESISTANCE_TEST run before this commission's firmware
        # stream can emit its own foci_resistance_run/axis replies.
        # The cache is otherwise only cleared at commission exit
        # (success via pop_resistance_cache in _fold_commission_result,
        # failure/timeout via _clear_reply_caches in
        # _await_commission_done), so without this start-of-run
        # clear a full standalone run+axis0+axis1 entry could survive
        # to pre-populate this commission's cache. If this commission
        # then delivered only a partial set of replies (e.g. run+axis0,
        # axis1 dropped), handle_resistance_axis would overwrite only
        # the received axis, leaving the stale axis1 in place; the
        # all-or-nothing pop_resistance_cache would see run+axis0+
        # axis1 all "present" (axis1 stale) and fold/persist a result
        # blending data from two unrelated runs.
        self._clear_reply_caches()
        return toolhead, enable_line

    def _await_commission_done(self, gcmd, reactor) -> None:
        eventtime = reactor.monotonic()
        timeout = eventtime + ELECTRICAL_ID_WAIT_TIMEOUT_S
        while not self.done:
            eventtime = reactor.pause(eventtime + 0.1)
            if eventtime > timeout:
                self.cancel_and_await_quiescence(reactor, lambda: self.done, eventtime)
                self.on_commission_failure()
                self._clear_reply_caches()
                report_summary(
                    gcmd,
                    f"FOCI_SETUP {self.driver.stepper_name}: FAILED, timed out waiting "
                    "for the commissioning firmware.",
                )
                raise gcmd.error(f"FOCI {self.driver.name}: FOCI_SETUP timed out")
            if self.error_code != 0:
                error_name = self.format_commission_failure(self.error_code)
                raised_name = self.format_commission_failure(self.error_code, timing_evidence=False)
                if self.error_code == 18:
                    self.handle_chip_reset_detected()
                else:
                    self.on_commission_failure(error_name)
                self._clear_reply_caches()
                phase_name = PHASE_NAMES.get(self.last_phase_id or 0, "unknown")
                self._report_commission_diagnostics()
                if self.last_phase_id == 4 and _encoder_direction_sweep_failed(self.details):
                    phrase = format_encoder_direction_failure(self.details)
                else:
                    phrase = operator_failure_phrase(self.error_code)
                self._report_gain_floor_timing(gcmd)
                report_summary(
                    gcmd,
                    f"FOCI_SETUP {self.driver.stepper_name}: FAILED, {phrase}.",
                )
                self._report_rerun_advice(gcmd, self.error_code)
                raise self._commission_failed(
                    gcmd, self.error_code, raised_name, error_name, phase_name
                )

    def _commission_failed(
        self, gcmd, code: int, name: str, detailed_name: str, phase_name: str | None
    ):
        """Build the error a failed commission raises.

        The summary line above it already names the stepper and the failure in plain words, so
        the raised error carries only the error name and its code. The phase and the evidence
        detail go to klippy.log.
        """
        where = "" if phase_name is None else f" at {phase_name}"
        log.info("FOCI %s: FOCI_SETUP failed%s: %s", self.driver.name, where, detailed_name)
        return gcmd.error(f"FOCI_SETUP failed: {name} (code {code})")

    def _report_commission_diagnostics(self) -> None:
        """Log the detail lines collected for a failed commission to klippy.log."""
        if not self.details:
            return
        detail_lines = [f"FOCI {self.driver.stepper_name} commissioning diagnostics:"]
        detail_lines.extend(f"  {format_commission_detail(detail)}" for detail in self.details)
        log.info("\n".join(detail_lines))

    @staticmethod
    def _report_rerun_advice(gcmd, code: int) -> None:
        """Tell the operator to repeat the run when the failure code is a transient one."""
        if code in TRANSIENT_FAILURE_CODES:
            report_summary(gcmd, TRANSIENT_FAILURE_ADVICE)

    def _fold_commission_result(self, gcmd, enable_line, toolhead) -> dict:
        result = self.result
        if self.plant_gain_milli is not None:
            result["plant_gain_milli"] = self.plant_gain_milli
        # W1 firmware emits foci_resistance_run + two
        # foci_resistance_axis replies during FOCI_SETUP, just
        # before foci_commission_done. The diagnostics handlers
        # cache those reply values (keyed by oid); fold them into the
        # result dict now so persist_commission_results' presence-gated
        # resistance block sees them when commission() calls it after
        # this method. pop_resistance_cache always
        # clears the per-oid cache entry here, and is all-or-nothing:
        # it only returns folded values when run + axis0 + axis1 are
        # all cached, so a commission that completed before every
        # resistance reply arrived folds in nothing rather than a
        # partial set. The two early-exit failure paths in
        # _await_commission_done (timeout, mid-phase error) clear the
        # cache via _clear_reply_caches since they raise before
        # commission() reaches this method; together these guarantee
        # no stale or partial resistance cache entry ever survives
        # past commission().
        result.update(self.driver.diagnostics.pop_resistance_cache(self.driver.oid))
        result.update(self.driver.diagnostics.active.pop_inductance_cache(self.driver.oid))
        result.update(self.driver.diagnostics.active.pop_current_loop_cache(self.driver.oid))
        try:
            result["commission_timing"] = self.consume_timing_evidence(
                result.get("timing_summary", 0)
            )
        except ValueError as error:
            # This branch only runs once the firmware itself reported success,
            # meaning closed-loop entry already armed the motor directly
            # through the commissioning backend, bypassing EnableLine. Sync
            # EnableLine to that armed state before disabling, or its own
            # is_enabled bookkeeping (still False) makes motor_disable() a
            # no-op and no command ever reaches the MCU.
            self.driver.homing.sync_enable_line_armed()
            enable_line.motor_disable(toolhead.get_last_move_time())
            toolhead.wait_moves()
            self.on_commission_failure(str(error))
            report_summary(
                gcmd,
                f"FOCI_SETUP {self.driver.stepper_name}: FAILED, timing evidence was rejected.",
            )
            raise gcmd.error(
                f"FOCI {self.driver.name}: FOCI_SETUP timing evidence rejected: {error}"
            ) from error
        return result

    def _apply_commissioned_gains(self, result: dict) -> None:
        self.driver.state.is_calibrated = True
        self.driver.state.inhibited = False
        self.driver.state.last_commission_failure = None
        self.driver.homing.set_auto_calibrate_on_enable_allowed(True)
        self.driver.state.active_gains = {
            "flux_p": result["flux_p"],
            "flux_i": result["flux_i"],
            "torque_p": result["torque_p"],
            "torque_i": result["torque_i"],
            "velocity_p": result["velocity_p"],
            "velocity_i": result["velocity_i"],
            "position_p": result["position_p"],
            "position_i": 0,
            "velocity_limit": self._commissioned_velocity_limit(),
            "velocity_filter_hz": result.get("velocity_filter_hz", 0),
            "torque_filter_hz": result.get(
                "current_torque_filter_hz",
                self.driver.settings.torque_filter_hz,
            ),
            "position_filter_hz": result.get("position_filter_hz", 0),
            "flux_filter_hz": result.get(
                "current_flux_filter_hz",
                self.driver.settings.flux_filter_hz,
            ),
        }
        self.driver.state.runtime_status = "commissioned"

    def _report_commission_success(self, gcmd, result: dict, status: int) -> None:
        self._report_gain_floor_timing(gcmd)
        plant_gain_milli = result.get("plant_gain_milli", 0)
        plant_gain = (
            f"{plant_gain_milli / 1000:.1f} rad/s^2 per count"
            if plant_gain_milli
            else "unavailable"
        )
        report_summary(
            gcmd,
            f"FOCI_SETUP {self.driver.stepper_name}: SUCCEEDED, resistance/inductance "
            "identified, current gains applied; outer-loop starting gains installed: "
            f"velocity_p={int(result['velocity_p'])} velocity_i={int(result['velocity_i'])} "
            f"position_p={int(result['position_p'])} plant_gain={plant_gain}. "
            "Tune them with foci-tune.",
        )
        status_str = "accepted" if status == 0 else "accepted with warnings"
        theta_src = "measured" if result.get("theta_source", 1) == 0 else "config"
        report_detail(
            log,
            self.driver.global_config.debug,
            f"FOCI {self.driver.name} commissioned ({status_str}): r_count_milli="
            f"{int(result['r_count_milli'])} l_count_micro={int(result['l_count_micro'])} "
            f"bandwidth_hz={int(result.get('bandwidth_hz', 0))} current_candidate_attempt="
            f"{int(result.get('current_candidate_attempt', 0))} theta_e_us="
            f"{int(result['theta_e_us'])} theta_src={theta_src}",
        )
        flags = result.get("inner_warning_flags", 0)
        r_diff_permille = self._coil_resistance_difference_permille(result)
        if r_diff_permille is not None:
            report_detail(
                log,
                self.driver.global_config.debug,
                f"FOCI {self.driver.name} coil R difference: {r_diff_permille / 10:.1f}%",
            )
        if flags:
            warnings = format_inner_warning_flags(
                flags, r_diff_permille, self._theta_tau_ratio(result)
            )
            report_detail(
                log,
                self.driver.global_config.debug,
                f"FOCI {self.driver.name} inner confidence: {warnings}",
            )
        for method, evidence in result["commission_timing"].items():
            report_detail(
                log,
                self.driver.global_config.debug,
                format_timing_evidence(TIMING_METHOD_NAMES[method], evidence),
            )

    def format_commission_failure(self, status: int, timing_evidence: bool = True) -> str:
        """Format a commission terminal status with cached subordinate evidence.

        `timing_evidence` adds the failing gain-floor capture's timing numbers, which belong in
        klippy.log and not in the error the operator reads.
        """
        error_name = format_commission_error_name(status)
        if status == 9:
            detail = format_current_loop_failure_summary(
                self.driver.diagnostics.active.last_current_loop_evidence(self.driver.oid),
                self.driver.diagnostics.active.last_current_loop_samples(self.driver.oid),
            )
            if detail is not None:
                return f"{error_name} ({detail})"
        failing = [entry for entry in self.gain_floor_timing if entry["result"] == 113]
        if timing_evidence and status == 113 and failing:
            entry = failing[-1]
            return (
                f"{error_name} (capture {entry['capture']}: dropped "
                f"{entry['dropped_slots']}, first dropped slot "
                f"{entry['first_dropped_slot']}, analog {entry['analog_spans']} spans "
                f"{entry['analog_busy_us']} us, usb {entry['usb_spans']} spans "
                f"{entry['usb_busy_us']} us)"
            )
        return error_name

    def on_commission_failure(self, failure: str | None = None) -> None:
        """Handle commissioning failure state transitions."""
        self.driver.state.is_calibrated = False
        self.driver.state.active_gains = None
        self.driver.state.runtime_status = "uncommissioned"
        self.driver.state.inhibited = True
        self.driver.state.last_commission_failure = failure
        self.driver.homing.set_auto_calibrate_on_enable_allowed(False)

    def handle_chip_reset_detected(self) -> None:
        """Clear calibration after firmware reports chip reset without inhibiting."""
        self.driver.state.is_calibrated = False
        self.driver.state.inhibited = False
        self.driver.state.last_commission_failure = None
        self.driver.homing.set_auto_calibrate_on_enable_allowed(True)

    def maybe_clear_calibration_for_chip_reset(self, status: int) -> None:
        """Apply chip-reset recovery for CommissionError status 18."""
        if status == 18:
            self.handle_chip_reset_detected()

    def _commissioned_velocity_limit(self) -> int:
        if self.driver.settings.pid_velocity_limit is None:
            return FIRMWARE_DEFAULT_VELOCITY_LIMIT
        return self.driver.settings.pid_velocity_limit

    @staticmethod
    def _coil_resistance_difference_permille(result: dict) -> int | None:
        """Per-coil resistance difference, when both coil slopes reached the host."""
        slope0 = result.get("resistance_axis0_count_slope_milli")
        slope1 = result.get("resistance_axis1_count_slope_milli")
        if slope0 is None or slope1 is None:
            return None
        return coil_resistance_difference_permille(int(slope0), int(slope1))

    def _theta_tau_ratio(self, result: dict) -> float | None:
        """Loop delay against the electrical time constant, when both are known."""
        tau_e_us = self._derive_tau_e_us(result)
        theta_e_us = result.get("theta_e_us")
        if not tau_e_us or theta_e_us is None:
            return None
        return int(theta_e_us) / tau_e_us

    @staticmethod
    def _derive_tau_e_us(result: dict) -> int | None:
        """Derive the electrical time constant the firmware stopped sending."""
        r_count_milli = result["r_count_milli"]
        if r_count_milli == 0:
            return None
        return result["l_count_micro"] * ELECTRICAL_MODEL_RESISTANCE_SCALE // r_count_milli

    def persist_commission_results(self, result: dict, profile_name: str) -> None:
        """Persist commissioning results to printer.cfg pending SAVE_CONFIG."""
        configfile = self.driver.printer.lookup_object("configfile")
        configfile.set(self.driver.name, "pid_flux_p", f"{int(result['flux_p'])}")
        configfile.set(self.driver.name, "pid_flux_i", f"{int(result['flux_i'])}")
        configfile.set(self.driver.name, "pid_torque_p", f"{int(result['torque_p'])}")
        configfile.set(self.driver.name, "pid_torque_i", f"{int(result['torque_i'])}")
        configfile.set(self.driver.name, "pid_velocity_p", f"{int(result['velocity_p'])}")
        configfile.set(self.driver.name, "pid_velocity_i", f"{int(result['velocity_i'])}")
        configfile.set(self.driver.name, "pid_position_p", f"{int(result['position_p'])}")
        configfile.set(self.driver.name, "pid_position_i", "0")
        configfile.set(
            self.driver.name, "pid_velocity_limit", f"{int(self._commissioned_velocity_limit())}"
        )
        configfile.set(
            self.driver.name,
            "identified_r_count_milli",
            f"{int(result['r_count_milli'])}",
        )
        plant_gain_milli = result.get("plant_gain_milli")
        if isinstance(plant_gain_milli, int) and plant_gain_milli > 0:
            configfile.set(self.driver.name, "identified_plant_gain_milli", f"{plant_gain_milli}")
        configfile.set(self.driver.name, "identified_lambda_us", f"{int(result['lambda_us'])}")
        configfile.set(
            self.driver.name,
            "identified_theta_e_us",
            f"{int(result['theta_e_us'])}",
        )
        configfile.set(
            self.driver.name,
            "identified_theta_source",
            f"{int(result.get('theta_source', 1))}",
        )
        configfile.set(
            self.driver.name,
            "identified_bandwidth_hz",
            f"{int(result['bandwidth_hz'])}",
        )
        tau_e_us = self._derive_tau_e_us(result)
        if tau_e_us is not None:
            configfile.set(self.driver.name, "identified_tau_e_us", f"{int(tau_e_us)}")
        configfile.set(
            self.driver.name,
            "identified_inner_warning_flags",
            f"{int(result.get('inner_warning_flags', 0))}",
        )
        self._persist_resistance_identification(configfile, result)
        self._persist_inductance_identification(configfile, result)
        self._persist_current_loop_identification(configfile, result)
        configfile.set(self.driver.name, "commissioning_profile", profile_name)
        configfile.set(self.driver.name, "commissioning_status", "commissioned")

    RESISTANCE_RESULT_KEYS: tuple[tuple[str, str], ...] = (
        ("resistance_selected_count_slope_milli", "identified_r_count_slope_milli"),
    )

    def _persist_resistance_identification(self, configfile, result: dict) -> None:
        """Persist firmware-owned resistance-identification evidence."""
        if "resistance_selected_count_slope_milli" not in result:
            return
        for result_key, config_key in self.RESISTANCE_RESULT_KEYS:
            configfile.set(self.driver.name, config_key, f"{int(result[result_key])}")

    INDUCTANCE_RESULT_KEYS: Sequence[tuple[str, str]] = (
        ("inductance_source", "identified_l_source"),
        (
            "inductance_reactance_count_ratio_milli",
            "identified_l_reactance_count_ratio_milli",
        ),
        ("inductance_saliency_status", "identified_l_saliency_status"),
    )

    def _persist_inductance_identification(self, configfile, result: dict) -> None:
        """Persist firmware-owned production inductance evidence."""
        if "inductance_reactance_count_ratio_milli" not in result:
            return
        for result_key, config_key in self.INDUCTANCE_RESULT_KEYS:
            configfile.set(self.driver.name, config_key, f"{int(result[result_key])}")

    CURRENT_LOOP_RESULT_KEYS: tuple[tuple[str, str], ...] = (
        ("current_gains_source", "identified_current_gains_source"),
        ("current_gains_tier", "identified_current_gains_tier"),
        (
            "current_retry_budget_exhausted",
            "identified_current_retry_budget_exhausted",
        ),
        ("current_failure_reason", "identified_current_failure_reason"),
    )

    def _persist_current_loop_identification(self, configfile, result: dict) -> None:
        """Persist firmware-owned current-loop commissioning evidence."""
        if "current_gains_source" not in result:
            return
        for result_key, config_key in self.CURRENT_LOOP_RESULT_KEYS:
            configfile.set(self.driver.name, config_key, f"{int(result[result_key])}")
