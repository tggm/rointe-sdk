"""Tests for the Rointe Nexa client, with simulated answers only."""

from collections.abc import Awaitable, Callable, Iterator
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from rointesdk import (
    RointeAccessError,
    RointeAccountNotMigratedError,
    RointeAuthError,
    RointeClient,
    RointeConnectionError,
    RointeError,
    RointeLoginError,
    RointeResponseError,
)
from rointesdk.device import RointeDevice
from rointesdk.nexa import NexaClient
from rointesdk.settings import (
    AUTH_REFRESH_URL,
    NEXA_AUTH_URL,
    NEXA_DATABASE,
    NEXA_DATABASE_HOST,
    NEXA_FIREBASE_KEY,
)

from .conftest import NOW_MS, FakeSession, load_fixture, make_device

USERNAME = "user@example.invalid"
PASSWORD = "fake-password"
USER_ID = "fake-user-id"
API_TOKEN = "fake-api-token"
AUTH_TOKEN = "fake-id-token"
SERIAL = "00000000000121"

LOGIN_URL = "https://rointenexa.com/api/user/login"
INSTALLATIONS_URL = "https://rointenexa.com/api/installations"
DEVICE_URL = f"https://{NEXA_DATABASE_HOST}/devices/{SERIAL}.json"

LOGIN_ANSWER = {"data": {"token": API_TOKEN, "user": {"id": USER_ID}}}
# As answered on 2026-12-31 to an email without an account, without its requestId.
WRONG_CREDENTIALS = {
    "data": {"message": "Incorrect username or password"},
    "commons": None,
}
INSTALLATIONS: dict[str, Any] = {
    "data": [
        {
            "id": 7,
            "name": "Home",
            "zones": [
                {
                    "id": 1,
                    "devices": [{"id": 11, "name": "Bedroom", "serialNumber": SERIAL}],
                    "zones": [{"devices": [{"serialNumber": "serial-2"}]}],
                },
                {"id": 2, "devices": [{"id": 13}, "invalid"]},
                {"id": 3, "devices": None},
            ],
        },
        {"id": "beach"},
        "invalid",
    ]
}


@pytest.fixture(autouse=True)
def freeze_time(frozen_time: None) -> None:
    """Freeze the time in all tests."""


@pytest.fixture
def merge() -> Iterator[AsyncMock]:
    """Mock the database writes."""
    with patch("rointesdk.nexa.database_merge", autospec=True) as mock:
        yield mock


def add_login(session: FakeSession) -> None:
    """Register the answers of a successful login."""
    session.add("POST", LOGIN_URL, LOGIN_ANSWER)
    session.add("POST", NEXA_AUTH_URL, load_fixture("auth_login_success.json"))


def make_client(session: FakeSession) -> NexaClient:
    """Return a client that has not logged in."""
    return NexaClient(session, USERNAME, PASSWORD)  # type: ignore[arg-type]


@pytest.fixture
async def client(session: FakeSession) -> NexaClient:
    """Return a logged in client, with the login left out of the calls."""
    add_login(session)
    nexa = make_client(session)
    await nexa.login()
    session.calls.clear()
    return nexa


def nexa_payload(**overrides: Any) -> dict[str, Any]:
    """Return a device as Nexa sends it."""
    data = {
        "name": "Bedroom",
        "nominal_power": 770,
        "power": 2,
        "mode": 0,
        "status": "none",
        "temp": 20.5,
        "temp_probe": 19.5,
        "comfort": 21,
        "eco": 18,
        "ice": 7,
        "product_type": 1,
        "product_version": "v2",
        "schedule": {str(day): letter * 24 for day, letter in enumerate("CEOCEOC")},
        "status_warming": 2,
        "last_sync_datetime_app": NOW_MS,
        "last_sync_datetime_device": NOW_MS,
        **overrides,
    }
    return {"data": data, "firmware": {"firmware_version": "3.0.4"}}


# Account


