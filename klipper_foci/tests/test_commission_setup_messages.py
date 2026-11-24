"""Tests for the FOCI_SETUP operator messages: success line, diagnostics, re-run advice."""

import logging

import pytest

from klipper_foci.commissioning import TRANSIENT_FAILURE_CODES, TROUBLESHOOTING_DOC_LINKS
from tests.mocks import (
    CommandError,
    MockConfigFile,
    MockGCmd,
    complete_commission_result,
    make_driver,
)

RERUN_ADVICE = "Send M84, wait at least 45 seconds, then run FOCI_SETUP again."


def _run_success(plant_gain_milli):
    d = make_driver()
    d.printer._objects["configfile"] = MockConfigFile()
    result = complete_commission_result()
    result.update({"velocity_p": 516, "velocity_i": 258, "position_p": 164})
    if plant_gain_milli is not None:
        result["plant_gain_milli"] = plant_gain_milli

    def drive_success(_args):
        d.commissioning.result = result
        d.commissioning.done = True

    d.protocol.commands.commission.send = drive_success
    gcmd = MockGCmd({"PROFILE": "balanced"})
    d.commissioning.commission(gcmd)
    return gcmd._responses[0]


def test_success_line_reports_installed_outer_loop_gains_and_plant_gain():
    line = _run_success(16700)

    assert "resistance/inductance identified, current gains applied" in line
    assert "outer-loop starting gains installed" in line
    assert "velocity_p=516 velocity_i=258 position_p=164" in line
    assert "plant_gain=16.7 rad/s^2 per count" in line
    assert line.endswith("Tune them with foci-tune.")


@pytest.mark.parametrize("plant_gain_milli", [None, 0])
def test_success_line_marks_plant_gain_unavailable(plant_gain_milli):
    line = _run_success(plant_gain_milli)

    assert "plant_gain=unavailable" in line
    assert "velocity_p=516 velocity_i=258 position_p=164" in line


def _fail_terminal(status, with_detail=False):
    d = make_driver()
    d.global_config.debug = True
    result = complete_commission_result()
    result["status"] = status

    def drive(_args):
        if with_detail:
            d.commissioning.handle_commission_detail(
                {"phase": 5, "code": 28, "status": 1, "value0": 0, "value1": 0, "value2": 0}
            )
        d.commissioning.result = result
        d.commissioning.done = True

    d.protocol.commands.commission.send = drive
    gcmd = MockGCmd({"PROFILE": "balanced"})
    with pytest.raises(CommandError):
        d.commissioning.commission(gcmd)
    return gcmd


def _fail_mid_run(code):
    d = make_driver()

    def drive(_args):
        d.commissioning.error_code = code
        d.commissioning.last_phase_id = 5

    d.protocol.commands.commission.send = drive
    gcmd = MockGCmd({"PROFILE": "balanced"})
    with pytest.raises(CommandError):
        d.commissioning.commission(gcmd)
    return gcmd


def test_terminal_failure_logs_collected_diagnostics(caplog):
    with caplog.at_level(logging.INFO, logger="klipper_foci.commissioning"):
        _fail_terminal(32, with_detail=True)

    assert "commissioning diagnostics" in caplog.text


@pytest.mark.parametrize("code", [32, 125])
def test_transient_failure_advises_rerun_on_both_paths(code):
    assert code in TRANSIENT_FAILURE_CODES
    assert RERUN_ADVICE in _fail_terminal(code)._responses
    assert RERUN_ADVICE in _fail_mid_run(code)._responses


@pytest.mark.parametrize("code", [7, 14])
def test_non_transient_failure_gives_no_rerun_advice_on_both_paths(code):
    assert RERUN_ADVICE not in _fail_terminal(code)._responses
    assert RERUN_ADVICE not in _fail_mid_run(code)._responses


def test_troubleshooting_links_point_at_the_site_page():
    assert set(TROUBLESHOOTING_DOC_LINKS.values()) == {"https://foci.rs/troubleshooting/"}
