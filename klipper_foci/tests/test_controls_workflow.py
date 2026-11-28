"""Tests for FOCI runtime controls workflow behavior."""

import unittest

from tests.mocks import (
    SAMPLE_ACTIVE_GAINS,
    CommandError,
    MockGCmd,
    make_driver,
)


class TestDebugGainsCommand(unittest.TestCase):
    def test_inner_gain_boundary_rejects_negative_register_encoding(self):
        d = make_driver()
        command = d.protocol.commands.set_pid_gains
        maximum = {
            "FLUX_P": 32767,
            "FLUX_I": 32767,
            "TORQUE_P": 32767,
            "TORQUE_I": 32767,
        }

        d.controls.set_inner_gains(MockGCmd(maximum))

        self.assertEqual(command.call_count, 1)
        self.assertEqual(command.last_args, [d.oid, 32767, 32767, 32767, 32767])

        for key in maximum:
            with self.subTest(key=key):
                params = dict(maximum)
                params[key] = 32768
                previous_args = list(command.last_args)
                previous_count = command.call_count

                with self.assertRaises(CommandError):
                    d.controls.set_inner_gains(MockGCmd(params))

                self.assertEqual(command.call_count, previous_count)
                self.assertEqual(command.last_args, previous_args)

    def test_outer_gain_boundary_rejects_negative_register_encoding(self):
        d = make_driver()
        command = d.protocol.commands.set_position_gains
        maximum = {
            "VELOCITY_P": 32767.0 / 256.0,
            "VELOCITY_I": 32767.0 / 4096.0,
            "POSITION_P": 32767.0 / 256.0,
            "POSITION_I": 32767.0 / 4096.0,
        }

        d.controls.set_gains(MockGCmd(maximum))

        self.assertEqual(command.call_count, 1)
        self.assertEqual(command.last_args, [d.oid, 32767, 32767, 32767, 32767])

        for key in maximum:
            with self.subTest(key=key):
                params = dict(maximum)
                params[key] = 128.0 if key.endswith("_P") else 8.0
                previous_args = list(command.last_args)
                previous_count = command.call_count

                with self.assertRaises(CommandError):
                    d.controls.set_gains(MockGCmd(params))

                self.assertEqual(command.call_count, previous_count)
                self.assertEqual(command.last_args, previous_args)

    def test_sets_run_current_in_milliamps_without_persisting(self):
        d = make_driver()

        gcmd = MockGCmd({"RUN_CURRENT": 10.0})
        d.controls.set_current(gcmd)

        self.assertEqual(d.protocol.commands.set_current.last_args, [d.oid, 10000])
        self.assertEqual(d.settings.run_current, 10.0)
        self.assertEqual(d.config.run_current, 0.8)
        self.assertIn("run_current=10.000A", gcmd.last_info)

        previous_count = d.protocol.commands.set_current.call_count
        with self.assertRaisesRegex(CommandError, "10.001.*10.000 A"):
            d.controls.set_current(MockGCmd({"RUN_CURRENT": 10.001}))
        self.assertEqual(d.protocol.commands.set_current.call_count, previous_count)
        self.assertEqual(d.settings.run_current, 10.0)

    def test_set_current_is_refused_while_accel_feedforward_is_live(self):
        cases = {"accel_gain": (1000, 0), "decel_gain": (0, 1000)}
        for name, (accel_gain, decel_gain) in cases.items():
            with self.subTest(case=name):
                d = make_driver()
                d.settings.accel_feedforward = True
                d.settings.accel_feedforward_accel_gain = accel_gain
                d.settings.accel_feedforward_decel_gain = decel_gain
                previous_run_current = d.settings.run_current

                with self.assertRaises(CommandError):
                    d.controls.set_current(MockGCmd({"RUN_CURRENT": 1.0}))

                self.assertEqual(d.protocol.commands.set_current.call_count, 0)
                self.assertEqual(d.settings.run_current, previous_run_current)

    def test_set_current_is_allowed_when_accel_feedforward_is_off_or_both_gains_are_zero(self):
        cases = {"disabled": (False, 1000, 1000), "zero_gains": (True, 0, 0)}
        for name, (enabled, accel_gain, decel_gain) in cases.items():
            with self.subTest(case=name):
                d = make_driver()
                d.settings.accel_feedforward = enabled
                d.settings.accel_feedforward_accel_gain = accel_gain
                d.settings.accel_feedforward_decel_gain = decel_gain

                d.controls.set_current(MockGCmd({"RUN_CURRENT": 1.0}))

                self.assertEqual(d.protocol.commands.set_current.call_count, 1)
                self.assertEqual(d.settings.run_current, 1.0)

    def test_requests_position_and_velocity_gains_without_claiming_applied_state(self):
        d = make_driver()
        d.settings.pid_velocity_p = 101
        d.settings.pid_velocity_i = 102
        d.settings.pid_position_p = 103
        d.settings.pid_position_i = 104
        previous_active_gains = dict(SAMPLE_ACTIVE_GAINS)
        previous_active_gains.update(
            velocity_p=301,
            velocity_i=302,
            position_p=303,
            position_i=304,
        )
        d.state.active_gains = previous_active_gains.copy()

        gcmd = MockGCmd(
            {
                "VELOCITY_P": "2.0",
                "VELOCITY_I": "0.1015625",
                "POSITION_P": "1.0",
                "POSITION_I": "0.62109375",
            }
        )
        d.controls.set_gains(gcmd)

        self.assertEqual(
            d.protocol.commands.set_position_gains.last_args,
            [d.oid, 256, 2544, 512, 416],
        )
        self.assertEqual(d.settings.pid_velocity_p, 101)
        self.assertEqual(d.settings.pid_velocity_i, 102)
        self.assertEqual(d.settings.pid_position_p, 103)
        self.assertEqual(d.settings.pid_position_i, 104)
        self.assertEqual(d.state.active_gains, previous_active_gains)
        self.assertIn("requested", gcmd.last_info)

    def test_requests_inner_gains_without_claiming_applied_state(self):
        d = make_driver()
        d.settings.pid_flux_p = 201
        d.settings.pid_flux_i = 202
        d.settings.pid_torque_p = 203
        d.settings.pid_torque_i = 204
        previous_active_gains = dict(SAMPLE_ACTIVE_GAINS)
        previous_active_gains.update(
            flux_p=401,
            flux_i=402,
            torque_p=403,
            torque_i=404,
        )
        d.state.active_gains = previous_active_gains.copy()

        gcmd = MockGCmd(
            {
                "FLUX_P": 706,
                "FLUX_I": 2592,
                "TORQUE_P": 706,
                "TORQUE_I": 2592,
            }
        )
        d.controls.set_inner_gains(gcmd)

        self.assertEqual(
            d.protocol.commands.set_pid_gains.last_args,
            [d.oid, 706, 2592, 706, 2592],
        )
        self.assertEqual(d.settings.pid_flux_p, 201)
        self.assertEqual(d.settings.pid_flux_i, 202)
        self.assertEqual(d.settings.pid_torque_p, 203)
        self.assertEqual(d.settings.pid_torque_i, 204)
        self.assertEqual(d.state.active_gains, previous_active_gains)
        self.assertIn("requested", gcmd.last_info)


