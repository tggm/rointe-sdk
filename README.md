# 🌞 rointe-sdk

## A python 3 library to interact with Rointe Devices.

`rointe-sdk` is a Python 3 library for the Rointe HomeAssistant integration via a REST API.

- [Installation](#Installation)
- [Supported devices](#supported-devices)
- [Development](#development)

## Installation

```bash
pip install rointe-sdk
```

The SDK checks Rointe Connect for installations first. If there are none,
it checks Rointe Lite automatically. Both use the same `RointeAPI` constructor.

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