async def test_login(session: FakeSession) -> None:
    """The user ID of the API login opens the database."""
    add_login(session)

    await make_client(session).login()

    api, database = session.calls
    assert (api.method, api.url) == ("POST", LOGIN_URL)
    assert api.options["json"] == {
        "email": USERNAME,
        "password": PASSWORD,
        "push": "",
        "migrate": False,
    }
    assert database.url == NEXA_AUTH_URL
    assert database.options["params"] == {"key": NEXA_FIREBASE_KEY}
    assert database.options["json"] == {
        "email": f"{USER_ID}@rointe.com",
        "password": USER_ID,
        "returnSecureToken": True,
    }


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        pytest.param(
            {"json_body": WRONG_CREDENTIALS, "status": 418},
            RointeAuthError,
            id="wrong_credentials",
        ),
        pytest.param(
            {"json_body": {"data": {"message": "Too many requests"}}, "status": 418},
            RointeResponseError,
            id="too_many_requests",
        ),
        pytest.param({"status": 418}, RointeResponseError, id="418_without_reason"),
        pytest.param({"status": 410}, RointeAccountNotMigratedError, id="on_connect"),
        pytest.param({"status": 411}, RointeLoginError, id="http_411"),
        pytest.param({"status": 401}, RointeAuthError, id="http_401"),
        pytest.param({"status": 400}, RointeResponseError, id="http_400"),
        pytest.param({"status": 403}, RointeResponseError, id="firewall"),
        pytest.param({"status": 404}, RointeResponseError, id="http_404"),
        pytest.param({"status": 500}, RointeResponseError, id="http_500"),
        pytest.param({"text": "<html>"}, RointeResponseError, id="not_json"),
        pytest.param(
            {"json_body": {"data": {"token": "x"}}}, RointeResponseError, id="no_user"
        ),
        pytest.param({"error": TimeoutError()}, RointeConnectionError, id="timeout"),
    ],
)
async def test_login_failure(
    session: FakeSession, answer: dict[str, Any], error: type[RointeError]
) -> None:
    """Only rejected credentials are authentication errors."""
    session.add("POST", LOGIN_URL, **answer)

    with pytest.raises(RointeError) as raised:
        await make_client(session).login()
    assert type(raised.value) is error


async def test_login_reason(session: FakeSession) -> None:
    """Rointe's explanation is kept, without the email or password."""
    body = {"data": {"message": f"No user {USERNAME} with {PASSWORD}"}}
    session.add("POST", LOGIN_URL, body, status=411)

    with pytest.raises(RointeLoginError) as raised:
        await make_client(session).login()
    assert str(raised.value) == "Nexa login returned 411 (No user <email> with <password>)"


async def test_database_login_failure(session: FakeSession) -> None:
    """The user can't fix this with a new password, so it isn't an auth error."""
    session.add("POST", LOGIN_URL, LOGIN_ANSWER)
    session.add(
        "POST",
        NEXA_AUTH_URL,
        load_fixture("auth_login_invalid_password.json"),
        status=400,
    )

    with pytest.raises(RointeError) as raised:
        await make_client(session).login()

    assert type(raised.value) is RointeResponseError
    assert USER_ID not in str(raised.value)


async def test_installations(client: NexaClient, session: FakeSession) -> None:
    """The list is requested once, and holds zones and sub-zones."""
    session.add("GET", INSTALLATIONS_URL, INSTALLATIONS)

    assert await client.get_installations() == {"7": "Home", "beach": "beach"}
    assert await client.get_installation_devices("7") == [SERIAL, "serial-2"]
    assert await client.get_installation_devices("beach") == []
    with pytest.raises(RointeResponseError, match="Installation not found"):
        await client.get_installation_devices("other")

    assert session.urls() == [INSTALLATIONS_URL]
    assert session.calls[0].options["headers"] == {"token": API_TOKEN}


async def test_installations_cache_expires(
    client: NexaClient, session: FakeSession
) -> None:
    """Devices added later show up once the list is old."""
    session.add("GET", INSTALLATIONS_URL, INSTALLATIONS)
    await client.get_installations()
    client._installations_expire_at = 0
    await client.get_installations()

    assert session.urls() == [INSTALLATIONS_URL] * 2


async def test_expired_api_token(client: NexaClient, session: FakeSession) -> None:
    """A 401 logs in again, once."""
    session.add("GET", INSTALLATIONS_URL, status=401)
    session.add("GET", INSTALLATIONS_URL, INSTALLATIONS)

    assert "7" in await client.get_installations()
    assert session.urls() == [
        INSTALLATIONS_URL,
        LOGIN_URL,
        NEXA_AUTH_URL,
        INSTALLATIONS_URL,
    ]


