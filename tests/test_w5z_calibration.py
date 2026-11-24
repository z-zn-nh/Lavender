"""Regression coverage for the calibrated Pi settlement window."""

import pytest

from lavender import constants
from lavender.worker.watchdog import PiWatchdog, PiWatchdogFrame


def test_settlement_default_is_independent_of_transport_heartbeat(monkeypatch):
    monkeypatch.setattr(constants, "HEARTBEAT_S", 5.0)
    now = 0.0
    watchdog = PiWatchdog(lambda: now)
    watchdog.observe(PiWatchdogFrame(kind="settling"))
    assert watchdog.remaining() == 60.0

    now = 59.0
    # A duplicate native end must not extend the original settlement deadline.
    watchdog.observe(PiWatchdogFrame(kind="settling"))
    assert watchdog.remaining() == 1.0
    now = 60.0
    assert watchdog.remaining() == 0.0


@pytest.mark.parametrize("signal", ["busy", "reset"])
def test_resumed_activity_disarms_settlement(signal):
    now = 0.0
    watchdog = PiWatchdog(lambda: now)
    now = 600.0  # A long think or tool call is not a settlement stall.
    assert watchdog.remaining() is None

    watchdog.observe(PiWatchdogFrame(kind="settling"))
    now += 30.0
    watchdog.observe(PiWatchdogFrame(kind=signal))
    now += 600.0
    assert watchdog.remaining() is None

    watchdog.observe(PiWatchdogFrame(kind="settling"))
    assert watchdog.remaining() == 60.0
