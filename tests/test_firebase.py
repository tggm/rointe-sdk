"""Tests for the database writes, against a local WebSocket server."""

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any
from unittest.mock import patch

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from rointesdk import (
    RointeAccessError,
    RointeConnectionError,
    RointeError,
    RointeResponseError,
)
from rointesdk.firebase import database_merge

HOST = "fake-db.europe-west1.firebasedatabase.app"
OTHER_HOST = "s-fake-1.europe-west1.firebasedatabase.app"
TOKEN = "fake-id-token"
PATH = "/devices/serial/data"
VALUES = {"temp": 21.5, "power": 2}

HELLO = {"t": "c", "d": {"t": "h", "d": {"v": "5"}}}
AUTH = {"t": "d", "d": {"r": 1, "a": "auth", "b": {"cred": TOKEN}}}
MERGE = {"t": "d", "d": {"r": 2, "a": "m", "b": {"p": PATH, "d": VALUES}}}

Socket = web.WebSocketResponse
Script = Callable[[Socket], Awaitable[None]]


def answer(request_id: int, status: str = "ok") -> dict[str, Any]:
    """Return the server's answer to a request."""
    return {"t": "d", "d": {"r": request_id, "b": {"s": status, "d": ""}}}


class Database:
    """A server that runs one script per connection."""

    def __init__(self) -> None:
        self.scripts: list[Script] = []
        self.received: list[Any] = []
        self.hosts: list[str] = []

    async def handle(self, request: web.Request) -> Socket:
        """Run the next script."""
        assert request.path == "/.ws"
        assert dict(request.query) == {"v": "5", "ns": "fake-db"}
        socket = Socket()
        await socket.prepare(request)
        await self.scripts.pop(0)(socket)
        return socket

    async def receive(self, socket: Socket) -> None:
        """Keep the next request of the client."""
        self.received.append(await socket.receive_json())


@pytest.fixture
async def database() -> AsyncIterator[Database]:
    """Start the server."""
    yield Database()


async def merge(database: Database) -> None:
    """Write VALUES, with every wss:// host sent to the local server."""
    app = web.Application()
    app.router.add_get("/.ws", database.handle)

    async with TestServer(app) as server, aiohttp.ClientSession() as session:
        connect = session.ws_connect

        def local_connect(url: str, **kwargs: Any) -> Any:
            assert url.startswith("wss://") and url.endswith("/.ws")
            database.hosts.append(url[len("wss://"):-len("/.ws")])
            return connect(server.make_url("/.ws"), **kwargs)

        with patch.object(session, "ws_connect", local_connect):
            await database_merge(session, HOST, "fake-db", TOKEN, PATH, VALUES)


async def test_merge(database: Database) -> None:
    """The write is sent after the login is accepted, and waits for its answer."""

    async def script(socket: Socket) -> None:
        await socket.send_json(HELLO)
        await database.receive(socket)
        # Nothing else is sent until the login is accepted.
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(socket.receive(), 0.05)
        # wait_for cancelled the read: the rest is in a new connection.
        await socket.close()

    async def accept(socket: Socket) -> None:
        await socket.send_json(HELLO)
        await database.receive(socket)
        await socket.send_json({"t": "c", "d": {"t": "o"}})
        await socket.send_json({"t": "d", "d": {"a": "sd", "b": "news"}})
        await socket.send_json(answer(1))
        await database.receive(socket)
        await socket.send_json(answer(2))

    database.scripts = [script, accept]

    with pytest.raises(RointeConnectionError):
        await merge(database)
    assert database.received == [AUTH]

    database.received.clear()
    await merge(database)
    assert database.received == [AUTH, MERGE]


@pytest.mark.parametrize("statuses", [["expired_token"], ["ok", "permission_denied"]])
async def test_refused(database: Database, statuses: list[str]) -> None:
    """A refused login or write is an error, without the token in it."""

    async def script(socket: Socket) -> None:
        await socket.send_json(HELLO)
        for request_id, status in enumerate(statuses, start=1):
            await database.receive(socket)
            await socket.send_json(answer(request_id, status))

    database.scripts = [script]

    with pytest.raises(RointeResponseError, match=statuses[-1]) as raised:
        await merge(database)
    assert TOKEN not in str(raised.value)
    assert len(database.received) == len(statuses)


