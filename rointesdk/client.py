"""The interface shared by the Rointe Connect and Rointe Nexa clients."""

from __future__ import annotations

import asyncio
import time
from abc import ABC, abstractmethod
from datetime import tzinfo
from enum import Enum
from typing import Any, ClassVar

import aiohttp

from .device import RointeDevice, ScheduleMode
from .dto import EnergyConsumptionData

# Temperatures that must stay within the user mode range, and their attributes.
USER_MODE_LIMITED_FIELDS = (
    ("temp", "temp"),
    ("eco", "eco_temp"),
    ("comfort", "comfort_temp"),
)

PRESET_TEMP_ATTRIBUTES = {
    "comfort": "comfort_temp",
    "eco": "eco_temp",
    "ice": "ice_temp",
}


class RointePlatform(str, Enum):
    """Rointe's clouds. An account exists in one of them."""

    # Also covers Rointe Lite, which is detected by the client.
    CONNECT = "connect"
    NEXA = "nexa"


class RointeClient(ABC):
    """A logged in Rointe account.

    Commands are built here, once, with the field names and types of Rointe
    Connect. Each client translates them, and the devices it reads, to and from
    its own format.
    """

    platform: ClassVar[RointePlatform]

    # Settings set_device_setting accepts, and "user_mode" for
    # set_device_user_mode.
    writable_settings: ClassVar[frozenset[str]]

    # False when get_latest_energy_stats never returns data.
    supports_energy: ClassVar[bool]

    def __init__(
        self,
        session: aiohttp.ClientSession,
        username: str,
        password: str,
        time_zone: tzinfo | None = None,
    ) -> None:
        """Initialize the client. Call login next, to check the credentials.

        time_zone is the installation's time zone. It is used to pick the current
        schedule slot and the hourly energy record. Defaults to UTC for the
        schedule and to the host's local time for energy.
        """
        self._session = session
        self._username = username
        self._password = password
        self.time_zone = time_zone
        self._auth_lock = asyncio.Lock()

    # Account

    @abstractmethod
    async def login(self) -> None:
        """Log in. Raises RointeAuthError if the credentials are wrong."""

    @abstractmethod
    async def get_installations(self) -> dict[str, str]:
        """Return the names of the account's installations, by ID."""

    @abstractmethod
    async def get_installation_devices(self, installation_id: str) -> list[str]:
        """Return the IDs of the devices in all zones of an installation."""

    # Devices

    @abstractmethod
    async def get_device(self, device_id: str) -> dict[str, Any]:
        """Return a device as sent by Rointe. See normalize_device."""

    @abstractmethod
    def normalize_device(
        self, device_id: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        """Convert a payload of get_device to the format RointeDevice reads."""

    @abstractmethod
    async def get_latest_energy_stats(
        self, device_id: str
    ) -> EnergyConsumptionData | None:
        """Return the last hourly energy record, or None if there is none."""

    @abstractmethod
    async def _write_device(
        self, device: RointeDevice, *steps: dict[str, Any]
    ) -> None:
        """Send changes to a device, in order."""

    # Commands

    async def set_device_temp(self, device: RointeDevice, new_temp: float) -> None:
        """Set the target temperature, in manual mode."""
        await self._write_device(
            device, {"temp": new_temp, "mode": "manual", "power": True}
        )

    async def set_device_preset(self, device: RointeDevice, preset_mode: str) -> None:
        """Set the preset: comfort, eco or ice."""
        if preset_mode not in PRESET_TEMP_ATTRIBUTES:
            raise ValueError(f"Unknown preset {preset_mode}")

        await self._write_device(
            device,
            {
                "power": True,
                "mode": "manual",
                "temp": getattr(device, PRESET_TEMP_ATTRIBUTES[preset_mode]),
                "status": preset_mode,
            },
        )

    async def set_device_preset_temp(
        self, device: RointeDevice, preset: str, temp: float
    ) -> None:
        """Set the temperature of the comfort or eco preset.

        A device running that preset also gets the new target temperature.
        """
        if preset not in ("comfort", "eco"):
            raise ValueError(f"Unknown preset {preset}")

        body: dict[str, Any] = {preset: temp}
        if device.power and device.preset == preset:
            body["temp"] = temp

        await self._write_device(device, body)

    async def set_device_setting(
        self, device: RointeDevice, setting: str, value: bool | float | str
    ) -> None:
        """Change one of the settings in writable_settings."""
        if setting == "user_mode" or setting not in self.writable_settings:
            raise ValueError(f"Unknown setting {setting}")

        await self._write_device(device, {setting: value})

    async def set_device_user_mode(
        self,
        device: RointeDevice,
        enabled: bool,
        min_temp: float | None = None,
        max_temp: float | None = None,
    ) -> dict[str, Any]:
        """Turn user mode on or off, optionally with new limits.

        With user mode on, the device limits itself but leaves the target, eco and
        comfort temperatures stored in the cloud as they were, so they are moved
        into the range here, as the Rointe app does. Returns the fields sent.
        """
        if "user_mode" not in self.writable_settings:
            raise ValueError("User mode can't be changed on this platform")

        low = device.um_min_temp if min_temp is None else min_temp
        high = device.um_max_temp if max_temp is None else max_temp

        body: dict[str, Any] = {"user_mode": enabled}
        if min_temp is not None:
            body["um_min_temp"] = min_temp
        if max_temp is not None:
            body["um_max_temp"] = max_temp

        if enabled:
            for field, attribute in USER_MODE_LIMITED_FIELDS:
                value = getattr(device, attribute)
                limited = min(max(value, low), high)
                if limited != value:
                    body[field] = limited

        await self._write_device(device, body)
        return body

    async def set_device_mode(
        self, device: RointeDevice, hvac_mode: str, temp: float | None = None
    ) -> None:
        """Set the HVAC mode: off, heat or auto.

        For "heat", temp is the target temperature (defaults to comfort).
        """
        if hvac_mode == "off":
            mode = "auto" if device.mode == "auto" else "manual"
            await self._write_device(
                device, {"power": False, "mode": mode, "status": "off"}
            )

        elif hvac_mode == "heat":
            await self._write_device(
                device,
                {"temp": device.comfort_temp if temp is None else temp},
                {"mode": "manual", "power": True, "status": "none"},
            )

        elif hvac_mode == "auto":
            # When changing modes the temperature of the slot is needed too.
            current_mode = device.get_current_schedule_mode(self.time_zone)
            if current_mode == ScheduleMode.COMFORT:
                auto_temp = device.comfort_temp
            elif current_mode == ScheduleMode.ECO:
                auto_temp = device.eco_temp
            elif device.ice_mode:
                auto_temp = device.ice_temp
            else:
                auto_temp = 20

            await self._write_device(
                device, {"temp": auto_temp}, {"mode": "auto", "power": True}
            )

        else:
            raise ValueError(f"Invalid HVAC mode {hvac_mode}")


def sync_time() -> int:
    """Return the time of a command, in ms. Devices ignore commands without it."""
    return round(time.time() * 1000)


def create_client(
    platform: RointePlatform | str,
    session: aiohttp.ClientSession,
    username: str,
    password: str,
    time_zone: tzinfo | None = None,
) -> RointeClient:
    """Return the client of a platform."""
    # Imported here because the clients import this module.
    from .connect import ConnectClient
    from .nexa import NexaClient

    clients: dict[RointePlatform, type[RointeClient]] = {
        RointePlatform.CONNECT: ConnectClient,
        RointePlatform.NEXA: NexaClient,
    }
    return clients[RointePlatform(platform)](session, username, password, time_zone)
