"""Unit tests for the outage grace period (no Home Assistant needed)."""
from datetime import datetime, timedelta, timezone

import importlib.util
from pathlib import Path

# Load grace.py directly: importing the package would pull in Home Assistant.
_spec = importlib.util.spec_from_file_location(
    "grace", Path(__file__).resolve().parents[1] / "custom_components" / "pumpspy_ha" / "grace.py"
)
_grace = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_grace)
OutageGrace = _grace.OutageGrace

T0 = datetime(2026, 11, 13, 23, 5, tzinfo=timezone.utc)   # 18:05 Eastern
MIN = timedelta(minutes=1)


def test_failures_inside_grace_keep_data():
    g = OutageGrace(grace=timedelta(minutes=90))
    g.record_success(T0 - 5 * MIN)
    assert g.record_failure(T0, have_data=True) is True
    assert g.record_failure(T0 + 45 * MIN, have_data=True) is True
    assert g.record_failure(T0 + 89 * MIN, have_data=True) is True
    assert g.outage_duration(T0 + 89 * MIN) == 89 * MIN


def test_failure_beyond_grace_fails_once_logged():
    g = OutageGrace(grace=timedelta(minutes=90))
    g.record_success(T0 - 5 * MIN)
    assert g.record_failure(T0, have_data=True) is True
    assert g.record_failure(T0 + 90 * MIN, have_data=True) is False
    assert g.should_log_exhausted() is True
    assert g.should_log_exhausted() is False      # logged once per outage
    assert g.record_failure(T0 + 95 * MIN, have_data=True) is False


def test_success_resets_outage():
    g = OutageGrace(grace=timedelta(minutes=90))
    g.record_failure(T0, have_data=True)
    g.record_failure(T0 + 100 * MIN, have_data=True)
    g.should_log_exhausted()
    g.record_success(T0 + 105 * MIN)
    assert g.failing_since is None
    assert g.last_success == T0 + 105 * MIN
    assert g.outage_duration(T0 + 106 * MIN) == timedelta(0)
    # a new outage gets a fresh grace period and a fresh log line
    assert g.record_failure(T0 + 110 * MIN, have_data=True) is True
    assert g.should_log_exhausted() is True


def test_no_cached_data_never_keeps():
    g = OutageGrace(grace=timedelta(minutes=90))
    assert g.record_failure(T0, have_data=False) is False
    assert g.failing_since == T0


def test_zero_grace_disables():
    g = OutageGrace(grace=timedelta(0))
    g.record_success(T0 - MIN)
    assert g.record_failure(T0, have_data=True) is False
