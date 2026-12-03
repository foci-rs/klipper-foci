"""Tests for klipper-foci per-driver config parsing."""

from __future__ import annotations

from dataclasses import fields

import pytest

from klipper_foci.config import (
    CONTROL_SETTING_FIELDS,
    FociControlSettings,
    FociDriverConfig,
    RuntimeValidationResult,
    gain_to_permille,
    parse_driver_config,
    stall_ceiling_units,
    stall_margin_units,
    validate_runtime_config,
)
from tests.mocks import (
    CommandError,
    MockConfig,
    MockMCU,
    MockMoveToolhead,
    complete_commission_result,
    make_config_driver,
    make_config_printer,
    make_driver,
)

CONFIG_FIELD_NAMES = {
    "name",
    "stepper_name",
    "run_current",
    "encoder_ppr",
    "voltage_limit",
    "encoder_reversed",
    "homing_current",
    "idle_flux_current",
    "stall_ceiling_mm",
    "stall_margin_mm",
    "stall_persistence",
    "rotation_distance",
    "homing_speed_mm_s",
    "microsteps",
    "full_steps",
    "planner_steps_per_rev",
    "step_pin_name",
    "mcu",
    "channel",
    "pid_flux_p",
    "pid_flux_i",
    "pid_torque_p",
    "pid_torque_i",
    "velocity_filter_hz",
    "torque_filter_hz",
    "position_filter_hz",
    "flux_filter_hz",
    "pid_position_p",
    "pid_position_i",
    "pid_velocity_p",
    "pid_velocity_i",
    "velocity_feedforward",
    "velocity_feedforward_gain",
    "accel_feedforward",
    "accel_feedforward_accel_gain",
    "accel_feedforward_decel_gain",
    "pid_velocity_limit",
    "identified_r_count_milli",
    "identified_lambda_us",
    "identified_theta_e_us",
    "identified_theta_source",
    "identified_bandwidth_hz",
    "identified_tau_e_us",
    "identified_inner_warning_flags",
    "identified_l_source",
    "identified_l_reactance_count_ratio_milli",
    "identified_l_saliency_status",
    "identified_current_gains_source",
    "identified_current_gains_tier",
    "identified_current_retry_budget_exhausted",
    "identified_current_failure_reason",
    "identified_r_count_slope_milli",
    "identified_plant_gain_milli",
    "commissioning_profile",
    "commissioning_status",
}


DRIVER_CONFIG_FACADE_FIELDS = {
    "name",
    "stepper_name",
    "mcu",
    "channel",
}


DISALLOWED_DRIVER_CONFIG_FACADE_FIELDS = CONFIG_FIELD_NAMES - DRIVER_CONFIG_FACADE_FIELDS


EXPECTED_CONTROL_SETTING_FIELDS = (
    "run_current",
    "voltage_limit",
    "pid_flux_p",
    "pid_flux_i",
    "pid_torque_p",
    "pid_torque_i",
    "velocity_filter_hz",
    "torque_filter_hz",
    "position_filter_hz",
    "flux_filter_hz",
    "pid_position_p",
    "pid_position_i",
    "pid_velocity_p",
    "pid_velocity_i",
    "velocity_feedforward",
    "velocity_feedforward_gain",
    "accel_feedforward",
    "accel_feedforward_accel_gain",
    "accel_feedforward_decel_gain",
    "pid_velocity_limit",
)


CURRENT_LOOP_FIELD_MAX_VALUES = {
    "identified_current_gains_source": 255,
    "identified_current_gains_tier": 255,
    "identified_current_retry_budget_exhausted": 255,
    "identified_current_failure_reason": 255,
}


INDUCTANCE_FIELD_MAX_VALUES = {
    "identified_l_source": 255,
    "identified_l_reactance_count_ratio_milli": None,
    "identified_l_saliency_status": 255,
}


ACTIVE_PID_GAIN_FIELDS = (
    "pid_flux_p",
    "pid_flux_i",
    "pid_torque_p",
    "pid_torque_i",
    "pid_position_p",
    "pid_position_i",
    "pid_velocity_p",
    "pid_velocity_i",
)


def make_foci_config(stepper_values=None, foci_values=None, chips=None):
    stepper_values = dict(stepper_values or {})
    stepper_values.setdefault("step_pin", "foci:STEP0")
    stepper_values.setdefault("dir_pin", "foci:DIR0")
    stepper_values.setdefault("oid", 10)
    printer, chips, sections = make_config_printer(
        {"stepper_x": stepper_values},
        chips=chips,
    )
    if foci_values:
        sections["foci stepper_x"].update(foci_values)
    return printer, chips, sections, MockConfig(printer, sections, "foci stepper_x")


def test_foci_driver_config_field_inventory_is_explicit():
    assert {field.name for field in fields(FociDriverConfig)} == CONFIG_FIELD_NAMES


def test_foci_control_settings_field_inventory_and_types_match_config():
    settings_fields = tuple(field.name for field in fields(FociControlSettings))
    assert settings_fields == EXPECTED_CONTROL_SETTING_FIELDS
    assert CONTROL_SETTING_FIELDS == EXPECTED_CONTROL_SETTING_FIELDS

    config_types = {field.name: field.type for field in fields(FociDriverConfig)}
    settings_types = {field.name: field.type for field in fields(FociControlSettings)}
    for field_name in EXPECTED_CONTROL_SETTING_FIELDS:
        assert settings_types[field_name] == config_types[field_name]


def test_parse_driver_config_captures_identity_motor_binding_and_defaults():
    printer, chips, _sections, config = make_foci_config(
        stepper_values={
            "microsteps": 32,
            "full_steps_per_rotation": 400,
            "rotation_distance": 32.0,
            "step_pin": "foci:STEP1",
            "oid": 10,
        },
        foci_values={
            "run_current": 1.25,
            "encoder_ppr": 2048,
            "encoder_direction": "reversed",
        },
    )

    parsed = parse_driver_config(config)

    assert parsed.name == "foci stepper_x"
    assert parsed.stepper_name == "stepper_x"
    assert parsed.run_current == 1.25
    assert parsed.encoder_ppr == 2048
    assert parsed.voltage_limit == 16000
    assert parsed.encoder_reversed is True
    assert parsed.rotation_distance == 32.0
    assert parsed.microsteps == 32
    assert parsed.full_steps == 400
    assert parsed.planner_steps_per_rev == 12800
    assert parsed.step_pin_name == "STEP1"
    assert parsed.mcu is chips["foci"]
    assert parsed.channel == 1
    assert printer.lookup_object("pins") is not None


def test_parse_driver_config_leaves_run_current_maximum_to_the_board_cap():
    _printer, _chips, _sections, config = make_foci_config(foci_values={"run_current": 20.0})

    assert parse_driver_config(config).run_current == 20.0

    _printer, _chips, _sections, config = make_foci_config(foci_values={"run_current": 0.0})
    with pytest.raises(CommandError, match="run_current must be above"):
        parse_driver_config(config)


def identify_with_cap(run_current, constants):
    chips = {"foci": MockMCU("foci", constants=constants)}
    printer, _chips, sections, _config = make_foci_config(
        foci_values={"run_current": run_current}, chips=chips
    )
    driver = make_config_driver(printer, sections, "foci stepper_x")
    driver._handle_mcu_identify()
    return driver


def test_identify_accepts_run_current_at_the_board_cap():
    driver = identify_with_cap(10.0, {"FOCI_MAX_RUN_CURRENT_MA": 10_000})

    assert driver.max_run_current_ma == 10_000