class TestRuntimeFiltersCommand(unittest.TestCase):
    def test_sets_current_filters_without_persisting(self):
        d = make_driver()

        gcmd = MockGCmd({"TORQUE_HZ": 3000, "FLUX_HZ": 1600})
        d.controls.set_filters(gcmd)

        self.assertEqual(d.protocol.commands.set_torque_filter.last_args, [d.oid, 3000])
        self.assertEqual(d.protocol.commands.set_flux_filter.last_args, [d.oid, 1600])
        self.assertEqual(d.settings.torque_filter_hz, 3000)
        self.assertEqual(d.settings.flux_filter_hz, 1600)
        self.assertIsNone(d.config.torque_filter_hz)
        self.assertIsNone(d.config.flux_filter_hz)
        self.assertIn("torque=3000Hz", gcmd.last_info)
        self.assertIn("flux=1600Hz", gcmd.last_info)

    def test_allows_disabling_current_filters(self):
        d = make_driver()
        d.settings.torque_filter_hz = 1200
        d.settings.flux_filter_hz = 800

        d.controls.set_filters(MockGCmd({"TORQUE_HZ": 0, "FLUX_HZ": 0}))

        self.assertEqual(d.protocol.commands.set_torque_filter.last_args, [d.oid, 0])
        self.assertEqual(d.protocol.commands.set_flux_filter.last_args, [d.oid, 0])
        self.assertEqual(d.settings.torque_filter_hz, 0)
        self.assertEqual(d.settings.flux_filter_hz, 0)

    def test_keeps_motion_filter_cap_at_one_khz(self):
        d = make_driver()

        with self.assertRaisesRegex(CommandError, "VELOCITY_HZ"):
            d.controls.set_filters(MockGCmd({"VELOCITY_HZ": 1001}))

        with self.assertRaisesRegex(CommandError, "POSITION_HZ"):
            d.controls.set_filters(MockGCmd({"POSITION_HZ": 1001}))

    def test_invalid_filter_leaves_earlier_filters_unapplied(self):
        d = make_driver()
        previous_velocity_hz = d.settings.velocity_filter_hz

        with self.assertRaisesRegex(CommandError, "TORQUE_HZ"):
            d.controls.set_filters(MockGCmd({"VELOCITY_HZ": 200, "TORQUE_HZ": 5}))

        self.assertIsNone(d.protocol.commands.set_velocity_filter.last_args)
        self.assertEqual(d.settings.velocity_filter_hz, previous_velocity_hz)

    def test_rejects_missing_filter_parameter(self):
        d = make_driver()

        with self.assertRaisesRegex(CommandError, "at least one"):
            d.controls.set_filters(MockGCmd({}))


