# TMC4671 register definitions and FOCI driver class.
#
# Copyright (C) 2026 Morton Jonuschat
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Register reference: TMC4671-LA datasheet rev 2.08

import logging
from collections.abc import Callable

from .commissioning import (
    CommissioningWorkflow,
)
from .config import (
    FociControlSettings,
    gain_to_permille,
    parse_driver_config,
    stall_ceiling_units,
    stall_margin_units,
    validate_runtime_config,
)
from .constants import FOCI_DEFAULT_IDLE_FLUX_MA_CONSTANT, FOCI_MAX_RUN_CURRENT_MA_CONSTANT
from .controls import (
    ControlsWorkflow,
)
from .diagnostics import DiagnosticsWorkflow
from .diagnostics.stepper_scale import POSITION_UNITS_PER_REV, tmc_grid
from .dump import RegisterDumpWorkflow
from .homing import HomingWorkflow
from .protocol import FociProtocol
from .registry import GCODE_COMMANDS, discover_optional_specs, register_gcode_commands
from .selftest import SelftestWorkflow
from .state import FociRuntimeState
from .virtual_endstop import FociVirtualEndstop


class FociDriver:
    """Klipper extras driver for a single TMC4671 FOC channel."""

    def __init__(self, config) -> None:
        self.printer = config.get_printer()
        self.global_config = self.printer.load_object(config, "foci")

        self.config = parse_driver_config(config)
        self.settings = FociControlSettings.from_config(self.config)
        self.name = self.config.name
        self.stepper_name = self.config.stepper_name
        self.mcu = self.config.mcu
        self.channel = self.config.channel

        self.oid: int | None = None
        self.stepper_oid: int | None = None
        self.max_run_current_ma: int | None = None
        self.idle_flux_ma: int = 0
        self.idle_flux_note: str = ""
        self.idle_flux_degraded: bool = False

        self.mcu_bound_hooks: list[Callable[[FociDriver], None]] = []
        self.protocol = FociProtocol(self)
        self.state = FociRuntimeState()
        self.global_config.move_guard.register(self)
        self.dump = RegisterDumpWorkflow(self)
        self.controls = ControlsWorkflow(self)
        self.homing = HomingWorkflow(self)
        self.virtual_endstop = FociVirtualEndstop(self)
        self.commissioning = CommissioningWorkflow(self)
        self.selftest = SelftestWorkflow(self)
        self.diagnostics = DiagnosticsWorkflow(self)

        gcode = self.printer.lookup_object("gcode")
        register_gcode_commands(
            self, gcode, command_specs=GCODE_COMMANDS + discover_optional_specs(self)
        )

        self.printer.register_event_handler("klippy:mcu_identify", self._handle_mcu_identify)
        self.printer.register_event_handler("klippy:connect", self._handle_connect)
        self.printer.register_event_handler(
            "homing:home_rails_begin", self.homing.handle_home_rails_begin
        )
        self.printer.register_event_handler(
            "homing:homing_move_begin", self.homing.handle_homing_move_begin
        )
        self.printer.register_event_handler(
            "homing:homing_move_end", self.homing.handle_homing_move_end
        )

    def _find_linked_stepper(self):
        toolhead = self.printer.lookup_object("toolhead", None)
        if toolhead is not None:
            kin = toolhead.get_kinematics()
            rails = getattr(kin, "rails", None)
            if rails is None and hasattr(kin, "get_rails"):
                rails = kin.get_rails()
            if rails is not None:
                for rail in rails:
                    for stepper in rail.get_steppers():
                        if stepper.get_name() == self.stepper_name:
                            return stepper
            get_steppers = getattr(kin, "get_steppers", None)
            if get_steppers is not None:
                for stepper in get_steppers():
                    if stepper.get_name() == self.stepper_name:
                        return stepper
        for _name, manual_stepper in self.printer.lookup_objects("manual_stepper"):
            steppers = getattr(manual_stepper, "steppers", [])
            for stepper in steppers:
                if stepper.get_name() == self.stepper_name:
                    return stepper
        return None

    def _resolve_stepper_oid(self) -> int:
        force_move = self.printer.lookup_object("force_move", None)
        if force_move is not None and hasattr(force_move, "lookup_stepper"):
            stepper = force_move.lookup_stepper(self.stepper_name)
        else:
            stepper = self._find_linked_stepper()
        if stepper is None or not hasattr(stepper, "get_oid"):
            raise self.printer.config_error(
                f"[{self.name}] could not resolve MCU stepper OID for {self.stepper_name}"
            )
        oid = stepper.get_oid()
        if oid is None:
            raise self.printer.config_error(
                f"[{self.name}] could not resolve MCU stepper OID for {self.stepper_name}"
            )
        return oid

    def _handle_mcu_identify(self) -> None:
        """Look up MCU commands after data dictionary is loaded."""
        self.stepper_oid = self._resolve_stepper_oid()
        self.oid = self.stepper_oid
        self.protocol.bind_mcu(self.mcu, self.oid)
        for hook in self.mcu_bound_hooks:
            hook(self)
        self.max_run_current_ma = self._read_run_current_cap()
        run_ma = int(self.settings.run_current * 1000.0)
        if run_ma > self.max_run_current_ma:
            raise self.printer.config_error(
                f"[{self.name}] run_current {self.settings.run_current:.3f} A exceeds the "
                f"{self.max_run_current_ma / 1000.0:.3f} A cap of MCU {self.mcu.get_name()}"
            )
        self.idle_flux_ma, self.idle_flux_note = self._resolve_idle_flux(run_ma)

    def _resolve_idle_flux(self, run_ma: int) -> tuple[int, str]:
        """Return the standing flux hold in milliamps RMS and a note for the connect-time line.

        An explicit `idle_flux_current` wins, including zero. Otherwise the board default applies,
        limited to half of the run current. With no `tmc_set_idle_flux` command on the firmware the
        hold is zero.
        """
        half_run_ma = run_ma // 2
        explicit = self.config.idle_flux_current
        if explicit is not None:
            wanted = min(int(explicit * 1000.0), half_run_ma)
            note = f"{wanted} mA RMS from idle_flux_current"
        else:
            default = self._read_idle_flux_default()
            wanted = min(default, half_run_ma)
            note = f"{wanted} mA RMS (board default)"
            if wanted < default:
                self.idle_flux_degraded = True
                note = (
                    f"{wanted} mA RMS, the board default {default} mA reduced to half of "
                    f"run_current {self.settings.run_current:.3f} A"
                )
        if self.protocol.commands.set_idle_flux is None:
            if wanted > 0:
                self.idle_flux_degraded = True
                return 0, (
                    f"0 mA RMS: the firmware lacks tmc_set_idle_flux, so the {wanted} mA hold "
                    "cannot be applied; update the firmware"
                )
            return 0, "0 mA RMS (firmware lacks tmc_set_idle_flux)"
        return wanted, note

    def _read_idle_flux_default(self) -> int:
        """Return the board's default hold in milliamps, or 0 when the MCU does not report one."""
        raw = self.mcu.get_constants().get(FOCI_DEFAULT_IDLE_FLUX_MA_CONSTANT)
        try:
            return max(int(raw), 0)
        except (TypeError, ValueError):
            return 0

    def _read_run_current_cap(self) -> int:
        """Return the board's run current cap in milliamps from the MCU dictionary."""
        mcu_name = self.mcu.get_name()
        constants = self.mcu.get_constants()
        if FOCI_MAX_RUN_CURRENT_MA_CONSTANT not in constants:
            raise self.printer.config_error(
                f"[{self.name}] MCU {mcu_name} does not report "
                f"{FOCI_MAX_RUN_CURRENT_MA_CONSTANT}; update the firmware"
            )
        raw = constants[FOCI_MAX_RUN_CURRENT_MA_CONSTANT]
        try:
            cap_ma = int(raw)
        except (TypeError, ValueError):
            cap_ma = 0
        if cap_ma <= 0:
            raise self.printer.config_error(
                f"[{self.name}] MCU {mcu_name} reports an invalid "
                f"{FOCI_MAX_RUN_CURRENT_MA_CONSTANT}: {raw!r}"
            )
        return cap_ma

    def _handle_connect(self) -> None:
        """Send truthful planner and encoder configuration to firmware."""
        settings = self.settings
        parsed = self.config
        run_ma: int = int(settings.run_current * 1000.0)

        validation = validate_runtime_config(self.config)
        self.state.runtime_status = validation.runtime_status
        self.state.active_gains = validation.active_gains

        pid_gains = None
        if settings.pid_flux_p is not None:
            pid_gains = (
                settings.pid_flux_p,
                settings.pid_flux_i,
                settings.pid_torque_p,
                settings.pid_torque_i,
            )
        position_gains = None
        if None not in (
            settings.pid_position_p,
            settings.pid_position_i,
            settings.pid_velocity_p,
            settings.pid_velocity_i,
        ):
            position_gains = (
                settings.pid_position_p,
                settings.pid_position_i,
                settings.pid_velocity_p,
                settings.pid_velocity_i,
            )
        self.protocol.configure_startup(
            current_ma=run_ma,
            idle_flux_ma=(
                self.idle_flux_ma if self.protocol.commands.set_idle_flux is not None else None
            ),
            voltage_limit=settings.voltage_limit,
            channel=self.channel,
            encoder_ppr=parsed.encoder_ppr,
            planner_steps_per_rev=parsed.planner_steps_per_rev,
            encoder_reversed=parsed.encoder_reversed,
            pid_gains=pid_gains,
            filter_hz={
                name: getattr(settings, f"{name}_filter_hz")
                for name in ("velocity", "torque", "position", "flux")
            },
            position_gains=position_gains,
            velocity_feedforward=(
                settings.velocity_feedforward,
                gain_to_permille(settings.velocity_feedforward_gain),
            ),
            velocity_limit=settings.pid_velocity_limit,
            homing=(
                round(parsed.homing_current * 1000.0),
                stall_ceiling_units(parsed),
                stall_margin_units(parsed),
                parsed.stall_persistence,
            ),
        )
        self._report_motion_scale_mapping()
        self._report_idle_flux()
        self.homing.apply_initial_state()

    def _report_idle_flux(self) -> None:
        """Print the idle flux hold that was sent, or why it was not."""
        line = f"[foci {self.stepper_name}] idle flux hold: {self.idle_flux_note}"
        if self.idle_flux_degraded:
            logging.warning(line)
        self.printer.lookup_object("gcode").respond_info(line)

    def _report_motion_scale_mapping(self) -> None:
        """Explain the deterministic startup mapping without overriding firmware."""
        parsed = self.config
        planner_steps = parsed.planner_steps_per_rev
        grid = tmc_grid(planner_steps)
        step_width = POSITION_UNITS_PER_REV // grid
        error_bound = str(step_width // 2) if step_width % 2 == 0 else "0.5"
        gcode = self.printer.lookup_object("gcode")
        gcode.respond_info(
            f"[foci {self.stepper_name}] motion scale:\nplanner={int(parsed.full_steps)}*"
            f"{int(parsed.microsteps)}={int(planner_steps)} steps/rev encoder="
            f"{int(parsed.encoder_ppr)} ppr={int(parsed.encoder_ppr * 4)} quadrature "
            f"counts/rev\ntmc_grid={int(grid)} pulses/rev step_width={int(step_width)} "
            f"position_units/pulse pulse_ratio={int(grid)}/{int(planner_steps)}"
            f"\naccumulated_scale_error=0 instantaneous_error_bound={error_bound} "
            f"position_units\nconfigured rotation_distance={parsed.rotation_distance:g}"
        )
