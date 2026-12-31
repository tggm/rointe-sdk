# 🌞 rointe-sdk

## A python 3 library to interact with Rointe Devices.

`rointe-sdk` is an async Python library for the Rointe Home Assistant integration. It supports Rointe Connect, Rointe Lite and Rointe Nexa accounts.

- [Installation](#Installation)
- [Supported devices](#supported-devices)
- [Development](#development)

## Installation

```bash
pip install rointe-sdk
```

## Usage

```python
import aiohttp
from rointesdk import RointePlatform, create_client
from rointesdk.device import RointeDevice


async def main():
    async with aiohttp.ClientSession() as session:
        client = create_client(
            RointePlatform.CONNECT, session, "me@example.com", "password"
        )
        await client.login()

        for installation_id in await client.get_installations():
            for device_id in await client.get_installation_devices(installation_id):
                payload = await client.get_device(device_id)
                data = client.normalize_device(device_id, payload)
                device = RointeDevice(device_id, data, None, None)
                await client.set_device_temp(device, 20)
```

- `RointePlatform.CONNECT` checks Rointe Connect for installations first. If there
  are none, it checks Rointe Lite automatically.
- `RointePlatform.NEXA` has not been tested with a real account yet.

All errors derive from `RointeError`. `RointeAuthError` means the email or password
is wrong, and `RointeAccountNotMigratedError` that a Rointe Nexa login used an account
that seems to be still on Rointe Connect; the others can be temporary.

`python scripts/probe.py nexa` (or `connect`) shows what Rointe answers for an
account, without changing anything. Names, serial numbers and any value that is not
known to be safe to share are hidden.

## Supported devices

Currently supported devices include:

- D-Series radiators
- Belize radiators
- Olympia radiators
- Wi-Fi enabled towel rails
- Thermostat

## Development

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
pre-commit install
```

`requirements.txt` holds only the runtime dependencies (it is read by `setup.py`);
development tooling goes in `requirements-dev.txt`.

## Contributions used

- Portions from https://github.com/bachya/pypi-template
- Portions from https://github.com/bachya/aiopurpleair