def test_identify_rejects_run_current_one_milliamp_over_the_board_cap():
    with pytest.raises(CommandError, match=r"10\.001.*10\.000 A.*foci"):
        identify_with_cap(10.001, {"FOCI_MAX_RUN_CURRENT_MA": 10_000})


def test_identify_requires_the_board_cap_constant():
    with pytest.raises(CommandError, match="FOCI_MAX_RUN_CURRENT_MA.*update the firmware"):
        identify_with_cap(0.8, {})


@pytest.mark.parametrize("bad", [0, "many", None])
def test_identify_rejects_unusable_board_cap_constant(bad):
    with pytest.raises(CommandError, match="FOCI_MAX_RUN_CURRENT_MA"):
        identify_with_cap(0.8, {"FOCI_MAX_RUN_CURRENT_MA": bad})


def test_parse_driver_config_idle_flux_current_defaults_to_none():
    _printer, _chips, _sections, config = make_foci_config()

    assert parse_driver_config(config).idle_flux_current is None


def test_parse_driver_config_accepts_explicit_idle_flux_of_zero_and_of_half_run_current():
    _printer, _chips, _sections, config = make_foci_config(
        foci_values={"run_current": 2.0, "idle_flux_current": 0}
    )
    assert parse_driver_config(config).idle_flux_current == 0.0

    _printer, _chips, _sections, config = make_foci_config(
        foci_values={"run_current": 2.0, "idle_flux_current": 1.0}
    )
    assert parse_driver_config(config).idle_flux_current == 1.0


def test_parse_driver_config_rejects_idle_flux_above_half_run_current():
    _printer, _chips, _sections, config = make_foci_config(
        foci_values={"run_current": 2.0, "idle_flux_current": 1.001}
    )

    with pytest.raises(CommandError, match=r"idle_flux_current 1\.001.*half.*run_current 2\.000"):
        parse_driver_config(config)


def identify_with_idle_flux(run_current, constants, idle_flux_current=None, missing=()):
    chips = {"foci": MockMCU("foci", constants=constants, missing_commands=missing)}
    values = {"run_current": run_current}
    if idle_flux_current is not None:
        values["idle_flux_current"] = idle_flux_current
    printer, _chips, sections, _config = make_foci_config(foci_values=values, chips=chips)
    driver = make_config_driver(printer, sections, "foci stepper_x")
    driver._handle_mcu_identify()
    return driver


BOARD_CONSTANTS = {"FOCI_MAX_RUN_CURRENT_MA": 10_000, "FOCI_DEFAULT_IDLE_FLUX_MA": 425}


def test_identify_uses_the_board_default_idle_flux():
    driver = identify_with_idle_flux(2.3, BOARD_CONSTANTS)

    assert driver.idle_flux_ma == 425
    assert "board default" in driver.idle_flux_note


def test_identify_caps_the_board_default_at_half_the_run_current_and_says_so():
    driver = identify_with_idle_flux(0.3, BOARD_CONSTANTS)

    assert driver.idle_flux_ma == 150
    assert "150 mA" in driver.idle_flux_note
    assert "half" in driver.idle_flux_note


def test_identify_explicit_idle_flux_overrides_the_board_default_including_zero():
    assert identify_with_idle_flux(2.3, BOARD_CONSTANTS, idle_flux_current=0).idle_flux_ma == 0
    assert identify_with_idle_flux(2.3, BOARD_CONSTANTS, idle_flux_current=0.3).idle_flux_ma == 300


def test_identify_without_the_default_constant_uses_zero_unless_the_option_is_set():
    constants = {"FOCI_MAX_RUN_CURRENT_MA": 10_000}

    assert identify_with_idle_flux(2.3, constants).idle_flux_ma == 0
    assert identify_with_idle_flux(2.3, constants, idle_flux_current=0.2).idle_flux_ma == 200


def test_identify_forces_zero_when_the_firmware_lacks_the_command():
    driver = identify_with_idle_flux(2.3, BOARD_CONSTANTS, missing=("tmc_set_idle_flux",))

    assert driver.idle_flux_ma == 0
    assert "tmc_set_idle_flux" in driver.idle_flux_note


def test_handle_connect_sends_the_idle_flux_hold_and_reports_it_once():
    printer, _chips, sections, _config = make_foci_config(
        foci_values={"run_current": 2.3},
        chips={"foci": MockMCU("foci", constants=BOARD_CONSTANTS)},
    )
    driver = make_config_driver(printer, sections, "foci stepper_x")
    driver._handle_mcu_identify()

    driver._handle_connect()

    cmds = driver.protocol.commands
    assert cmds.set_idle_flux.last_args == [10, 425]
    assert cmds.set_idle_flux.call_count == 1
    lines = [m for m in printer.lookup_object("gcode")._responses if "idle flux" in m]
    assert len(lines) == 1
    assert "425 mA" in lines[0]


def test_handle_connect_sends_the_reduced_default_and_reports_the_reduction_once():
    printer, _chips, sections, _config = make_foci_config(
        foci_values={"run_current": 0.3},
        chips={"foci": MockMCU("foci", constants=BOARD_CONSTANTS)},
    )
    driver = make_config_driver(printer, sections, "foci stepper_x")
    driver._handle_mcu_identify()

    driver._handle_connect()

    assert driver.protocol.commands.set_idle_flux.last_args == [10, 150]
    lines = [m for m in printer.lookup_object("gcode")._responses if "idle flux" in m]
    assert len(lines) == 1
    assert "150 mA" in lines[0] and "reduced" in lines[0]


def test_handle_connect_logs_a_warning_when_the_hold_is_reduced_or_unavailable(caplog):
    printer, _chips, sections, _config = make_foci_config(
        foci_values={"run_current": 0.3},
        chips={"foci": MockMCU("foci", constants=BOARD_CONSTANTS)},
    )
    driver = make_config_driver(printer, sections, "foci stepper_x")
    driver._handle_mcu_identify()

    with caplog.at_level("WARNING"):
        driver._handle_connect()

    assert [r.message for r in caplog.records if "idle flux" in r.message] == [
        "[foci stepper_x] idle flux hold: 150 mA RMS, the board default 425 mA reduced to half of "
        "run_current 0.300 A"
    ]


def test_handle_connect_logs_no_warning_when_the_hold_is_as_configured(caplog):
    printer, _chips, sections, _config = make_foci_config(
        foci_values={"run_current": 2.3},
        chips={"foci": MockMCU("foci", constants=BOARD_CONSTANTS)},
    )
    driver = make_config_driver(printer, sections, "foci stepper_x")
    driver._handle_mcu_identify()

    with caplog.at_level("WARNING"):
        driver._handle_connect()

    assert not [r for r in caplog.records if "idle flux" in r.message]


def test_handle_connect_sends_nothing_and_reports_once_when_the_command_is_missing():
    printer, _chips, sections, _config = make_foci_config(
        foci_values={"run_current": 2.3},
        chips={
            "foci": MockMCU(
                "foci", constants=BOARD_CONSTANTS, missing_commands=("tmc_set_idle_flux",)
            )
        },
    )
    driver = make_config_driver(printer, sections, "foci stepper_x")
    driver._handle_mcu_identify()

    driver._handle_connect()

    assert driver.protocol.commands.set_idle_flux is None
    lines = [m for m in printer.lookup_object("gcode")._responses if "tmc_set_idle_flux" in m]
    assert len(lines) == 1


def test_parse_driver_config_accepts_largest_encoder_ppr_that_fits_quadrature():
    _printer, _chips, _sections, config = make_foci_config(foci_values={"encoder_ppr": 0x3FFF_FFFF})

    parsed = parse_driver_config(config)

    assert parsed.encoder_ppr == 0x3FFF_FFFF


