"""Client for Rointe Nexa accounts.

Written from the protocol facts published by the community. It has not been
tested with a real account: what is uncertain is marked "Unconfirmed".
"""

from __future__ import annotations

import time
from datetime import tzinfo
from typing import Any

import aiohttp

from .client import RointeClient, RointePlatform, sync_time
from .device import RointeDevice
from .dto import EnergyConsumptionData
from .errors import (
    RointeAccessError,
    RointeAccountNotMigratedError,
    RointeAuthError,
    RointeError,
    RointeLoginError,
    RointeResponseError,
)
from .firebase import FirebaseAuth, database_merge, is_expired_token, request_json
from .settings import (
    NEXA_API_URL,
    NEXA_AUTH_URL,
    NEXA_DATABASE,
    NEXA_DATABASE_HOST,
    NEXA_DEVICE_PATH,
    NEXA_FIREBASE_KEY,
    NEXA_INSTALLATIONS_PATH,
    NEXA_INVENTORY_MAX_AGE_SECONDS,
    NEXA_INVENTORY_RETRY_SECONDS,
    NEXA_LOGIN_PATH,
)

# Nexa answers a wrong email or password with 418 and this message. It is reported
# to use 418 for too many requests too, which is not about the password.
WRONG_CREDENTIALS_MESSAGE = "incorrect username or password"

# RointeDevice can't do without them, and there is no safe default.
REQUIRED_FIELDS = ("temp", "temp_probe", "comfort", "eco", "ice")

MODES = {"0": "manual", "1": "auto"}
MODE_VALUES = {"manual": 0, "auto": 1}

# 0 is off at the device, which restores it if written: use standby instead.
POWER_STANDBY = 1
POWER_ON = 2

PRODUCT_TYPES = {
    "1": "radiator",
    "2": "towel",
    "3": "acs",
    "4": "therm",
    "5": "storage_heater",
}


