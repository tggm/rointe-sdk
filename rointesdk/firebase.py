"""Firebase authentication and Realtime Database writes over WebSocket."""

from __future__ import annotations

import asyncio
import json
import re
import time
from typing import Any

import aiohttp

from .errors import (
    RointeAccessError,
    RointeAccountNotFoundError,
    RointeAuthError,
    RointeConnectionError,
    RointeResponseError,
)
from .settings import (
    AUTH_REFRESH_URL,
    REQUEST_TIMEOUT_SECONDS,
    TOKEN_EXPIRY_MARGIN_SECONDS,
)

CLOSE_TIMEOUT_SECONDS = 1

# Database answers that a new token can solve.
ACCESS_ERRORS = ("expired_token", "invalid_token", "permission_denied")

REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=REQUEST_TIMEOUT_SECONDS)

DATABASE_HOST = re.compile(r"[a-z0-9.-]+\.(firebasedatabase\.app|firebaseio\.com)", re.I)

# Firebase reasons that mean the email or password is wrong. Others, such as
# TOO_MANY_ATTEMPTS_TRY_LATER, are temporary and must not ask for a new password.
CREDENTIAL_ERRORS = (
    "INVALID_EMAIL",
    "INVALID_LOGIN_CREDENTIALS",
    "INVALID_PASSWORD",
    "MISSING_EMAIL",
    "MISSING_PASSWORD",
    "USER_DISABLED",
)


async def request_json(
    session: aiohttp.ClientSession, method: str, url: str, **kwargs: Any
) -> tuple[int, Any]:
    """Send a request. Return the status and the JSON body.

    The body of an error is None if it isn't JSON. A 200 without JSON raises an
    error, as None would look like Firebase's null: no data.
    """
    try:
        async with session.request(
            method, url, timeout=REQUEST_TIMEOUT, **kwargs
        ) as response:
            body = await response.read()
            status = response.status
    except (aiohttp.ClientError, TimeoutError) as err:
        # Not chained: the error can hold the URL, which carries the token.
        raise RointeConnectionError(f"Network error {type(err).__name__}") from None

    try:
        return status, json.loads(body)
    except ValueError as err:
        if status == 200:
            raise RointeResponseError("Rointe returned invalid JSON", status) from err
        return status, None


def is_expired_token(status: int, body: Any) -> bool:
    """Return True if a database answer can mean that the ID token expired.

    The database also answers 401 for data the account can't read, and a new
    token doesn't help with that.
    """
    reason = body.get("error") if isinstance(body, dict) else None
    return status == 401 and "permission denied" not in str(reason).lower()


def _error_reason(body: Any) -> str:
    """Return the reason in a Firebase error body."""
    if isinstance(body, dict) and isinstance(body.get("error"), dict):
        return str(body["error"].get("message") or "Bad Request")
    return "Bad Request"


class FirebaseAuth:
    """A Firebase session: logs in and keeps the ID token valid."""

    def __init__(self, session: aiohttp.ClientSession, login_url: str, key: str) -> None:
        """Initialize the session. login_url is the project's sign-in endpoint."""
        self._session = session
        self._login_url = login_url
        self._key = key

        self.id_token: str | None = None
        self.local_id: str | None = None
        self._refresh_token: str | None = None
        self._expires_at = 0.0

    @property
    def is_valid(self) -> bool:
        """Return True if the ID token is present and not about to expire."""
        return self.id_token is not None and time.monotonic() < self._expires_at

    async def login(self, email: str, password: str) -> None:
        """Log in with an email and password."""
        status, body = await request_json(
            self._session,
            "POST",
            self._login_url,
            params={"key": self._key},
            json={"email": email, "password": password, "returnSecureToken": True},
        )

        if status == 400:
            # Firebase explains why, e.g. "INVALID_PASSWORD" or "CODE : details".
            reason = _error_reason(body)
            code = reason.split(" ")[0]
            message = f"Authentication returned 400 ({reason})"
            if code == "EMAIL_NOT_FOUND":
                raise RointeAccountNotFoundError(message)
            if code in CREDENTIAL_ERRORS:
                raise RointeAuthError(message)
            raise RointeResponseError(message, status)

        if status != 200:
            raise RointeResponseError(f"Authentication returned {status}", status)

        try:
            self._store(body["idToken"], body["refreshToken"], body["expiresIn"])
            self.local_id = body["localId"]
        except (KeyError, TypeError, ValueError) as err:
            raise RointeResponseError("Authentication returned invalid data") from err

    def expire(self) -> None:
        """Renew the ID token before its next use."""
        self._expires_at = 0.0

    async def refresh(self) -> bool:
        """Renew the ID token. Return False if a new login is needed."""
        if not self._refresh_token:
            return False

        status, body = await request_json(
            self._session,
            "POST",
            AUTH_REFRESH_URL,
            params={"key": self._key},
            data={"grant_type": "refresh_token", "refresh_token": self._refresh_token},
        )

        if status >= 500:
            raise RointeResponseError(f"Token refresh returned {status}", status)
        if status != 200:
            return False

        try:
            self._store(body["id_token"], body["refresh_token"], body["expires_in"])
        except (KeyError, TypeError, ValueError) as err:
            raise RointeResponseError("Token refresh returned invalid data") from err
        return True

    def _store(self, id_token: str, refresh_token: str, expires_in: str) -> None:
        """Keep the tokens of a login or refresh."""
        lifetime = int(expires_in) - TOKEN_EXPIRY_MARGIN_SECONDS
        self.id_token = id_token
        self._refresh_token = refresh_token
        self._expires_at = time.monotonic() + lifetime