async def test_message_in_parts(database: Database) -> None:
    """Long messages come as their number of parts, then the parts."""

    async def script(socket: Socket) -> None:
        text = json.dumps(HELLO)
        await socket.send_str("3")
        for part in (text[:5], text[5:9], text[9:]):
            await socket.send_str(part)
        for request_id in (1, 2):
            await database.receive(socket)
            await socket.send_json(answer(request_id))

    database.scripts = [script]
    await merge(database)

    assert database.received == [AUTH, MERGE]


def redirect(host: str) -> Script:
    """Return a script that sends the client to another host."""

    async def script(socket: Socket) -> None:
        await socket.send_json({"t": "c", "d": {"t": "r", "d": host}})

    return script


async def test_redirect(database: Database) -> None:
    """The write goes to the host the server asks for."""

    async def script(socket: Socket) -> None:
        await socket.send_json(HELLO)
        for request_id in (1, 2):
            await database.receive(socket)
            await socket.send_json(answer(request_id))

    database.scripts = [redirect(OTHER_HOST), script]
    await merge(database)

    assert database.hosts == [HOST, OTHER_HOST]
    assert database.received == [AUTH, MERGE]


async def test_redirect_loop(database: Database) -> None:
    """Redirects are followed once."""
    database.scripts = [redirect(OTHER_HOST), redirect(HOST)]

    with pytest.raises(RointeResponseError, match="Too many"):
        await merge(database)


@pytest.mark.parametrize(
    "host",
    [
        "evil.com",
        "evil.com/x.firebaseio.com",
        "evil.com?.firebaseio.com",
        "evil.com#x.firebasedatabase.app",
        "firebaseio.com.evil.com",
        "evilfirebaseio.com",
    ],
)
async def test_redirect_elsewhere(database: Database, host: str) -> None:
    """The token is never sent to a host that isn't Firebase."""
    database.scripts = [redirect(host)]

    with pytest.raises(RointeResponseError, match="Unexpected database redirect"):
        await merge(database)
    assert database.hosts == [HOST]
    assert not database.received


@pytest.mark.parametrize(
    ("text", "error"),
    [
        (None, RointeConnectionError),
        ("not json", RointeResponseError),
        ("[]", RointeResponseError),
    ],
    ids=["closed", "not_json", "not_a_dict"],
)
async def test_bad_connection(
    database: Database, text: str | None, error: type[RointeError]
) -> None:
    """A closed connection or invalid data is an error, not a wait."""

    async def script(socket: Socket) -> None:
        if text is None:
            await socket.close()
        else:
            await socket.send_str(text)

    database.scripts = [script]

    with pytest.raises(error):
        await merge(database)


async def test_keepalive_frame(database: Database) -> None:
    """A lone "0" is a keepalive, not a message in zero parts."""

    async def script(socket: Socket) -> None:
        await socket.send_str("0")
        await socket.send_json(HELLO)
        for request_id in (1, 2):
            await database.receive(socket)
            await socket.send_str("0")
            await socket.send_json(answer(request_id))

    database.scripts = [script]
    await merge(database)
    assert database.received == [AUTH, MERGE]


async def test_slow_close(database: Database) -> None:
    """An accepted write is a success, however long the server takes to close."""

    async def script(socket: Socket) -> None:
        await socket.send_json(HELLO)
        for request_id in (1, 2):
            await database.receive(socket)
            await socket.send_json(answer(request_id))
        await asyncio.sleep(0.6)

    database.scripts = [script]
    with (
        patch("rointesdk.firebase.REQUEST_TIMEOUT_SECONDS", 0.3),
        patch("rointesdk.firebase.CLOSE_TIMEOUT_SECONDS", 0.4),
    ):
        await merge(database)


@pytest.mark.parametrize("status", ["permission_denied", "expired_token"])
async def test_refused_access(database: Database, status: str) -> None:
    """The caller can tell a refused session from other errors."""

    async def script(socket: Socket) -> None:
        await socket.send_json(HELLO)
        await database.receive(socket)
        await socket.send_json(answer(1, status))

    database.scripts = [script]
    with pytest.raises(RointeAccessError):
        await merge(database)


async def test_timeout(database: Database) -> None:
    """A server that doesn't answer doesn't block the command."""

    async def script(socket: Socket) -> None:
        await socket.receive()

    database.scripts = [script]

    with (
        patch("rointesdk.firebase.REQUEST_TIMEOUT_SECONDS", 0.05),
        pytest.raises(RointeConnectionError, match="TimeoutError"),
    ):
        await merge(database)
