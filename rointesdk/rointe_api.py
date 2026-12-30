"""Rointe API Client"""

from __future__ import annotations

from collections import namedtuple
from datetime import datetime, timedelta, tzinfo
from typing import Any, Dict, List, Optional

import requests
from requests.exceptions import RequestException

from .device import RointeDevice, ScheduleMode
from .dto import EnergyConsumptionData
from .settings import (
    AUTH_ACCT_INFO_URL,
    AUTH_HOST,
    AUTH_REFRESH_ENDPOINT,
    AUTH_TIMEOUT_SECONDS,
    AUTH_VERIFY_URL,
    ENERGY_STATS_MAX_TRIES,
    FIREBASE_APP_KEY,
    FIREBASE_DEFAULT_URL,
    FIREBASE_DEVICE_DATA_PATH_BY_ID,
    FIREBASE_DEVICE_ENERGY_PATH_BY_ID,
    FIREBASE_DEVICES_PATH_BY_ID,
    FIREBASE_GLOBAL_SETTINGS_PATH,
    FIREBASE_INSTALLATIONS_PATH,
    FIREBASE_LITE_INSTALLATIONS_PATH,
    REQUEST_TIMEOUT_SECONDS,
)
from .utils import build_update_map

ApiResponse = namedtuple("ApiResponse", ["success", "data", "error_message"])


# Settings set_device_setting accepts. User mode has set_device_user_mode.
DEVICE_SETTINGS = frozenset(
    {
        "backlight",
        "backlight_on",
        "block_local",
        "block_remote",
        "buzzer",
        "color",
        "ice_mode",
        "windows_open_mode",
    }
)

# Temperatures that must stay within the user mode range, and their attributes.
USER_MODE_LIMITED_FIELDS = (("temp", "temp"), ("eco", "eco_temp"), ("comfort", "comfort_temp"))


def _json_or_none(response: requests.Response) -> Any:
    """Return the decoded JSON body, or None when it is not valid JSON."""
    try:
        return response.json()
    except ValueError:
        return None


