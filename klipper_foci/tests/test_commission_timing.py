"""Tests for commissioning timing evidence handling."""

import pytest

from klipper_foci import commissioning
from tests.mocks import (
    CommandError,
    MockConfigFile,
    MockGCmd,
    complete_commission_result,
    gain_floor_timing_reply,
    make_driver,
    timing_reply,
)


def test_timing_rejection_is_not_downgraded():
    driver = make_driver()

    driver.commissioning.handle_commission_timing(
        timing_reply(method=2, status=2, requested_period_us=160)
    )

    assert driver.commissioning.timing_by_method[2]["status"] == 2


def test_timing_summary_decodes_not_run_accepted_and_rejected():
    packed = 0 | (1 << 2) | (2 << 4) | (1 << 6) | (5 << 8) | (40 << 16)

    summary = commissioning.decode_timing_summary(packed)

    assert summary == {
        "statuses": {0: 0, 1: 1, 2: 2},
        "rejected": True,
        "overflowed": False,
        "missed_samples": 5,
        "max_lateness_us": 40,
    }


def test_timing_formatter_uses_microseconds_and_exact_field_order():
    assert commissioning.format_timing_evidence("resistance", timing_reply()) == (
        "timing resistance: status=accepted period_us=5000 valid=8 missed=0 "
        "max_lateness_us=12 max_interval_us=5012 max_poll_wall_us=20 "
        "max_spi_wall_us=8"
    )


def test_timing_detail_must_match_terminal_summary():
    driver = make_driver()
    driver.commissioning.handle_commission_timing(timing_reply(status=2))

    with pytest.raises(ValueError, match="resistance.*detail=rejected.*summary=accepted"):
        driver.commissioning.consume_timing_evidence(1)


def test_rejected_timing_is_fatal_even_with_plausible_model_values():
    driver = make_driver()
    driver.printer._objects["configfile"] = MockConfigFile()
    result = complete_commission_result()
    result["timing_summary"] = 2 << 4 | 1 << 6

    def drive_rejected_timing(_args):
        driver.commissioning.handle_commission_timing(
            timing_reply(method=2, status=2, requested_period_us=160)
        )
        driver.commissioning.result = result
        driver.commissioning.done = True

    driver.protocol.commands.commission.send = drive_rejected_timing

    with pytest.raises(CommandError, match="delay_timing"):
        driver.commissioning.commission(MockGCmd({"PROFILE": "balanced"}))

    assert not driver.state.is_calibrated
    assert driver.commissioning.timing_by_method == {}


def test_rejected_timing_forces_a_real_disable_of_the_armed_motor():
    driver = make_driver()
    driver.printer._objects["configfile"] = MockConfigFile()
    result = complete_commission_result()
    result["timing_summary"] = 2 << 4 | 1 << 6
    enable_line = driver.printer.lookup_object("stepper_enable").lookup_enable(driver.stepper_name)

    def drive_rejected_timing(_args):
        driver.commissioning.handle_commission_timing(
            timing_reply(method=2, status=2, requested_period_us=160)
        )
        driver.commissioning.result = result
        driver.commissioning.done = True

    driver.protocol.commands.commission.send = drive_rejected_timing

    with pytest.raises(CommandError, match="delay_timing"):
        driver.commissioning.commission(MockGCmd({"PROFILE": "balanced"}))

    assert not enable_line.is_motor_enabled()
    assert enable_line.real_disable_count == 1


def test_rejected_timing_disables_motor_with_enable_hooks_installed():
    driver = make_driver()
    driver.printer._objects["configfile"] = MockConfigFile()
    driver.homing.install_enable_hooks()
    result = complete_commission_result()
    result["timing_summary"] = 2 << 4 | 1 << 6
    enable_line = driver.printer.lookup_object("stepper_enable").lookup_enable(driver.stepper_name)

    def drive_rejected_timing(_args):
        driver.commissioning.handle_commission_timing(
            timing_reply(method=2, status=2, requested_period_us=160)
        )
        driver.commissioning.result = result
        driver.commissioning.done = True

    driver.protocol.commands.commission.send = drive_rejected_timing

    with pytest.raises(CommandError, match="timing evidence rejected"):
        driver.commissioning.commission(MockGCmd({"PROFILE": "balanced"}))

    assert enable_line.real_disable_count == 1
    assert enable_line.enable_count == 0
    assert driver.state.inhibited


