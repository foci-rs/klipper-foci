"""Calibrate an off FOCI motor before a move that needs it is queued.

An axis can be homed while its FOCI motor is off and uncalibrated, after
`SET_KINEMATIC_POSITION` or a single-stepper `SET_STEPPER_ENABLE ... ENABLE=0`. Klipper
then enables the motor lazily from its motion flush, which cannot pause the reactor for
calibration and shuts Klipper down on any error. The guard wraps `toolhead.move`, which runs
in G-code context, and calibrates such a motor there, before the move is queued.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from typing import Any

AXIS_NAMES = "xyz"


class MoveGuard:
    """Wraps the toolhead's `move` to calibrate uncalibrated FOCI motors a move activates."""

    def __init__(self, printer) -> None:
        self.printer = printer
        self._drivers: list[Any] = []
        self._uncalibrated: set[str] = set()
        self._installed_on = None

    def register(self, driver) -> None:
        """Track `driver`'s calibration state through its state listener."""
        name = driver.stepper_name
        self._drivers.append(driver)
        self._drivers.sort(key=lambda d: d.stepper_name)
        if not driver.state.is_calibrated:
            self._uncalibrated.add(name)

        def on_calibration_change(calibrated: bool) -> None:
            if calibrated:
                self._uncalibrated.discard(name)
            else:
                self._uncalibrated.add(name)

        driver.state.set_calibration_listener(on_calibration_change)

    def install(self, toolhead, move_factory: Callable[..., Any] | None = None) -> None:
        """Wrap `toolhead.move` once.

        Args:
            toolhead: The Klipper or Kalico toolhead instance.
            move_factory: Builds the validation move as
                `move_factory(toolhead, start_pos, end_pos, speed)`; defaults to the `Move`
                class of the module that defines the toolhead's class.
        """
        if self._installed_on is toolhead:
            return
        self._installed_on = toolhead
        if move_factory is None:
            move_factory = sys.modules[type(toolhead).__module__].Move
        original = toolhead.move

        def guarded_move(newpos, speed):
            if not self._uncalibrated:
                return original(newpos, speed)
            self._calibrate_for_move(toolhead, move_factory, newpos, speed)
            return original(newpos, speed)

        toolhead.move = guarded_move

    def _calibrate_for_move(self, toolhead, move_factory, newpos, speed) -> None:
        """Validate the move as `toolhead.move` does, then calibrate the motors it activates."""
        move = move_factory(toolhead, toolhead.commanded_pos, newpos, speed)
        if not move.move_d:
            return
        if move.is_kinematic_move:
            toolhead.kin.check_move(move)
        for index, extra_axis in enumerate(toolhead.extra_axes):
            if move.axes_d[index + 3]:
                extra_axis.check_move(move, index + 3)
        moved_axes = [axis for i, axis in enumerate(AXIS_NAMES) if move.axes_d[i] != 0.0]
        if not moved_axes:
            return
        steppers = {s.get_name(): s for s in toolhead.get_kinematics().get_steppers()}
        drained = False
        for driver in self._drivers:
            if driver.stepper_name not in self._uncalibrated:
                continue
            stepper = steppers.get(driver.stepper_name)
            if stepper is None or not any(stepper.is_active_axis(a) for a in moved_axes):
                continue
            if not drained:
                toolhead.wait_moves()
                drained = True
            driver.homing.ensure_calibrated()
