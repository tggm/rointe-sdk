"""Tests for the Rointe Connect and Rointe Lite client."""

import asyncio
import traceback
from collections.abc import Awaitable, Callable, Iterator
from datetime import datetime, timedelta
from typing import Any
from unittest.mock import patch
from zoneinfo import ZoneInfo

import aiohttp
import pytest

from rointesdk import (
    RointeAccountNotFoundError,
    RointeAuthError,
    RointeClient,
    RointeConnectionError,
    RointeError,
    RointePlatform,
    RointeResponseError,
    create_client,
)
from rointesdk.connect import ConnectClient
from rointesdk.device import RointeDevice
from rointesdk.firebase import REQUEST_TIMEOUT
from rointesdk.model import RointeProduct, ScheduleMode
from rointesdk.nexa import NexaClient
from rointesdk.settings import (
    AUTH_REFRESH_URL,
    CONNECT_AUTH_URL,
    CONNECT_DATABASE_URL,
    CONNECT_FIREBASE_KEY,
    ENERGY_STATS_MAX_TRIES,
)

from .conftest import NOW, NOW_MS, FakeSession, load_fixture, make_device

USERNAME = "user@example.invalid"
PASSWORD = "fake-password"
AUTH_TOKEN = "fake-id-token"
NEW_TOKEN = "fake-new-id-token"
REFRESH_TOKEN = "fake-refresh-token"
LOCAL_ID = "fake-local-id"
DEVICE_ID = "fake-device-1"
INSTALLATION_ID = "-Nfakeinstallation1"

INSTALLATIONS_URL = f"{CONNECT_DATABASE_URL}/installations2.json"
LITE_INSTALLATIONS_URL = f"{CONNECT_DATABASE_URL}/installations3.json"
GLOBAL_SETTINGS_URL = f"{CONNECT_DATABASE_URL}/global_settings.json"
DEVICE_URL = f"{CONNECT_DATABASE_URL}/devices/{DEVICE_ID}.json"
DEVICE_DATA_URL = f"{CONNECT_DATABASE_URL}/devices/{DEVICE_ID}/data.json"

HOUR = NOW.replace(minute=0, second=0, microsecond=0)

Command = Callable[[RointeClient, RointeDevice], Awaitable[Any]]


def energy_url(hour: datetime) -> str:
    """Build the hourly energy statistics URL."""
    return (
        f"{CONNECT_DATABASE_URL}/history_statistics/{DEVICE_ID}/daily/"
        f"{hour:%Y/%m/%d}/energy/{hour:%H}0000.json"
    )


def frozen_datetime(now: datetime, asked: list[Any] | None = None) -> type[datetime]:
    """Return a datetime subclass whose now() is fixed."""

    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:  # type: ignore[override]
            if asked is not None:
                asked.append(tz)
            return now.replace(tzinfo=tz)

    return FrozenDatetime


@pytest.fixture(autouse=True)
def freeze_now(frozen_time: None) -> Iterator[None]:
    """Freeze the clock of the energy lookup too."""
    with patch("rointesdk.connect.datetime", frozen_datetime(NOW)):
        yield


def make_client(session: FakeSession, **kwargs: Any) -> ConnectClient:
    """Return a client that has not logged in."""
    return ConnectClient(session, USERNAME, PASSWORD, **kwargs)  # type: ignore[arg-type]


@pytest.fixture
async def client(session: FakeSession) -> ConnectClient:
    """Return a logged in client, with the login left out of the calls."""
    session.add("POST", CONNECT_AUTH_URL, load_fixture("auth_login_success.json"))
    connect = make_client(session)
    await connect.login()
    session.calls.clear()
    return connect


def expire_token(client: ConnectClient) -> None:
    """Make the client's token look expired."""
    client._auth._expires_at = 0


def sent_bodies(session: FakeSession) -> list[dict[str, Any]]:
    """Return the bodies of the commands sent, all to the device's data."""
    for call in session.calls:
        assert (call.method, call.url) == ("PATCH", DEVICE_DATA_URL)
        assert call.options["params"] == {"auth": AUTH_TOKEN}
    return [call.options["json"] for call in session.calls]