@pytest.mark.parametrize(
    "answer",
    [{"status": 401}, {"status": 500}, {"json_body": {"data": "x"}}, {}],
    ids=["http_401_twice", "http_500", "not_a_list", "null"],
)
async def test_installations_failure(
    client: NexaClient, session: FakeSession, answer: dict[str, Any]
) -> None:
    """A failure does not look like an empty account."""
    session.add("GET", INSTALLATIONS_URL, **answer)

    with pytest.raises(RointeResponseError):
        await client.get_installations()


async def test_installations_outage(client: NexaClient, session: FakeSession) -> None:
    """The last list is used while the API fails, and not requested every time."""
    session.add("GET", INSTALLATIONS_URL, INSTALLATIONS)
    session.add("GET", INSTALLATIONS_URL, status=500)
    await client.get_installations()
    client._installations_expire_at = 0

    for _ in range(2):
        assert await client.get_installation_devices("7") == [SERIAL, "serial-2"]
    assert session.urls() == [INSTALLATIONS_URL] * 2


async def test_password_changed_during_use(
    client: NexaClient, session: FakeSession
) -> None:
    """The last list does not hide a rejected password."""
    session.add("GET", INSTALLATIONS_URL, INSTALLATIONS)
    session.add("GET", INSTALLATIONS_URL, status=401)
    await client.get_installations()
    client._installations_expire_at = 0
    session.answers[("POST", LOGIN_URL)] = []
    session.add("POST", LOGIN_URL, WRONG_CREDENTIALS, status=418)

    with pytest.raises(RointeAuthError):
        await client.get_installations()


# Devices


async def test_get_device(client: NexaClient, session: FakeSession) -> None:
    """Devices are read from the database, unchanged."""
    session.add("GET", DEVICE_URL, nexa_payload())

    assert await client.get_device(SERIAL) == nexa_payload()
    assert session.calls[0].options["params"] == {"auth": AUTH_TOKEN}


async def test_get_device_expired_token(
    client: NexaClient, session: FakeSession
) -> None:
    """The database token is refreshed, or replaced with a full login."""
    session.add("GET", DEVICE_URL, nexa_payload())
    session.add("POST", AUTH_REFRESH_URL, load_fixture("auth_refresh_success.json"))
    session.add("POST", AUTH_REFRESH_URL, status=400)

    client._auth._expires_at = 0
    await client.get_device(SERIAL)
    client._auth._expires_at = 0
    await client.get_device(SERIAL)

    assert session.urls() == [
        AUTH_REFRESH_URL,
        DEVICE_URL,
        AUTH_REFRESH_URL,
        LOGIN_URL,
        NEXA_AUTH_URL,
        DEVICE_URL,
    ]


async def test_get_device_refused_token(
    client: NexaClient, session: FakeSession
) -> None:
    """A token refused before its time is renewed once."""
    session.add("GET", DEVICE_URL, {"error": "Auth token is expired"}, status=401)
    session.add("GET", DEVICE_URL, nexa_payload())
    session.add("POST", AUTH_REFRESH_URL, load_fixture("auth_refresh_success.json"))

    assert await client.get_device(SERIAL) == nexa_payload()
    assert session.urls() == [DEVICE_URL, AUTH_REFRESH_URL, DEVICE_URL]


@pytest.mark.parametrize(
    "answer",
    [{}, {"json_body": {"error": "Permission denied"}, "status": 401}],
    ids=["unknown", "denied"],
)
async def test_get_device_failure(
    client: NexaClient, session: FakeSession, answer: dict[str, Any]
) -> None:
    """An unknown device and a refused request are errors."""
    session.add("GET", DEVICE_URL, **answer)

    with pytest.raises(RointeResponseError):
        await client.get_device(SERIAL)
    # A device the account can't read must not cause logins on every update.
    assert session.urls() == [DEVICE_URL]


def read_device(client: NexaClient, payload: dict[str, Any]) -> RointeDevice:
    """Return the device of a Nexa payload."""
    return make_device(SERIAL, client.normalize_device(SERIAL, payload))


