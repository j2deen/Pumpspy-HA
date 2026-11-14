"""Outage grace period: ride out short vendor-API outages without going unavailable.

Pure Python, no Home Assistant imports, so it can be unit-tested on its own.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta


@dataclass
class OutageGrace:
    """Decide whether a failed poll should keep the last good data.

    The vendor API (www.pumpspy.com) drops connections for roughly 50 minutes
    every evening around 18:00 Eastern. Within ``grace`` of the first failure
    the coordinator keeps serving its last data and the entities stay
    available; after that it reports the failure as before.
    """

    grace: timedelta
    failing_since: datetime | None = None
    last_success: datetime | None = None
    _logged_exhausted: bool = field(default=False, repr=False)

    def record_success(self, now: datetime) -> None:
        """A poll succeeded: clear any outage in progress."""
        self.failing_since = None
        self.last_success = now
        self._logged_exhausted = False

    def record_failure(self, now: datetime, have_data: bool) -> bool:
        """A poll failed. Return True to keep the last data, False to fail.

        ``have_data`` is whether there is any previous data to keep; with
        nothing cached there is nothing to serve, so the failure propagates.
        """
        if self.failing_since is None:
            self.failing_since = now
        if not have_data or self.grace <= timedelta(0):
            return False
        return now - self.failing_since < self.grace

    def outage_duration(self, now: datetime) -> timedelta:
        """Length of the current outage as of ``now`` (zero if healthy)."""
        if self.failing_since is None:
            return timedelta(0)
        return now - self.failing_since

    def should_log_exhausted(self) -> bool:
        """True exactly once per outage, when the grace period is exceeded."""
        if self._logged_exhausted:
            return False
        self._logged_exhausted = True
        return True