def with_time(*bodies: dict[str, Any]) -> list[dict[str, Any]]:
    """Add the time of the command to each body."""
    return [{**body, "last_sync_datetime_app": NOW_MS} for body in bodies]


# Factory


@pytest.mark.parametrize(
    ("platform", "expected"),
    [
        (RointePlatform.CONNECT, ConnectClient),
        ("connect", ConnectClient),
        ("nexa", NexaClient),
    ],
)
async def test_create_client(
    session: FakeSession, platform: RointePlatform | str, expected: type[RointeClient]
) -> None:
    """The platform can be the enum or its stored value."""
    client = create_client(platform, session, USERNAME, PASSWORD)  # type: ignore[arg-type]
    assert type(client) is expected
    assert client.platform == platform


async def test_create_client_unknown_platform(session: FakeSession) -> None:
    """An unknown platform is an error, not a default."""
    with pytest.raises(ValueError):
        create_client("other", session, USERNAME, PASSWORD)  # type: ignore[arg-type]


# Authentication


async def test_login(session: FakeSession) -> None:
    """The login sends the credentials to Firebase."""
    session.add("POST", CONNECT_AUTH_URL, load_fixture("auth_login_success.json"))

    await make_client(session).login()

    assert [call.options for call in session.calls] == [
        {
            "timeout": REQUEST_TIMEOUT,
            "params": {"key": CONNECT_FIREBASE_KEY},
            "json": {
                "email": USERNAME,
                "password": PASSWORD,
                "returnSecureToken": True,
            },
        }
    ]


@pytest.mark.parametrize(
    ("answer", "error", "message"),
    [
        pytest.param(
            {
                "status": 400,
                "json_body": load_fixture("auth_login_invalid_password.json"),
            },
            RointeAuthError,
            "Authentication returned 400 (INVALID_PASSWORD)",
            id="invalid_password",
        ),
        pytest.param(
            {
                "status": 400,
                "json_body": {"error": {"message": "INVALID_LOGIN_CREDENTIALS : x"}},
            },
            RointeAuthError,
            "Authentication returned 400 (INVALID_LOGIN_CREDENTIALS : x)",
            id="reason_with_details",
        ),
        pytest.param(
            {"status": 400, "json_body": {"error": {"message": "EMAIL_NOT_FOUND"}}},
            RointeAccountNotFoundError,
            "Authentication returned 400 (EMAIL_NOT_FOUND)",
            id="unknown_email",
        ),
        pytest.param(
            {
                "status": 400,
                "json_body": {
                    "error": {"message": "TOO_MANY_ATTEMPTS_TRY_LATER : wait"}
                },
            },
            RointeResponseError,
            "Authentication returned 400 (TOO_MANY_ATTEMPTS_TRY_LATER : wait)",
            id="too_many_attempts",
        ),
        pytest.param(
            {"status": 400, "text": "not json"},
            RointeResponseError,
            "Authentication returned 400 (Bad Request)",
            id="bad_request_without_reason",
        ),
        pytest.param(
            {"status": 503, "text": "Service Unavailable"},
            RointeResponseError,
            "Authentication returned 503",
            id="server_error",
        ),
        pytest.param(
            {"json_body": {"idToken": AUTH_TOKEN}},
            RointeResponseError,
            "Authentication returned invalid data",
            id="missing_tokens",
        ),
        pytest.param(
            {"json_body": None},
            RointeResponseError,
            "Authentication returned invalid data",
            id="null",
        ),
        pytest.param(
            {"error": aiohttp.ClientConnectionError("refused")},
            RointeConnectionError,
            "Network error ClientConnectionError",
            id="network_error",
        ),
        pytest.param(
            {"error": TimeoutError()},
            RointeConnectionError,
            "Network error TimeoutError",
            id="timeout",
        ),
    ],
)
async def test_login_failure(
    session: FakeSession,
    answer: dict[str, Any],
    error: type[RointeError],
    message: str,
) -> None:
    """Only rejected credentials are authentication errors."""
    session.add("POST", CONNECT_AUTH_URL, **answer)

    with pytest.raises(RointeError) as raised:
        await make_client(session).login()

    assert type(raised.value) is error
    assert str(raised.value) == message


