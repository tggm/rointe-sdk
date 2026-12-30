"""Tests for rointesdk.rointe_api."""

import copy
import json
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta, timezone
from typing import Any, cast
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest
import requests
import responses
from responses import matchers

from rointesdk.device import RointeDevice
from rointesdk.dto import EnergyConsumptionData
from rointesdk.model import RointeProduct, ScheduleMode
from rointesdk.rointe_api import ApiResponse, RointeAPI
from rointesdk.settings import (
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
    REQUEST_TIMEOUT_SECONDS,
)

from .conftest import load_fixture

# Wednesday; local naive time used by rointe_api, UTC time used by device schedules.
NOW = datetime(2026, 1, 21, 10, 30, 15, 123456)
NOW_MS = round(NOW.timestamp() * 1000)

USERNAME = "user@example.invalid"
PASSWORD = "fake-password"
AUTH_TOKEN = "fake-id-token"
REFRESH_TOKEN = "fake-refresh-token"
LOCAL_ID = "fake-local-id"
DEVICE_ID = "fake-device-1"

LOGIN_URL = f"{AUTH_HOST}{AUTH_VERIFY_URL}"
ACCT_INFO_URL = f"{AUTH_HOST}{AUTH_ACCT_INFO_URL}"
INSTALLATIONS_URL = f"{FIREBASE_DEFAULT_URL}{FIREBASE_INSTALLATIONS_PATH}"
LITE_INSTALLATIONS_URL = f"{FIREBASE_DEFAULT_URL}/installations3.json"
GLOBAL_SETTINGS_URL = f"{FIREBASE_DEFAULT_URL}{FIREBASE_GLOBAL_SETTINGS_PATH}"
DEVICE_URL = f"{FIREBASE_DEFAULT_URL}{FIREBASE_DEVICES_PATH_BY_ID.format(DEVICE_ID)}"
DEVICE_DATA_URL = (
    f"{FIREBASE_DEFAULT_URL}{FIREBASE_DEVICE_DATA_PATH_BY_ID.format(DEVICE_ID)}"
)
ENERGY_BASE_URL = (
    f"{FIREBASE_DEFAULT_URL}{FIREBASE_DEVICE_ENERGY_PATH_BY_ID.format(DEVICE_ID)}"
)

NULL_BODY: dict[str, Any] = {"body": "null", "content_type": "application/json"}
KEY_QUERY = matchers.query_param_matcher({"key": FIREBASE_APP_KEY})
AUTH_QUERY = matchers.query_param_matcher({"auth": AUTH_TOKEN})
INSTALLATIONS_QUERY = matchers.query_param_matcher(
    {"auth": AUTH_TOKEN, "orderBy": '"userid"', "equalTo": f'"{LOCAL_ID}"'}
)


def energy_url(hour: datetime) -> str:
    """Build the hourly energy statistics URL."""
    return f"{ENERGY_BASE_URL}{hour:%Y/%m/%d}/energy/{hour:%H}0000.json"


def frozen_datetime(now: datetime) -> type[datetime]:
    """Return a datetime subclass whose now() is fixed."""

    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:  # type: ignore[override]
            return now

    return FrozenDatetime


@pytest.fixture(autouse=True)
def freeze_now() -> Iterator[None]:
    """Freeze the clock in rointe_api (local naive) and utils (UTC)."""
    with (
        patch("rointesdk.rointe_api.datetime", frozen_datetime(NOW)),
        patch(
            "rointesdk.utils.now", return_value=NOW.replace(tzinfo=timezone.utc)
        ),
    ):
        yield


@pytest.fixture
def mock_api() -> Iterator[responses.RequestsMock]:
    """Mock HTTP; unregistered requests fail with ConnectionError."""
    with responses.RequestsMock(assert_all_requests_are_fired=True) as rsps:
        yield rsps


@pytest.fixture
def api() -> RointeAPI:
    """An API client that is already logged in with a valid token."""
    client = RointeAPI(USERNAME, PASSWORD)
    client.auth_token = AUTH_TOKEN
    client.refresh_token = REFRESH_TOKEN
    client.local_id = LOCAL_ID
    client.auth_token_expire_date = NOW + timedelta(hours=1)
    return client


def make_device(device_data: dict[str, Any], **overrides: Any) -> RointeDevice:
    """Build a RointeDevice from a fixture payload with data overrides."""
    payload = copy.deepcopy(device_data)
    payload["data"].update(overrides)
    return RointeDevice(DEVICE_ID, payload, None, None)  # type: ignore[arg-type]


def sent_bodies(mock: responses.RequestsMock) -> list[dict[str, Any]]:
    """Return the JSON bodies of all requests sent."""
    return [json.loads(cast(str, call.request.body)) for call in mock.calls]


# Authentication


def test_initialize_authentication_success(mock_api: responses.RequestsMock) -> None:
    """Login stores tokens and expiry and wipes the credentials."""
    mock_api.post(
        LOGIN_URL,
        json=load_fixture("auth_login_success.json"),
        match=[
            KEY_QUERY,
            matchers.urlencoded_params_matcher(
                {"email": USERNAME, "password": PASSWORD, "returnSecureToken": "True"}
            ),
        ],
    )
    client = RointeAPI(USERNAME, PASSWORD)

    result = client.initialize_authentication()

    assert result == ApiResponse(True, None, None)
    assert client.is_logged_in()
    assert client.auth_token == "fake-id-token"
    assert client.refresh_token == "fake-refresh-token"
    assert client.local_id == LOCAL_ID
    assert client.auth_token_expire_date == NOW + timedelta(seconds=3600)
    assert client.username is None
    assert client.password is None