class TestVelocityFeedforwardCommand(unittest.TestCase):
    def test_sets_feedforward_enable_and_gain(self):
        d = make_driver()

        d.controls.set_velocity_feedforward(
            MockGCmd(
                {
                    "ENABLE": 1,
                    "GAIN": 8,
                }
            )
        )

        d.printer.lookup_object("toolhead").flush_lookahead(0.0)
        self.assertEqual(d.protocol.commands.set_velocity_feedforward.last_args, [d.oid, 1, 8000])
        self.assertTrue(d.settings.velocity_feedforward)
        self.assertEqual(d.settings.velocity_feedforward_gain, 8.0)

    def test_gain_change_waits_for_the_motion_before_it_and_is_timed_to_it(self):
        d = make_driver()
        toolhead = d.printer.lookup_object("toolhead")
        command = d.protocol.commands.set_velocity_feedforward

        d.controls.set_velocity_feedforward(MockGCmd({"ENABLE": 1, "GAIN": 1.35}))

        self.assertEqual(command.call_count, 0)
        toolhead.flush_lookahead(12.5)
        self.assertEqual(command.last_args, [d.oid, 1, 1350])
        self.assertEqual(command.last_timing, (12500, 12500))

    def test_gain_changes_are_sent_in_the_order_they_were_requested(self):
        d = make_driver()
        toolhead = d.printer.lookup_object("toolhead")
        command = d.protocol.commands.set_velocity_feedforward
        sent = []
        command.send = lambda args, minclock=0, reqclock=0: sent.append((args[2], reqclock))

        d.controls.set_velocity_feedforward(MockGCmd({"GAIN": 1.35}))
        d.controls.set_velocity_feedforward(MockGCmd({"GAIN": 1.0}))
        toolhead.flush_lookahead(3.0)

        self.assertEqual(sent, [(1350, 3000), (1000, 3000)])

    def test_disable_preserves_configured_gain(self):
        d = make_driver()
        d.settings.velocity_feedforward_gain = 4.0

        d.controls.set_velocity_feedforward(
            MockGCmd(
                {
                    "ENABLE": 0,
                }
            )
        )

        d.printer.lookup_object("toolhead").flush_lookahead(0.0)
        self.assertEqual(d.protocol.commands.set_velocity_feedforward.last_args, [d.oid, 0, 4000])
        self.assertFalse(d.settings.velocity_feedforward)
        self.assertEqual(d.settings.velocity_feedforward_gain, 4.0)


class TestVoltageLimitCommand(unittest.TestCase):
    def test_sets_pidout_voltage_limit_without_persisting(self):
        d = make_driver()

        gcmd = MockGCmd({"VOLTAGE_LIMIT": 20000})
        d.controls.set_voltage_limit(gcmd)

        self.assertEqual(d.protocol.commands.set_voltage_limit.last_args, [d.oid, 20000])
        self.assertIn("pidout_uq_ud_limit=20000", gcmd.last_info)

    def test_accepts_voltage_limit_at_chip_max(self):
        d = make_driver()

        gcmd = MockGCmd({"VOLTAGE_LIMIT": 32767})
        d.controls.set_voltage_limit(gcmd)

        self.assertEqual(d.protocol.commands.set_voltage_limit.last_args, [d.oid, 32767])
        self.assertIn("pidout_uq_ud_limit=32767", gcmd.last_info)

    def test_accepts_voltage_limit_at_chip_min(self):
        d = make_driver()

        gcmd = MockGCmd({"VOLTAGE_LIMIT": 0})
        d.controls.set_voltage_limit(gcmd)

        self.assertEqual(d.protocol.commands.set_voltage_limit.last_args, [d.oid, 0])
        self.assertIn("pidout_uq_ud_limit=0", gcmd.last_info)

    def test_voltage_limit_change_is_used_by_homing_preload(self):
        d = make_driver()
        d.state.active_gains = SAMPLE_ACTIVE_GAINS.copy()

        d.controls.set_voltage_limit(MockGCmd({"VOLTAGE_LIMIT": 20000}))
        d.homing.apply_active_gains_to_firmware()

        self.assertEqual(d.protocol.commands.set_voltage_limit.last_args, [d.oid, 20000])