async def test_first_request_logs_in(
    session: FakeSession, device_1_data: dict[str, Any]
) -> None:
    """A client that never logged in does so when needed."""
    session.add("POST", CONNECT_AUTH_URL, load_fixture("auth_login_success.json"))
    session.add("GET", DEVICE_URL, device_1_data)

    assert await make_client(session).get_device(DEVICE_ID) == device_1_data
    assert session.urls() == [CONNECT_AUTH_URL, DEVICE_URL]


async def test_valid_token_is_not_refreshed(
    client: ConnectClient, session: FakeSession, device_1_data: dict[str, Any]
) -> None:
    """A valid token is reused, and every request has a timeout."""
    session.add("GET", DEVICE_URL, device_1_data)

    assert await client.get_device(DEVICE_ID) == device_1_data
    assert await client.get_device(DEVICE_ID) == device_1_data

    assert session.urls() == [DEVICE_URL, DEVICE_URL]
    assert session.calls[0].options == {
        "timeout": REQUEST_TIMEOUT,
        "params": {"auth": AUTH_TOKEN},
    }


async def test_concurrent_requests_refresh_once(
    client: ConnectClient, session: FakeSession, device_1_data: dict[str, Any]
) -> None:
    """An expired token is refreshed once, then used by all requests."""
    expire_token(client)
    session.add("POST", AUTH_REFRESH_URL, load_fixture("auth_refresh_success.json"))
    session.add("GET", DEVICE_URL, device_1_data)

    # Without the lock, all of them would get here before the first answer.
    original = session.request

    def slow_request(method: str, url: str, **options: Any) -> Any:
        response = original(method, url, **options)
        read = response.read

        async def slow_read() -> bytes:
            await asyncio.sleep(0)
            return await read()

        response.read = slow_read  # type: ignore[method-assign]
        return response

    with patch.object(session, "request", slow_request):
        await asyncio.gather(*(client.get_device(DEVICE_ID) for _ in range(4)))

    assert session.urls() == [AUTH_REFRESH_URL] + [DEVICE_URL] * 4
    assert session.calls[0].options["data"] == {
        "grant_type": "refresh_token",
        "refresh_token": REFRESH_TOKEN,
    }
    assert {call.options["params"]["auth"] for call in session.calls[1:]} == {NEW_TOKEN}


async def test_rejected_refresh_logs_in_again(
    client: ConnectClient, session: FakeSession, device_1_data: dict[str, Any]
) -> None:
    """The credentials are used again when the refresh token is not valid."""
    expire_token(client)
    session.add(
        "POST", AUTH_REFRESH_URL, {"error": {"message": "TOKEN_EXPIRED"}}, status=400
    )
    session.add("GET", DEVICE_URL, device_1_data)

    assert await client.get_device(DEVICE_ID) == device_1_data
    assert session.urls() == [AUTH_REFRESH_URL, CONNECT_AUTH_URL, DEVICE_URL]


async def test_password_changed(client: ConnectClient, session: FakeSession) -> None:
    """A login rejected after the refresh asks for new credentials."""
    expire_token(client)
    session.add("POST", AUTH_REFRESH_URL, status=400)
    session.answers["POST", CONNECT_AUTH_URL] = []
    session.add(
        "POST",
        CONNECT_AUTH_URL,
        load_fixture("auth_login_invalid_password.json"),
        status=400,
    )

    with pytest.raises(RointeAuthError):
        await client.get_device(DEVICE_ID)


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        pytest.param({"status": 503}, RointeResponseError, id="server_error"),
        pytest.param(
            {"json_body": {"id_token": "x"}}, RointeResponseError, id="missing_keys"
        ),
        pytest.param({"error": TimeoutError()}, RointeConnectionError, id="timeout"),
    ],
)
async def test_refresh_failure(
    client: ConnectClient,
    session: FakeSession,
    answer: dict[str, Any],
    error: type[RointeError],
) -> None:
    """A temporary failure of the refresh does not use the credentials."""
    expire_token(client)
    session.add("POST", AUTH_REFRESH_URL, **answer)

    with pytest.raises(error):
        await client.get_device(DEVICE_ID)
    assert session.urls() == [AUTH_REFRESH_URL]