@pytest.mark.parametrize(
    ("response_kwargs", "expected_error"),
    [
        pytest.param(
            {"status": 400, "json": load_fixture("auth_login_invalid_password.json")},
            "Authentication returned 400 (INVALID_PASSWORD)",
            id="invalid_credentials",
        ),
        pytest.param(
            {"status": 400, "body": "not json"},
            "Authentication returned 400 (Bad Request)",
            id="bad_request_without_reason",
        ),
        pytest.param(
            {"status": 200, "json": {"idToken": "fake-id-token"}},
            "Authentication returned invalid or empty response",
            id="missing_tokens",
        ),
        pytest.param(
            {"status": 503, "body": "Service Unavailable"},
            "Authentication returned: 503",
            id="server_error",
        ),
        pytest.param(
            {"status": 200, "json": {}},
            "Authentication returned invalid or empty response",
            id="empty_body",
        ),
        pytest.param(
            {"body": requests.exceptions.ConnectionError("connection refused")},
            "Network error connection refused",
            id="network_error",
        ),
    ],
)
def test_initialize_authentication_failure(
    mock_api: responses.RequestsMock,
    response_kwargs: dict[str, Any],
    expected_error: str,
) -> None:
    """Failed logins return the error and keep the credentials for a retry."""
    mock_api.post(LOGIN_URL, **response_kwargs)
    client = RointeAPI(USERNAME, PASSWORD)

    result = client.initialize_authentication()

    assert result == ApiResponse(False, None, expected_error)
    assert not client.is_logged_in()
    assert client.username == USERNAME
    assert client.password == PASSWORD


def test_expired_token_is_refreshed(
    api: RointeAPI, mock_api: responses.RequestsMock, device_1_data: dict[str, Any]
) -> None:
    """An expired token is refreshed before the request and the new one is used."""
    api.auth_token_expire_date = NOW - timedelta(seconds=1)
    mock_api.post(
        AUTH_REFRESH_ENDPOINT,
        json=load_fixture("auth_refresh_success.json"),
        match=[
            KEY_QUERY,
            matchers.urlencoded_params_matcher(
                {"grant_type": "refresh_token", "refresh_token": REFRESH_TOKEN}
            ),
        ],
    )
    mock_api.get(
        DEVICE_URL,
        json=device_1_data,
        match=[matchers.query_param_matcher({"auth": "fake-new-id-token"})],
    )

    result = api.get_device(DEVICE_ID)

    assert result == ApiResponse(True, device_1_data, None)
    assert api.auth_token == "fake-new-id-token"
    assert api.refresh_token == "fake-new-refresh-token"
    assert api.auth_token_expire_date == NOW + timedelta(seconds=3600)


def test_valid_token_is_not_refreshed(
    api: RointeAPI, mock_api: responses.RequestsMock, device_1_data: dict[str, Any]
) -> None:
    """A token that has not expired is used as is."""
    mock_api.get(DEVICE_URL, json=device_1_data, match=[AUTH_QUERY])

    assert api.get_device(DEVICE_ID).success
    assert len(mock_api.calls) == 1


@pytest.mark.parametrize(
    "response_kwargs",
    [
        pytest.param({"status": 400, "json": {"error": {}}}, id="http_400"),
        pytest.param({"status": 200, "json": {}}, id="no_id_token"),
        pytest.param(
            {"body": requests.exceptions.ConnectionError("connection refused")},
            id="network_error",
        ),
    ],
)
def test_token_refresh_failure(
    api: RointeAPI, mock_api: responses.RequestsMock, response_kwargs: dict[str, Any]
) -> None:
    """A failed refresh aborts the call without hitting the database."""
    api.auth_token_expire_date = NOW - timedelta(seconds=1)
    mock_api.post(AUTH_REFRESH_ENDPOINT, **response_kwargs)

    result = api.get_device(DEVICE_ID)

    assert result == ApiResponse(False, None, "Invalid authentication.")
    assert len(mock_api.calls) == 1


def test_no_refresh_when_never_logged_in(
    mock_api: responses.RequestsMock,
) -> None:
    """Without login there is no refresh token, so nothing is sent."""
    client = RointeAPI(USERNAME, PASSWORD)

    assert client.get_device(DEVICE_ID) == ApiResponse(
        False, None, "Invalid authentication."
    )
    assert len(mock_api.calls) == 0


@pytest.mark.parametrize(
    ("response_kwargs", "expected"),
    [
        pytest.param(
            {"json": {"users": [{"localId": LOCAL_ID}]}},
            ApiResponse(True, LOCAL_ID, None),
            id="success",
        ),
        pytest.param(
            {"status": 401},
            ApiResponse(False, None, "get_local_id() returned 401"),
            id="http_401",
        ),
        pytest.param(
            {"json": {"users": []}},
            ApiResponse(False, None, "get_local_id() returned invalid data"),
            id="no_users",
        ),
    ],
)
def test_get_local_id(
    api: RointeAPI,
    mock_api: responses.RequestsMock,
    response_kwargs: dict[str, Any],
    expected: ApiResponse,
) -> None:
    """get_local_id posts the token and returns the user's localId."""
    mock_api.post(
        ACCT_INFO_URL,
        match=[KEY_QUERY, matchers.urlencoded_params_matcher({"idToken": AUTH_TOKEN})],
        **response_kwargs,
    )

    assert api.get_local_id() == expected


# Installations


def test_get_installations_success(
    api: RointeAPI, mock_api: responses.RequestsMock
) -> None:
    """Installations are returned as an id to location map."""
    mock_api.get(
        INSTALLATIONS_URL,
        json=load_fixture("installations.json"),
        match=[INSTALLATIONS_QUERY],
    )

    assert api.get_installations() == ApiResponse(
        True,
        {"-Nfakeinstallation1": "Home", "-Nfakeinstallation2": "Beach house"},
        None,
    )
    assert len(mock_api.calls) == 1


