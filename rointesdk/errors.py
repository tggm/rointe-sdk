"""Errors raised by the clients."""

from __future__ import annotations


class RointeError(Exception):
    """Base class of all errors raised by the SDK."""


class RointeAuthError(RointeError):
    """The email or password was rejected. Trying again will not help."""


class RointeAccountNotFoundError(RointeAuthError):
    """No account uses this email on this platform."""


class RointeConnectionError(RointeError):
    """Rointe could not be reached, or did not answer in time."""


class RointeResponseError(RointeError):
    """Rointe refused the request, or answered with something unexpected."""

    def __init__(self, message: str, status: int | None = None) -> None:  # noqa: B042
        """Initialize the error. status is the HTTP status, if there is one."""
        super().__init__(message)
        self.status = status


class RointeLoginError(RointeResponseError):
    """Rointe refused the login, for a reason other than the credentials."""


class RointeAccountNotMigratedError(RointeLoginError):
    """The account seems to be still on Rointe Connect, not on Rointe Nexa."""


class RointeAccessError(RointeResponseError):
    """The database refused the session, or its access to a device."""