async def test_errors_hold_no_secrets(
    client: ConnectClient, session: FakeSession
) -> None:
    """The token and device ID stay out of the error's text."""
    session.add(
        "GET",
        DEVICE_URL,
        error=aiohttp.ClientConnectionError(f"{DEVICE_URL}?auth={AUTH_TOKEN}"),
    )
    session.add("GET", DEVICE_URL, {"error": "Permission denied"}, status=401)

    for expected in ("Network error ClientConnectionError", "GET devices returned 401"):
        with pytest.raises(RointeError) as raised:
            await client.get_device(DEVICE_ID)
        assert str(raised.value) == expected
        assert AUTH_TOKEN not in "".join(traceback.format_exception(raised.value))


async def test_expired_token_is_renewed_once(
    client: ConnectClient, session: FakeSession, device_1_data: dict[str, Any]
) -> None:
    """A token refused before its time is renewed, but not over and over."""
    expired = {"error": "Auth token is expired"}
    session.add("GET", DEVICE_URL, expired, status=401)
    session.add("GET", DEVICE_URL, device_1_data)
    session.add("GET", DEVICE_URL, expired, status=401)
    session.add("POST", AUTH_REFRESH_URL, load_fixture("auth_refresh_success.json"))

    assert await client.get_device(DEVICE_ID) == device_1_data
    assert session.urls() == [DEVICE_URL, AUTH_REFRESH_URL, DEVICE_URL]

    session.calls.clear()
    with pytest.raises(RointeResponseError):
        await client.get_device(DEVICE_ID)
    assert session.urls() == [DEVICE_URL, AUTH_REFRESH_URL, DEVICE_URL]


async def test_denied_device_does_not_renew_token(
    client: ConnectClient, session: FakeSession
) -> None:
    """A device the account can't read must not cause logins on every update."""
    session.add("GET", DEVICE_URL, {"error": "Permission denied"}, status=401)

    with pytest.raises(RointeResponseError):
        await client.get_device(DEVICE_ID)
    assert session.urls() == [DEVICE_URL]


# Installations


async def test_get_installations(client: ConnectClient, session: FakeSession) -> None:
    """Installations are returned as an ID to location map."""
    session.add("GET", INSTALLATIONS_URL, load_fixture("installations.json"))

    assert await client.get_installations() == {
        INSTALLATION_ID: "Home",
        "-Nfakeinstallation2": "Beach house",
    }
    assert [call.options["params"] for call in session.calls] == [
        {"auth": AUTH_TOKEN, "orderBy": '"userid"', "equalTo": f'"{LOCAL_ID}"'}
    ]


async def test_get_installations_without_location(
    client: ConnectClient, session: FakeSession
) -> None:
    """An installation without a location is named by its ID."""
    session.add("GET", INSTALLATIONS_URL, {"-Nfake": {"userid": LOCAL_ID}})

    assert await client.get_installations() == {"-Nfake": "-Nfake"}


@pytest.mark.parametrize("empty", [{}, None], ids=["empty", "null"])
async def test_lite_installations(
    client: ConnectClient, session: FakeSession, empty: Any
) -> None:
    """A Lite lookup reuses the discovered path and reads fresh zone data."""
    session.add("GET", INSTALLATIONS_URL, empty)
    session.add("GET", LITE_INSTALLATIONS_URL, {INSTALLATION_ID: {"location": "Home"}})
    session.add("GET", LITE_INSTALLATIONS_URL, load_fixture("installations.json"))

    assert await client.get_installations() == {INSTALLATION_ID: "Home"}
    assert await client.get_installation_devices(INSTALLATION_ID) == [
        DEVICE_ID,
        "fake-device-2",
        "fake-device-3",
        "fake-device-4",
    ]
    assert session.urls() == [
        INSTALLATIONS_URL,
        LITE_INSTALLATIONS_URL,
        LITE_INSTALLATIONS_URL,
    ]


async def test_lite_installation_by_id_without_listing(
    client: ConnectClient, session: FakeSession
) -> None:
    """A Lite installation can be restored by ID after a restart."""
    session.add("GET", INSTALLATIONS_URL)
    session.add("GET", LITE_INSTALLATIONS_URL, load_fixture("installations.json"))

    assert DEVICE_ID in await client.get_installation_devices(INSTALLATION_ID)