@pytest.mark.parametrize("empty", [{"json": {}}, NULL_BODY], ids=["empty", "null"])
def test_lite_installations(
    api: RointeAPI,
    mock_api: responses.RequestsMock,
    empty: dict[str, Any],
    device_1_data: dict[str, Any],
) -> None:
    """A Lite lookup reuses the discovered path and reads fresh zone data."""
    mock_api.get(INSTALLATIONS_URL, match=[INSTALLATIONS_QUERY], **empty)
    mock_api.get(
        LITE_INSTALLATIONS_URL,
        json={"-Nfakeinstallation1": {"location": "Home"}},
        match=[INSTALLATIONS_QUERY],
    )
    mock_api.get(
        LITE_INSTALLATIONS_URL,
        json=load_fixture("installations.json"),
        match=[INSTALLATIONS_QUERY],
    )

    assert api.get_installations() == ApiResponse(
        True, {"-Nfakeinstallation1": "Home"}, None
    )
    assert api.get_installation_devices("-Nfakeinstallation1") == ApiResponse(
        True, [DEVICE_ID, "fake-device-2", "fake-device-3", "fake-device-4"], None
    )
    assert len(mock_api.calls) == 3

    # Only the installations path changes for Lite.
    mock_api.get(DEVICE_URL, json=device_1_data, match=[AUTH_QUERY])
    mock_api.get(
        energy_url(NOW), json=load_fixture("energy_hour.json"), match=[AUTH_QUERY]
    )
    mock_api.get(
        GLOBAL_SETTINGS_URL, json=load_fixture("global_settings.json"), match=[AUTH_QUERY]
    )
    assert api.get_device(DEVICE_ID).data == device_1_data
    assert api.get_latest_energy_stats(DEVICE_ID).success
    assert api.get_latest_firmware().success


def test_lite_installation_by_id_without_listing(
    api: RointeAPI, mock_api: responses.RequestsMock
) -> None:
    """An integration can restore a Lite installation by ID after a restart."""
    mock_api.get(INSTALLATIONS_URL, match=[INSTALLATIONS_QUERY], **NULL_BODY)
    installations = load_fixture("installations.json")
    mock_api.get(
        LITE_INSTALLATIONS_URL, json=installations, match=[INSTALLATIONS_QUERY]
    )
    assert api.get_installation_by_id("-Nfakeinstallation1") == ApiResponse(
        True, installations["-Nfakeinstallation1"], None
    )


def test_lite_installations_error(
    api: RointeAPI, mock_api: responses.RequestsMock
) -> None:
    """An error on the fallback path should not look like an empty account."""
    mock_api.get(INSTALLATIONS_URL, json={})
    mock_api.get(LITE_INSTALLATIONS_URL, status=503)
    assert api.get_installations() == ApiResponse(
        False, None, "get_installations() returned 503"
    )


@pytest.mark.parametrize("empty", [{"json": {}}, NULL_BODY], ids=["empty", "null"])
def test_both_installation_paths_empty(
    api: RointeAPI, mock_api: responses.RequestsMock, empty: dict[str, Any]
) -> None:
    """Both entry points keep their original errors when neither app has data."""
    mock_api.get(INSTALLATIONS_URL, match=[INSTALLATIONS_QUERY], **empty)
    mock_api.get(LITE_INSTALLATIONS_URL, match=[INSTALLATIONS_QUERY], **empty)
    assert api.get_installations() == ApiResponse(
        False, None, "No Rointe installations found."
    )
    assert api.get_installation_devices("-Nfakeinstallation1") == ApiResponse(
        False, None, "No Rointe installation found."
    )
    assert len(mock_api.calls) == 4


@pytest.mark.parametrize(
    ("response_kwargs", "expected_error"),
    [
        pytest.param(
            {"body": "not json"}, "No Rointe installations found.", id="invalid_json"
        ),
        pytest.param(
            {"json": {"-Nfake": "not an installation"}},
            "No Rointe installations found.",
            id="invalid_entry",
        ),
        pytest.param(
            {"status": 401, "json": {"error": "Permission denied"}},
            "get_installations() returned 401",
            id="http_401",
        ),
        pytest.param(
            {"body": requests.exceptions.ConnectionError("connection refused")},
            "Network error connection refused",
            id="network_error",
        ),
    ],
)
def test_get_installations_failure(
    api: RointeAPI,
    mock_api: responses.RequestsMock,
    response_kwargs: dict[str, Any],
    expected_error: str,
) -> None:
    """Do not retry malformed responses, HTTP errors or network failures on Lite."""
    mock_api.get(INSTALLATIONS_URL, **response_kwargs)

    assert api.get_installations() == ApiResponse(False, None, expected_error)
    assert len(mock_api.calls) == 1


@pytest.mark.parametrize(
    ("installation_id", "expected_devices"),
    [
        pytest.param(
            "-Nfakeinstallation1",
            ["fake-device-1", "fake-device-2", "fake-device-3", "fake-device-4"],
            id="nested_zones",
        ),
        pytest.param("-Nfakeinstallation2", [], id="no_devices"),
    ],
)
def test_get_installation_devices_success(
    api: RointeAPI,
    mock_api: responses.RequestsMock,
    installation_id: str,
    expected_devices: list[str],
) -> None:
    """Devices are collected from all zones and sub zones."""
    mock_api.get(
        INSTALLATIONS_URL,
        json=load_fixture("installations.json"),
        match=[INSTALLATIONS_QUERY],
    )

    assert api.get_installation_devices(installation_id) == ApiResponse(
        True, expected_devices, None
    )


@pytest.mark.parametrize(
    ("installation_id", "response_kwargs", "expected_error"),
    [
        pytest.param(
            "-Nunknown",
            {"json": load_fixture("installations.json")},
            "No Rointe installation found.",
            id="unknown_installation",
        ),
        pytest.param(
            "-Nfakeinstallation1",
            {"status": 500},
            "get_installation_by_id() returned 500",
            id="http_500",
        ),
    ],
)
def test_get_installation_devices_failure(
    api: RointeAPI,
    mock_api: responses.RequestsMock,
    installation_id: str,
    response_kwargs: dict[str, Any],
    expected_error: str,
) -> None:
    """Errors from the installation lookup are passed through."""
    mock_api.get(INSTALLATIONS_URL, **response_kwargs)

    assert api.get_installation_devices(installation_id) == ApiResponse(
        False, None, expected_error
    )


