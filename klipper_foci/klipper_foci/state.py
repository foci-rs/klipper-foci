"""Shared runtime state for one FOCI driver instance."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Literal, Protocol

CalibrationResponse = Mapping[str, int]
RuntimeStatus = Literal["uncommissioned", "commissioned"]


class CalibrationCompletion(Protocol):
    """Minimal protocol used by Klipper reactor completion objects."""

    def complete(self, result: CalibrationResponse) -> None:
        """Complete the wait with a firmware calibration response."""
        ...

    def wait(self, deadline: float) -> CalibrationResponse | None:
        """Wait until `deadline` and return the response or `None`."""
        ...


@dataclass
class FociRuntimeState:
    """Mutable runtime state shared by FOCI workflows for one stepper."""

    _is_calibrated: bool = field(default=False, repr=False)
    inhibited: bool = False
    last_commission_failure: str | None = None
    active_gains: dict[str, int | None] | None = None
    adc_vm_offset_raw: int | None = None
    runtime_status: RuntimeStatus = "uncommissioned"
    operation_lock: bool = False
    active_label: str | None = None
    calibration_completion: CalibrationCompletion | None = None
    _calibration_listener: Callable[[bool], None] | None = field(
        default=None, repr=False, compare=False
    )

    @property
    def is_calibrated(self) -> bool:
        """Whether the firmware reports this motor calibrated and armed."""
        return self._is_calibrated

    @is_calibrated.setter
    def is_calibrated(self, value: bool) -> None:
        self._is_calibrated = value
        if self._calibration_listener is not None:
            self._calibration_listener(value)

    def set_calibration_listener(self, listener: Callable[[bool], None] | None) -> None:
        """Call `listener` with the new value on every `is_calibrated` assignment."""
        self._calibration_listener = listener

    def try_acquire(self, label: str) -> bool:
        """Try to acquire the per-driver operation lock under `label`."""
        if self.operation_lock:
            return False
        self.operation_lock = True
        self.active_label = label
        return True

    def release(self) -> None:
        """Release the per-driver operation lock."""
        self.operation_lock = False
        self.active_label = None
