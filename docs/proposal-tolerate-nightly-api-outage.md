# Proposal: ride out the nightly Pumpspy API outage

Status: proposed 2026-11-13, implemented 2026-11-14 in 0.1.6 (`grace.py`, coordinator, options flow). Awaiting a live test over a few evenings.

## Problem

Every evening between roughly 18:05 and 18:55 Eastern, `www.pumpspy.com` closes
connections on us. The integration retries three times (pypumpspy `MAX_ATTEMPTS`),
raises `PumpspyConnectionError`, the coordinator turns that into `UpdateFailed`, and
every entity goes `unavailable` until the next successful 5-minute poll. Observed in
the HA log on 11-10, 11-11, 11-12 and twice on 11-13, always in that window:

    Error fetching Pumpspy data: Pumpspy API unreachable: Unable to reach Pumpspy API
    while fetching current data after 3 attempts: Server disconnected

`binary_sensor.basement_sump_pump_connected` therefore flaps to `unavailable` for
10–40 minutes a day. The UniFi controller shows the outlet itself dropping and
rejoining Wi-Fi in the same window (it appears to reset its radio when its cloud
socket dies), so the device, the API and HA all go dark together. Nothing on the home
network is at fault: AP uptime 64 days, interference 1–3 %, no neighbouring client
drops in step, EV charger and the pump itself don't line up.

The window stays at 18:xx local across the DST change (22:xx UTC before Nov 1, 23:xx
after), so it is a job scheduled on US local time on Pumpspy's side.

Before commit 9507c3e the entry failed permanently on the first such error, so the
outage was invisible. Now it is visible but noisy.

## Proposed change

Add a grace period to the coordinator: a transient API failure keeps the last good
data and keeps entities **available** until failures have persisted for longer than
the grace period. Only then raise `UpdateFailed`.

In `custom_components/pumpspy_ha/__init__.py`, `PumpspyCoordinator`:

- New constant `OUTAGE_GRACE = timedelta(minutes=90)` (covers the ~50-minute window
  plus one poll either side).
- Track `self._last_success: datetime | None` (set on every successful fetch) and
  `self._failing_since: datetime | None` (set on the first failure, cleared on success).
- In `_async_update_data`, on `PumpspyConnectionError` or a 5xx `PumpspyError`:
  - if `self.data` exists and `now - self._failing_since < OUTAGE_GRACE`, log at
    `DEBUG` ("Pumpspy API unreachable, keeping last data (failing for Xm)") and
    **return `self.data`** so `last_update_success` stays True;
  - otherwise raise `UpdateFailed` as today (log once at ERROR when the grace period
    is exceeded, not every poll).
- `InvalidAccessToken` is not covered by the grace period; it still raises immediately
  so a real credential problem surfaces.
- Expose the staleness: add `last_successful_update` as an extra state attribute on
  the connected binary sensor (or a diagnostic timestamp sensor) so the dashboard can
  show data age during an outage.

Config: make the grace period an option in the options flow (`outage_grace_minutes`,
default 90, 0 disables) so nobody is forced into it.

## Why not an automation-side fix

Suppressing alerts 18:00–19:00 in the "Sump pump alerts" automation would hide the
symptom but leave every Pumpspy entity flapping in history/graphs, and would break the
day the vendor moves the job. The coordinator is the right place; it also helps with
any other short vendor outage.

## Tests

- Unit: coordinator returns cached data and `last_update_success` stays True for
  failures inside the grace period; raises `UpdateFailed` once `_failing_since` is
  older than the grace period; `InvalidAccessToken` raises immediately; a success
  resets `_failing_since`.
- Live: after deploying, `binary_sensor.basement_sump_pump_connected` should show no
  `unavailable` spells in the 18:xx window over the next three evenings (check with
  the HA history summary); the DEBUG log should show the kept-data message instead.

## Also worth doing

- Ask Pumpspy support about the daily ~18:00 ET API outage; include the log line above.
- Bump `manifest.json` to 0.1.6 and tag a release so HACS shows a version.