def test_get_installation_devices_without_zones_key(
    api: RointeAPI, mock_api: responses.RequestsMock
) -> None:
    """An installation without zones has no devices."""
    mock_api.get(
        INSTALLATIONS_URL,
        json={"-Nfakeinstallation3": {"location": "Garage", "userid": LOCAL_ID}},
    )

    assert api.get_installation_devices("-Nfakeinstallation3") == ApiResponse(
        True, [], None
    )


# Devices and firmware


def test_get_device_success(
    api: RointeAPI, mock_api: responses.RequestsMock, device_1_data: dict[str, Any]
) -> None:
    """The raw device payload is returned."""
    mock_api.get(DEVICE_URL, json=device_1_data, match=[AUTH_QUERY])

    assert api.get_device(DEVICE_ID) == ApiResponse(True, device_1_data, None)


@pytest.mark.parametrize(
    ("response_kwargs", "expected_error"),
    [
        pytest.param(
            {"status": 401, "json": {"error": "Permission denied"}},
            "get_device() returned 401",
            id="http_401",
        ),
        pytest.param(
            {"body": requests.exceptions.ConnectionError("connection refused")},
            "Network error connection refused",
            id="network_error",
        ),
    ],
)
def test_get_device_failure(
    api: RointeAPI,
    mock_api: responses.RequestsMock,
    response_kwargs: dict[str, Any],
    expected_error: str,
) -> None:
    """HTTP and network errors are reported with their cause."""
    mock_api.get(DEVICE_URL, **response_kwargs)

    assert api.get_device(DEVICE_ID) == ApiResponse(False, None, expected_error)


@pytest.mark.parametrize(
    "response_kwargs",
    [
        pytest.param(NULL_BODY, id="null"),
        pytest.param({"body": "not json"}, id="invalid_json"),
    ],
)
def test_get_device_unknown_device(
    api: RointeAPI, mock_api: responses.RequestsMock, response_kwargs: dict[str, Any]
) -> None:
    """Firebase answers null for unknown ids: that is reported as an error."""
    mock_api.get(DEVICE_URL, **response_kwargs)

    assert api.get_device(DEVICE_ID) == ApiResponse(
        False, None, f"Device {DEVICE_ID} not found."
    )


@pytest.mark.parametrize(
    ("response_kwargs", "expected"),
    [
        pytest.param(
            {"json": load_fixture("global_settings.json")},
            ApiResponse(
                True,
                {
                    product: (
                        {"2_0_1": "2_0_2"}
                        if product is RointeProduct.RADIATOR_V2
                        else None
                    )
                    for product in RointeProduct
                },
                None,
            ),
            id="success",
        ),
        pytest.param(
            {"json": {}},
            ApiResponse(False, None, "Global Settings is empty."),
            id="empty",
        ),
        pytest.param(
            {"status": 401},
            ApiResponse(False, None, "get_latest_firmware() returned 401"),
            id="http_401",
        ),
    ],
)
def test_get_latest_firmware(
    api: RointeAPI,
    mock_api: responses.RequestsMock,
    response_kwargs: dict[str, Any],
    expected: ApiResponse,
) -> None:
    """The global settings are turned into a firmware upgrade map."""
    mock_api.get(GLOBAL_SETTINGS_URL, match=[AUTH_QUERY], **response_kwargs)

    assert api.get_latest_firmware() == expected


# Device control


@pytest.mark.parametrize(
    "new_temp", [pytest.param(22.5, id="float"), pytest.param(19, id="int")]
)
def test_set_device_temp(
    api: RointeAPI,
    mock_api: responses.RequestsMock,
    device_1_data: dict[str, Any],
    new_temp: float,
) -> None:
    """Setting a temperature switches the device on in manual mode."""
    mock_api.patch(DEVICE_DATA_URL, json={}, match=[AUTH_QUERY])

    result = api.set_device_temp(make_device(device_1_data), new_temp)

    assert result == ApiResponse(True, None, None)
    assert sent_bodies(mock_api) == [
        {
            "temp": new_temp,
            "mode": "manual",
            "power": True,
            "last_sync_datetime_app": NOW_MS,
        }
    ]


@pytest.mark.parametrize(
    ("preset", "expected_temp"),
    [
        pytest.param("comfort", 21.0, id="comfort"),
        pytest.param("eco", 10.5, id="eco"),
        pytest.param("ice", 7.0, id="ice"),
    ],
)
def test_set_device_preset(
    api: RointeAPI,
    mock_api: responses.RequestsMock,
    device_1_data: dict[str, Any],
    preset: str,
    expected_temp: float,
) -> None:
    """Presets send the preset temperature and status in manual mode."""
    mock_api.patch(DEVICE_DATA_URL, json={}, match=[AUTH_QUERY])

    result = api.set_device_preset(make_device(device_1_data), preset)

    assert result == ApiResponse(True, None, None)
    assert sent_bodies(mock_api) == [
        {
            "power": True,
            "mode": "manual",
            "temp": expected_temp,
            "status": preset,
            "last_sync_datetime_app": NOW_MS,
        }
    ]


def test_set_device_preset_unknown(
    api: RointeAPI, mock_api: responses.RequestsMock, device_1_data: dict[str, Any]
) -> None:
    """An unknown preset is rejected without contacting the API."""
    mock_api.patch(DEVICE_DATA_URL, json={})
    mock_api.assert_all_requests_are_fired = False

    result = api.set_device_preset(make_device(device_1_data), "boost")

    assert not result.success
    assert len(mock_api.calls) == 0