class TestAccelFeedforwardCommand(unittest.TestCase):
    def test_sets_accel_feedforward_enable_and_split_gains(self):
        d = make_driver()

        d.controls.set_accel_feedforward(
            MockGCmd({"ENABLE": 1, "ACCEL_GAIN": 750, "DECEL_GAIN": 250})
        )

        self.assertEqual(d.protocol.commands.set_accel_feedforward.last_args, [d.oid, 1, 750, 250])
        self.assertTrue(d.settings.accel_feedforward)
        self.assertEqual(d.settings.accel_feedforward_accel_gain, 750)
        self.assertEqual(d.settings.accel_feedforward_decel_gain, 250)

    def test_gain_alias_sets_both_split_gains(self):
        d = make_driver()

        d.controls.set_accel_feedforward(MockGCmd({"ENABLE": 1, "GAIN": 500}))

        self.assertEqual(d.protocol.commands.set_accel_feedforward.last_args, [d.oid, 1, 500, 500])
        self.assertTrue(d.settings.accel_feedforward)
        self.assertEqual(d.settings.accel_feedforward_accel_gain, 500)
        self.assertEqual(d.settings.accel_feedforward_decel_gain, 500)

    def test_disable_preserves_configured_gain(self):
        d = make_driver()
        d.settings.accel_feedforward_accel_gain = 750
        d.settings.accel_feedforward_decel_gain = 250

        d.controls.set_accel_feedforward(MockGCmd({"ENABLE": 0}))

        self.assertEqual(d.protocol.commands.set_accel_feedforward.last_args, [d.oid, 0, 750, 250])
        self.assertFalse(d.settings.accel_feedforward)
        self.assertEqual(d.settings.accel_feedforward_accel_gain, 750)
        self.assertEqual(d.settings.accel_feedforward_decel_gain, 250)


def test_controls_workflow_has_no_raw_register_method():
    driver = make_driver()
    assert not hasattr(driver.controls, "tmc_write_register")


def test_controls_workflow_no_longer_has_rare_setters():
    driver = make_driver()
    for name in (
        "set_velocity_transient_feedforward",
        "set_decoupling_feedforward",
        "set_position_lead",
        "set_phase_advance",
    ):
        assert not hasattr(driver.controls, name)


class TestTraceModeCommand(unittest.TestCase):
    def test_sets_the_mode_and_reports_the_device_and_read_back(self):
        d = make_driver()
        command = d.protocol.commands.set_trace_mode
        command.response = {"oid": d.oid, "mode": 1}
        gcmd = MockGCmd({"MODE": "critical"})

        d.controls.set_trace_mode(gcmd)

        self.assertEqual(command.last_args, [d.oid, 1])
        self.assertIn("critical", gcmd.last_info)
        self.assertIn(d.mcu.get_name(), gcmd.last_info)

    def test_accepts_upper_case_mode_names(self):
        d = make_driver()
        command = d.protocol.commands.set_trace_mode
        command.response = {"oid": d.oid, "mode": 2}

        d.controls.set_trace_mode(MockGCmd({"MODE": "DIAGNOSTIC"}))

        self.assertEqual(command.last_args, [d.oid, 2])

    def test_rejects_an_unknown_mode_before_sending(self):
        d = make_driver()

        with self.assertRaises(CommandError):
            d.controls.set_trace_mode(MockGCmd({"MODE": "loud"}))

        self.assertEqual(d.protocol.commands.set_trace_mode.call_count, 0)

    def test_read_back_mismatch_is_an_error(self):
        d = make_driver()
        d.protocol.commands.set_trace_mode.response = {"oid": d.oid, "mode": 0}

        with self.assertRaises(CommandError) as ctx:
            d.controls.set_trace_mode(MockGCmd({"MODE": "diagnostic"}))

        self.assertIn("diagnostic", str(ctx.exception))
        self.assertIn("dormant", str(ctx.exception))

    def test_missing_reply_is_an_error(self):
        d = make_driver()

        with self.assertRaises(CommandError):
            d.controls.set_trace_mode(MockGCmd({"MODE": "critical"}))
