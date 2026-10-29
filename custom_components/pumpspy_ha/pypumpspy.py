"""Python package to talk to Pumpspy API"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import aiohttp

AUTH_USERNAME = "IOS"
AUTH_PASSWORD = "secret"

# LIST OF ENDPOINTS
BASE_URL = "http://www.pumpspy.com:8081"
TOKEN_URL = "/oauth/token"
UID_URL = "/users/email/"
LOCATIONS_URL = "/locations/uid/"
DEVICES_URL = "/devices/lid/"
CURRENT_URL = "/bbs/deviceid/"
DEVICEINFO_URL = "devices/deviceid"
DAILY_URL = "/bbs_cycles/deviceid/<DEVICEID>/motor/ac/interval/day"

# Retry policy. The vendor API is known to accept TCP connections and then
# reset or drop them during outages, so every request is bounded: a few
# attempts with backoff, then a typed exception the integration can map to
# ConfigEntryNotReady / UpdateFailed. The old code looped forever, which
# stalled Home Assistant startup and never surfaced the failure.
MAX_ATTEMPTS = 3
BACKOFF_SECONDS = (1, 3)
# Weekly/monthly interval queries for outlet devices can take over a minute.
REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=120, connect=15)

# Everything aiohttp raises for a dropped / reset / refused / disconnected
# connection derives from ClientError (ClientOSError, ServerDisconnectedError,
# ClientConnectorError, ClientPayloadError, ...). asyncio.TimeoutError covers
# the ClientTimeout above.
RETRYABLE_ERRORS = (aiohttp.ClientError, asyncio.TimeoutError)

LOG = logging.getLogger(__name__)

device_types = {
    2: {
        "endpoint": "pump_outlets",
        "interval_endpoint": "pump_outlet",
        "has_backup": False,
    },
    3: {"endpoint": "bbs", "interval_endpoint": "bbs", "has_backup": True},
    4: {
        "endpoint": "rht_outlets",
        "interval_endpoint": "rht_outlet",
        "has_backup": False,
    },
    5: {
        "endpoint": "rht_outlets",
        "interval_endpoint": "rht_outlet",
        "has_backup": False,
    },
    6: {
        "endpoint": "rht_outlets",
        "interval_endpoint": "rht_outlet",
        "has_backup": False,
    },
}


class PumpspyError(Exception):
    """Base exception for Pumpspy API errors."""


class PumpspyConnectionError(PumpspyError):
    """The API could not be reached after all retry attempts."""


class PumpspyAuthError(PumpspyError):
    """The API rejected the username/password."""


class InvalidAccessToken(PumpspyError):
    """The bearer token has expired or been rejected."""


class Pumpspy:
    """Python class to talk to Pumpspy API"""

    def __init__(self, username, password, device_id=None, iddevice_type=None) -> None:
        """Initialize."""
        self.username = username
        self.password = password
        self.device_name = None
        self.device_id = device_id
        self.iddevice_type = iddevice_type
        self.access_token = None
        self.uid = None
        self.lid = None

    # ------------------------------------------------------------------ #
    # Transport
    # ------------------------------------------------------------------ #

    async def _request(
        self,
        session: aiohttp.ClientSession,
        method: str,
        url: str,
        what: str,
        **kwargs: Any,
    ) -> Any:
        """Perform one API call with bounded retries.

        Returns the decoded JSON body on HTTP 200.
        Raises InvalidAccessToken on a 401 invalid_token response,
        PumpspyConnectionError once MAX_ATTEMPTS transport failures occur,
        and PumpspyError for any other non-200 response.
        """
        last_err: Exception | None = None
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                async with session.request(method, url, **kwargs) as resp:
                    text = await resp.text()
                    if resp.status == 200:
                        return await resp.json(content_type=None)
                    if resp.status == 401:
                        try:
                            body = await resp.json(content_type=None)
                        except Exception:  # pylint: disable=broad-except
                            body = {}
                        if isinstance(body, dict) and body.get("error") == "invalid_token":
                            raise InvalidAccessToken()
                    LOG.error("Error %s: HTTP %s %s", what, resp.status, text)
                    raise PumpspyError(f"Error {what}: HTTP {resp.status}")
            except RETRYABLE_ERRORS as err:
                last_err = err
                LOG.debug(
                    "Connection problem %s (attempt %d/%d): %s",
                    what,
                    attempt,
                    MAX_ATTEMPTS,
                    err,
                )
                if attempt < MAX_ATTEMPTS:
                    await asyncio.sleep(BACKOFF_SECONDS[min(attempt - 1, len(BACKOFF_SECONDS) - 1)])
        raise PumpspyConnectionError(
            f"Unable to reach Pumpspy API while {what} after {MAX_ATTEMPTS} attempts: {last_err}"
        ) from last_err

    def _new_session(self, authed: bool = True) -> aiohttp.ClientSession:
        headers = self.authed_headers() if authed else None
        return aiohttp.ClientSession(headers=headers, timeout=REQUEST_TIMEOUT)

    # ------------------------------------------------------------------ #
    # Setup / auth
    # ------------------------------------------------------------------ #

    async def setup(self) -> None:
        """Setup the class with access token and user id"""
        await self.get_token()
        async with self._new_session() as session:
            await self.get_uid(session=session)
            if self.device_id is not None:
                # need to get the device type info so we know which endpoint to query
                device_info = await self.get_device_info_from_id(session=session)
                self.iddevice_type = device_info[0]["iddevice_types"]
                self.device_name = device_info[0]["device_types_name"]

    async def get_token(self) -> None:
        """Get bearer token"""
        headers = {"Content-Type": "application/x-www-form-urlencoded"}
        data = {
            "grant_type": "password",
            "username": self.username,
            "password": self.password,
        }
        async with self._new_session(authed=False) as session:
            try:
                response = await self._request(
                    session,
                    "POST",
                    f"{BASE_URL}{TOKEN_URL}",
                    "getting authorization",
                    auth=aiohttp.BasicAuth(AUTH_USERNAME, AUTH_PASSWORD),
                    headers=headers,
                    data=data,
                )
            except PumpspyConnectionError:
                raise
            except PumpspyError as err:
                # A non-200 from the token endpoint means the credentials were
                # rejected (or the OAuth tier is unhealthy); either way we must
                # not keep going with no token.
                raise PumpspyAuthError("Pumpspy rejected the username/password") from err
        self.access_token = response["access_token"]
        LOG.debug("Got a new access token")

    async def get_uid(self, session: aiohttp.ClientSession) -> None:
        """Get the uid of the user"""
        response = await self._request(
            session,
            "GET",
            f"{BASE_URL}{UID_URL}{self.username}",
            "getting user id",
            headers=self.authed_headers(),
        )
        self.uid = response[0]["uid"]
        LOG.debug("Got uid: %s", self.uid)

    async def get_locations(self):
        """Get the available locations"""
        async with self._new_session() as session:
            response = await self._request(
                session,
                "GET",
                f"{BASE_URL}{LOCATIONS_URL}{self.uid}",
                "getting locations",
            )
        LOG.debug("Got locations: %s", response)
        return response

    async def get_devices(self):
        """Get the available devices"""
        async with self._new_session() as session:
            response = await self._request(
                session,
                "GET",
                f"{BASE_URL}{DEVICES_URL}{self.lid}",
                "getting devices",
            )
        LOG.debug("Got devices: %s", response)
        return response

    async def get_device_info_from_id(self, session: aiohttp.ClientSession):
        """Get the device info"""
        response = await self._request(
            session,
            "GET",
            f"{BASE_URL}/{DEVICEINFO_URL}/{self.device_id}",
            "getting device info",
            headers=self.authed_headers(),
        )
        LOG.debug("Got device info: %s", response)
        return response

    def set_location(self, lid):
        """Setter for location id"""
        self.lid = lid

    def get_device_info(self):
        """Getter for device id"""
        return {"deviceid": self.device_id, "device_name": self.device_name}

    def has_backup(self):
        """Check if the device has a backup pump"""
        if self.iddevice_type is None:
            return False
        return device_types[self.iddevice_type]["has_backup"]

    # ------------------------------------------------------------------ #
    # Polling
    # ------------------------------------------------------------------ #

    async def fetch_data(self, intervals):
        """Get all the data from the API.

        If the bearer token has expired, refresh it once and retry the whole
        fetch. Any other failure propagates as a PumpspyError subclass so the
        coordinator can report UpdateFailed instead of handing entities None.
        """
        for attempt in (1, 2):
            async with self._new_session() as session:
                try:
                    data = {"current": None, "ac": {}, "dc": {}}
                    data["current"] = await self.fetch_current_data(session=session)
                    for interval in intervals:
                        data["ac"][interval] = await self.fetch_interval_data(
                            session=session, motor="ac", interval=interval
                        )
                        if self.has_backup() is True:
                            data["dc"][interval] = await self.fetch_interval_data(
                                session=session, motor="dc", interval=interval
                            )
                    LOG.debug(data)
                    return data
                except InvalidAccessToken:
                    if attempt == 2:
                        raise
                    LOG.info("Access token expired, refreshing and retrying")
                    await self.get_token()
        raise PumpspyError("fetch_data exhausted retries")  # unreachable

    async def fetch_current_data(self, session: aiohttp.ClientSession):
        """Get the current data"""
        updated_url = f"{BASE_URL}/{device_types[self.iddevice_type]['endpoint']}/deviceid/{self.device_id}"
        LOG.debug("Querying api: %s", updated_url)
        return await self._request(session, "GET", updated_url, "fetching current data")

    async def fetch_interval_data(
        self, session: aiohttp.ClientSession, motor: str, interval: str
    ):
        """
        Get the interval data.
        motor = "ac" for main, "dc" for backup
        interval = "day", "month", "week"
        """
        updated_url = f"{BASE_URL}/{device_types[self.iddevice_type]['interval_endpoint']}_cycles/deviceid/{self.device_id}"
        if self.has_backup() is True:
            updated_url = f"{updated_url}/motor/{motor}"
        updated_url = f"{updated_url}/interval/{interval}"
        LOG.debug("Querying api: %s", updated_url)
        return await self._request(
            session, "GET", updated_url, f"fetching {motor} {interval} data"
        )

    def authed_headers(self):
        "Return headers with bearer token"
        return {
            "Authorization": f"Bearer {self.access_token}",
            "Content-Type": "application/json",
        }