def test_parse_driver_config_rejects_encoder_ppr_above_quadrature_bound_with_context():
    _printer, _chips, _sections, config = make_foci_config(foci_values={"encoder_ppr": 0x4000_0000})

    with pytest.raises(CommandError) as excinfo:
        parse_driver_config(config)

    message = str(excinfo.value)
    assert "foci stepper_x" in message
    assert "encoder_ppr" in message
    assert "1073741824" in message
    assert "1..1073741823" in message


@pytest.mark.parametrize(
    ("stepper_values", "invalid_value"),
    [
        ({"microsteps": 0, "full_steps_per_rotation": 200}, 0),
        ({"microsteps": 256, "full_steps_per_rotation": 65537}, 16777472),
    ],
)
def test_parse_driver_config_rejects_invalid_planner_scale_with_context(
    stepper_values, invalid_value
):
    _printer, _chips, _sections, config = make_foci_config(stepper_values=stepper_values)

    with pytest.raises(CommandError) as excinfo:
        parse_driver_config(config)

    message = str(excinfo.value)
    assert "stepper_x" in message
    assert str(invalid_value) in message
    assert "1..16777216" in message


def test_parse_driver_config_preserves_persisted_and_tuning_fields():
    _printer, _chips, _sections, config = make_foci_config(
        foci_values={
            "pid_flux_p": 256,
            "pid_flux_i": 416,
            "pid_torque_p": 257,
            "pid_torque_i": 432,
            "velocity_filter_hz": 200,
            "torque_filter_hz": 100,
            "position_filter_hz": 300,
            "flux_filter_hz": 400,
            "pid_position_p": 640,
            "pid_position_i": 16,
            "pid_velocity_p": 1152,
            "pid_velocity_i": 32,
            "velocity_feedforward": True,
            "velocity_feedforward_gain": 7,
            "pid_velocity_limit": 500000,
            "identified_r_count_milli": 1700,
            "identified_lambda_us": 12,
            "identified_theta_e_us": 160,
            "identified_theta_source": 1,
            "identified_bandwidth_hz": 25,
            "identified_tau_e_us": 730,
            "identified_inner_warning_flags": 2,
            "identified_l_source": 1,
            "identified_l_reactance_count_ratio_milli": 8600,
            "identified_l_saliency_status": 1,
            "identified_current_gains_source": 1,
            "identified_current_gains_tier": 2,
            "identified_current_retry_budget_exhausted": 0,
            "identified_current_failure_reason": 0,
            "commissioning_profile": "balanced",
            "commissioning_status": "commissioned",
        },
    )

    parsed = parse_driver_config(config)

    assert parsed.pid_flux_p == 256
    assert parsed.pid_torque_i == 432
    assert parsed.velocity_filter_hz == 200
    assert parsed.flux_filter_hz == 400
    assert parsed.pid_position_p == 640
    assert parsed.pid_velocity_i == 32
    assert parsed.velocity_feedforward is True
    assert parsed.velocity_feedforward_gain == 7
    assert parsed.accel_feedforward is False
    assert parsed.accel_feedforward_accel_gain == 1000
    assert parsed.accel_feedforward_decel_gain == 1000
    assert parsed.pid_velocity_limit == 500000
    assert parsed.identified_r_count_milli == 1700
    assert parsed.identified_theta_source == 1
    assert parsed.identified_tau_e_us == 730
    assert parsed.identified_inner_warning_flags == 2
    assert parsed.identified_l_source == 1
    assert parsed.identified_l_reactance_count_ratio_milli == 8600
    assert parsed.identified_l_saliency_status == 1
    assert parsed.identified_current_gains_source == 1
    assert parsed.identified_current_gains_tier == 2
    assert parsed.identified_current_retry_budget_exhausted == 0
    assert parsed.identified_current_failure_reason == 0
    assert parsed.commissioning_profile == "balanced"
    assert parsed.commissioning_status == "commissioned"


def test_gain_default_and_maxval_and_retired_key():
    printer, _chips, sections, _config = make_foci_config(
        foci_values={"velocity_feedforward": "true"}
    )
    driver = make_config_driver(printer, sections, "foci stepper_x")
    driver._handle_mcu_identify()
    assert driver.settings.velocity_feedforward_gain == 1.0

    with pytest.raises(CommandError):
        p, _c, s, _cfg = make_foci_config(foci_values={"velocity_feedforward_gain": "40"})
        make_config_driver(p, s, "foci stepper_x")

    with pytest.raises(CommandError):
        p, _c, s, _cfg = make_foci_config(foci_values={"velocity_feedforward_multiplier": "40"})
        config = MockConfig(p, s, "foci stepper_x")
        parse_driver_config(config)
        unused = config.unused_options()
        assert "velocity_feedforward_multiplier" in unused
        raise CommandError(f"Option(s) {', '.join(unused)} in [foci stepper_x] are not valid")


def test_gain_to_permille_conversion():
    assert gain_to_permille(1.0) == 1000 and gain_to_permille(2.5) == 2500


def test_config_path_sends_gain_as_permille():
    printer, _chips, sections, _config = make_foci_config(
        foci_values={"velocity_feedforward": "true", "velocity_feedforward_gain": "1.0"}
    )
    driver = make_config_driver(printer, sections, "foci stepper_x")
    driver._handle_mcu_identify()
    driver._handle_connect()
    assert driver.protocol.commands.set_velocity_feedforward.last_args == [driver.oid, 1, 1000]


def test_parse_driver_config_bounds_current_loop_evidence_fields():
    for field_name, max_value in CURRENT_LOOP_FIELD_MAX_VALUES.items():
        with pytest.raises(CommandError, match="below minimum"):
            parsed_config_with({field_name: -1})
        with pytest.raises(CommandError, match="above maximum"):
            parsed_config_with({field_name: max_value + 1})


@pytest.mark.parametrize("field_name", ACTIVE_PID_GAIN_FIELDS)
def test_parse_driver_config_bounds_active_pid_gains(field_name):
    inner = dict.fromkeys(ACTIVE_PID_GAIN_FIELDS[:4], 0)
    outer = dict.fromkeys(ACTIVE_PID_GAIN_FIELDS[4:], 0)
    values = {**inner, **outer, field_name: 32767}

    parsed = parsed_config_with(values)

    assert getattr(parsed, field_name) == 32767

    values[field_name] = 32768
    with pytest.raises(CommandError, match=f"{field_name} above maximum"):
        parsed_config_with(values)


def test_parse_driver_config_bounds_inductance_evidence_fields():
    for field_name, max_value in INDUCTANCE_FIELD_MAX_VALUES.items():
        with pytest.raises(CommandError, match="below minimum"):
            parsed_config_with({field_name: -1})
        if max_value is not None:
            with pytest.raises(CommandError, match="above maximum"):
                parsed_config_with({field_name: max_value + 1})


def test_parse_driver_config_rejects_low_filter_hz():
    _printer, _chips, _sections, config = make_foci_config(foci_values={"velocity_filter_hz": 5})

    with pytest.raises(CommandError, match="velocity_filter_hz must be 0"):
        parse_driver_config(config)


def test_parse_driver_config_allows_current_filters_up_to_ten_khz():
    _printer, _chips, _sections, config = make_foci_config(
        foci_values={"torque_filter_hz": 10000, "flux_filter_hz": 10000}
    )

    parsed = parse_driver_config(config)

    assert parsed.torque_filter_hz == 10000
    assert parsed.flux_filter_hz == 10000


