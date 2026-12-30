"""Tests for scripts/probe.py: people share its output in public."""

import importlib.util
import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from rointesdk import RointePlatform
from rointesdk.settings import (
    NEXA_API_URL,
    NEXA_AUTH_URL,
    NEXA_DATABASE_HOST,
    NEXA_INSTALLATIONS_PATH,
    NEXA_LOGIN_PATH,
)

from .conftest import FakeSession, load_fixture

SPEC = importlib.util.spec_from_file_location(
    "probe", Path(__file__).parent.parent / "scripts" / "probe.py"
)
assert SPEC and SPEC.loader
probe = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(probe)

SERIAL = "A1B2C3D4E5F6A1B2C3D4E5F6"
SECRETS = {
    "wifissid": "My home network",
    "ssid": "My home network",
    "macAddress": "A1:B2:C3:D4:E5:F6",
    "localId": "secret-local-id",
    "userId": "secret-user-id",
    "refreshToken": "secret-token",
    "debug_server_path": "secret-path",
    "name": "Anna",
    "latitude": 38.7223,
    "a_new_field": "secret-value",
}


def test_redact() -> None:
    """Only known fields show their value."""
    data = {**SECRETS, "power": 2, "schedule": {"0": "CEO"}, SERIAL: {"temp": 21}}
    result = probe.redact(data)

    assert result["power"] == 2
    assert result["schedule"] == {"0": "CEO"}
    assert {"temp": 21} in result.values()
    assert result["wifissid"] == "<text, 15 characters>"
    for secret in (*SECRETS.values(), SERIAL):
        assert str(secret) not in json.dumps(result)


async def test_probe_nexa(
    session: FakeSession, capsys: pytest.CaptureFixture[str]
) -> None:
    """The output of an account holds nothing private."""
    login = {"data": {"token": "secret-api-token", "user": {"id": "secret-user-id"}}}
    zone = {"id": 5, "name": "Anna", "devices": [{"serialNumber": SERIAL, **SECRETS}]}
    device: dict[str, Any] = {**SECRETS, "power": 2, "mode": 0, "temp": 21.5}
    device |= {"temp_probe": 19, "comfort": 21, "eco": 18, "ice": 7}
    session.add("POST", f"{NEXA_API_URL}{NEXA_LOGIN_PATH}", login)
    session.add("POST", NEXA_AUTH_URL, load_fixture("auth_login_success.json"))
    session.add(
        "GET",
        f"{NEXA_API_URL}{NEXA_INSTALLATIONS_PATH}",
        {"data": [{"id": 7, "name": "Anna", "zones": [zone]}]},
    )
    database = f"https://{NEXA_DATABASE_HOST}"
    session.add("GET", f"{database}/zones/5/data.json", {"power": 2, **SECRETS})
    session.add("GET", f"{database}/devices/{SERIAL}.json", {"data": device})
    session.add("GET", probe.NEXA_ENERGY_URL, {"data": {"consumption": [{"value": 1}]}})

    with patch.object(probe.aiohttp, "ClientSession") as client_session:
        client_session.return_value.__aenter__.return_value = session
        serials = await probe.probe(RointePlatform.NEXA, "anna@example.com", "secret-pw")

    output = capsys.readouterr().out
    assert serials == [SERIAL]
    assert '"temp": 21.5' in output
    assert "24 characters, the same half twice" in output
    for secret in (*SECRETS.values(), SERIAL, "secret", "anna@example.com"):
        assert str(secret) not in output
    # Nothing but the two logins.
    assert [call.url for call in session.calls if call.method != "GET"] == [
        f"{NEXA_API_URL}{NEXA_LOGIN_PATH}",
        NEXA_AUTH_URL,
    ]


def test_compare() -> None:
    """The comparison counts the serial numbers without showing them."""
    assert probe.compare(["a", "b"], ["b", "c", "d"]) == (
        "1 of 2 serial numbers are the same. New ones: 2"
    )