@pytest.mark.parametrize(
    ("overrides", "preset", "expected_body"),
    [
        pytest.param(
            {"power": True, "status": "none"},
            "comfort",
            {"comfort": 22.5},
            id="comfort_not_running",
        ),
        pytest.param(
            {"power": True, "status": "comfort"},
            "comfort",
            {"comfort": 22.5, "temp": 22.5},
            id="comfort_running",
        ),
        pytest.param(
            {"power": True, "status": "eco"},
            "eco",
            {"eco": 22.5, "temp": 22.5},
            id="eco_running",
        ),
        pytest.param(
            {"power": True, "status": "comfort"},
            "eco",
            {"eco": 22.5},
            id="eco_while_comfort",
        ),
        pytest.param(
            {"power": False, "status": "comfort"},
            "comfort",
            {"comfort": 22.5},
            id="comfort_off",
        ),
    ],
)
def test_set_device_preset_temp(
    api: RointeAPI,
    mock_api: responses.RequestsMock,
    device_1_data: dict[str, Any],
    overrides: dict[str, Any],
    preset: str,
    expected_body: dict[str, Any],
) -> None:
    """The preset temperature is sent, and the target too when the preset runs."""
    device_1_data["data"].update(overrides)
    mock_api.patch(DEVICE_DATA_URL, json={}, match=[AUTH_QUERY])

    result = api.set_device_preset_temp(make_device(device_1_data), preset, 22.5)

    assert result == ApiResponse(True, None, None)
    assert sent_bodies(mock_api) == [
        {**expected_body, "last_sync_datetime_app": NOW_MS}
    ]


def test_set_device_preset_temp_unknown(
    api: RointeAPI, mock_api: responses.RequestsMock, device_1_data: dict[str, Any]
) -> None:
    """Only comfort and eco temperatures can be set."""
    mock_api.patch(DEVICE_DATA_URL, json={})
    mock_api.assert_all_requests_are_fired = False

    result = api.set_device_preset_temp(make_device(device_1_data), "ice", 8)

    assert result == ApiResponse(False, None, "Unknown preset ice")
    assert len(mock_api.calls) == 0


@pytest.mark.parametrize(
    ("setting", "value"),
    [
        pytest.param("block_local", True, id="block_local"),
        pytest.param("block_remote", False, id="block_remote"),
        pytest.param("ice_mode", True, id="ice_mode"),
        pytest.param("windows_open_mode", True, id="windows_open_mode"),
        pytest.param("backlight", 0, id="backlight"),
        pytest.param("backlight_on", 10, id="backlight_on"),
        pytest.param("color", "#ffa600", id="color"),
        pytest.param("buzzer", True, id="buzzer"),
    ],
)
def test_set_device_setting(
    api: RointeAPI,
    mock_api: responses.RequestsMock,
    device_1_data: dict[str, Any],
    setting: str,
    value: bool | float | str,
) -> None:
    """A setting is sent on its own."""
    mock_api.patch(DEVICE_DATA_URL, json={}, match=[AUTH_QUERY])

    result = api.set_device_setting(make_device(device_1_data), setting, value)

    assert result == ApiResponse(True, None, None)
    assert sent_bodies(mock_api) == [
        {setting: value, "last_sync_datetime_app": NOW_MS}
    ]


@pytest.mark.parametrize(
    ("overrides", "call_args", "expected_body"),
    [
        pytest.param(
            {"temp": 25, "eco": 15, "comfort": 22.5},
            {"enabled": True},
            {"user_mode": True, "temp": 23, "eco": 17},
            id="on_moves_values_into_range",
        ),
        pytest.param(
            {"temp": 20, "eco": 18, "comfort": 21},
            {"enabled": True},
            {"user_mode": True},
            id="on_values_already_in_range",
        ),
        pytest.param(
            {"temp": 25, "eco": 10, "comfort": 25},
            {"enabled": True, "max_temp": 19},
            {
                "user_mode": True,
                "um_max_temp": 19,
                "temp": 19,
                "eco": 17,
                "comfort": 19,
            },
            id="new_max",
        ),
        pytest.param(
            {"temp": 25, "eco": 10},
            {"enabled": False, "min_temp": 14},
            {"user_mode": False, "um_min_temp": 14},
            id="off_keeps_values",
        ),
    ],
)
def test_set_device_user_mode(
    api: RointeAPI,
    mock_api: responses.RequestsMock,
    device_1_data: dict[str, Any],
    overrides: dict[str, Any],
    call_args: dict[str, Any],
    expected_body: dict[str, Any],
) -> None:
    """User mode moves the stored temperatures into its range, as the app does."""
    device_1_data["data"].update({"um_min_temp": 17, "um_max_temp": 23, **overrides})
    mock_api.patch(DEVICE_DATA_URL, json={}, match=[AUTH_QUERY])

    result = api.set_device_user_mode(make_device(device_1_data), **call_args)

    assert result == ApiResponse(True, expected_body, None)
    assert sent_bodies(mock_api) == [
        {**expected_body, "last_sync_datetime_app": NOW_MS}
    ]


def test_set_device_setting_unknown(
    api: RointeAPI, mock_api: responses.RequestsMock, device_1_data: dict[str, Any]
) -> None:
    """Settings outside the allowed list are rejected without contacting the API."""
    mock_api.patch(DEVICE_DATA_URL, json={})
    mock_api.assert_all_requests_are_fired = False

    result = api.set_device_setting(make_device(device_1_data), "user_mode", True)

    assert result == ApiResponse(False, None, "Unknown setting user_mode")
    assert len(mock_api.calls) == 0


