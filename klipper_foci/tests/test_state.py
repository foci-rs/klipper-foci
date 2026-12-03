"""Tests for FociRuntimeState's operation lock and active_label."""

from klipper_foci.state import FociRuntimeState


def test_try_acquire_sets_active_label_on_success():
    state = FociRuntimeState()
    assert state.try_acquire("setup") is True
    assert state.active_label == "setup"


def test_try_acquire_fails_when_already_held():
    state = FociRuntimeState()
    state.try_acquire("setup")
    assert state.try_acquire("selftest") is False
    assert state.active_label == "setup"


def test_release_clears_active_label():
    state = FociRuntimeState()
    state.try_acquire("setup")
    state.release()
    assert state.operation_lock is False
    assert state.active_label is None


def test_reacquire_after_release_can_change_label():
    state = FociRuntimeState()
    state.try_acquire("setup")
    state.release()
    state.try_acquire("selftest")
    assert state.active_label == "selftest"


def test_calibration_listener_sees_every_assignment():
    state = FociRuntimeState()
    seen = []
    state.set_calibration_listener(seen.append)

    state.is_calibrated = True
    state.is_calibrated = False
    state.is_calibrated = False

    assert seen == [True, False, False]
    assert state.is_calibrated is False


def test_is_calibrated_assignment_works_without_a_listener():
    state = FociRuntimeState()

    state.is_calibrated = True

    assert state.is_calibrated is True
