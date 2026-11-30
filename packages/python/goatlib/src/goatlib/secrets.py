"""Encryption of stored credentials, shared by every service that keeps any.

A Fernet token over a JSON object, so a stored secret may hold several fields
(a username and password, an API key, an AWS key pair). ``MultiFernet``
decrypts with any configured key and encrypts with the first, which is what
rotation needs: put the new key first, keep the old one behind it, re-encrypt
every stored value with ``rotate``, then drop the old key.

Each service reads its own key setting and hands the parsed keys to
``SecretBox``: ``ASSISTANT_SECRETS_KEY`` for the assistant's model
credentials, ``CONNECTION_SECRETS_KEY`` for saved connections. Stdlib and
``cryptography`` only, so core can import it without the geospatial stack.
"""

import json
from collections.abc import Mapping, Sequence
from typing import Self

from cryptography.fernet import Fernet, InvalidToken, MultiFernet


class CredentialsUnreadable(Exception):  # noqa: N818
    """The stored credentials cannot be decrypted with the configured keys."""


def parse_keys(raw: str | None) -> list[str]:
    """Split a comma separated key setting, newest first. Unset or blank gives []."""
    if not raw:
        return []
    return [key.strip() for key in raw.split(",") if key.strip()]


class SecretBox:
    def __init__(self, keys: Sequence[str]) -> None:
        if not keys:
            raise ValueError("SecretBox needs at least one key")
        self._fernet = MultiFernet([Fernet(key.encode()) for key in keys])

    @classmethod
    def from_keys(cls, keys: Sequence[str]) -> Self | None:
        return cls(keys) if keys else None

    def encrypt(self, data: Mapping[str, str]) -> str:
        payload = json.dumps(dict(data), sort_keys=True).encode()
        return self._fernet.encrypt(payload).decode()

    def decrypt(self, token: str) -> dict[str, str]:
        try:
            raw = self._fernet.decrypt(token.encode())
        except InvalidToken as exc:
            raise CredentialsUnreadable() from exc
        try:
            value = json.loads(raw)
        except ValueError as exc:
            raise CredentialsUnreadable() from exc
        if not isinstance(value, dict):
            raise CredentialsUnreadable()
        return {str(key): str(item) for key, item in value.items()}

    def rotate(self, token: str) -> str:
        try:
            return self._fernet.rotate(token.encode()).decode()
        except InvalidToken as exc:
            raise CredentialsUnreadable() from exc