@pytest.mark.parametrize(
    ("overrides", "hvac_mode", "temp", "expected_bodies"),
    [
        pytest.param(
            {"mode": "manual"},
            "off",
            None,
            [{"power": False, "mode": "manual", "status": "off"}],
            id="off_manual",
        ),
        pytest.param(
            {"mode": "auto"},
            "off",
            None,
            [{"power": False, "mode": "auto", "status": "off"}],
            id="off_auto",
        ),
        pytest.param(
            {"mode": "manual", "ice_mode": True},
            "off",
            None,
            [{"power": False, "mode": "manual", "status": "off"}],
            id="off_manual_ice_mode",
        ),
        pytest.param(
            {},
            "heat",
            None,
            [{"temp": 21.0}, {"mode": "manual", "power": True, "status": "none"}],
            id="heat_comfort_temp",
        ),
        pytest.param(
            {},
            "heat",
            23.5,
            [{"temp": 23.5}, {"mode": "manual", "power": True, "status": "none"}],
            id="heat_with_temp",
        ),
        pytest.param(
            {"schedule": ["C" * 24] * 7},
            "auto",
            None,
            [{"temp": 21.0}, {"mode": "auto", "power": True}],
            id="auto_schedule_comfort",
        ),
        pytest.param(
            {"schedule": ["E" * 24] * 7},
            "auto",
            None,
            [{"temp": 10.5}, {"mode": "auto", "power": True}],
            id="auto_schedule_eco",
        ),
        pytest.param(
            {"schedule": ["O" * 24] * 7, "ice_mode": True},
            "auto",
            None,
            [{"temp": 7.0}, {"mode": "auto", "power": True}],
            id="auto_schedule_off_ice_mode",
        ),
        pytest.param(
            {"schedule": ["O" * 24] * 7, "ice_mode": False},
            "auto",
            None,
            [{"temp": 20}, {"mode": "auto", "power": True}],
            id="auto_schedule_off_default_20",
        ),
    ],
)
def test_set_device_mode(
    api: RointeAPI,
    mock_api: responses.RequestsMock,
    device_1_data: dict[str, Any],
    overrides: dict[str, Any],
    hvac_mode: str,
    temp: float | None,
    expected_bodies: list[dict[str, Any]],
) -> None:
    """Each HVAC mode sends exactly the expected PATCH bodies to the data node."""
    mock_api.patch(DEVICE_DATA_URL, json={}, match=[AUTH_QUERY])

    result = api.set_device_mode(make_device(device_1_data, **overrides), hvac_mode, temp)

    assert result == ApiResponse(True, None, None)
    assert sent_bodies(mock_api) == [
        body | {"last_sync_datetime_app": NOW_MS} for body in expected_bodies
    ]


def test_set_device_mode_auto_uses_schedule_slot_for_now(
    api: RointeAPI, mock_api: responses.RequestsMock, device_1_data: dict[str, Any]
) -> None:
    """The schedule slot is picked by weekday and hour (Wednesday 10h here)."""
    schedule = ["O" * 24] * 7
    schedule[NOW.weekday()] = "O" * NOW.hour + "E" + "O" * (23 - NOW.hour)
    mock_api.patch(DEVICE_DATA_URL, json={})

    api.set_device_mode(make_device(device_1_data, schedule=schedule), "auto")

    assert sent_bodies(mock_api)[0]["temp"] == 10.5


def test_set_device_mode_invalid(
    api: RointeAPI, mock_api: responses.RequestsMock, device_1_data: dict[str, Any]
) -> None:
    """An unknown HVAC mode is rejected without a request."""
    result = api.set_device_mode(make_device(device_1_data), "cool")

    assert result == ApiResponse(False, None, "Invalid HVAC Mode cool.")
    assert len(mock_api.calls) == 0


@pytest.mark.parametrize(
    ("call", "status"),
    [
        pytest.param(lambda a, d: a.set_device_temp(d, 22), 401, id="temp"),
        pytest.param(lambda a, d: a.set_device_preset(d, "eco"), 403, id="preset"),
        pytest.param(
            lambda a, d: a.set_device_preset_temp(d, "comfort", 22),
            401,
            id="preset_temp",
        ),
        pytest.param(
            lambda a, d: a.set_device_setting(d, "block_local", True),
            401,
            id="setting",
        ),
        pytest.param(
            lambda a, d: a.set_device_user_mode(d, True), 401, id="user_mode"
        ),
        pytest.param(lambda a, d: a.set_device_mode(d, "off"), 401, id="mode_off"),
        pytest.param(lambda a, d: a.set_device_mode(d, "heat"), 500, id="mode_heat"),
        pytest.param(lambda a, d: a.set_device_mode(d, "auto"), 401, id="mode_auto"),
    ],
)
def test_set_device_patch_failure(
    api: RointeAPI,
    mock_api: responses.RequestsMock,
    device_1_data: dict[str, Any],
    call: Callable[[RointeAPI, RointeDevice], ApiResponse],
    status: int,
) -> None:
    """A failing PATCH returns its status code and stops any follow-up PATCH."""
    mock_api.patch(DEVICE_DATA_URL, status=status, json={"error": "denied"})

    result = call(api, make_device(device_1_data))

    assert result == ApiResponse(False, None, f"PATCH request returned {status}")
    assert len(mock_api.calls) == 1


def test_set_device_patch_network_error(
    api: RointeAPI, mock_api: responses.RequestsMock, device_1_data: dict[str, Any]
) -> None:
    """Network errors on PATCH are reported as communication errors."""
    mock_api.patch(
        DEVICE_DATA_URL, body=requests.exceptions.ConnectionError("connection reset")
    )

    result = api.set_device_temp(make_device(device_1_data), 22)

    assert result == ApiResponse(False, None, "Communications error connection reset")


@pytest.mark.parametrize(
    "call",
    [
        pytest.param(lambda a, d: a.set_device_temp(d, 22), id="temp"),
        pytest.param(lambda a, d: a.set_device_preset(d, "eco"), id="preset"),
        pytest.param(lambda a, d: a.set_device_mode(d, "off"), id="mode"),
    ],
)
def test_set_device_invalid_auth(
    api: RointeAPI,
    mock_api: responses.RequestsMock,
    device_1_data: dict[str, Any],
    call: Callable[[RointeAPI, RointeDevice], ApiResponse],
) -> None:
    """Without a usable token nothing is written to the device."""
    api.auth_token_expire_date = NOW - timedelta(seconds=1)
    mock_api.post(AUTH_REFRESH_ENDPOINT, status=400)

    result = call(api, make_device(device_1_data))

    assert result == ApiResponse(False, None, "Invalid authentication.")
    assert [c.request.method for c in mock_api.calls] == ["POST"]


