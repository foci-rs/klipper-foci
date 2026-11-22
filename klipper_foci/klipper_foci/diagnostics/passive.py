"""Passive FOCI diagnostic commands and response handlers."""

from __future__ import annotations

import logging

from ..report import report_detail
from .formatting import format_stepper_event, stepper_event_always_logged

log = logging.getLogger(__name__)


class PassiveDiagnostics:
    """Own read-only FOCI diagnostic commands and events."""

    def __init__(self, driver) -> None:
        self.driver = driver

    def handle_stepper_event(self, params: dict) -> None:
        """Handle bounded firmware stepper diagnostics: per-step noise, klippy.log
        only, gated behind [foci] debug -- see report.report_detail. Reasons in
        ALWAYS_LOGGED_STEPPER_EVENT_REASONS are logged regardless."""
        message = format_stepper_event(self.driver.stepper_name, params)
        enabled = self.driver.global_config.debug or stepper_event_always_logged(params)
        report_detail(log, enabled, message)
