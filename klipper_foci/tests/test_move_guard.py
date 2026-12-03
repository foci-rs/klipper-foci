"""Tests for the move guard that calibrates an off FOCI motor before a move is queued."""

from types import SimpleNamespace

import pytest

from klipper_foci.move_guard import MoveGuard
from klipper_foci.state import FociRuntimeState
from tests.mocks import (
    CommandError,
    FakeMove,
    MockCartesianKinematics,
    MockMoveToolhead,
    MockPrinter,
    MockStepper,
)


def make_fake_driver(stepper_name, calls, *, fail=False):
    """A driver with the surface the guard uses; calibrating records `stepper_name`."""
    state = FociRuntimeState()

    def ensure_calibrated():
        calls.append(stepper_name)
        if fail:
            raise CommandError(f"{stepper_name} calibration failed")
        state.is_calibrated = True

    return SimpleNamespace(
        stepper_name=stepper_name,
        state=state,
        homing=SimpleNamespace(ensure_calibrated=ensure_calibrated),
    )


def make_guarded(steppers, driver_names, *, fail=()):
    """Install a guard on a move toolhead over `steppers`, with FOCI drivers for `driver_names`."""
    kinematics = MockCartesianKinematics([[stepper] for stepper in steppers])
    toolhead = MockMoveToolhead(kinematics)
    calls = []
    drivers = {name: make_fake_driver(name, calls, fail=name in fail) for name in driver_names}
    guard = MoveGuard(MockPrinter())
    for driver in drivers.values():
        guard.register(driver)
    guard.install(toolhead, move_factory=FakeMove)
    return toolhead, drivers, calls


CARTESIAN = [MockStepper("stepper_x"), MockStepper("stepper_y"), MockStepper("stepper_z")]


def corexy():
    return [
        MockStepper("stepper_x", active_axes="xy"),
        MockStepper("stepper_y", active_axes="xy"),
        MockStepper("stepper_z"),
    ]


def test_fast_path_calls_original_when_all_calibrated():
    toolhead, drivers, calls = make_guarded(CARTESIAN, ["stepper_x"])
    drivers["stepper_x"].state.is_calibrated = True

    toolhead.move([110.0, 100.0, 10.0, 0.0], 50.0)

    assert toolhead.moves == [([110.0, 100.0, 10.0, 0.0], 50.0)]
    assert calls == []
    assert toolhead.wait_moves_calls == 0


def test_uncalibrated_driver_calibrates_before_move():
    toolhead, _drivers, calls = make_guarded(CARTESIAN, ["stepper_x"])

    toolhead.move([110.0, 100.0, 10.0, 0.0], 50.0)

    assert calls == ["stepper_x"]
    assert toolhead.moves == [([110.0, 100.0, 10.0, 0.0], 50.0)]
    assert toolhead.wait_moves_calls == 1


def test_corexy_x_move_calibrates_both_motors():
    toolhead, _drivers, calls = make_guarded(corexy(), ["stepper_y", "stepper_x"])

    toolhead.move([110.0, 100.0, 10.0, 0.0], 50.0)

    assert calls == ["stepper_x", "stepper_y"]
    assert len(toolhead.moves) == 1


def test_corexy_diagonal_calibrates_the_motor_with_no_net_travel():
    toolhead, _drivers, calls = make_guarded(corexy(), ["stepper_x", "stepper_y"])

    toolhead.move([110.0, 110.0, 10.0, 0.0], 50.0)

    assert calls == ["stepper_x", "stepper_y"]


def test_y_move_leaves_cartesian_x_motor_alone():
    toolhead, _drivers, calls = make_guarded(CARTESIAN, ["stepper_x"])

    toolhead.move([100.0, 120.0, 10.0, 0.0], 50.0)

    assert calls == []
    assert len(toolhead.moves) == 1


def test_rejected_move_never_calibrates():
    toolhead, _drivers, calls = make_guarded(CARTESIAN, ["stepper_x"])
    toolhead.kin.homed = {0, 2}

    with pytest.raises(CommandError, match="Must home axis first"):
        toolhead.move([110.0, 110.0, 10.0, 0.0], 50.0)

    assert calls == []
    assert toolhead.moves == []


def test_extruder_only_move_does_not_calibrate():
    toolhead, _drivers, calls = make_guarded(CARTESIAN, ["stepper_x"])

    toolhead.move([100.0, 100.0, 10.0, 5.0], 5.0)

    assert calls == []
    assert len(toolhead.moves) == 1


def test_non_kinematic_foci_stepper_never_calibrates():
    toolhead, _drivers, calls = make_guarded(CARTESIAN, ["manual_stepper foo"])

    toolhead.move([110.0, 100.0, 10.0, 0.0], 50.0)

    assert calls == []
    assert len(toolhead.moves) == 1


def test_calibration_error_propagates_and_skips_move():
    toolhead, drivers, calls = make_guarded(CARTESIAN, ["stepper_x"], fail={"stepper_x"})

    with pytest.raises(CommandError, match="calibration failed"):
        toolhead.move([110.0, 100.0, 10.0, 0.0], 50.0)
    with pytest.raises(CommandError, match="calibration failed"):
        toolhead.move([110.0, 100.0, 10.0, 0.0], 50.0)

    assert toolhead.moves == []
    assert calls == ["stepper_x", "stepper_x"]
    assert drivers["stepper_x"].state.is_calibrated is False


def test_disable_after_calibration_reenters_slow_path():
    toolhead, drivers, calls = make_guarded(CARTESIAN, ["stepper_x"])
    drivers["stepper_x"].state.is_calibrated = True
    toolhead.move([110.0, 100.0, 10.0, 0.0], 50.0)

    drivers["stepper_x"].state.is_calibrated = False
    toolhead.move([120.0, 100.0, 10.0, 0.0], 50.0)

    assert calls == ["stepper_x"]
    assert len(toolhead.moves) == 2


def test_next_move_after_calibration_is_fast_path():
    toolhead, _drivers, calls = make_guarded(CARTESIAN, ["stepper_x"])
    toolhead.move([110.0, 100.0, 10.0, 0.0], 50.0)

    toolhead.move([120.0, 100.0, 10.0, 0.0], 50.0)

    assert calls == ["stepper_x"]
    assert toolhead.wait_moves_calls == 1
    assert len(toolhead.moves) == 2


def test_install_twice_wraps_once():
    toolhead = MockMoveToolhead(MockCartesianKinematics([[stepper] for stepper in CARTESIAN]))
    calls = []
    guard = MoveGuard(MockPrinter())
    guard.register(make_fake_driver("stepper_x", calls))

    guard.install(toolhead, move_factory=FakeMove)
    wrapped = toolhead.move
    guard.install(toolhead, move_factory=FakeMove)
    toolhead.move([110.0, 100.0, 10.0, 0.0], 50.0)

    assert toolhead.move is wrapped
    assert calls == ["stepper_x"]
    assert len(toolhead.moves) == 1