def test_parse_driver_config_rejects_current_filters_above_ten_khz():
    _printer, _chips, _sections, config = make_foci_config(foci_values={"torque_filter_hz": 10001})

    with pytest.raises(CommandError, match="above maximum"):
        parse_driver_config(config)


def test_parse_driver_config_rejects_velocity_filter_above_motion_ceiling():
    _printer, _chips, _sections, config = make_foci_config(foci_values={"velocity_filter_hz": 2000})

    with pytest.raises(CommandError, match="above maximum"):
        parse_driver_config(config)


def test_parse_driver_config_leaves_omitted_filters_unset_for_firmware_auto():
    _printer, _chips, _sections, config = make_foci_config()

    parsed = parse_driver_config(config)

    assert parsed.velocity_filter_hz is None
    assert parsed.torque_filter_hz is None
    assert parsed.position_filter_hz is None
    assert parsed.flux_filter_hz is None


def test_parse_driver_config_preserves_explicit_zero_filter_disable():
    _printer, _chips, _sections, config = make_foci_config(
        foci_values={
            "velocity_filter_hz": 0,
            "torque_filter_hz": 0,
            "position_filter_hz": 0,
            "flux_filter_hz": 0,
        }
    )

    parsed = parse_driver_config(config)

    assert parsed.velocity_filter_hz == 0
    assert parsed.torque_filter_hz == 0
    assert parsed.position_filter_hz == 0
    assert parsed.flux_filter_hz == 0


def test_parse_driver_config_keeps_motion_filters_capped_at_one_khz():
    for option in ("velocity_filter_hz", "position_filter_hz"):
        _printer, _chips, _sections, config = make_foci_config(foci_values={option: 1001})

        with pytest.raises(CommandError, match=f"{option} above maximum"):
            parse_driver_config(config)


def test_parse_driver_config_rejects_incomplete_inner_pid_group():
    _printer, _chips, _sections, config = make_foci_config(foci_values={"pid_flux_p": 256})

    with pytest.raises(CommandError, match="must be set as a complete group"):
        parse_driver_config(config)


def test_parse_driver_config_rejects_missing_linked_stepper_section():
    printer, _chips, sections, _config = make_foci_config()
    del sections["stepper_x"]

    with pytest.raises(CommandError, match="cannot find stepper section"):
        parse_driver_config(MockConfig(printer, sections, "foci stepper_x"))


def test_parse_driver_config_rejects_invalid_foci_step_pin():
    _printer, _chips, _sections, config = make_foci_config(
        stepper_values={"step_pin": "foci:STEP9"}
    )

    with pytest.raises(CommandError, match="not a FOCI STEP pin"):
        parse_driver_config(config)


def test_parse_driver_config_supports_dual_mcu_binding():
    mcu_x = MockMCU("foci_x")
    mcu_y = MockMCU("foci_y")
    printer, _chips, sections = make_config_printer(
        {
            "stepper_x": {"step_pin": "foci_x:STEP0", "oid": 10},
            "stepper_y": {"step_pin": "foci_y:STEP1", "oid": 12},
        },
        chips={"foci_x": mcu_x, "foci_y": mcu_y},
    )

    parsed_x = parse_driver_config(MockConfig(printer, sections, "foci stepper_x"))
    parsed_y = parse_driver_config(MockConfig(printer, sections, "foci stepper_y"))

    assert parsed_x.mcu is mcu_x
    assert parsed_x.channel == 0
    assert parsed_y.mcu is mcu_y
    assert parsed_y.channel == 1


def test_foci_driver_stores_config_settings_and_explicit_facade():
    _printer, _chips, sections, config = make_foci_config(
        stepper_values={"microsteps": 16, "full_steps_per_rotation": 400},
        foci_values={"run_current": 0.9, "encoder_ppr": 1200},
    )

    driver = make_config_driver(config.get_printer(), sections, "foci stepper_x")

    assert isinstance(driver.config, FociDriverConfig)
    assert isinstance(driver.settings, FociControlSettings)
    assert driver.config.run_current == 0.9
    assert driver.settings.run_current == 0.9
    assert driver.config.encoder_ppr == 1200
    assert driver.config.rotation_distance == 40.0
    assert driver.config.microsteps == 16
    assert driver.config.full_steps == 400
    assert driver.config.planner_steps_per_rev == 6400
    for field_name in DRIVER_CONFIG_FACADE_FIELDS:
        assert getattr(driver, field_name) == getattr(driver.config, field_name)
    for field_name in DISALLOWED_DRIVER_CONFIG_FACADE_FIELDS:
        assert not hasattr(driver, field_name), (
            f"{field_name} should live on driver.config or driver.settings, not the driver facade"
        )


def parsed_config_with(foci_values):
    _printer, _chips, _sections, config = make_foci_config(foci_values=foci_values)
    return parse_driver_config(config)


def assert_uncommissioned(result):
    assert isinstance(result, RuntimeValidationResult)
    assert result.runtime_status == "uncommissioned"
    assert result.active_gains is None


def test_validate_runtime_config_returns_uncommissioned_for_absent_status():
    result = validate_runtime_config(parsed_config_with({}))

    assert_uncommissioned(result)


def test_persisted_identified_values_keep_value_and_type_on_reload():
    """theta_e_us and bandwidth_hz survive a persist/reload round trip.

    ``persist_commission_results`` writes these as decimal strings (the
    ``configfile.set`` convention); parsing them back must recover the same
    int value and type the firmware originally reported.
    """
    config = parsed_config_with(
        {
            "identified_theta_e_us": "930",
            "identified_bandwidth_hz": "1700",
        }
    )

    assert config.identified_theta_e_us == 930
    assert isinstance(config.identified_theta_e_us, int)
    assert config.identified_bandwidth_hz == 1700
    assert isinstance(config.identified_bandwidth_hz, int)


COMMISSIONED_VALUES = {
    "commissioning_status": "commissioned",
    "commissioning_profile": "balanced",
    "pid_flux_p": 256,
    "pid_flux_i": 416,
    "pid_torque_p": 257,
    "pid_torque_i": 432,
    "identified_lambda_us": 12,
    "identified_theta_e_us": 160,
    "identified_bandwidth_hz": 1600,
    "pid_velocity_p": 1100,
    "pid_velocity_i": 48,
    "pid_position_p": 600,
    "pid_position_i": 64,
    "pid_velocity_limit": 300000,
}

LEGACY_AUTOTUNE_KEYS = (
    "autotune_status",
    "autotune_profile",
    "autotune_mode",
    "autotune_probed_velocity_mrev_s",
    "autotune_d_eq_q",
    "autotune_confidence_q",
    "autotune_band_lower_percent",
    "autotune_band_upper_percent",
    "autotune_band_position_q",
    "autotune_position_bound_units",
    "autotune_position_homing_peak_units",
    "autotune_position_motion_cruise_units",
    "autotune_position_velocity_ceiling_reached",
    "autotune_position_peak_velocity_mrev_s",
)

LEGACY_COMMISSIONED_KEYS = (
    "commissioned_velocity_p",
    "commissioned_velocity_i",
    "commissioned_position_p",
    "commissioned_position_i",
    "commissioned_velocity_limit",
)