async def test_lite_installations_error(
    client: ConnectClient, session: FakeSession
) -> None:
    """An error on the fallback path does not look like an empty account."""
    session.add("GET", INSTALLATIONS_URL, {})
    session.add("GET", LITE_INSTALLATIONS_URL, status=503)

    with pytest.raises(RointeResponseError, match="GET installations3 returned 503"):
        await client.get_installations()


async def test_no_installations(client: ConnectClient, session: FakeSession) -> None:
    """An account without installations in either app is not an error."""
    session.add("GET", INSTALLATIONS_URL)
    session.add("GET", LITE_INSTALLATIONS_URL)

    assert await client.get_installations() == {}
    with pytest.raises(RointeResponseError, match="Installation not found"):
        await client.get_installation_devices(INSTALLATION_ID)


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        pytest.param({"text": "not json"}, RointeResponseError, id="invalid_json"),
        pytest.param({"json_body": ["x"]}, RointeResponseError, id="not_a_dict"),
        pytest.param({"status": 401, "json_body": {"error": "Permission denied"}}, RointeResponseError, id="http_401"),
        pytest.param({"error": TimeoutError()}, RointeConnectionError, id="timeout"),
    ],
)
async def test_get_installations_failure(
    client: ConnectClient,
    session: FakeSession,
    answer: dict[str, Any],
    error: type[RointeError],
) -> None:
    """Lite is not tried after malformed answers, HTTP errors or network failures."""
    session.add("GET", INSTALLATIONS_URL, **answer)

    with pytest.raises(error):
        await client.get_installations()
    assert session.urls() == [INSTALLATIONS_URL]


async def test_get_installations_ignores_invalid_entries(
    client: ConnectClient, session: FakeSession
) -> None:
    """An entry that is not an installation is left out, without trying Lite."""
    session.add("GET", INSTALLATIONS_URL, {"-Nfake": "not an installation"})

    assert await client.get_installations() == {}
    assert session.urls() == [INSTALLATIONS_URL]


@pytest.mark.parametrize(
    "installation", [{"zones": {}}, {"location": "Garage"}], ids=["empty", "missing"]
)
async def test_installation_without_zones(
    client: ConnectClient, session: FakeSession, installation: dict[str, Any]
) -> None:
    """An installation without zones has no devices."""
    session.add("GET", INSTALLATIONS_URL, {INSTALLATION_ID: installation})

    assert await client.get_installation_devices(INSTALLATION_ID) == []


# Devices and firmware


async def test_get_device_unknown(client: ConnectClient, session: FakeSession) -> None:
    """Firebase answers null for an unknown device."""
    session.add("GET", DEVICE_URL)

    with pytest.raises(RointeResponseError, match="not found"):
        await client.get_device(DEVICE_ID)


async def test_normalize_device(
    client: ConnectClient, device_1_data: dict[str, Any]
) -> None:
    """RointeDevice reads the format of Connect as it is."""
    assert client.normalize_device(DEVICE_ID, device_1_data) == device_1_data


async def test_get_latest_firmware(
    client: ConnectClient, session: FakeSession
) -> None:
    """The global settings are turned into a firmware upgrade map."""
    session.add("GET", GLOBAL_SETTINGS_URL, load_fixture("global_settings.json"))
    session.add("GET", GLOBAL_SETTINGS_URL, {})
    session.add(
        "GET", GLOBAL_SETTINGS_URL, {"error": "Permission denied"}, status=401
    )

    firmware = await client.get_latest_firmware()
    assert firmware[RointeProduct.RADIATOR_V2] == {"2_0_1": "2_0_2"}
    assert firmware[RointeProduct.TOWEL_RAIL_V2] is None
    for _ in range(2):
        with pytest.raises(RointeResponseError):
            await client.get_latest_firmware()


# Commands