# Energy statistics


def test_get_latest_energy_stats_current_hour(
    api: RointeAPI, mock_api: responses.RequestsMock
) -> None:
    """The current hour's record is returned when present."""
    hour = NOW.replace(minute=0, second=0, microsecond=0)
    mock_api.get(
        energy_url(hour), json=load_fixture("energy_hour.json"), match=[AUTH_QUERY]
    )

    result = api.get_latest_energy_stats(DEVICE_ID)

    assert result.success
    assert result.error_message is None
    data: EnergyConsumptionData = result.data
    assert data.start == hour
    assert data.end == hour + timedelta(hours=1)
    assert data.kwh == 0.6229
    assert data.effective_power == 675.5617
    assert data.created == NOW


@pytest.mark.parametrize(
    "missing_body",
    [
        pytest.param(NULL_BODY, id="null"),
        pytest.param({"json": {}}, id="empty_object"),
    ],
)
def test_get_latest_energy_stats_falls_back_to_earlier_hours(
    api: RointeAPI,
    mock_api: responses.RequestsMock,
    missing_body: dict[str, Any],
) -> None:
    """Missing hours are skipped until a record is found."""
    hour = NOW.replace(minute=0, second=0, microsecond=0)
    mock_api.get(energy_url(hour), **missing_body)
    mock_api.get(energy_url(hour - timedelta(hours=1)), **missing_body)
    mock_api.get(
        energy_url(hour - timedelta(hours=2)), json=load_fixture("energy_hour.json")
    )

    result = api.get_latest_energy_stats(DEVICE_ID)

    assert result.success
    assert result.data.start == hour - timedelta(hours=2)
    assert [str(c.request.url).split("?")[0] for c in mock_api.calls] == [
        energy_url(hour - timedelta(hours=offset)) for offset in range(3)
    ]


def test_get_latest_energy_stats_crosses_midnight(
    api: RointeAPI, mock_api: responses.RequestsMock
) -> None:
    """Falling back from 00h looks at 23h of the previous day."""
    now = datetime(2026, 3, 1, 0, 5)
    api.auth_token_expire_date = now + timedelta(hours=1)
    mock_api.get(f"{ENERGY_BASE_URL}2026/03/01/energy/000000.json", **NULL_BODY)
    mock_api.get(
        f"{ENERGY_BASE_URL}2026/02/28/energy/230000.json",
        json=load_fixture("energy_hour.json"),
    )

    with patch("rointesdk.rointe_api.datetime", frozen_datetime(now)):
        result = api.get_latest_energy_stats(DEVICE_ID)

    assert result.data.start == datetime(2026, 2, 28, 23)


def test_get_latest_energy_stats_max_tries(
    api: RointeAPI, mock_api: responses.RequestsMock
) -> None:
    """The lookup gives up after ENERGY_STATS_MAX_TRIES empty hours."""
    hour = NOW.replace(minute=0, second=0, microsecond=0)
    for offset in range(ENERGY_STATS_MAX_TRIES):
        mock_api.get(energy_url(hour - timedelta(hours=offset)), **NULL_BODY)

    result = api.get_latest_energy_stats(DEVICE_ID)

    assert result == ApiResponse(False, None, "Max tries exceeded.")
    assert len(mock_api.calls) == ENERGY_STATS_MAX_TRIES


@pytest.mark.parametrize(
    ("response_kwargs", "expected_error"),
    [
        pytest.param(
            {"status": 401},
            "_retrieve_hour_energy_stats() returned 401",
            id="http_401",
        ),
        pytest.param(
            {"body": requests.exceptions.ConnectionError("connection refused")},
            "Network error connection refused",
            id="network_error",
        ),
    ],
)
def test_get_latest_energy_stats_error_stops_lookup(
    api: RointeAPI,
    mock_api: responses.RequestsMock,
    response_kwargs: dict[str, Any],
    expected_error: str,
) -> None:
    """HTTP and network errors end the lookup without trying earlier hours."""
    hour = NOW.replace(minute=0, second=0, microsecond=0)
    mock_api.get(energy_url(hour), **response_kwargs)

    result = api.get_latest_energy_stats(DEVICE_ID)

    assert result == ApiResponse(False, None, expected_error)
    assert len(mock_api.calls) == 1


# Timeouts