# The [foci stepper_x] options a pre-change FOCI_SETUP wrote into the SAVE_CONFIG block.
PRE_CHANGE_SAVE_CONFIG_BLOCK = {
    "pid_flux_p": "256",
    "pid_flux_i": "416",
    "pid_torque_p": "257",
    "pid_torque_i": "432",
    "commissioned_velocity_p": "1152",
    "commissioned_velocity_i": "0",
    "commissioned_position_p": "640",
    "commissioned_position_i": "0",
    "commissioned_velocity_limit": "500000",
    "identified_r_count_milli": "1706",
    "identified_lambda_us": "0",
    "identified_theta_e_us": "160",
    "identified_theta_source": "1",
    "identified_bandwidth_hz": "1600",
    "identified_tau_e_us": "729",
    "identified_inner_warning_flags": "0",
    "identified_r_count_slope_milli": "1042",
    "identified_l_source": "1",
    "identified_l_reactance_count_ratio_milli": "8600",
    "identified_l_saliency_status": "1",
    "identified_current_gains_source": "1",
    "identified_current_gains_tier": "2",
    "identified_current_retry_budget_exhausted": "0",
    "identified_current_failure_reason": "0",
    "autotune_profile": "balanced",
    "autotune_status": "commissioned",
}

# The exact text foci-tune's config_block::render produces for velocity_p=1408, velocity_i=48,
# position_p=704, position_i=0 and the four filters at a 25 kHz PWM.
FOCI_TUNE_CONFIG_BLOCK = """[foci stepper_x]
pid_velocity_p: 1408     # 5.500 Q8.8
pid_velocity_i: 48       # 2.9 Hz corner at 25 kHz PWM
pid_position_p: 704      # 2.750 Q8.8
pid_position_i: 0
velocity_filter_hz: 150
torque_filter_hz: 0
position_filter_hz: 300
flux_filter_hz: 0
"""


def parse_pasted_block(text):
    """Parse a pasted printer.cfg block the way Klipper's config parser reads option lines."""
    values = {}
    for raw_line in text.splitlines()[1:]:
        entry = raw_line.split("#", 1)[0].strip()
        key, value = entry.split(":", 1)
        values[key.strip()] = value.strip()
    return values


def test_newly_commissioned_config_without_ringing_validates():
    """A config built from the trimmed post-change commission result validates.

    Firmware no longer sends ``ringing_count``, so a config persisted from the
    new flow carries no ``identified_ringing_count`` key at all; commissioned
    status must still validate on the remaining required fields alone.
    """
    result = validate_runtime_config(
        parsed_config_with({**COMMISSIONED_VALUES, "identified_tau_e_us": 730})
    )

    assert result.runtime_status == "commissioned"
    assert result.active_gains is not None


def test_validate_runtime_config_returns_commissioned_active_gains_from_pid_keys():
    result = validate_runtime_config(
        parsed_config_with({**COMMISSIONED_VALUES, "position_filter_hz": 200})
    )

    assert result.runtime_status == "commissioned"
    assert result.active_gains == {
        "flux_p": 256,
        "flux_i": 416,
        "torque_p": 257,
        "torque_i": 432,
        "velocity_p": 1100,
        "velocity_i": 48,
        "position_p": 600,
        "position_i": 64,
        "velocity_limit": 300000,
        "velocity_filter_hz": None,
        "torque_filter_hz": None,
        "position_filter_hz": 200,
        "flux_filter_hz": None,
    }


def test_q4_12_i_values_remain_exact_through_host_lifecycle():
    configured_i = {
        "flux_i": 416,
        "torque_i": 2544,
        "velocity_i": 8192,
        "position_i": 2048,
    }
    parsed = parsed_config_with(
        {
            **COMMISSIONED_VALUES,
            "pid_flux_i": configured_i["flux_i"],
            "pid_torque_i": configured_i["torque_i"],
            "pid_velocity_i": configured_i["velocity_i"],
            "pid_position_i": configured_i["position_i"],
        }
    )
    validation = validate_runtime_config(parsed)
    active = validation.active_gains
    assert active is not None

    driver = make_driver()
    driver.protocol.preload_active_gains(active, voltage_limit=29000)
    assert driver.protocol.commands.set_pid_gains.last_args == [
        driver.oid,
        256,
        configured_i["flux_i"],
        257,
        configured_i["torque_i"],
    ]
    assert driver.protocol.commands.set_position_gains.last_args == [
        driver.oid,
        600,
        configured_i["position_i"],
        1100,
        configured_i["velocity_i"],
    ]
    driver.state.active_gains = dict(active)
    assert {name: driver.state.active_gains[name] for name in configured_i} == configured_i

    class ConfigSink:
        def __init__(self):
            self.values = {}

        def set(self, section, key, value):
            self.values[(section, key)] = value

    sink = ConfigSink()
    driver.printer._objects["configfile"] = sink
    reply = complete_commission_result()
    reply.update(
        flux_i=configured_i["flux_i"],
        torque_i=configured_i["torque_i"],
        velocity_i=configured_i["velocity_i"],
    )
    driver.commissioning.persist_commission_results(reply, "balanced")
    assert sink.values[(driver.name, "pid_flux_i")] == str(configured_i["flux_i"])
    assert sink.values[(driver.name, "pid_torque_i")] == str(configured_i["torque_i"])
    assert sink.values[(driver.name, "pid_velocity_i")] == str(configured_i["velocity_i"])
    assert sink.values[(driver.name, "pid_position_i")] == "0"


def test_validate_runtime_config_preserves_explicit_zero_current_filter_disable():
    result = validate_runtime_config(
        parsed_config_with({**COMMISSIONED_VALUES, "torque_filter_hz": 0, "flux_filter_hz": 0})
    )

    assert result.runtime_status == "commissioned"
    assert result.active_gains["torque_filter_hz"] == 0
    assert result.active_gains["flux_filter_hz"] == 0


def test_validate_runtime_config_warns_for_unknown_status(caplog):
    result = validate_runtime_config(
        parsed_config_with({**COMMISSIONED_VALUES, "commissioning_status": "unsafe"})
    )

    assert_uncommissioned(result)
    assert "unknown commissioning_status='unsafe'" in caplog.text


@pytest.mark.parametrize("legacy_status", ["commissioned", "tuned"])
def test_legacy_autotune_status_never_counts_as_a_commissioning_state(legacy_status):
    values = {
        key: value for key, value in COMMISSIONED_VALUES.items() if "commissioning" not in key
    }

    result = validate_runtime_config(
        parsed_config_with({**values, "autotune_status": legacy_status})
    )

    assert_uncommissioned(result)


def test_validate_runtime_config_warns_for_missing_inner_and_identified_fields(caplog):
    result = validate_runtime_config(
        parsed_config_with(
            {
                "commissioning_status": "commissioned",
                "pid_flux_p": 256,
                "pid_flux_i": 416,
                "pid_torque_p": 257,
                "pid_torque_i": 432,
            }
        )
    )

    assert_uncommissioned(result)
    assert "missing required fields" in caplog.text
    assert "identified_lambda_us" in caplog.text
    assert "pid_velocity_p" in caplog.text


def test_commissioned_config_without_velocity_limit_is_uncommissioned(caplog):
    values = {k: v for k, v in COMMISSIONED_VALUES.items() if k != "pid_velocity_limit"}

    result = validate_runtime_config(parsed_config_with(values))

    assert_uncommissioned(result)
    assert "missing required fields: pid_velocity_limit" in caplog.text


def test_commissioned_config_without_any_outer_gain_is_uncommissioned(caplog):
    outer_keys = ("pid_velocity_p", "pid_velocity_i", "pid_position_p", "pid_position_i")
    values = {k: v for k, v in COMMISSIONED_VALUES.items() if k not in outer_keys}

    result = validate_runtime_config(parsed_config_with(values))

    assert_uncommissioned(result)
    assert "missing required fields" in caplog.text
    for key in outer_keys:
        assert key in caplog.text


OUTER_PID_KEYS = (
    "pid_velocity_p",
    "pid_velocity_i",
    "pid_position_p",
    "pid_position_i",
    "pid_velocity_limit",
)