async def test_normalize_device(client: NexaClient) -> None:
    """RointeDevice reads a Nexa device like one of Connect."""
    payload = nexa_payload()
    device = read_device(client, payload)

    assert payload == nexa_payload(), "the payload must not change"
    assert (device.power, device.mode, device.preset) == (True, "manual", "none")
    assert (device.type, device.product_version) == ("radiator", "v2")
    assert (device.temp, device.temp_probe, device.temp_calc) == (20.5, 19.5, 19.5)
    assert device.schedule == [letter * 24 for letter in "CEOCEOC"]
    assert device.serialnumber == SERIAL
    assert device.firmware_version == "3.0.4"
    assert device.status_warming == 2


@pytest.mark.parametrize(
    ("power", "expected"), [(0, False), (1, False), (2, True), (True, True), (False, False)]
)
async def test_normalize_power(client: NexaClient, power: Any, expected: bool) -> None:
    """Standby is off, and a bool keeps its meaning."""
    assert read_device(client, nexa_payload(power=power)).power is expected


@pytest.mark.parametrize(
    ("mode", "expected"), [(0, "manual"), (1, "auto"), ("1", "auto"), ("auto", "auto"), (9, "manual")]
)
async def test_normalize_mode(client: NexaClient, mode: Any, expected: str) -> None:
    """The mode is a number."""
    assert read_device(client, nexa_payload(mode=mode)).mode == expected


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({"type": "towel", "product_type": 1}, "towel"),
        ({"type": 2}, "towel"),
        ({"product_type": "1"}, "radiator"),
        ({"product_type": 99}, "99"),
    ],
)
async def test_normalize_type(
    client: NexaClient, fields: dict[str, Any], expected: str
) -> None:
    """The type can be a text or a number."""
    payload = nexa_payload()
    del payload["data"]["product_type"]
    payload["data"].update(fields)
    assert read_device(client, payload).type == expected


@pytest.mark.parametrize(
    ("schedule", "expected"),
    [
        (["C" * 24] * 7, ["C" * 24] * 7),
        ({"0": "E" * 24}, ["E" * 24, "", "", "", "", "", ""]),
        (None, []),
    ],
    ids=["list", "missing_days", "missing"],
)
async def test_normalize_schedule(
    client: NexaClient, schedule: Any, expected: list[str]
) -> None:
    """The schedule can be a list or a dict."""
    device = read_device(client, nexa_payload(schedule=schedule))
    assert device.schedule == expected
    device.get_current_schedule_mode()


async def test_normalize_missing_fields(
    client: NexaClient, session: FakeSession
) -> None:
    """A device needs its temperatures: the rest has defaults."""
    session.add("GET", INSTALLATIONS_URL, INSTALLATIONS)
    await client.get_installation_devices("7")
    temperatures = {"temp": 20, "temp_probe": 19, "comfort": 21, "eco": 18, "ice": 7}

    device = read_device(client, {"data": temperatures})

    # The name comes from the list of installations.
    assert device.name == "Bedroom"
    assert (device.type, device.product_version) == ("unknown", "nexa")
    assert (device.power, device.mode, device.preset) == (False, "manual", "none")
    assert device.firmware_version is None
    assert not device.user_mode_supported()

    del temperatures["temp"]
    with pytest.raises(RointeResponseError, match="Device has no temp$"):
        read_device(client, {"data": temperatures})


@pytest.mark.parametrize(
    ("firmware", "expected"),
    [({"firmware_version": 30004}, "30004"), ({}, None), (None, None)],
)
async def test_normalize_firmware(
    client: NexaClient, firmware: Any, expected: str | None
) -> None:
    """The version is a text, whatever the device sends."""
    payload = {**nexa_payload(), "firmware": firmware}
    assert read_device(client, payload).firmware_version == expected


@pytest.mark.parametrize("payload", [{}, {"data": None}])
async def test_normalize_without_data(
    client: NexaClient, payload: dict[str, Any]
) -> None:
    """A device without data stays without it."""
    assert client.normalize_device(SERIAL, payload)["data"] == {}


async def test_energy_is_not_supported(
    client: NexaClient, session: FakeSession
) -> None:
    """There is no energy data, and nothing is requested."""
    assert not client.supports_energy
    assert await client.get_latest_energy_stats(SERIAL) is None
    assert not session.calls


# Commands


Command = Callable[[RointeClient, RointeDevice], Awaitable[Any]]


