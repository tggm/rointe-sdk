"""Shared fixtures for rointesdk tests."""

import copy
import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from rointesdk.device import RointeDevice

FIXTURES = Path(__file__).parent / "fixtures"

# Wednesday.
NOW = datetime(2026, 1, 21, 10, 30, 15, 123456)
NOW_MS = 1768991415123


def load_fixture(name: str) -> Any:
    """Load a JSON fixture from tests/fixtures."""
    return json.loads((FIXTURES / name).read_text())


def make_device(device_id: str, payload: dict[str, Any], **overrides: Any) -> RointeDevice:
    """Build a RointeDevice from a payload with data overrides."""
    payload = copy.deepcopy(payload)
    payload["data"].update(overrides)
    return RointeDevice(device_id, payload, None, None)  # type: ignore[arg-type]


@dataclass
class Call:
    """A request sent through FakeSession."""

    method: str
    url: str
    options: dict[str, Any]


@dataclass
class FakeResponse:
    """An answer of FakeSession."""

    status: int
    body: bytes

    async def __aenter__(self) -> "FakeResponse":
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def read(self) -> bytes:
        """Return the body."""
        return self.body


@dataclass
class FakeSession:
    """The part of aiohttp.ClientSession the SDK uses for HTTP.

    Answers are used in order; the last one of each URL is repeated. Unexpected
    requests fail the test.
    """

    calls: list[Call] = field(default_factory=list)
    answers: dict[tuple[str, str], list[FakeResponse | Exception]] = field(
        default_factory=dict
    )

    def add(
        self,
        method: str,
        url: str,
        json_body: Any = None,
        *,
        status: int = 200,
        text: str | None = None,
        error: Exception | None = None,
    ) -> None:
        """Register an answer: JSON (null by default), text or an exception."""
        body = json.dumps(json_body) if text is None else text
        self.answers.setdefault((method, url), []).append(
            error or FakeResponse(status, body.encode())
        )

    def request(self, method: str, url: str, **options: Any) -> FakeResponse:
        """Record the request and return its answer."""
        self.calls.append(Call(method, url, options))
        answers = self.answers.get((method, url))
        assert answers, f"Unexpected request: {method} {url}"
        answer = answers.pop(0) if len(answers) > 1 else answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def urls(self) -> list[str]:
        """Return the URLs requested, in order."""
        return [call.url for call in self.calls]


@pytest.fixture
def session() -> FakeSession:
    """Return a session without answers."""
    return FakeSession()


@pytest.fixture
def frozen_time() -> Iterator[None]:
    """Freeze the time of commands and schedules."""
    with (
        patch("rointesdk.connect.sync_time", return_value=NOW_MS),
        patch("rointesdk.nexa.sync_time", return_value=NOW_MS),
        patch("rointesdk.utils.now", return_value=NOW.replace(tzinfo=timezone.utc)),
    ):
        yield


@pytest.fixture
def device_1_data() -> dict[str, Any]:
    """Device payload of a v2 radiator, as returned by /devices/<id>.json."""
    return load_fixture("device_1_data.json")


@pytest.fixture
def device_2_data() -> dict[str, Any]:
    """Second device payload, as returned by /devices/<id>.json."""
    return load_fixture("device_2_data.json")