@pytest.mark.parametrize("missing_key", OUTER_PID_KEYS)
def test_commissioned_config_missing_one_outer_key_loads_uncommissioned_without_crash(
    missing_key, caplog
):
    values = {k: v for k, v in COMMISSIONED_VALUES.items() if k != missing_key}
    _printer, _chips, sections, config = make_foci_config(foci_values=values)
    driver = make_config_driver(config.get_printer(), sections, "foci stepper_x")
    driver._handle_mcu_identify()
    caplog.clear()

    driver._handle_connect()

    assert driver.state.runtime_status == "uncommissioned"
    assert driver.state.active_gains is None
    assert f"missing required fields: {missing_key}." in caplog.text
    assert "Motor cannot be enabled until FOCI_SETUP is run" in caplog.text
    cmds = driver.protocol.commands
    if missing_key == "pid_velocity_limit":
        assert cmds.set_velocity_limit.call_count == 0
    else:
        assert cmds.set_position_gains.call_count == 0


def test_handle_connect_installs_validation_result():
    _printer, _chips, sections, config = make_foci_config(foci_values=COMMISSIONED_VALUES)
    driver = make_config_driver(config.get_printer(), sections, "foci stepper_x")
    driver._handle_mcu_identify()

    driver._handle_connect()

    assert driver.state.runtime_status == "commissioned"
    assert driver.state.active_gains["velocity_p"] == 1100


def test_pre_change_save_config_block_loads_uncommissioned_and_ignores_commissioned_gains(
    caplog,
):
    printer, _chips, sections, config = make_foci_config(foci_values=PRE_CHANGE_SAVE_CONFIG_BLOCK)
    parse_driver_config(config)
    assert config.unused_options() == []
    caplog.clear()
    driver = make_config_driver(printer, sections, "foci stepper_x")
    driver._handle_mcu_identify()

    driver._handle_connect()

    assert driver.state.runtime_status == "uncommissioned"
    assert driver.state.active_gains is None
    cmds = driver.protocol.commands
    assert cmds.set_position_gains.call_count == 0
    assert cmds.set_velocity_limit.call_count == 0
    legacy_warnings = [r for r in caplog.records if "legacy" in r.getMessage()]
    assert len(legacy_warnings) == 1
    message = legacy_warnings[0].getMessage()
    assert legacy_warnings[0].levelname == "WARNING"
    for key in ("autotune_profile", "autotune_status", *LEGACY_COMMISSIONED_KEYS):
        assert key in message
    assert "FOCI_SETUP" in message


def test_every_legacy_key_is_read_and_discarded_without_interpretation():
    legacy = dict.fromkeys((*LEGACY_AUTOTUNE_KEYS, *LEGACY_COMMISSIONED_KEYS), "not-a-number")
    _printer, _chips, _sections, config = make_foci_config(foci_values=legacy)

    parsed = parse_driver_config(config)

    assert config.unused_options() == []
    assert parsed.commissioning_status is None
    assert parsed.commissioning_profile is None
    assert parsed.pid_velocity_p is None
    assert parsed.pid_velocity_limit is None


def test_clean_config_logs_no_legacy_warning(caplog):
    parsed_config_with(COMMISSIONED_VALUES)

    assert "legacy" not in caplog.text


def test_foci_tune_block_over_commissioned_config_becomes_the_active_gains():
    pasted = parse_pasted_block(FOCI_TUNE_CONFIG_BLOCK)
    _printer, _chips, sections, config = make_foci_config(
        foci_values={**COMMISSIONED_VALUES, **pasted}
    )
    driver = make_config_driver(config.get_printer(), sections, "foci stepper_x")
    driver._handle_mcu_identify()

    driver._handle_connect()

    assert driver.state.runtime_status == "commissioned"
    assert driver.state.active_gains["velocity_p"] == 1408
    assert driver.state.active_gains["velocity_i"] == 48
    assert driver.state.active_gains["position_p"] == 704
    assert driver.state.active_gains["position_i"] == 0
    assert driver.state.active_gains["velocity_filter_hz"] == 150
    assert driver.state.active_gains["position_filter_hz"] == 300
    assert driver.state.active_gains["velocity_limit"] == 300000
    cmds = driver.protocol.commands
    assert cmds.set_position_gains.last_args == [10, 704, 0, 1408, 48]
    assert cmds.set_velocity_filter.last_args == [10, 150]
    assert cmds.set_position_filter.last_args == [10, 300]


_CONNECT_SAVED_GAINS = {
    **COMMISSIONED_VALUES,
    "position_filter_hz": 200,
    "voltage_limit": 16000,
}


def test_handle_connect_sends_each_command_once_with_saved_gains():
    """A commissioned config sends each startup command once, with its pid values."""
    _printer, _chips, sections, config = make_foci_config(foci_values=_CONNECT_SAVED_GAINS)
    driver = make_config_driver(config.get_printer(), sections, "foci stepper_x")
    driver._handle_mcu_identify()

    driver._handle_connect()

    cmds = driver.protocol.commands
    expected_last_args = {
        "set_current": [10, 800],
        "set_voltage_limit": [10, 16000],
        "query_adc_vm_offset": [10],
        "set_motion_scale": [10, 0, 1000, 4000],
        "set_encoder_dir": [10, 0, 0],
        "set_pid_gains": [10, 256, 416, 257, 432],
        "set_position_filter": [10, 200],
        "set_position_gains": [10, 600, 64, 1100, 48],
        "set_velocity_limit": [10, 300000],
    }
    for name, args in expected_last_args.items():
        command = getattr(cmds, name)
        assert command.call_count <= 1, f"{name} sent more than once"
        assert command.last_args == args

    for name in (
        "set_velocity_filter",
        "set_torque_filter",
        "set_flux_filter",
        "set_velocity_feedforward",
    ):
        assert getattr(cmds, name).call_count == 0


def test_handle_connect_matches_configure_startup_output_with_no_saved_gains():
    """Uncommissioned config: connect sequence is unchanged from configure_startup alone."""
    _printer, _chips, sections, config = make_foci_config(
        foci_values={
            "run_current": 0.8,
            "voltage_limit": 16000,
            "pid_position_p": 111,
            "pid_position_i": 22,
            "pid_velocity_p": 33,
            "pid_velocity_i": 44,
            "pid_velocity_limit": 5000,
            "position_filter_hz": 200,
        }
    )
    driver = make_config_driver(config.get_printer(), sections, "foci stepper_x")
    driver._handle_mcu_identify()

    driver._handle_connect()

    assert driver.state.active_gains is None
    cmds = driver.protocol.commands
    assert cmds.set_current.last_args == [10, 800]
    assert cmds.set_voltage_limit.last_args == [10, 16000]
    assert cmds.set_voltage_limit.call_count == 1
    assert cmds.set_position_gains.last_args == [10, 111, 22, 33, 44]
    assert cmds.set_position_gains.call_count == 1
    assert cmds.set_velocity_limit.last_args == [10, 5000]
    assert cmds.set_velocity_limit.call_count == 1
    assert cmds.set_position_filter.last_args == [10, 200]
    assert cmds.set_position_filter.call_count == 1
    for name in (
        "set_velocity_filter",
        "set_torque_filter",
        "set_flux_filter",
        "set_velocity_feedforward",
    ):
        assert getattr(cmds, name).call_count == 0


