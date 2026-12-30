"""Show what Rointe answers for an account, to share in a bug report.

It never changes a device: its only POST requests are logins. The password is
asked for, and never printed. Only the values in SHOWN are printed. Of anything
else, such as names, serial numbers or the Wi-Fi network, only its type is.

    python scripts/probe.py connect --save serials.json
    python scripts/probe.py nexa --compare serials.json

The second command tells if the devices kept their serial numbers after moving
an account to Rointe Nexa. Keep serials.json to yourself.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import re
from datetime import date
from pathlib import Path
from typing import Any

import aiohttp

from rointesdk import RointeClient, RointeError, RointePlatform, create_client
from rointesdk.firebase import request_json
from rointesdk.nexa import NexaClient
from rointesdk.settings import NEXA_DATABASE_HOST

SHOWN = frozenset(
    """
    backlight backlight_on backlight_time block_local block_remote boost_active
    boost_countdown brand buzzer color comfort consumption cost devicestatus eco
    effective_power end_user error_heating error_low_wifi error_temperature_probe
    firmware_version firmware_version_device hardware_version ice ice_mode is_alive
    kw_h last_sync_datetime_app last_sync_datetime_device mode model nominal_power
    offset_probe offset_surface pir_mode power product_type product_version saving
    schedule schedule_day schedule_hour silence_mode status status_warming
    surface_probe_enabled temp temp_calc temp_probe temp_surface temperature
    temperatureprobe time timer_time type um_max_temp um_min_temp use_floor_probe
    user_mode utcoffset value windows_open_mode windows_open_status
    """.split()
)
FIELD_NAME = re.compile(r"[A-Za-z][A-Za-z_]*[0-9]{0,2}|[0-9]{1,3}")

# Not used by the SDK yet: its units are unconfirmed.
NEXA_ENERGY_URL = "https://api-v4-prod.rointe.io/api/statistics"


def redact(value: Any, shown: bool = False) -> Any:
    """Hide every value that is not known to be safe, at any depth."""
    if isinstance(value, dict):
        return {
            # Some keys are IDs.
            key if FIELD_NAME.fullmatch(key) else f"<id {number}>": redact(
                # The keys of a schedule or a list are numbers.
                item,
                key.lower() in SHOWN or (shown and key.isdigit()),
            )
            for number, (key, item) in enumerate(value.items(), 1)
        }
    if isinstance(value, list):
        return [redact(item, shown) for item in value]
    if shown or value is None or isinstance(value, bool):
        return value
    if isinstance(value, str):
        return f"<text, {len(value)} characters>"
    return f"<{type(value).__name__}>"


def show(title: str, value: Any) -> None:
    """Print a section."""
    print(f"\n== {title}\n{json.dumps(redact(value), indent=2, default=str)}")


def describe_serial(serial: str) -> str:
    """Return the format of a serial number."""
    half = len(serial) // 2
    repeated = len(serial) % 2 == 0 and serial[:half] == serial[half:]
    return f"{len(serial)} characters" + (", the same half twice" if repeated else "")


def compare(before: list[str], after: list[str]) -> str:
    """Return how many serial numbers are in both accounts."""
    return (
        f"{len(set(before) & set(after))} of {len(set(before))} serial numbers "
        f"are the same. New ones: {len(set(after) - set(before))}"
    )


async def show_device(client: RointeClient, device_id: str) -> str:
    """Print a device as sent by Rointe, and its energy. Return its serial."""
    payload = await client.get_device(device_id)
    show("Device", payload)
    serial = str(client.normalize_device(device_id, payload).get("serialnumber"))
    print(f"Serial number: {describe_serial(serial)}")

    if client.supports_energy:
        energy = await client.get_latest_energy_stats(device_id)
        print(f"Last hourly energy: {energy.kwh if energy else None} kWh")
    return serial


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


async def show_nexa_installations(
    client: NexaClient, session: aiohttp.ClientSession
) -> None:
    """Print the list of installations, and what the database has of each zone."""
    installations = await client._get_inventory()
    show("Nexa installations", installations)
    for installation in installations:
        for zone in installation.get("zones") or []:
            status, body = await request_json(
                session,
                "GET",
                f"https://{NEXA_DATABASE_HOST}/zones/{zone.get('id')}/data.json",
                params={"auth": await client._ensure_database_login()},
            )
            show(f"Zone, status {status}", body)


async def probe(platform: RointePlatform, username: str, password: str) -> list[str]:
    """Log in and print everything. Return the serial numbers."""
    serials = []
    async with aiohttp.ClientSession() as session:
        client = create_client(platform, session, username, password)
        await client.login()
        print("Login OK")

        installations = await client.get_installations()
        print(f"Installations: {len(installations)}")
        if isinstance(client, NexaClient):
            await show_nexa_installations(client, session)

        for installation_id in installations:
            devices = await client.get_installation_devices(installation_id)
            print(f"\nInstallation with {len(devices)} devices")
            for number, device_id in enumerate(devices, 1):
                print(f"\n---- Device {number}")
                try:
                    serials.append(await show_device(client, device_id))
                    if isinstance(client, NexaClient):
                        await show_nexa_energy(client, session, device_id)
                except RointeError as err:
                    print(f"Failed: {type(err).__name__}: {err}")
                except (KeyError, TypeError, ValueError) as err:
                    # Its text can hold a value.
                    print(f"Unexpected data: {type(err).__name__}")
    return serials


def main() -> None:
    """Ask for the account and run."""
    parser = argparse.ArgumentParser(description="Show what Rointe answers (read-only)")
    parser.add_argument("platform", choices=[item.value for item in RointePlatform])
    parser.add_argument("--save", type=Path, help="save the serial numbers to a file")
    parser.add_argument("--compare", type=Path, help="compare with a saved file")
    args = parser.parse_args()
    before = json.loads(args.compare.read_text()) if args.compare else None

    username = input("Email: ")
    password = getpass.getpass("Password: ")
    try:
        serials = asyncio.run(probe(RointePlatform(args.platform), username, password))
    except RointeError as err:
        raise SystemExit(f"{type(err).__name__}: {err}") from err

    if before is not None:
        print(f"\n{compare(before, serials)}")
    if args.save:
        args.save.write_text(json.dumps(serials))
        print(f"\nSaved {len(serials)} serial numbers. Don't share the file.")


if __name__ == "__main__":
    main()