async def database_merge(
    session: aiohttp.ClientSession,
    host: str,
    namespace: str,
    id_token: str,
    path: str,
    values: dict[str, Any],
) -> None:
    """Merge values into a database path over WebSocket, in one atomic write.

    Raises RointeAccessError if the database refuses the token or the write.
    """
    deadline = asyncio.get_running_loop().time() + REQUEST_TIMEOUT_SECONDS
    try:
        # The server can ask to connect to another host, once.
        for _ in range(2):
            async with asyncio.timeout_at(deadline):
                socket = await session.ws_connect(
                    f"wss://{host}/.ws",
                    params={"v": "5", "ns": namespace},
                    timeout=aiohttp.ClientWSTimeout(ws_close=CLOSE_TIMEOUT_SECONDS),
                )
            try:
                async with asyncio.timeout_at(deadline):
                    connection = _DatabaseConnection(socket)
                    new_host = await connection.handshake()
                    if new_host is None:
                        await connection.request("auth", {"cred": id_token})
                        await connection.request("m", {"p": path, "d": values})
                        return
                    host = new_host
            finally:
                # Outside the deadline: closing must not fail an accepted write.
                await socket.close()
    except (aiohttp.ClientError, TimeoutError) as err:
        raise RointeConnectionError(f"Network error {type(err).__name__}") from None
    raise RointeResponseError("Too many database redirects")


class _DatabaseConnection:
    """The parts of the Realtime Database protocol needed to write."""

    def __init__(self, socket: aiohttp.ClientWebSocketResponse) -> None:
        self._socket = socket
        self._request_id = 0

    async def handshake(self) -> str | None:
        """Wait for the server's greeting. Return a host to use instead, if any."""
        while True:
            message = await self._receive()
            if message.get("t") != "c":
                continue
            control = message.get("d") or {}
            if control.get("t") == "h":
                return None
            if control.get("t") == "r":
                host = str(control.get("d"))
                # The ID token goes to this host next.
                if not DATABASE_HOST.fullmatch(host):
                    raise RointeResponseError("Unexpected database redirect")
                return host

    async def request(self, action: str, body: dict[str, Any]) -> None:
        """Send a request and wait until the server accepts it."""
        self._request_id += 1
        request = {"r": self._request_id, "a": action, "b": body}
        await self._socket.send_str(json.dumps({"t": "d", "d": request}))

        while True:
            message = await self._receive()
            answer = message.get("d")
            # Skip anything else, such as control messages.
            if (
                message.get("t") != "d"
                or not isinstance(answer, dict)
                or answer.get("r") != self._request_id
            ):
                continue
            status = (answer.get("b") or {}).get("s")
            if status in ACCESS_ERRORS:
                raise RointeAccessError(f"Database {action} returned {status}")
            if status != "ok":
                raise RointeResponseError(f"Database {action} returned {status}")
            return

    async def _receive(self) -> dict[str, Any]:
        """Return the next message. Long ones come in parts, after their number."""
        text = await self._receive_text()
        # A keepalive, not a number of parts.
        while text == "0":
            text = await self._receive_text()
        if text.isdigit():
            text = "".join([await self._receive_text() for _ in range(int(text))])
        try:
            message = json.loads(text)
        except ValueError as err:
            raise RointeResponseError("Database sent invalid data") from err
        if not isinstance(message, dict):
            raise RointeResponseError("Database sent invalid data")
        return message

    async def _receive_text(self) -> str:
        """Return the next text frame."""
        frame = await self._socket.receive()
        if frame.type is not aiohttp.WSMsgType.TEXT:
            raise RointeConnectionError("Database connection closed")
        return str(frame.data)