def timing_lines(gcmd):
    return [line for line in gcmd._responses if "gain_floor_timing" in line]


def test_gain_floor_timing_line_has_exact_fields():
    entry = gain_floor_timing_reply(capture=1, result=0, dropped_slots=3)

    line = commissioning.format_gain_floor_timing("stepper_x", entry)

    assert line == (
        "FOCI stepper_x gain_floor_timing: capture=1 result=0 dropped=3 valid=64 "
        "first_dropped=none max_lateness_us=11 max_service_us=22 max_spi_wall_us=33 "
        "analog_spans=1 analog_busy_us=44 usb_spans=2 usb_busy_us=55"
    )


def test_success_reports_every_capture_and_the_worst():
    driver = make_driver()
    driver.printer._objects["configfile"] = MockConfigFile()
    drops = [1, 0, 5, 2]

    def drive_success(_args):
        for capture, dropped in enumerate(drops):
            driver.commissioning.handle_gain_floor_timing(
                gain_floor_timing_reply(capture=capture, dropped_slots=dropped)
            )
        driver.commissioning.result = complete_commission_result()
        driver.commissioning.done = True

    driver.protocol.commands.commission.send = drive_success
    gcmd = MockGCmd({"PROFILE": "balanced"})
    driver.commissioning.commission(gcmd)

    lines = timing_lines(gcmd)
    name = driver.stepper_name
    assert len(lines) == 5
    for capture, line in enumerate(lines[:4]):
        assert f"capture={capture} result=0 dropped={drops[capture]} " in line
    assert lines[4] == f"FOCI {name} gain_floor_timing worst: capture=2 dropped=5"


def test_coverage_failure_reports_captures_and_names_the_failing_one():
    driver = make_driver()

    def drive_failure(_args):
        for capture in range(2):
            driver.commissioning.handle_gain_floor_timing(gain_floor_timing_reply(capture=capture))
        driver.commissioning.handle_gain_floor_timing(
            gain_floor_timing_reply(
                capture=2,
                result=113,
                dropped_slots=9,
                first_dropped_slot=41,
                analog_spans=2,
                analog_busy_us=150,
                usb_spans=7,
                usb_busy_us=90,
            )
        )
        driver.commissioning.handle_commission_phase({"phase": 0, "status": 113})

    driver.protocol.commands.commission.send = drive_failure
    gcmd = MockGCmd({"PROFILE": "balanced"})

    with pytest.raises(CommandError) as raised:
        driver.commissioning.commission(gcmd)

    assert (
        "(capture 2: dropped 9, first dropped slot 41, analog 2 spans 150 us, usb 7 spans 90 us)"
    ) in str(raised.value)
    assert len([line for line in timing_lines(gcmd) if "gain_floor_timing:" in line]) == 3


def test_failure_without_captures_prints_no_timing_lines():
    driver = make_driver()

    def drive_failure(_args):
        driver.commissioning.handle_commission_phase({"phase": 0, "status": 113})

    driver.protocol.commands.commission.send = drive_failure
    gcmd = MockGCmd({"PROFILE": "balanced"})

    with pytest.raises(CommandError):
        driver.commissioning.commission(gcmd)

    assert timing_lines(gcmd) == []


def test_second_run_does_not_show_previous_captures():
    driver = make_driver()
    driver.printer._objects["configfile"] = MockConfigFile()
    captures = [2]

    def drive_success(_args):
        for capture in range(captures[0]):
            driver.commissioning.handle_gain_floor_timing(gain_floor_timing_reply(capture=capture))
        driver.commissioning.result = complete_commission_result()
        driver.commissioning.done = True

    driver.protocol.commands.commission.send = drive_success
    driver.commissioning.commission(MockGCmd({"PROFILE": "balanced"}))
    captures[0] = 0
    second = MockGCmd({"PROFILE": "balanced"})
    driver.commissioning.commission(second)

    assert timing_lines(second) == []