def test_handle_connect_reads_payloads_from_settings_not_config():
    _printer, _chips, sections, config = make_foci_config(
        foci_values={
            "run_current": 0.8,
            "encoder_ppr": 1200,
            "voltage_limit": 16000,
            "velocity_feedforward": False,
            "velocity_feedforward_gain": 1,
        }
    )
    driver = make_config_driver(config.get_printer(), sections, "foci stepper_x")
    driver._handle_mcu_identify()

    driver.settings.run_current = 1.5
    driver.settings.voltage_limit = 22000
    driver.settings.pid_flux_p = 101
    driver.settings.pid_flux_i = 102
    driver.settings.pid_torque_p = 103
    driver.settings.pid_torque_i = 104
    driver.settings.pid_position_p = 201
    driver.settings.pid_position_i = 202
    driver.settings.pid_velocity_p = 203
    driver.settings.pid_velocity_i = 204
    driver.settings.velocity_filter_hz = 40
    driver.settings.torque_filter_hz = 50
    driver.settings.position_filter_hz = 60
    driver.settings.flux_filter_hz = 70
    driver.settings.velocity_feedforward = True
    driver.settings.velocity_feedforward_gain = 9
    driver.settings.pid_velocity_limit = 123456

    driver.config.run_current = 0.1
    driver.config.voltage_limit = 0
    driver.config.pid_flux_p = None
    driver.config.pid_position_p = None
    driver.config.velocity_filter_hz = 0
    driver.config.velocity_feedforward = False
    driver.config.velocity_feedforward_gain = 1
    driver.config.pid_velocity_limit = None

    driver._handle_connect()

    assert driver.protocol.commands.set_current.last_args == [10, 1500]
    assert driver.protocol.commands.set_voltage_limit.last_args == [10, 22000]
    assert driver.protocol.commands.set_pid_gains.last_args == [
        10,
        101,
        102,
        103,
        104,
    ]
    assert driver.protocol.commands.set_position_gains.last_args == [
        10,
        201,
        202,
        203,
        204,
    ]
    assert driver.protocol.commands.set_velocity_filter.last_args == [10, 40]
    assert driver.protocol.commands.set_torque_filter.last_args == [10, 50]
    assert driver.protocol.commands.set_position_filter.last_args == [10, 60]
    assert driver.protocol.commands.set_flux_filter.last_args == [10, 70]
    assert driver.protocol.commands.set_velocity_feedforward.last_args == [
        10,
        1,
        gain_to_permille(9),
    ]
    assert driver.protocol.commands.set_velocity_limit.last_args == [10, 123456]


def test_handle_connect_reads_mechanical_payloads_from_config_not_facade():
    _printer, _chips, sections, config = make_foci_config(
        foci_values={
            "encoder_ppr": 1000,
            "encoder_direction": "reversed",
        }
    )
    driver = make_config_driver(config.get_printer(), sections, "foci stepper_x")
    driver._handle_mcu_identify()

    driver.encoder_ppr = 1
    driver.encoder_reversed = False
    driver.microsteps = 1
    driver.full_steps = 0

    driver._handle_connect()

    assert driver.protocol.commands.set_encoder_dir.last_args == [10, 0, 1]
    assert driver.protocol.commands.set_motion_scale.last_args == [10, 0, 1000, 4000]


@pytest.mark.parametrize("full_steps", [200, 400])
@pytest.mark.parametrize("microsteps", [1, 2, 4, 8, 16, 32, 64, 128, 256])
def test_handle_connect_supports_common_power_of_two_microsteps_without_warning(
    microsteps, full_steps
):
    printer, _chips, sections, _config = make_foci_config(
        stepper_values={
            "microsteps": microsteps,
            "full_steps_per_rotation": full_steps,
        }
    )
    driver = make_config_driver(printer, sections, "foci stepper_x")
    driver._handle_mcu_identify()

    driver._handle_connect()

    planner_steps_per_rev = full_steps * microsteps
    assert driver.protocol.commands.set_motion_scale.last_args == [
        10,
        0,
        1000,
        planner_steps_per_rev,
    ]
    output = "\n".join(printer.lookup_object("gcode")._responses)
    assert "Consider microsteps" not in output
    assert "does not match" not in output


def test_handle_connect_reports_exact_ldo_mapping():
    printer, _chips, sections, _config = make_foci_config(
        stepper_values={
            "microsteps": 16,
            "full_steps_per_rotation": 200,
            "rotation_distance": 40.0,
        }
    )
    driver = make_config_driver(printer, sections, "foci stepper_x")
    driver._handle_mcu_identify()

    driver._handle_connect()

    output = "\n".join(printer.lookup_object("gcode")._responses)
    assert (
        "planner=200*16=3200 steps/rev encoder=1000 ppr=4000 quadrature counts/rev\n"
        "tmc_grid=4096 pulses/rev step_width=16 position_units/pulse "
        "pulse_ratio=4096/3200\n"
        "accumulated_scale_error=0 instantaneous_error_bound=8 position_units"
    ) in output
    assert "rotation_distance=40" in output


def test_stall_units_use_distance_per_motor_revolution_with_gear_ratio():
    printer, _chips, sections, _config = make_foci_config(
        stepper_values={"rotation_distance": 40.0}
    )
    sections["stepper_x"]["gear_ratio"] = "3:1"
    driver = make_config_driver(printer, sections, "foci stepper_x")

    assert stall_ceiling_units(driver.config) == round(1.0 / (40.0 / 3.0) * 65536)


def test_homing_defaults_and_threshold_units():
    printer, _chips, sections, _config = make_foci_config(
        stepper_values={"rotation_distance": 40.0}
    )
    driver = make_config_driver(printer, sections, "foci stepper_x")
    cfg = driver.config
    assert cfg.homing_current == 0.0
    assert cfg.stall_ceiling_mm == 1.0
    assert cfg.stall_margin_mm == 0.15
    assert cfg.stall_persistence == 3
    assert stall_ceiling_units(cfg) == 1638
    assert stall_margin_units(cfg) == 246


def test_stall_margin_rejected_when_units_collapse_at_rounding_boundary():
    with pytest.raises(CommandError):
        printer, _chips, sections, _config = make_foci_config(
            stepper_values={"rotation_distance": 40.0},
            foci_values={
                "run_current": 2.3,
                "stall_ceiling_mm": "0.1501",
                "stall_margin_mm": "0.15",
            },
        )
        make_config_driver(printer, sections, "foci stepper_x")


@pytest.mark.parametrize(
    "values",
    [
        {"homing_current": "2.3"},
        {"homing_current": "2.26"},
        {"homing_current": "-0.1"},
        {"homing_current": "0"},
        {"stall_ceiling_mm": "0"},
        {"stall_ceiling_mm": "10.1"},
        {"stall_margin_mm": "0"},
        {"stall_margin_mm": "10.1"},
        {"stall_ceiling_mm": "0.5", "stall_margin_mm": "0.5"},
        {"stall_ceiling_mm": "0.5", "stall_margin_mm": "0.6"},
        {"stall_persistence": "0"},
        {"stall_persistence": "256"},
        {"stall_distance": "0.5"},
    ],
)
def test_homing_config_rejects_out_of_range(values):
    with pytest.raises(CommandError):
        printer, _chips, sections, _config = make_foci_config(
            stepper_values={"rotation_distance": 40.0},
            foci_values={"run_current": 2.3, **values},
        )
        make_config_driver(printer, sections, "foci stepper_x")


