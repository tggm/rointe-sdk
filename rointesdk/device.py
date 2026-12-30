"""Device data model."""

from __future__ import annotations

from datetime import datetime, tzinfo
from typing import Optional

from rointesdk.utils import get_product_by_type_version

from . import utils
from .dto import EnergyConsumptionData
from .model import RointeProduct, ScheduleMode


class RointeDevice:
    """Represent a Rointe device from the API."""

    id: str
    name: str
    serialnumber: str
    type: str

    # This represents the model of a particular product. Not the FW version.
    product_version: str

    firmware_version: Optional[str]
    latest_firmware_version: Optional[str]

    nominal_power: int
    power: bool

    # Describes the preset: ICE, ECO, Comfort, None
    preset: str
    mode: str

    temp: float
    temp_calc: float
    temp_probe: float

    # Heating element state as reported by the device (0, 1, 2...), if present
    status_warming: int | None

    # preset temperatures
    comfort_temp: float
    eco_temp: float
    ice_temp: float

    # User mode
    um_max_temp: float
    um_min_temp: float
    user_mode: bool
    ice_mode: bool

    # Control panel locks, None when the device does not report them
    block_local: bool | None
    block_remote: bool | None

    # Open window detection, None when the device does not report it
    windows_open_mode: bool | None
    windows_open_status: bool | None

    # Error flags, None when the device does not report them
    error_heating: bool | None
    error_low_wifi: bool | None
    error_temperature_probe: bool | None

    # Display brightness (0-10) in standby and in use, and its color as #rrggbb.
    # None when the device does not report them
    backlight: int | None
    backlight_on: int | None
    color: str | None

    # Control panel sound, None when the device does not report it
    buzzer: bool | None
    # Subtracted from the temperature the probe measures.
    offset_probe: float | None

    # Schedule
    schedule: list[str]
    schedule_day: int
    schedule_hour: int

    energy_data: EnergyConsumptionData

    last_sync_datetime_app: datetime
    last_sync_datetime_device: datetime

    hass_available: bool

    def __init__(
        self,
        device_id: str,
        device_info: dict,
        energy_data: EnergyConsumptionData,
        latest_fw: str | None,
    ) -> None:
        """Initialize the device from the rointe's json blob."""
        self.id = device_id
        self.type = str.lower(device_info["data"]["type"])
        self.product_version = str.lower(device_info["data"]["product_version"])
        self.serialnumber = device_info["serialnumber"]
        self.update_data(device_info, energy_data, latest_fw)

    def update_data(
        self,
        device_info: dict,
        energy_data: EnergyConsumptionData,
        latest_fw: str | None,
    ) -> None:
        """Update the device data from a Json object."""

        data = device_info["data"]
        firmware_data = device_info.get("firmware")

        self.name = data["name"]
        self.nominal_power = int(data["nominal_power"])
        self.power = bool(data["power"])
        self.preset = data["status"]
        self.mode = data["mode"]

        self.temp = float(data["temp"])
        self.temp_calc = float(data["temp_calc"])
        self.temp_probe = float(data["temp_probe"])
        self.status_warming = (
            int(data["status_warming"]) if "status_warming" in data else None
        )

        self.comfort_temp = float(data["comfort"])
        self.eco_temp = float(data["eco"])
        self.ice_temp = float(data["ice"])

        # User mode settings are only valid for V2 radiators.
        if self.product_version == "v2":
            self.um_max_temp = float(data.get("um_max_temp", 0))
            self.um_min_temp = float(data.get("um_min_temp", 0))
            self.user_mode = bool(data.get("user_mode", False))
        else:
            self.um_max_temp = 0
            self.um_min_temp = 0
            self.user_mode = False

        self.ice_mode = bool(data["ice_mode"])
        self.block_local = (
            bool(data["block_local"]) if "block_local" in data else None
        )
        self.block_remote = (
            bool(data["block_remote"]) if "block_remote" in data else None
        )
        self.windows_open_mode = (
            bool(data["windows_open_mode"]) if "windows_open_mode" in data else None
        )
        self.windows_open_status = (
            bool(data["windows_open_status"])
            if "windows_open_status" in data
            else None
        )
        self.error_heating = (
            bool(data["error_heating"]) if "error_heating" in data else None
        )
        self.error_low_wifi = (
            bool(data["error_low_wifi"]) if "error_low_wifi" in data else None
        )
        self.error_temperature_probe = (
            bool(data["error_temperature_probe"])
            if "error_temperature_probe" in data
            else None
        )
        self.backlight = int(data["backlight"]) if "backlight" in data else None
        self.backlight_on = (
            int(data["backlight_on"]) if "backlight_on" in data else None
        )
        self.color = data.get("color")
        self.buzzer = bool(data["buzzer"]) if "buzzer" in data else None
        self.offset_probe = (
            float(data["offset_probe"]) if "offset_probe" in data else None
        )
        self.schedule = data["schedule"]
        self.schedule_day = data.get("schedule_day", 0)
        self.schedule_hour = data.get("schedule_hour", 0)

        self.energy_data = energy_data

        self.last_sync_datetime_app = datetime.fromtimestamp(
            int(data["last_sync_datetime_app"]) / 1000.0
        )

        self.last_sync_datetime_device = datetime.fromtimestamp(
            int(data["last_sync_datetime_device"]) / 1000.0
        )

        if firmware_data:
            self.firmware_version = firmware_data.get("firmware_version_device")
        else:
            self.firmware_version = None

        self.latest_firmware_version = latest_fw
        self.hass_available = True

    def get_current_schedule_mode(
        self, time_zone: Optional[tzinfo] = None
    ) -> ScheduleMode:
        """Return the current schedule mode for the device.

        The schedule is in the installation's local time: pass its time zone
        (defaults to UTC). Returns C for Comfort, E for Eco, O for no-schedule.
        """
        day_time = utils.now(time_zone)
        day_of_week = day_time.weekday()  # 0 is Monday
        hour_index = day_time.hour

        try:
            current_mode = self.schedule[day_of_week][hour_index]
        except (IndexError, TypeError):
            return ScheduleMode.NONE

        if current_mode == "C":
            return ScheduleMode.COMFORT
        elif current_mode == "E":
            return ScheduleMode.ECO
        else:
            return ScheduleMode.NONE

    def user_mode_supported(self) -> bool:
        """Return True if this device supports user mode."""
        return self.product_version == "v2"

    @property
    def rointe_product(self) -> RointeProduct | None:
        """Return the product name."""
        return get_product_by_type_version(self.type, self.product_version)