class RointeAPI:
    """Rointe API Communication. Handles low level calls to the API."""

    def __init__(
        self, username: str, password: str, time_zone: Optional[tzinfo] = None
    ):
        """Initializes the API.

        time_zone is the installation's time zone. It is used to pick the current
        schedule slot and the hourly energy record. Defaults to UTC for the schedule
        and to the host's local time for energy.
        """

        self.username: Optional[str] = username
        self.password: Optional[str] = password
        self.time_zone = time_zone

        self.refresh_token: Optional[str] = None
        self.auth_token: Optional[str] = None
        self.auth_token_expire_date: Optional[datetime] = None
        self.local_id: Optional[str] = None
        self._installation_paths: dict[str, str] = {}

    def initialize_authentication(self) -> ApiResponse:
        """
        Initializes the refresh token and cleans
        the original credentials.
        """

        login_data: ApiResponse = self._login_user()

        if not login_data.success:
            self.auth_token = None
            self.refresh_token = None
            return login_data

        self.auth_token = login_data.data["auth_token"]
        self.refresh_token = login_data.data["refresh_token"]
        self.auth_token_expire_date = login_data.data["expires"]
        self.local_id = login_data.data["local_id"]
        self._installation_paths.clear()

        self._clean_credentials()

        return ApiResponse(True, None, None)

    def _clean_credentials(self) -> None:
        """Cleans authentication values"""
        self.username = None
        self.password = None

    def is_logged_in(self) -> bool:
        """Check if the login was successful."""
        return self.auth_token is not None and self.refresh_token is not None

    def _ensure_valid_auth(self) -> bool:
        """Ensure there is a valid authentication token present."""

        now = datetime.now()

        if not self.auth_token or (
            self.auth_token_expire_date and self.auth_token_expire_date < now
        ):
            if not self._refresh_token():
                return False

        return True

    def _refresh_token(self) -> bool:
        """Refreshes authentication."""

        if not self.refresh_token:
            return False

        payload = {"grant_type": "refresh_token", "refresh_token": self.refresh_token}

        try:
            response = requests.post(
                f"{AUTH_REFRESH_ENDPOINT}?key={FIREBASE_APP_KEY}",
                data=payload,
                timeout=AUTH_TIMEOUT_SECONDS,
            )
        except RequestException:
            return False

        if response.status_code != 200:
            return False

        response_json = _json_or_none(response)

        if not isinstance(response_json, dict) or not all(
            key in response_json for key in ("id_token", "expires_in", "refresh_token")
        ):
            return False

        self.auth_token = response_json["id_token"]
        self.auth_token_expire_date = datetime.now() + timedelta(
            seconds=int(response_json["expires_in"])
        )
        self.refresh_token = response_json["refresh_token"]

        return True

    def _login_user(self) -> ApiResponse:
        """Log the user in."""

        payload = {
            "email": self.username,
            "password": self.password,
            "returnSecureToken": True,
        }

        try:
            response = requests.post(
                f"{AUTH_HOST}{AUTH_VERIFY_URL}?key={FIREBASE_APP_KEY}",
                data=payload,
                timeout=AUTH_TIMEOUT_SECONDS,
            )
        except RequestException as e:
            return ApiResponse(False, None, f"Network error {e}")

        if response.status_code == 400:
            # Firebase explains why, e.g. INVALID_PASSWORD or EMAIL_NOT_FOUND.
            error_json = _json_or_none(response)
            reason = "Bad Request"
            if isinstance(error_json, dict) and isinstance(error_json.get("error"), dict):
                reason = error_json["error"].get("message") or reason
            return ApiResponse(False, None, f"Authentication returned 400 ({reason})")

        if response.status_code != 200:
            return ApiResponse(
                False, None, "Authentication returned: " + str(response.status_code)
            )

        response_json = _json_or_none(response)

        if not isinstance(response_json, dict) or not all(
            key in response_json
            for key in ("idToken", "expiresIn", "refreshToken", "localId")
        ):
            return ApiResponse(
                False, None, "Authentication returned invalid or empty response"
            )

        data = {
            "auth_token": response_json["idToken"],
            "expires": datetime.now()
            + timedelta(seconds=int(response_json["expiresIn"])),
            "refresh_token": response_json["refreshToken"],
            "local_id": response_json["localId"],
        }

        return ApiResponse(True, data, None)

    def get_local_id(self) -> ApiResponse:
        """Retrieve user local_id value."""

        if not self._ensure_valid_auth():
            return ApiResponse(False, None, "Invalid authentication.")

        payload = {"idToken": self.auth_token}

        try:
            response = requests.post(
                f"{AUTH_HOST}{AUTH_ACCT_INFO_URL}?key={FIREBASE_APP_KEY}",
                data=payload,
                timeout=AUTH_TIMEOUT_SECONDS,
            )
        except RequestException as e:
            return ApiResponse(False, None, f"Network error {e}")

        if response.status_code != 200:
            return ApiResponse(
                False, None, f"get_local_id() returned {response.status_code}"
            )

        response_json = _json_or_none(response)

        try:
            local_id = response_json["users"][0]["localId"]
        except (KeyError, IndexError, TypeError):
            return ApiResponse(False, None, "get_local_id() returned invalid data")

        return ApiResponse(True, local_id, None)

    def get_installation_devices(self, installation_id: str) -> ApiResponse:
        """Retrieve all devices present in an installation."""
        installation_response = self.get_installation_by_id(installation_id)

        if not installation_response.success:
            return installation_response

        detected_devices: List[str] = []

        zones = installation_response.data.get("zones") or {}

        for zone_key in zones:
            detected_devices.extend(self._extract_devices(zones.get(zone_key)))

        return ApiResponse(True, detected_devices, None)

    def _extract_devices(self, zone_data: Optional[dict[str, Any]]) -> List[str]:
        """Parses a single zone block recursively."""

        if not zone_data:
            return []

        zone_devices: List[str] = []

        if devices := zone_data.get("devices"):
            zone_devices.extend(list(devices.keys()))

        if sub_zones := zone_data.get("zones"):
            for sub_zone_key in sub_zones:
                zone_devices.extend(self._extract_devices(sub_zones.get(sub_zone_key)))

        return zone_devices

    def get_installation_by_id(self, installation_id: str) -> ApiResponse:
        """Retrieve a specific installation by ID."""
        response = self._query_installations(installation_id)
        if not response.success:
            return response

        installation = response.data.get(installation_id)
        if not isinstance(installation, dict):
            return ApiResponse(False, None, "No Rointe installation found.")

        return ApiResponse(True, installation, None)

    def _query_installations(self, installation_id: Optional[str] = None) -> ApiResponse:
        """Try Connect first unless this installation was found in Lite."""

        if not self._ensure_valid_auth():
            return ApiResponse(False, None, "Invalid authentication.")

        args = {
            "auth": self.auth_token,
            "orderBy": '"userid"',
            "equalTo": f'"{self.local_id}"',
        }

        paths = [FIREBASE_INSTALLATIONS_PATH, FIREBASE_LITE_INSTALLATIONS_PATH]
        if (
            installation_id is not None
            and self._installation_paths.get(installation_id) == FIREBASE_LITE_INSTALLATIONS_PATH
        ):
            paths.reverse()

        for path in paths:
            url = f"{FIREBASE_DEFAULT_URL}{path}"
            try:
                response = requests.get(url, params=args, timeout=REQUEST_TIMEOUT_SECONDS)
            except RequestException as e:
                return ApiResponse(False, None, f"Network error {e}")

            if response.status_code != 200:
                method = (
                    "get_installation_by_id" if installation_id is not None else "get_installations"
                )
                return ApiResponse(
                    False, None, f"{method}() returned {response.status_code}"
                )

            # Only an empty Firebase result warrants trying the other app.
            try:
                data = response.json()
            except ValueError:
                break
            if data is None or data == {}:
                continue
            if not isinstance(data, dict):
                break

            for key, installation in data.items():
                if isinstance(installation, dict):
                    self._installation_paths[key] = path
            return ApiResponse(True, data, None)

        return ApiResponse(True, {}, None)

    def get_latest_firmware(self) -> ApiResponse:
        """Retrieves the latest firmware available for each device type"""

        if not self._ensure_valid_auth():
            return ApiResponse(False, None, "Invalid authentication.")

        url = f"{FIREBASE_DEFAULT_URL}{FIREBASE_GLOBAL_SETTINGS_PATH}"
        args = {"auth": self.auth_token}

        try:
            response = requests.get(url, params=args, timeout=REQUEST_TIMEOUT_SECONDS)
        except RequestException as e:
            return ApiResponse(False, None, f"Network error {e}")

        if response.status_code != 200:
            return ApiResponse(
                False, None, f"get_latest_firmware() returned {response.status_code}"
            )

        data = _json_or_none(response)

        if not isinstance(data, dict) or len(data) == 0:
            return ApiResponse(False, None, "Global Settings is empty.")

        return ApiResponse(True, build_update_map(data), None)

    def get_installations(self) -> ApiResponse:
        """Retrieve the client's installations."""

        response = self._query_installations()
        if not response.success:
            return response

        installations = {}

        for key, installation in response.data.items():
            if isinstance(installation, dict):
                installations[key] = installation.get("location", key)

        if not installations:
            return ApiResponse(False, None, "No Rointe installations found.")

        return ApiResponse(True, installations, None)

    def get_device(self, device_id: str) -> ApiResponse:
        """Retrieve device data."""

        if not self._ensure_valid_auth():
            return ApiResponse(False, None, "Invalid authentication.")

        args = {"auth": self.auth_token}

        try:
            response = requests.get(
                "{}{}".format(
                    FIREBASE_DEFAULT_URL, FIREBASE_DEVICES_PATH_BY_ID.format(device_id)
                ),
                params=args,
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
        except RequestException as e:
            return ApiResponse(False, None, f"Network error {e}")

        if response.status_code != 200:
            return ApiResponse(
                False, None, f"get_device() returned {response.status_code}"
            )

        device_json = _json_or_none(response)

        if not isinstance(device_json, dict):
            return ApiResponse(False, None, f"Device {device_id} not found.")

        return ApiResponse(True, device_json, None)

    def get_latest_energy_stats(self, device_id: str) -> ApiResponse:
        """Retrieve the latest energy consumption values."""

        result: ApiResponse
        now = datetime.now(self.time_zone)

        # Attempt to retrieve the latest value. If not found, go back one hour, up to
        # ENERGY_STATS_MAX_TRIES times.
        attempts = ENERGY_STATS_MAX_TRIES
        target_date = now.replace(
            minute=0, second=0, microsecond=0
        )  # Strip minutes, seconds and microseconds.

        while attempts > 0:
            result = self._retrieve_hour_energy_stats(
                device_id, target_date
            )

            if result.error_message == "No energy stats found.":
                # Try again.
                attempts = attempts - 1
                target_date = target_date - timedelta(hours=1)
            else:
                # It's either a success or an error message, return the ApiResponse.
                return result

        return ApiResponse(False, None, "Max tries exceeded.")

    def _retrieve_hour_energy_stats(
        self, device_id: str, target_date: datetime
    ) -> ApiResponse:
        if not self._ensure_valid_auth():
            return ApiResponse(False, None, "Invalid authentication.")

        # Sample URL /history_statistics/device_id/daily/2022/01/21/energy/010000.json
        args = {"auth": self.auth_token}
        url = "{}{}{}/energy/{}0000.json".format(
            FIREBASE_DEFAULT_URL,
            FIREBASE_DEVICE_ENERGY_PATH_BY_ID.format(device_id),
            target_date.strftime("%Y/%m/%d"),
            target_date.strftime("%H"),
        )

        try:
            response = requests.get(url, params=args, timeout=REQUEST_TIMEOUT_SECONDS)
        except RequestException as e:
            return ApiResponse(False, None, f"Network error {e}")

        if response.status_code != 200:
            return ApiResponse(
                False,
                None,
                f"_retrieve_hour_energy_stats() returned {response.status_code}",
            )

        response_json = _json_or_none(response)

        if not isinstance(response_json, dict) or len(response_json) == 0:
            return ApiResponse(False, None, "No energy stats found.")

        try:
            kwh = float(response_json["kw_h"])
            effective_power = float(response_json["effective_power"])
        except (KeyError, TypeError, ValueError):
            return ApiResponse(False, None, "Energy stats returned invalid data")

        data = EnergyConsumptionData(
            created=datetime.now(),
            start=target_date,
            end=target_date + timedelta(hours=1),
            kwh=kwh,
            effective_power=effective_power,
        )

        return ApiResponse(True, data, None)

    def set_device_temp(self, device: RointeDevice, new_temp: float) -> ApiResponse:
        """Set the device target temperature."""

        if not self._ensure_valid_auth():
            return ApiResponse(False, None, "Invalid authentication.")

        device_id = device.id
        args = {"auth": self.auth_token}
        body = {"temp": new_temp, "mode": "manual", "power": True}

        url = "{}{}".format(
            FIREBASE_DEFAULT_URL, FIREBASE_DEVICE_DATA_PATH_BY_ID.format(device_id)
        )

        return self._send_patch_request(url, args, body)

    def set_device_preset(self, device: RointeDevice, preset_mode: str) -> ApiResponse:
        """Set the preset."""

        if not self._ensure_valid_auth():
            return ApiResponse(False, None, "Invalid authentication.")

        device_id = device.id
        args = {"auth": self.auth_token}
        body: Dict[str, Any] = {}

        url = "{}{}".format(
            FIREBASE_DEFAULT_URL, FIREBASE_DEVICE_DATA_PATH_BY_ID.format(device_id)
        )

        if preset_mode == "comfort":
            body = {
                "power": True,
                "mode": "manual",
                "temp": device.comfort_temp,
                "status": "comfort",
            }

        elif preset_mode == "eco":
            body = {
                "power": True,
                "mode": "manual",
                "temp": device.eco_temp,
                "status": "eco",
            }
        elif preset_mode == "ice":
            body = {
                "power": True,
                "mode": "manual",
                "temp": device.ice_temp,
                "status": "ice",
            }
        else:
            return ApiResponse(False, None, f"Unknown preset {preset_mode}")

        return self._send_patch_request(url, args, body)

    def set_device_preset_temp(
        self, device: RointeDevice, preset: str, temp: float
    ) -> ApiResponse:
        """Set the temperature of the comfort or eco preset.

        A device running that preset also gets the new target temperature.
        """

        if preset not in ("comfort", "eco"):
            return ApiResponse(False, None, f"Unknown preset {preset}")

        if not self._ensure_valid_auth():
            return ApiResponse(False, None, "Invalid authentication.")

        args = {"auth": self.auth_token}
        body: Dict[str, Any] = {preset: temp}
        if device.power and device.preset == preset:
            body["temp"] = temp

        url = "{}{}".format(
            FIREBASE_DEFAULT_URL, FIREBASE_DEVICE_DATA_PATH_BY_ID.format(device.id)
        )

        return self._send_patch_request(url, args, body)

    def set_device_setting(
        self, device: RointeDevice, setting: str, value: bool | float | str
    ) -> ApiResponse:
        """Change one of the device settings in DEVICE_SETTINGS."""

        if setting not in DEVICE_SETTINGS:
            return ApiResponse(False, None, f"Unknown setting {setting}")

        if not self._ensure_valid_auth():
            return ApiResponse(False, None, "Invalid authentication.")

        args = {"auth": self.auth_token}
        url = "{}{}".format(
            FIREBASE_DEFAULT_URL, FIREBASE_DEVICE_DATA_PATH_BY_ID.format(device.id)
        )

        return self._send_patch_request(url, args, {setting: value})

    def set_device_user_mode(
        self,
        device: RointeDevice,
        enabled: bool,
        min_temp: float | None = None,
        max_temp: float | None = None,
    ) -> ApiResponse:
        """Turn user mode on or off, optionally with new limits.

        With user mode on, the device limits itself but leaves the target, eco and
        comfort temperatures stored in the cloud as they were, so they are moved
        into the range here, as the Rointe app does. On success, data holds the
        fields that were sent.
        """

        if not self._ensure_valid_auth():
            return ApiResponse(False, None, "Invalid authentication.")

        low = device.um_min_temp if min_temp is None else min_temp
        high = device.um_max_temp if max_temp is None else max_temp

        body: Dict[str, Any] = {"user_mode": enabled}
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

        url = "{}{}".format(
            FIREBASE_DEFAULT_URL, FIREBASE_DEVICE_DATA_PATH_BY_ID.format(device.id)
        )

        # _send_patch_request adds the sync time to the body it gets.
        result = self._send_patch_request(url, {"auth": self.auth_token}, dict(body))
        if not result.success:
            return result

        return ApiResponse(True, body, None)

    def set_device_mode(
        self, device: RointeDevice, hvac_mode: str, temp: Optional[float] = None
    ) -> ApiResponse:
        """Set the HVAC mode.

        For "heat", temp is the target temperature (defaults to comfort).
        """

        if not self._ensure_valid_auth():
            return ApiResponse(False, None, "Invalid authentication.")

        device_id = device.id
        args = {"auth": self.auth_token}
        body: Dict[str, Any] = {}

        url = "{}{}".format(
            FIREBASE_DEFAULT_URL, FIREBASE_DEVICE_DATA_PATH_BY_ID.format(device_id)
        )

        if hvac_mode == "off":
            # This depends if the device is in Auto or Manual modes.
            if device.mode == "auto":
                body = {"power": False, "mode": "auto", "status": "off"}
                return self._send_patch_request(url, args, body)
            else:
                body = {"power": False, "mode": "manual", "status": "off"}
                return self._send_patch_request(url, args, body)

        elif hvac_mode == "heat":
            heat_temp = device.comfort_temp if temp is None else temp
            set_mode_response = self._send_patch_request(
                url, args, {"temp": heat_temp}
            )

            if not set_mode_response.success:
                return set_mode_response

            body = {"mode": "manual", "power": True, "status": "none"}
            return self._send_patch_request(url, args, body)

        elif hvac_mode == "auto":
            current_mode: ScheduleMode = device.get_current_schedule_mode(
                self.time_zone
            )

            # When changing modes we need to send the proper
            # temperature also.
            if current_mode == ScheduleMode.COMFORT:
                body = {"temp": device.comfort_temp}
            elif current_mode == ScheduleMode.ECO:
                body = {"temp": device.eco_temp}
            elif device.ice_mode:
                body = {"temp": device.ice_temp}
            else:
                body = {"temp": 20}

            set_mode_response = self._send_patch_request(url, args, body)

            if not set_mode_response.success:
                return set_mode_response

            # and then set AUTO mode.
            request_mode_status = self._send_patch_request(
                url, args, {"mode": "auto", "power": True}
            )

            return request_mode_status
        else:
            return ApiResponse(False, None, f"Invalid HVAC Mode {hvac_mode}.")

    def _send_patch_request(
        self,
        url: str,
        params: Optional[Dict[str, Any]] = None,
        body: Optional[Dict] = None,
    ) -> ApiResponse:
        """Send a patch request."""

        if not body:
            body = {}

        body["last_sync_datetime_app"] = round(datetime.now().timestamp() * 1000)

        try:
            response = requests.patch(
                url,
                params=params,
                json=body,
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
        except RequestException as e:
            return ApiResponse(False, None, f"Communications error {e}")

        if response.status_code != 200:
            return ApiResponse(
                False, None, f"PATCH request returned {response.status_code}"
            )

        return ApiResponse(True, None, None)