@pytest.mark.parametrize(
    ("call", "method", "url", "expected_timeout"),
    [
        pytest.param(
            lambda a, d: RointeAPI(USERNAME, PASSWORD).initialize_authentication(),
            responses.POST,
            LOGIN_URL,
            AUTH_TIMEOUT_SECONDS,
            id="login",
        ),
        pytest.param(
            lambda a, d: a.get_local_id(),
            responses.POST,
            ACCT_INFO_URL,
            AUTH_TIMEOUT_SECONDS,
            id="get_local_id",
        ),
        pytest.param(
            lambda a, d: a.get_installations(),
            responses.GET,
            INSTALLATIONS_URL,
            REQUEST_TIMEOUT_SECONDS,
            id="get_installations",
        ),
        pytest.param(
            lambda a, d: a.get_installation_by_id("-Nfakeinstallation1"),
            responses.GET,
            INSTALLATIONS_URL,
            REQUEST_TIMEOUT_SECONDS,
            id="get_installation_by_id",
        ),
        pytest.param(
            lambda a, d: a.get_latest_firmware(),
            responses.GET,
            GLOBAL_SETTINGS_URL,
            REQUEST_TIMEOUT_SECONDS,
            id="get_latest_firmware",
        ),
        pytest.param(
            lambda a, d: a.get_device(DEVICE_ID),
            responses.GET,
            DEVICE_URL,
            REQUEST_TIMEOUT_SECONDS,
            id="get_device",
        ),
        pytest.param(
            lambda a, d: a.get_latest_energy_stats(DEVICE_ID),
            responses.GET,
            energy_url(NOW.replace(minute=0, second=0, microsecond=0)),
            REQUEST_TIMEOUT_SECONDS,
            id="get_latest_energy_stats",
        ),
        pytest.param(
            lambda a, d: a.set_device_temp(d, 22),
            responses.PATCH,
            DEVICE_DATA_URL,
            REQUEST_TIMEOUT_SECONDS,
            id="set_device_temp",
        ),
        pytest.param(
            lambda a, d: a.set_device_preset(d, "eco"),
            responses.PATCH,
            DEVICE_DATA_URL,
            REQUEST_TIMEOUT_SECONDS,
            id="set_device_preset",
        ),
        pytest.param(
            lambda a, d: a.set_device_mode(d, "heat"),
            responses.PATCH,
            DEVICE_DATA_URL,
            REQUEST_TIMEOUT_SECONDS,
            id="set_device_mode",
        ),
    ],
)
def test_requests_pass_timeout(
    api: RointeAPI,
    mock_api: responses.RequestsMock,
    device_1_data: dict[str, Any],
    call: Callable[[RointeAPI, RointeDevice], ApiResponse],
    method: str,
    url: str,
    expected_timeout: int,
) -> None:
    """Every request is sent with a timeout."""
    mock_api.add(method, url, status=500)

    call(api, make_device(device_1_data))

    timeouts = [c.request.req_kwargs["timeout"] for c in mock_api.calls]  # type: ignore[attr-defined]
    assert timeouts == [expected_timeout]


def test_token_refresh_passes_timeout(
    api: RointeAPI, mock_api: responses.RequestsMock
) -> None:
    """The token refresh request is sent with a timeout."""
    api.auth_token_expire_date = NOW - timedelta(seconds=1)
    mock_api.post(AUTH_REFRESH_ENDPOINT, status=500)

    api.get_device(DEVICE_ID)

    timeout = mock_api.calls[0].request.req_kwargs["timeout"]  # type: ignore[attr-defined]
    assert timeout == AUTH_TIMEOUT_SECONDS


def test_get_installations_without_location(
    api: RointeAPI, mock_api: responses.RequestsMock
) -> None:
    """An installation without a location is named by its id."""
    mock_api.get(INSTALLATIONS_URL, json={"-Nfake": {"userid": LOCAL_ID}})

    assert api.get_installations() == ApiResponse(True, {"-Nfake": "-Nfake"}, None)


@pytest.mark.parametrize(
    "record",
    [
        pytest.param({"kw_h": 0.5}, id="missing_effective_power"),
        pytest.param({"kw_h": "n/a", "effective_power": 1}, id="not_a_number"),
    ],
)
def test_get_latest_energy_stats_invalid_record(
    api: RointeAPI, mock_api: responses.RequestsMock, record: dict[str, Any]
) -> None:
    """A malformed hourly record is reported as an error."""
    hour = NOW.replace(minute=0, second=0, microsecond=0)
    mock_api.get(energy_url(hour), json=record)

    assert api.get_latest_energy_stats(DEVICE_ID) == ApiResponse(
        False, None, "Energy stats returned invalid data"
    )


def test_token_refresh_missing_keys(
    api: RointeAPI, mock_api: responses.RequestsMock
) -> None:
    """A refresh response without all token fields counts as a failed refresh."""
    api.auth_token_expire_date = NOW - timedelta(seconds=1)
    mock_api.post(AUTH_REFRESH_ENDPOINT, json={"id_token": "fake-new-token"})

    assert api.get_device(DEVICE_ID) == ApiResponse(
        False, None, "Invalid authentication."
    )


def test_set_device_mode_auto_uses_api_time_zone(
    mock_api: responses.RequestsMock, device_1_data: dict[str, Any]
) -> None:
    """The API's time zone is used to pick the schedule slot."""
    madrid = ZoneInfo("Europe/Madrid")
    client = RointeAPI(USERNAME, PASSWORD, time_zone=madrid)
    client.auth_token = AUTH_TOKEN
    client.refresh_token = REFRESH_TOKEN
    client.auth_token_expire_date = NOW + timedelta(hours=1)
    mock_api.patch(DEVICE_DATA_URL, json={})
    device = make_device(device_1_data)

    with patch.object(
        RointeDevice, "get_current_schedule_mode", return_value=ScheduleMode.ECO
    ) as schedule_mode:
        client.set_device_mode(device, "auto")

    schedule_mode.assert_called_once_with(madrid)
    assert sent_bodies(mock_api)[0]["temp"] == device.eco_temp


def test_get_latest_energy_stats_uses_api_time_zone(
    mock_api: responses.RequestsMock,
) -> None:
    """The hourly energy record is looked up in the API's time zone."""
    madrid = ZoneInfo("Europe/Madrid")
    client = RointeAPI(USERNAME, PASSWORD, time_zone=madrid)
    client.auth_token = AUTH_TOKEN
    client.refresh_token = REFRESH_TOKEN
    client.auth_token_expire_date = NOW + timedelta(hours=1)
    asked: list[Any] = []
    local_now = datetime(2026, 1, 21, 11, 30, tzinfo=madrid)

    class RecordingDatetime(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:  # type: ignore[override]
            asked.append(tz)
            return local_now if tz else local_now.replace(tzinfo=None)

    mock_api.get(
        f"{ENERGY_BASE_URL}2026/01/21/energy/110000.json",
        json=load_fixture("energy_hour.json"),
    )

    with patch("rointesdk.rointe_api.datetime", RecordingDatetime):
        result = client.get_latest_energy_stats(DEVICE_ID)

    assert result.success
    assert madrid in asked
