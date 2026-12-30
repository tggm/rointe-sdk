"""Client for Rointe Connect and Rointe Lite accounts."""

from __future__ import annotations

from datetime import datetime, timedelta, tzinfo
from typing import Any

import aiohttp

from .client import RointeClient, RointePlatform, sync_time
from .device import RointeDevice
from .dto import EnergyConsumptionData
from .errors import RointeResponseError
from .firebase import FirebaseAuth, is_expired_token, request_json
from .model import RointeProduct
from .settings import (
    CONNECT_AUTH_URL,
    CONNECT_DATABASE_URL,
    CONNECT_DEVICE_DATA_PATH,
    CONNECT_DEVICE_PATH,
    CONNECT_ENERGY_PATH,
    CONNECT_FIREBASE_KEY,
    CONNECT_GLOBAL_SETTINGS_PATH,
    CONNECT_INSTALLATIONS_PATH,
    ENERGY_STATS_MAX_TRIES,
    LITE_INSTALLATIONS_PATH,
)
from .utils import build_update_map


class ConnectClient(RointeClient):
    """Rointe Connect: everything is in a Firebase database, over REST."""

    platform = RointePlatform.CONNECT
    writable_settings = frozenset(
        {
            "backlight",
            "backlight_on",
            "block_local",
            "block_remote",
            "buzzer",
            "color",
            "ice_mode",
            "offset_probe",
            "user_mode",
            "windows_open_mode",
        }
    )
    supports_energy = True

    def __init__(
        self,
        session: aiohttp.ClientSession,
        username: str,
        password: str,
        time_zone: tzinfo | None = None,
    ) -> None:
        """Initialize the client."""
        super().__init__(session, username, password, time_zone)
        self._auth = FirebaseAuth(session, CONNECT_AUTH_URL, CONNECT_FIREBASE_KEY)
        # Where each installation was found: Connect or Lite.
        self._installation_paths: dict[str, str] = {}

    async def login(self) -> None:
        """Log in."""
        async with self._auth_lock:
            await self._auth.login(self._username, self._password)
            self._installation_paths.clear()

    async def _request(
        self,
        method: str,
        path: str,
        params: dict[str, str] | None = None,
        **kwargs: Any,
    ) -> Any:
        """Send a request to the database. Return its JSON body."""
        for attempt in range(2):
            async with self._auth_lock:
                if not self._auth.is_valid and not await self._auth.refresh():
                    await self._auth.login(self._username, self._password)
                id_token = str(self._auth.id_token)

            status, body = await request_json(
                self._session,
                method,
                f"{CONNECT_DATABASE_URL}{path}",
                params={"auth": id_token, **(params or {})},
                **kwargs,
            )
            if attempt or not is_expired_token(status, body):
                break
            # Another request may have renewed it already.
            if id_token == self._auth.id_token:
                self._auth.expire()

        if status != 200:
            # Paths hold device IDs: name only the collection.
            collection = path.split("/")[1].removesuffix(".json")
            raise RointeResponseError(
                f"{method} {collection} returned {status}", status
            )
        return body

    async def _query_installations(
        self, installation_id: str | None = None
    ) -> dict[str, dict[str, Any]]:
        """Try Connect first unless this installation was found in Lite."""
        paths = [CONNECT_INSTALLATIONS_PATH, LITE_INSTALLATIONS_PATH]
        if (
            installation_id is not None
            and self._installation_paths.get(installation_id) == LITE_INSTALLATIONS_PATH
        ):
            paths.reverse()

        for path in paths:
            # local_id is only known after the login _request makes sure of.
            if self._auth.local_id is None:
                await self.login()
            data = await self._request(
                "GET",
                path,
                {"orderBy": '"userid"', "equalTo": f'"{self._auth.local_id}"'},
            )
            # Only an empty result warrants trying the other app.
            if data is None or data == {}:
                continue
            if not isinstance(data, dict):
                raise RointeResponseError("Installations returned invalid data")

            installations = {
                key: value for key, value in data.items() if isinstance(value, dict)
            }
            self._installation_paths.update(dict.fromkeys(installations, path))
            return installations

        return {}

    async def get_installations(self) -> dict[str, str]:
        """Return the names of the account's installations, by ID."""
        return {
            key: installation.get("location", key)
            for key, installation in (await self._query_installations()).items()
        }

    async def get_installation_devices(self, installation_id: str) -> list[str]:
        """Return the IDs of the devices in all zones of an installation."""
        installations = await self._query_installations(installation_id)
        if installation_id not in installations:
            raise RointeResponseError("Installation not found")

        return _zone_devices(installations[installation_id])

    async def get_device(self, device_id: str) -> dict[str, Any]:
        """Return a device as sent by Rointe."""
        payload = await self._request("GET", CONNECT_DEVICE_PATH.format(device_id))
        if not isinstance(payload, dict):
            raise RointeResponseError("Device not found")
        return payload

    def normalize_device(
        self, device_id: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        """Return the payload: RointeDevice reads this format."""
        return payload

    async def get_latest_firmware(
        self,
    ) -> dict[RointeProduct, dict[str, str] | None]:
        """Return the firmware upgrades of each product.

        Rointe no longer allows this for normal accounts (it returns 401).
        """
        data = await self._request("GET", CONNECT_GLOBAL_SETTINGS_PATH)
        if not isinstance(data, dict) or not data:
            raise RointeResponseError("Global settings are empty")
        return build_update_map(data)

    async def get_latest_energy_stats(
        self, device_id: str
    ) -> EnergyConsumptionData | None:
        """Return the last hourly energy record.

        Goes back one hour at a time, up to ENERGY_STATS_MAX_TRIES records.
        """
        hour = datetime.now(self.time_zone).replace(minute=0, second=0, microsecond=0)

        for _ in range(ENERGY_STATS_MAX_TRIES):
            record = await self._request(
                "GET",
                # /history_statistics/<id>/daily/2022/01/21/energy/010000.json
                f"{CONNECT_ENERGY_PATH.format(device_id)}"
                f"{hour:%Y/%m/%d}/energy/{hour:%H}0000.json",
            )
            if isinstance(record, dict) and record:
                try:
                    return EnergyConsumptionData(
                        created=datetime.now(),
                        start=hour,
                        end=hour + timedelta(hours=1),
                        kwh=float(record["kw_h"]),
                        effective_power=float(record["effective_power"]),
                    )
                except (KeyError, TypeError, ValueError) as err:
                    raise RointeResponseError("Energy returned invalid data") from err
            hour -= timedelta(hours=1)

        return None

    async def _write_device(
        self, device: RointeDevice, *steps: dict[str, Any]
    ) -> None:
        """Send each step as a PATCH, like the Rointe Connect app."""
        for step in steps:
            await self._request(
                "PATCH",
                CONNECT_DEVICE_DATA_PATH.format(device.id),
                json={**step, "last_sync_datetime_app": sync_time()},
            )


def _zone_devices(zone: dict[str, Any] | None) -> list[str]:
    """Return the devices of a zone (or installation) and its sub-zones."""
    if not zone:
        return []

    devices = list(zone.get("devices") or {})
    for sub_zone in (zone.get("zones") or {}).values():
        devices.extend(_zone_devices(sub_zone))
    return devices