@pytest.mark.parametrize("new_temp", [22.5, 19])
async def test_set_device_temp(
    client: ConnectClient,
    session: FakeSession,
    device_1_data: dict[str, Any],
    new_temp: float,
) -> None:
    """Setting a temperature switches the device on in manual mode."""
    session.add("PATCH", DEVICE_DATA_URL, {})

    await client.set_device_temp(make_device(DEVICE_ID, device_1_data), new_temp)

    assert sent_bodies(session) == with_time(
        {"temp": new_temp, "mode": "manual", "power": True}
    )


@pytest.mark.parametrize(
    ("preset", "expected_temp"), [("comfort", 21.0), ("eco", 10.5), ("ice", 7.0)]
)
async def test_set_device_preset(
    client: ConnectClient,
    session: FakeSession,
    device_1_data: dict[str, Any],
    preset: str,
    expected_temp: float,
) -> None:
    """Presets send the preset temperature and status in manual mode."""
    session.add("PATCH", DEVICE_DATA_URL, {})

    await client.set_device_preset(make_device(DEVICE_ID, device_1_data), preset)

    assert sent_bodies(session) == with_time(
        {"power": True, "mode": "manual", "temp": expected_temp, "status": preset}
    )


@pytest.mark.parametrize(
    ("overrides", "preset", "expected"),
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
async def test_set_device_preset_temp(
    client: ConnectClient,
    session: FakeSession,
    device_1_data: dict[str, Any],
    overrides: dict[str, Any],
    preset: str,
    expected: dict[str, Any],
) -> None:
    """The preset temperature is sent, and the target too when the preset runs."""
    session.add("PATCH", DEVICE_DATA_URL, {})
    device = make_device(DEVICE_ID, device_1_data, **overrides)

    await client.set_device_preset_temp(device, preset, 22.5)

    assert sent_bodies(session) == with_time(expected)


@pytest.mark.parametrize(
    ("setting", "value"),
    [
        ("block_local", True),
        ("block_remote", False),
        ("ice_mode", True),
        ("windows_open_mode", True),
        ("backlight", 0),
        ("offset_probe", -1.5),
        ("backlight_on", 10),
        ("color", "#ffa600"),
        ("buzzer", True),
    ],
)
async def test_set_device_setting(
    client: ConnectClient,
    session: FakeSession,
    device_1_data: dict[str, Any],
    setting: str,
    value: bool | float | str,
) -> None:
    """A setting is sent on its own."""
    session.add("PATCH", DEVICE_DATA_URL, {})

    await client.set_device_setting(
        make_device(DEVICE_ID, device_1_data), setting, value
    )

    assert sent_bodies(session) == with_time({setting: value})


@pytest.mark.parametrize(
    ("overrides", "call_args", "expected"),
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
async def test_set_device_user_mode(
    client: ConnectClient,
    session: FakeSession,
    device_1_data: dict[str, Any],
    overrides: dict[str, Any],
    call_args: dict[str, Any],
    expected: dict[str, Any],
) -> None:
    """User mode moves the stored temperatures into its range, as the app does."""
    session.add("PATCH", DEVICE_DATA_URL, {})
    limits = {"um_min_temp": 17, "um_max_temp": 23}
    device = make_device(DEVICE_ID, device_1_data, **limits, **overrides)

    assert await client.set_device_user_mode(device, **call_args) == expected
    assert sent_bodies(session) == with_time(expected)


OFF = "O" * 24
WEDNESDAY_10H_ECO = [OFF, OFF, "O" * 10 + "E" + "O" * 13, OFF, OFF, OFF, OFF]
AUTO_STEP = {"mode": "auto", "power": True}
HEAT_STEP = {"mode": "manual", "power": True, "status": "none"}


@pytest.mark.parametrize(
    ("overrides", "hvac_mode", "temp", "expected"),
    [
        pytest.param(
            {"mode": "manual", "ice_mode": True},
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
        pytest.param({}, "heat", None, [{"temp": 21.0}, HEAT_STEP], id="heat_comfort"),
        pytest.param({}, "heat", 23.5, [{"temp": 23.5}, HEAT_STEP], id="heat_temp"),
        pytest.param(
            {"schedule": ["C" * 24] * 7},
            "auto",
            None,
            [{"temp": 21.0}, AUTO_STEP],
            id="auto_comfort",
        ),
        pytest.param(
            {"schedule": WEDNESDAY_10H_ECO},
            "auto",
            None,
            [{"temp": 10.5}, AUTO_STEP],
            id="auto_eco_slot_for_now",
        ),
        pytest.param(
            {"schedule": [OFF] * 7, "ice_mode": True},
            "auto",
            None,
            [{"temp": 7.0}, AUTO_STEP],
            id="auto_off_ice_mode",
        ),
        pytest.param(
            {"schedule": [OFF] * 7, "ice_mode": False},
            "auto",
            None,
            [{"temp": 20}, AUTO_STEP],
            id="auto_off_default_20",
        ),
    ],
)
async def test_set_device_mode(
    client: ConnectClient,
    session: FakeSession,
    device_1_data: dict[str, Any],
    overrides: dict[str, Any],
    hvac_mode: str,
    temp: float | None,
    expected: list[dict[str, Any]],
) -> None:
    """Each HVAC mode sends exactly the expected PATCH bodies, in order."""
    session.add("PATCH", DEVICE_DATA_URL, {})
    device = make_device(DEVICE_ID, device_1_data, **overrides)

    await client.set_device_mode(device, hvac_mode, temp)

    assert sent_bodies(session) == with_time(*expected)


async def test_auto_uses_client_time_zone(
    session: FakeSession, device_1_data: dict[str, Any]
) -> None:
    """The client's time zone is used to pick the schedule slot."""
    madrid = ZoneInfo("Europe/Madrid")
    session.add("POST", CONNECT_AUTH_URL, load_fixture("auth_login_success.json"))
    session.add("PATCH", DEVICE_DATA_URL, {})

    with patch.object(
        RointeDevice, "get_current_schedule_mode", return_value=ScheduleMode.ECO
    ) as schedule_mode:
        await make_client(session, time_zone=madrid).set_device_mode(
            make_device(DEVICE_ID, device_1_data), "auto"
        )

    schedule_mode.assert_called_once_with(madrid)
    assert session.calls[1].options["json"]["temp"] == 10.5


@pytest.mark.parametrize(
    "command",
    [
        pytest.param(lambda c, d: c.set_device_preset(d, "boost"), id="preset"),
        pytest.param(lambda c, d: c.set_device_preset_temp(d, "ice", 7), id="ice_temp"),
        pytest.param(
            lambda c, d: c.set_device_setting(d, "user_mode", True), id="user_mode"
        ),
        pytest.param(lambda c, d: c.set_device_setting(d, "power", True), id="setting"),
        pytest.param(lambda c, d: c.set_device_mode(d, "cool"), id="hvac_mode"),
    ],
)
async def test_invalid_command(
    client: ConnectClient,
    session: FakeSession,
    device_1_data: dict[str, Any],
    command: Command,
) -> None:
    """Unknown values are rejected without contacting Rointe."""
    with pytest.raises(ValueError):
        await command(client, make_device(DEVICE_ID, device_1_data))
    assert not session.calls


@pytest.mark.parametrize(
    "command",
    [
        pytest.param(lambda c, d: c.set_device_temp(d, 22), id="temp"),
        pytest.param(lambda c, d: c.set_device_preset(d, "eco"), id="preset"),
        pytest.param(
            lambda c, d: c.set_device_preset_temp(d, "comfort", 22), id="preset_temp"
        ),
        pytest.param(
            lambda c, d: c.set_device_setting(d, "block_local", True), id="setting"
        ),
        pytest.param(lambda c, d: c.set_device_user_mode(d, True), id="user_mode"),
        pytest.param(lambda c, d: c.set_device_mode(d, "off"), id="off"),
        pytest.param(lambda c, d: c.set_device_mode(d, "heat"), id="heat"),
        pytest.param(lambda c, d: c.set_device_mode(d, "auto"), id="auto"),
    ],
)
@pytest.mark.parametrize(
    ("answer", "error"),
    [
        ({"status": 401, "json_body": {"error": "Permission denied"}}, RointeResponseError),
        ({"error": TimeoutError()}, RointeConnectionError),
    ],
    ids=["http_401", "timeout"],
)
async def test_command_failure(
    client: ConnectClient,
    session: FakeSession,
    device_1_data: dict[str, Any],
    command: Command,
    answer: dict[str, Any],
    error: type[RointeError],
) -> None:
    """A failed command raises, and its next steps are not sent."""
    session.add("PATCH", DEVICE_DATA_URL, **answer)

    with pytest.raises(error):
        await command(client, make_device(DEVICE_ID, device_1_data))
    assert len(session.calls) == 1


# Energy


@pytest.mark.parametrize("missing", [None, {}], ids=["null", "empty"])
async def test_energy_falls_back_to_earlier_hours(
    client: ConnectClient, session: FakeSession, missing: Any
) -> None:
    """Missing hours are skipped until a record is found."""
    hours = [HOUR - timedelta(hours=offset) for offset in range(3)]
    session.add("GET", energy_url(hours[0]), missing)
    session.add("GET", energy_url(hours[1]), missing)
    session.add("GET", energy_url(hours[2]), load_fixture("energy_hour.json"))

    energy = await client.get_latest_energy_stats(DEVICE_ID)

    assert energy is not None
    assert (energy.start, energy.end) == (hours[2], hours[1])
    assert (energy.kwh, energy.effective_power) == (0.6229, 675.5617)
    assert energy.created == NOW
    assert session.urls() == [energy_url(hour) for hour in hours]


async def test_energy_crosses_midnight(
    client: ConnectClient, session: FakeSession
) -> None:
    """Falling back from 00h looks at 23h of the previous day."""
    base = f"{CONNECT_DATABASE_URL}/history_statistics/{DEVICE_ID}/daily"
    session.add("GET", f"{base}/2026/03/01/energy/000000.json")
    session.add(
        "GET", f"{base}/2026/02/28/energy/230000.json", load_fixture("energy_hour.json")
    )

    now = datetime(2026, 3, 1, 0, 5)
    with patch("rointesdk.connect.datetime", frozen_datetime(now)):
        energy = await client.get_latest_energy_stats(DEVICE_ID)

    assert energy is not None
    assert energy.start == datetime(2026, 2, 28, 23)


async def test_energy_uses_client_time_zone(session: FakeSession) -> None:
    """The hourly record is looked up in the client's time zone."""
    madrid = ZoneInfo("Europe/Madrid")
    asked: list[Any] = []
    session.add("POST", CONNECT_AUTH_URL, load_fixture("auth_login_success.json"))
    session.add("GET", energy_url(HOUR), load_fixture("energy_hour.json"))

    with patch("rointesdk.connect.datetime", frozen_datetime(NOW, asked)):
        energy = await make_client(session, time_zone=madrid).get_latest_energy_stats(
            DEVICE_ID
        )

    assert madrid in asked
    assert energy is not None
    assert energy.start == HOUR.replace(tzinfo=madrid)


async def test_energy_gives_up(client: ConnectClient, session: FakeSession) -> None:
    """No record in ENERGY_STATS_MAX_TRIES hours means no data."""
    for offset in range(ENERGY_STATS_MAX_TRIES):
        session.add("GET", energy_url(HOUR - timedelta(hours=offset)))

    assert await client.get_latest_energy_stats(DEVICE_ID) is None
    assert len(session.calls) == ENERGY_STATS_MAX_TRIES


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        pytest.param({"status": 401, "json_body": {"error": "Permission denied"}}, RointeResponseError, id="http_401"),
        pytest.param({"error": TimeoutError()}, RointeConnectionError, id="timeout"),
        pytest.param(
            {"json_body": {"kw_h": 0.5}}, RointeResponseError, id="missing_power"
        ),
        pytest.param(
            {"json_body": {"kw_h": "n/a", "effective_power": 1}},
            RointeResponseError,
            id="not_a_number",
        ),
    ],
)
async def test_energy_error_stops_lookup(
    client: ConnectClient,
    session: FakeSession,
    answer: dict[str, Any],
    error: type[RointeError],
) -> None:
    """Errors end the lookup without trying earlier hours."""
    session.add("GET", energy_url(HOUR), **answer)

    with pytest.raises(error):
        await client.get_latest_energy_stats(DEVICE_ID)
    assert len(session.calls) == 1
