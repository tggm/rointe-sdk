"""Python SDK for Rointe Connect, Rointe Lite and Rointe Nexa."""

from .client import RointeClient, RointePlatform, create_client
from .errors import (
    RointeAccessError,
    RointeAccountNotFoundError,
    RointeAccountNotMigratedError,
    RointeAuthError,
    RointeConnectionError,
    RointeError,
    RointeLoginError,
    RointeResponseError,
)

__version__ = "2.0.0b1"

__all__ = [
    "RointeAccessError",
    "RointeAccountNotFoundError",
    "RointeAccountNotMigratedError",
    "RointeAuthError",
    "RointeClient",
    "RointeConnectionError",
    "RointeError",
    "RointeLoginError",
    "RointePlatform",
    "RointeResponseError",
    "create_client",
]