class NexaClient(RointeClient):
    """Rointe Nexa: an API for the account, and a Firebase database for devices.

    Devices are identified by their serial number.
    """

    platform = RointePlatform.NEXA
    # Not block_local: the Nexa app has no control for it, and nobody reported
    # that writing it locks the panel.
    writable_settings = frozenset({"windows_open_mode"})
    # Nexa has a per-device energy API, but its units are unconfirmed.
    supports_energy = False

    def __init__(
        self,
        session: aiohttp.ClientSession,
        username: str,
        password: str,
        time_zone: tzinfo | None = None,
    ) -> None:
        """Initialize the client."""
        super().__init__(session, username, password, time_zone)
        self._auth = FirebaseAuth(session, NEXA_AUTH_URL, NEXA_FIREBASE_KEY)
        self._token: str | None = None
        self._installations: list[dict[str, Any]] = []
        self._installations_expire_at = 0.0
        self._device_names: dict[str, str] = {}

    # Account

    async def login(self) -> None:
        """Log in to the API, and with its user ID to the database."""
        async with self._auth_lock:
            await self._login()

    async def _login(self) -> None:
        """Log in. The caller holds the lock."""
        status, body = await request_json(
            self._session,
            "POST",
            f"{NEXA_API_URL}{NEXA_LOGIN_PATH}",
            json={
                "email": self._username,
                "password": self._password,
                "push": "",
                # Never True: it may move a Rointe Connect account to Nexa.
                "migrate": False,
            },
        )
        if status != 200:
            raise self._login_error(status, body)

        try:
            token = str(body["data"]["token"])
            # Works as a password: keep it out of logs and errors.
            user_id = str(body["data"]["user"]["id"])
        except (KeyError, TypeError) as err:
            raise RointeResponseError("Nexa login returned invalid data") from err

        try:
            await self._auth.login(f"{user_id}@rointe.com", user_id)
        except RointeAuthError as err:
            # The user's own password was right: asking for it again won't help.
            raise RointeResponseError("Nexa database refused the login") from err
        self._token = token

    def _login_error(self, status: int, body: Any) -> RointeError:
        """Return the error of a refused login, without the email or password."""
        data = body.get("data") if isinstance(body, dict) else None
        reason = data.get("message") if isinstance(data, dict) else None
        message = f"Nexa login returned {status}"
        if isinstance(reason, str):
            safe = reason.replace(self._username, "<email>")
            safe = safe.replace(self._password, "<password>")
            message += f" ({safe[:100]})"

            if status == 418 and WRONG_CREDENTIALS_MESSAGE in reason.lower():
                return RointeAuthError(message)

        if status == 401:
            return RointeAuthError(message)
        if status == 410:
            # Rointe's web page then offers to migrate the account.
            return RointeAccountNotMigratedError(message, status)
        if status == 411:
            # The web page shows it as a login error. Its meaning is unknown.
            return RointeLoginError(message, status)
        return RointeResponseError(message, status)

    async def _ensure_database_login(self) -> str:
        """Return a valid database token."""
        async with self._auth_lock:
            if not self._auth.is_valid and not await self._auth.refresh():
                await self._login()
            return str(self._auth.id_token)

    def _expire(self, id_token: str) -> None:
        """Renew a refused token, unless another request already did."""
        if id_token == self._auth.id_token:
            self._auth.expire()

    async def _get_inventory(self) -> list[dict[str, Any]]:
        """Return the installations, with their zones and devices."""
        if self._installations and time.monotonic() < self._installations_expire_at:
            return self._installations

        try:
            self._installations = await self._fetch_inventory()
        except RointeAuthError:
            raise
        except RointeError:
            if not self._installations:
                raise
            # The devices are in another service, which may be working.
            max_age = NEXA_INVENTORY_RETRY_SECONDS
        else:
            max_age = NEXA_INVENTORY_MAX_AGE_SECONDS
        self._installations_expire_at = time.monotonic() + max_age
        return self._installations

    async def _fetch_inventory(self) -> list[dict[str, Any]]:
        """Request the installations, logging in again if needed."""
        status, body = await self._request_installations()
        if status == 401:
            # The API token lasts about a week, and can't be renewed.
            await self.login()
            status, body = await self._request_installations()
        if status != 200:
            raise RointeResponseError(f"Nexa installations returned {status}", status)

        data = body.get("data") if isinstance(body, dict) else None
        if not isinstance(data, list):
            raise RointeResponseError("Nexa installations returned invalid data")

        return [item for item in data if isinstance(item, dict) and "id" in item]

    async def _request_installations(self) -> tuple[int, Any]:
        """Request the installations with the current API token."""
        if self._token is None:
            await self.login()
        return await request_json(
            self._session,
            "GET",
            f"{NEXA_API_URL}{NEXA_INSTALLATIONS_PATH}",
            headers={"token": str(self._token)},
        )

    async def get_installations(self) -> dict[str, str]:
        """Return the names of the account's installations, by ID."""
        return {
            str(item["id"]): str(item.get("name") or item["id"])
            for item in await self._get_inventory()
        }

    async def get_installation_devices(self, installation_id: str) -> list[str]:
        """Return the serial numbers of the devices in an installation."""
        for item in await self._get_inventory():
            if str(item["id"]) == installation_id:
                devices = _zone_devices(item)
                self._device_names.update(devices)
                return list(devices)
        raise RointeResponseError("Installation not found")

    # Devices

    async def get_device(self, device_id: str) -> dict[str, Any]:
        """Return a device as sent by Rointe."""
        for attempt in range(2):
            id_token = await self._ensure_database_login()
            status, payload = await request_json(
                self._session,
                "GET",
                f"https://{NEXA_DATABASE_HOST}{NEXA_DEVICE_PATH.format(device_id)}",
                params={"auth": id_token},
            )
            if attempt or not is_expired_token(status, payload):
                break
            self._expire(id_token)

        if status != 200:
            raise RointeResponseError(f"Nexa device returned {status}", status)
        if not isinstance(payload, dict):
            raise RointeResponseError("Device not found")
        return payload

    def normalize_device(
        self, device_id: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        """Convert a device to the format of Rointe Connect."""
        data = dict(payload.get("data") or {})
        if not data:
            return {**payload, "data": data}

        if missing := [name for name in REQUIRED_FIELDS if data.get(name) is None]:
            raise RointeResponseError(f"Device has no {', '.join(missing)}")

        power = data.get("power")
        # Check for bool first: True == 1, which would read as standby.
        data["power"] = power if isinstance(power, bool) else power == POWER_ON

        mode = str(data.get("mode"))
        data["mode"] = mode if mode in MODE_VALUES else MODES.get(mode, "manual")

        # A number means the same as product_type.
        product = data.get("type") or data.get("product_type")
        data["type"] = PRODUCT_TYPES.get(str(product), str(product or "unknown"))
        data["product_version"] = str(data.get("product_version") or "nexa")
        data["name"] = (
            data.get("name") or self._device_names.get(device_id) or device_id
        )
        data["status"] = data.get("status") or "none"
        data["schedule"] = _schedule(data.get("schedule"))

        for field in ("nominal_power", "ice_mode"):
            data.setdefault(field, 0)
        data.setdefault("temp_calc", data.get("temp_probe"))
        for field in ("last_sync_datetime_app", "last_sync_datetime_device"):
            data.setdefault(field, 0)

        firmware = payload.get("firmware")
        if isinstance(firmware, dict):
            version = firmware.get("firmware_version_device") or firmware.get(
                "firmware_version"
            )
            # Some devices send a number, such as 30004.
            firmware = {"firmware_version_device": str(version) if version else None}

        return {
            "data": data,
            "firmware": firmware,
            # Unconfirmed: the same number Connect reports.
            "serialnumber": device_id,
        }

    async def get_latest_energy_stats(
        self, device_id: str
    ) -> EnergyConsumptionData | None:
        """Return None: see supports_energy."""
        return None

    async def _write_device(
        self, device: RointeDevice, *steps: dict[str, Any]
    ) -> None:
        """Send all steps as one write.

        Over WebSocket: the database is reported to refuse writes over REST, or
        the device to undo them.
        """
        values: dict[str, Any] = {}
        for step in steps:
            values.update(step)

        if "power" in values:
            if values["power"]:
                values["power"] = POWER_ON
                # Clears the "off" left by turning it off.
                values.setdefault("status", "none")
            else:
                values["power"] = POWER_STANDBY
                # The schedule would turn a device in auto mode back on.
                values["mode"] = "manual"
        if "mode" in values:
            values["mode"] = MODE_VALUES[values["mode"]]
        values["last_sync_datetime_app"] = sync_time()

        for attempt in range(2):
            id_token = await self._ensure_database_login()
            try:
                await database_merge(
                    self._session,
                    NEXA_DATABASE_HOST,
                    NEXA_DATABASE,
                    id_token,
                    f"/devices/{device.id}/data",
                    values,
                )
                return
            except RointeAccessError:
                if attempt:
                    raise
                self._expire(id_token)


def _zone_devices(zone: dict[str, Any]) -> dict[str, str]:
    """Return the names of the devices in a zone and its sub-zones, by serial."""
    devices: dict[str, str] = {}
    for device in zone.get("devices") or []:
        if isinstance(device, dict) and (serial := device.get("serialNumber")):
            devices[str(serial)] = str(device.get("name") or serial)
    for sub_zone in zone.get("zones") or []:
        if isinstance(sub_zone, dict):
            devices.update(_zone_devices(sub_zone))
    return devices


def _schedule(schedule: Any) -> list[str]:
    """Return the schedule as a list. Nexa can send it by day, "0" is Monday."""
    if isinstance(schedule, dict):
        return [str(schedule.get(str(day), "")) for day in range(7)]
    return schedule if isinstance(schedule, list) else []