@pytest.mark.parametrize(
    ("overrides", "command", "expected"),
    [
        pytest.param(
            {},
            lambda c, d: c.set_device_temp(d, 22.5),
            {"temp": 22.5, "mode": 0, "power": 2, "status": "none"},
            id="temp",
        ),
        pytest.param(
            {},
            lambda c, d: c.set_device_preset(d, "eco"),
            {"temp": 18.0, "mode": 0, "power": 2, "status": "eco"},
            id="preset",
        ),
        pytest.param(
            {},
            lambda c, d: c.set_device_preset_temp(d, "comfort", 22),
            {"comfort": 22},
            id="preset_temp",
        ),
        pytest.param(
            {"status": "comfort"},
            lambda c, d: c.set_device_preset_temp(d, "comfort", 22),
            {"comfort": 22, "temp": 22},
            id="preset_temp_running",
        ),
        pytest.param(
            {},
            lambda c, d: c.set_device_mode(d, "off"),
            {"mode": 0, "power": 1, "status": "off"},
            id="off",
        ),
        pytest.param(
            {"mode": 1},
            lambda c, d: c.set_device_mode(d, "off"),
            {"mode": 0, "power": 1, "status": "off"},
            id="off_from_auto",
        ),
        pytest.param(
            {},
            lambda c, d: c.set_device_mode(d, "heat", 19),
            {"temp": 19, "mode": 0, "power": 2, "status": "none"},
            id="heat",
        ),
        pytest.param(
            # The schedule has comfort on Mondays and off on Wednesdays.
            {"ice_mode": True},
            lambda c, d: c.set_device_mode(d, "auto"),
            {"temp": 7.0, "mode": 1, "power": 2, "status": "none"},
            id="auto",
        ),
        pytest.param(
            {},
            lambda c, d: c.set_device_setting(d, "windows_open_mode", False),
            {"windows_open_mode": False},
            id="open_window_detection",
        ),
    ],
)
async def test_commands(
    client: NexaClient,
    session: FakeSession,
    merge: AsyncMock,
    overrides: dict[str, Any],
    command: Command,
    expected: dict[str, Any],
) -> None:
    """Each command is one write, in Nexa's format."""
    await command(client, read_device(client, nexa_payload(**overrides)))

    merge.assert_awaited_once_with(
        session,
        NEXA_DATABASE_HOST,
        NEXA_DATABASE,
        AUTH_TOKEN,
        f"/devices/{SERIAL}/data",
        {**expected, "last_sync_datetime_app": NOW_MS},
    )


@pytest.mark.parametrize(
    "command",
    [
        lambda c, d: c.set_device_user_mode(d, True),
        lambda c, d: c.set_device_setting(d, "color", "#000000"),
        lambda c, d: c.set_device_setting(d, "block_local", True),
    ],
    ids=["user_mode", "color", "panel_lock"],
)
async def test_unsupported_commands(
    client: NexaClient, merge: AsyncMock, command: Command
) -> None:
    """Settings not known to work on Nexa are refused."""
    with pytest.raises(ValueError):
        await command(client, read_device(client, nexa_payload()))
    merge.assert_not_awaited()


async def test_command_failure(client: NexaClient, merge: AsyncMock) -> None:
    """A failed write is not hidden."""
    merge.side_effect = RointeResponseError("Database m returned permission_denied")

    with pytest.raises(RointeResponseError):
        await client.set_device_temp(read_device(client, nexa_payload()), 20)
    merge.assert_awaited_once()


async def test_command_with_refused_token(
    client: NexaClient, session: FakeSession, merge: AsyncMock
) -> None:
    """A refused write is sent again once, with a new token."""
    session.add("POST", AUTH_REFRESH_URL, load_fixture("auth_refresh_success.json"))
    device = read_device(client, nexa_payload())
    refused = RointeAccessError("Database auth returned expired_token")

    merge.side_effect = [refused, None]
    await client.set_device_temp(device, 20)
    assert merge.await_count == 2
    first, second = (call.args[3] for call in merge.await_args_list)
    assert first == AUTH_TOKEN != second

    merge.reset_mock()
    merge.side_effect = refused
    with pytest.raises(RointeAccessError):
        await client.set_device_temp(device, 20)
    assert merge.await_count == 2
