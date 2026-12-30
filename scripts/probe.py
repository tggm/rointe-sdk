"""Show what Rointe answers for an account. Read-only: it changes nothing.

Run it on Rointe Connect before moving an account to Rointe Nexa, and on Nexa
afterwards, to compare the serial numbers and fields of the devices:

    python scripts/probe.py connect
    python scripts/probe.py nexa

The output has the devices' names and serial numbers. Credentials, network
details and account IDs are hidden.
"""

import argparse
import asyncio
import getpass
import json
from datetime import date
from typing import Any

import aiohttp

from rointesdk import RointeClient, RointeError, RointePlatform, create_client
from rointesdk.firebase import request_json
from rointesdk.nexa import NexaClient

HIDDEN = {
    "email",
    "installation",
    "installation_id",
    "ip",
    "mac",
    "ssid",
    "token",
    "um_password",
    "user",
    "user_id",
    "userid",
}

# Not used by the SDK yet: its units are unconfirmed.
NEXA_ENERGY_URL = "https://api-v4-prod.rointe.io/api/statistics"


def redact(value: Any) -> Any:
    """Hide private fields, at any depth."""
    if isinstance(value, dict):
        return {
            key: "**hidden**" if key.lower() in HIDDEN else redact(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact(item) for item in value]
    return value


def show(title: str, value: Any) -> None:
    """Print a section."""
    print(f"\n== {title}\n{json.dumps(redact(value), indent=2, default=str)}")


async def show_device(client: RointeClient, device_id: str) -> None:
    """Print a device as sent by Rointe, and its energy."""
    payload = await client.get_device(device_id)
    show(f"Device {device_id}", payload)
    serial = client.normalize_device(device_id, payload).get("serialnumber")
    print(f"Serial number: {serial} (same as device ID: {serial == device_id})")

    if client.supports_energy:
        energy = await client.get_latest_energy_stats(device_id)
        show("Last energy record", vars(energy) if energy else None)


async def show_nexa_energy(
    client: NexaClient, session: aiohttp.ClientSession, device_id: str
) -> None:
    """Print today's answer of the Nexa energy API."""
    status, body = await request_json(
        session,
        "GET",
        NEXA_ENERGY_URL,
        params={
            "groupingType": "1",
            "groupingValue": date.today().isoformat(),
            "filterType": "3",
            "filterValue": device_id,
        },
        headers={"token": str(client._token)},
    )
    show(f"Nexa energy API, status {status}", body)


async def probe(platform: RointePlatform, username: str, password: str) -> None:
    """Log in and print everything."""
    async with aiohttp.ClientSession() as session:
        client = create_client(platform, session, username, password)
        await client.login()
        print("Login OK")

        for installation_id, name in (await client.get_installations()).items():
            devices = await client.get_installation_devices(installation_id)
            print(f"\nInstallation {name}: {len(devices)} devices")
            for device_id in devices:
                try:
                    await show_device(client, device_id)
                    if isinstance(client, NexaClient):
                        await show_nexa_energy(client, session, device_id)
                except RointeError as err:
                    print(f"Device {device_id}: {type(err).__name__}: {err}")


def main() -> None:
    """Ask for the account and run."""
    parser = argparse.ArgumentParser(description="Show what Rointe answers (read-only)")
    parser.add_argument("platform", choices=[item.value for item in RointePlatform])
    args = parser.parse_args()

    username = input("Email: ")
    password = getpass.getpass("Password: ")
    try:
        asyncio.run(probe(RointePlatform(args.platform), username, password))
    except RointeError as err:
        raise SystemExit(f"{type(err).__name__}: {err}") from err


if __name__ == "__main__":
    main()
