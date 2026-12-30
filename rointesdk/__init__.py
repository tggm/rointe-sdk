"""Python SDK for Rointe Connect, Rointe Lite and Rointe Nexa."""

from .client import RointeClient, RointePlatform, create_client
from .errors import (
    RointeAccessError,
    RointeAccountNotFoundError,
    RointeAuthError,
    RointeConnectionError,
    RointeError,
    RointeResponseError,
)

__version__ = "2.0.0b1"

__all__ = [
    "RointeAccessError",
    "RointeAccountNotFoundError",
    "RointeAuthError",
    "RointeClient",
    "RointeConnectionError",
    "RointeError",
    "RointePlatform",
    "RointeResponseError",
    "create_client",
]
