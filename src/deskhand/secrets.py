"""Credentials live in the macOS Keychain. A .env file still works as a fallback."""

import os

import keyring
from keyring.errors import KeyringError

from .config import settings

SERVICE = "Deskhand"
NAMES = ("GMAIL_ADDRESS", "GMAIL_APP_PASSWORD")


def _env_file() -> dict[str, str]:
    if not settings.env_file.exists():
        return {}
    pairs = (line.split("=", 1) for line in settings.env_file.read_text().splitlines()
             if "=" in line and not line.lstrip().startswith("#"))
    return {k.strip(): v.strip().strip("\"'") for k, v in pairs}


def get(name: str) -> str | None:
    if value := os.environ.get(name):
        return value
    try:
        if value := keyring.get_password(SERVICE, name):
            return value
    except KeyringError:
        pass
    return _env_file().get(name)


def put(name: str, value: str) -> None:
    keyring.set_password(SERVICE, name, value)


def source(name: str) -> str:
    """Where a credential comes from, without revealing it."""
    if os.environ.get(name):
        return "environment"
    try:
        if keyring.get_password(SERVICE, name):
            return "keychain"
    except KeyringError:
        pass
    return ".env file" if _env_file().get(name) else "missing"