@pytest.mark.parametrize(
    "values,field_name,expected",
    [
        ({"stall_ceiling_mm": "5.0"}, "stall_ceiling_mm", 5.0),
        ({"stall_margin_mm": "0.3"}, "stall_margin_mm", 0.3),
        ({"stall_persistence": "1"}, "stall_persistence", 1),
        ({"stall_persistence": "255"}, "stall_persistence", 255),
        ({"homing_current": "2.0"}, "homing_current", 2.0),
    ],
)
def test_homing_config_accepts_boundary_values(values, field_name, expected):
    printer, _chips, sections, _config = make_foci_config(
        stepper_values={"rotation_distance": 40.0},
        foci_values={"run_current": 2.3, **values},
    )
    driver = make_config_driver(printer, sections, "foci stepper_x")
    assert getattr(driver.config, field_name) == expected


def test_stall_ceiling_and_margin_default_independently():
    printer, _chips, sections, _config = make_foci_config(
        stepper_values={"rotation_distance": 40.0},
        foci_values={"run_current": 2.3, "stall_ceiling_mm": "2.0"},
    )
    driver = make_config_driver(printer, sections, "foci stepper_x")
    assert driver.config.stall_ceiling_mm == 2.0
    assert driver.config.stall_margin_mm == 0.15

    printer, _chips, sections, _config = make_foci_config(
        stepper_values={"rotation_distance": 40.0},
        foci_values={"run_current": 2.3, "stall_margin_mm": "0.3"},
    )
    driver = make_config_driver(printer, sections, "foci stepper_x")
    assert driver.config.stall_ceiling_mm == 1.0
    assert driver.config.stall_margin_mm == 0.3


def test_homing_current_zero_is_rejected():
    with pytest.raises(CommandError):
        printer, _chips, sections, _config = make_foci_config(foci_values={"homing_current": "0"})
        make_config_driver(printer, sections, "foci stepper_x")


def test_mock_getfloat_does_not_validate_absent_default():
    """A default value must not be run through minval/maxval/above.

    Real Klipper's configfile.py returns the default immediately when the
    option is absent, before any bounds check. This is a regression test for
    the mock, independent of any FOCI-specific config field.
    """
    from tests.mocks import MockConfig

    config = MockConfig(printer=None, sections={"section": {}}, name="section")
    assert config.getfloat("missing_key", 0.0, above=0.0) == 0.0
    assert config.getint("missing_int_key", 0, minval=1) == 0


def _parse_with_foci_values(foci_values, stepper_values=None):
    _printer, _chips, _sections, config = make_foci_config(
        stepper_values=stepper_values or {"rotation_distance": 40.0},
        foci_values={"run_current": 2.3, **foci_values},
    )
    return parse_driver_config(config)


def test_parse_driver_config_rejects_encoder_ppr_above_bound_with_exact_message():
    with pytest.raises(CommandError) as excinfo:
        _parse_with_foci_values({"encoder_ppr": 0x4000_0000})

    assert str(excinfo.value) == (
        "encoder_ppr 1073741824 in [foci stepper_x] is outside 1..1073741823"
    )


def test_parse_driver_config_rejects_homing_current_inside_run_current_margin():
    with pytest.raises(CommandError) as excinfo:
        _parse_with_foci_values({"homing_current": "2.26"})

    assert str(excinfo.value) == (
        "homing_current 2.260 in [foci stepper_x] must be at least 0.050 below "
        "run_current 2.300 (omit homing_current to disable the homing clamp)"
    )


def test_parse_driver_config_rejects_stall_margin_not_below_ceiling():
    with pytest.raises(CommandError) as excinfo:
        _parse_with_foci_values({"stall_ceiling_mm": "0.5", "stall_margin_mm": "0.5"})

    assert str(excinfo.value) == (
        "stall_margin_mm 0.500 in [foci stepper_x] must be less than stall_ceiling_mm 0.500"
    )


def test_parse_driver_config_rejects_removed_stall_distance():
    with pytest.raises(CommandError) as excinfo:
        _parse_with_foci_values({"stall_distance": "0.5"})

    assert str(excinfo.value) == (
        "[foci stepper_x] stall_distance is removed; use stall_ceiling_mm and "
        "stall_margin_mm instead"
    )


def test_parse_driver_config_rejects_stall_ceiling_above_quarter_rotation_distance():
    with pytest.raises(CommandError) as excinfo:
        _parse_with_foci_values({"stall_ceiling_mm": "10.1"})

    assert str(excinfo.value) == (
        "stall_ceiling_mm 10.100 in [foci stepper_x] must be at most a quarter of "
        "rotation_distance (10.000)"
    )


def test_parse_driver_config_rejects_stall_units_that_collapse_after_rounding():
    with pytest.raises(CommandError) as excinfo:
        _parse_with_foci_values({"stall_ceiling_mm": "0.1501", "stall_margin_mm": "0.15"})

    assert str(excinfo.value) == (
        "stall_margin_mm 0.1500 in [foci stepper_x] rounds to 246 position units, which is "
        "not less than stall_ceiling_mm 0.1501 rounding to 246 position units "
        "(rotation_distance=40.000); the firmware compares the rounded unit values, so "
        "increase the gap between stall_margin_mm and stall_ceiling_mm"
    )


def test_parse_driver_config_rejects_planner_steps_with_exact_message():
    with pytest.raises(CommandError) as excinfo:
        _parse_with_foci_values(
            {}, stepper_values={"microsteps": 0, "full_steps_per_rotation": 200}
        )

    assert str(excinfo.value) == (
        "[foci stepper_x] stepper stepper_x planner_steps_per_rev=0 "
        "(full_steps_per_rotation=200 * microsteps=0) must be in 1..16777216"
    )


def test_parse_driver_config_reports_first_of_two_simultaneous_faults():
    with pytest.raises(CommandError) as excinfo:
        _parse_with_foci_values({"encoder_ppr": 0x4000_0000, "homing_current": "2.3"})

    assert "encoder_ppr" in str(excinfo.value)
    assert "homing_current" not in str(excinfo.value)


def test_parse_driver_config_reports_stall_fault_before_stepper_geometry_fault():
    with pytest.raises(CommandError) as excinfo:
        _parse_with_foci_values(
            {"stall_distance": "0.5"},
            stepper_values={"microsteps": 0, "full_steps_per_rotation": 200},
        )

    assert "stall_distance is removed" in str(excinfo.value)


def test_parse_driver_config_reports_current_fault_before_stall_fault():
    with pytest.raises(CommandError) as excinfo:
        _parse_with_foci_values({"homing_current": "2.3", "stall_distance": "0.5"})

    assert "homing_current" in str(excinfo.value)
    assert "stall_distance" not in str(excinfo.value)


def test_drivers_register_with_the_shared_move_guard():
    printer, _chips, sections = make_config_printer(
        {
            "stepper_x": {"step_pin": "foci:STEP0"},
            "stepper_y": {"step_pin": "foci:STEP1", "dir_pin": "foci:DIR1"},
        }
    )
    kinematics = printer.lookup_object("toolhead").get_kinematics()
    toolhead = MockMoveToolhead(kinematics)
    printer._objects["toolhead"] = toolhead
    driver_x = make_config_driver(printer, sections, "foci stepper_x")
    driver_y = make_config_driver(printer, sections, "foci stepper_y")
    calls = []
    driver_x.homing.ensure_calibrated = lambda: calls.append("stepper_x")
    driver_y.homing.ensure_calibrated = lambda: calls.append("stepper_y")
    foci = printer.lookup_object("foci")

    for handler in printer._event_handlers["klippy:connect"]:
        if getattr(handler, "__self__", None) is foci:
            handler()
    toolhead.move([110.0, 100.0, 10.0, 0.0], 50.0)

    assert driver_x.global_config is foci
    assert driver_y.global_config is foci
    assert calls == ["stepper_x"]
    assert len(toolhead.moves) == 1
