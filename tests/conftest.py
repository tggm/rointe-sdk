"""Shared fixtures for rointesdk tests."""

import json
from pathlib import Path
from typing import Any

import pytest

FIXTURES = Path(__file__).parent / "fixtures"


def load_fixture(name: str) -> Any:
    """Load a JSON fixture from tests/fixtures."""
    return json.loads((FIXTURES / name).read_text())


@pytest.fixture
def device_1_data() -> dict[str, Any]:
    """Device payload of a v2 radiator, as returned by /devices/<id>.json."""
    return load_fixture("device_1_data.json")


@pytest.fixture
def device_2_data() -> dict[str, Any]:
    """Second device payload, as returned by /devices/<id>.json."""
    return load_fixture("device_2_data.json")
