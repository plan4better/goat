"""Single-use grants: how a job gets its credentials.

processes submits every job that needs credentials together with a grant: a
bundle of the connection's sign-in, a database login of its own and storage
keys scoped to what it may touch, sealed (AES-GCM) with a one-time key. The
grant's id and key travel as the hidden job arguments ``_grant_id`` and
``_grant_key``; the ciphertext stays in processes' database. The job's
generated Windmill script calls ``enter_grant`` first: it redeems the grant
once against processes' internal route, presenting the job's own Windmill
token, and unseals it. The database login and the storage keys go into the
job process's environment, where every tool reads them through
``ToolSettings.from_env``; the sign-in stays in this module, for
``current_signin``, and never reaches the environment.

The grant id is the associated data of the seal, so a ciphertext only opens
under the grant it was issued as. Stdlib, pydantic and ``cryptography`` at
import, so processes and core can seal without the geospatial stack;
``httpx`` loads only to redeem.
"""

from __future__ import annotations

import base64
import binascii
import os
import secrets
import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Literal

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

if TYPE_CHECKING:
    import httpx

#: Bytes of the one-time key (AES-256) and of the nonce before the ciphertext.
KEY_BYTES = 32
NONCE_BYTES = 12


class GrantError(Exception):
    """A grant cannot be used."""


class GrantRefused(GrantError):  # noqa: N818
    """The grant does not open with this key, is bound to another job, or
    is for another connection."""


class GrantExpired(GrantError):  # noqa: N818
    """The grant expired before the job redeemed it: the job waited too long
    in the queue."""


class GrantUnavailable(GrantError):  # noqa: N818
    """No such grant: already redeemed, or deleted by housekeeping after it
    expired."""


class GrantMissing(GrantError):  # noqa: N818
    """The job was started without a grant and has no credentials of its own."""


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True)


class SignIn(_Frozen):
    """A connection's sign-in as the job uses it. The secrets stay out of
    the ``repr``.

    ``hosts`` is the seal processes puts on it: the hosts (as
    ``connections.inspect.service_host`` gives them) the sign-in may be sent
    to, and ``https_only`` refuses sending it over plain http (the entry's
    address is https). A sign-in without hosts does not validate, so a
    grant that names none cannot be opened."""

    auth_kind: Literal["none", "basic", "api_key"]
    username: str | None = None
    password: str | None = Field(default=None, repr=False)
    key: str | None = Field(default=None, repr=False)
    key_in: Literal["query", "header"] = "query"
    key_name: str = "apikey"
    hosts: tuple[str, ...] = ()
    https_only: bool = False

    @model_validator(mode="after")
    def _sealed_to_hosts(self) -> SignIn:
        if self.auth_kind != "none" and not any(self.hosts):
            # No value in the message: pydantic would quote the input.
            raise ValueError("a sign-in names the hosts it may be sent to")
        return self

    def sealed_for(self, address: str) -> bool:
        """Whether this sign-in may be sent with ``address``: its host is
        one of ``hosts``, and it is https when ``https_only``."""
        from urllib.parse import urlsplit

        from goatlib.connections.inspect import service_host

        host = service_host(address)
        if not host or host not in self.hosts:
            return False
        try:
            scheme = urlsplit(address).scheme.lower()
        except ValueError:
            return False
        return scheme == "https" or (scheme == "http" and not self.https_only)


class DbLogin(_Frozen):
    """The job's own database login, valid until ``valid_until``."""

    user: str
    password: str = Field(repr=False)
    role: str = "goat_job"
    valid_until: datetime


class StorageCredentials(_Frozen):
    """Storage keys scoped to ``prefixes`` of ``bucket``; ``catalog`` holds
    the keys for the catalog bucket when the job reads it."""

    access_key_id: str
    secret_access_key: str = Field(repr=False)
    session_token: str | None = Field(default=None, repr=False)
    expires_at: datetime
    bucket: str
    prefixes: list[str]
    catalog: StorageCredentials | None = None


class GrantBundle(_Frozen):
    """What a grant holds. ``connection_id`` names the connection the
    sign-in is for (None for a job without one)."""

    connection_id: str | None = None
    signin: SignIn | None = None
    db: DbLogin | None = None
    storage: StorageCredentials | None = None


def new_key() -> bytes:
    """A fresh one-time key."""
    return secrets.token_bytes(KEY_BYTES)


def encode_key(key: bytes) -> str:
    """The key as a job argument: urlsafe base64 without padding."""
    return base64.urlsafe_b64encode(key).rstrip(b"=").decode("ascii")


def decode_key(text: str) -> bytes:
    """The key from its job argument. ``ValueError`` for anything that is
    not the urlsafe base64 of ``KEY_BYTES`` bytes."""
    try:
        key = base64.b64decode(
            text + "=" * (-len(text) % 4), altchars=b"-_", validate=True
        )
    except ValueError:
        # binascii.Error and a non-ASCII text's UnicodeEncodeError alike.
        raise ValueError("The grant key is not valid") from None
    if len(key) != KEY_BYTES:
        raise ValueError("The grant key is not valid")
    return key


def seal(bundle: GrantBundle, key: bytes, *, grant_id: str) -> bytes:
    """The bundle encrypted with ``key``: a fresh nonce, then the AES-GCM
    ciphertext of its JSON, bound to ``grant_id`` as associated data.
    ``ValueError`` for a key of another length than ``KEY_BYTES`` (AES-GCM
    would also take a 16 or 24 byte key)."""
    if len(key) != KEY_BYTES:
        raise ValueError("The grant key is not valid")
    nonce = os.urandom(NONCE_BYTES)
    plaintext = bundle.model_dump_json().encode()
    return nonce + AESGCM(key).encrypt(nonce, plaintext, grant_id.encode())


def unseal(ciphertext: bytes, key: bytes, *, grant_id: str) -> GrantBundle:
    """The bundle ``seal`` encrypted. ``GrantRefused`` when the ciphertext
    does not open with ``key`` under ``grant_id``."""
    if len(ciphertext) <= NONCE_BYTES:
        raise GrantRefused("The grant cannot be opened")
    nonce, body = ciphertext[:NONCE_BYTES], ciphertext[NONCE_BYTES:]
    try:
        plaintext = AESGCM(key).decrypt(nonce, body, grant_id.encode())
    except (InvalidTag, ValueError):
        raise GrantRefused("The grant cannot be opened") from None
    try:
        return GrantBundle.model_validate_json(plaintext)
    except ValidationError:
        # The error would quote the plaintext.
        raise GrantRefused("The grant cannot be opened") from None


def redeem(
    grant_id: str,
    grant_key: str,
    *,
    processes_url: str,
    wm_token: str,
    timeout: float = 10.0,
    _transport: httpx.BaseTransport | None = None,
) -> GrantBundle:
    """Redeem the grant at processes with the job's Windmill token and
    unseal it. 404 ``GrantUnavailable``, 410 ``GrantExpired``, 403
    ``GrantRefused``; any other answer a ``GrantError`` that names the
    status only: no response body reaches an error or a log."""
    import httpx

    key = decode_key(grant_key)
    url = f"{processes_url.rstrip('/')}/internal/grants/{grant_id}/redeem"
    try:
        with httpx.Client(timeout=timeout, transport=_transport) as client:
            response = client.post(url, headers={"Authorization": f"Bearer {wm_token}"})
    except httpx.HTTPError as error:
        raise GrantError(
            f"Redeeming the grant failed: {type(error).__name__}"
        ) from None
    status = response.status_code
    if status == 404:
        raise GrantUnavailable("The grant is gone")
    if status == 410:
        raise GrantExpired("The grant expired")
    if status == 403:
        raise GrantRefused("The grant was refused")
    if status != 200:
        raise GrantError(f"Redeeming the grant failed with status {status}")
    try:
        ciphertext = base64.b64decode(response.json()["ciphertext"], validate=True)
    except (ValueError, KeyError, TypeError, binascii.Error):
        raise GrantError("Redeeming the grant returned no grant") from None
    return unseal(ciphertext, key, grant_id=grant_id)


#: The bundle this job process redeemed; None until ``enter_grant`` ran
#: with a grant.
_entered: GrantBundle | None = None


def _set_env(name: str, value: str | None) -> None:
    """Set ``name``, or remove it for None, so no stale value stays."""
    if value is None:
        os.environ.pop(name, None)
    else:
        os.environ[name] = value


def enter_grant(grant_id: str | None, grant_key: str | None) -> GrantBundle | None:
    """Redeem the job's grant and put its credentials into this process.

    Without a grant: None when the job has credentials of its own
    (``POSTGRES_PASSWORD`` in the environment: a ``maintenance`` or
    ``print`` job, a dev stack), else ``GrantMissing``. With one: redeemed
    at ``PROCESSES_INTERNAL_URL`` with ``WM_TOKEN``; the login becomes
    ``POSTGRES_USER``, ``POSTGRES_PASSWORD``, ``POSTGRES_ROLE``, and any
    ``POSTGRES_DATABASE_URI`` goes, so ``ToolSettings.from_env`` builds the
    DuckLake catalog URI from the login with its own rule; storage keys
    become ``S3_ACCESS_KEY_ID``, ``S3_SECRET_ACCESS_KEY``,
    ``S3_SESSION_TOKEN`` and, for the catalog bucket, the ``CATALOG_S3_*``
    pair. The sign-in stays here, for ``current_signin``.
    """
    global _entered
    _entered = None
    if grant_id is None and grant_key is None:
        # Empty counts as unset: Windmill passes whitelisted variables the
        # worker lacks as "".
        if os.environ.get("POSTGRES_PASSWORD"):
            return None
        raise GrantMissing("This job was started without its credentials")
    if not grant_id or not grant_key:
        raise GrantMissing("This job was started without its credentials")
    # The id goes into the redeem route's path: anything but a UUID could
    # aim the job's token at another internal route.
    try:
        grant_id = str(uuid.UUID(grant_id))
    except (ValueError, TypeError, AttributeError):
        raise GrantRefused("The grant id is not valid") from None
    processes_url = os.environ.get("PROCESSES_INTERNAL_URL")
    wm_token = os.environ.get("WM_TOKEN")
    if not processes_url:
        raise GrantError(
            "PROCESSES_INTERNAL_URL is not set: the grant cannot be redeemed"
        )
    if not wm_token:
        raise GrantError("WM_TOKEN is not set: the grant cannot be redeemed")
    try:
        decode_key(grant_key)
    except ValueError:
        raise GrantRefused("The grant key is not valid") from None

    bundle = redeem(grant_id, grant_key, processes_url=processes_url, wm_token=wm_token)

    if bundle.db is not None:
        _set_env("POSTGRES_USER", bundle.db.user)
        _set_env("POSTGRES_PASSWORD", bundle.db.password)
        _set_env("POSTGRES_ROLE", bundle.db.role)
        _set_env("POSTGRES_DATABASE_URI", None)
    if bundle.storage is not None:
        _set_env("S3_ACCESS_KEY_ID", bundle.storage.access_key_id)
        _set_env("S3_SECRET_ACCESS_KEY", bundle.storage.secret_access_key)
        _set_env("S3_SESSION_TOKEN", bundle.storage.session_token)
        catalog = bundle.storage.catalog
        if catalog is not None:
            _set_env("CATALOG_S3_ACCESS_KEY_ID", catalog.access_key_id)
            _set_env("CATALOG_S3_SECRET_ACCESS_KEY", catalog.secret_access_key)
    _entered = bundle
    return bundle


def current_signin(connection_id: str) -> SignIn:
    """The sign-in of the grant this job redeemed, for ``connection_id``.

    ``GrantMissing`` when the job holds no grant; ``GrantRefused`` when the
    grant is for another connection; ``SignIn(auth_kind="none")`` for a
    grant without a sign-in.
    """
    bundle = _entered
    if bundle is None:
        raise GrantMissing("This job holds no grant")
    if bundle.connection_id is None and bundle.signin is None:
        return SignIn(auth_kind="none")
    if bundle.connection_id != str(connection_id):
        raise GrantRefused("The grant is for another connection")
    return bundle.signin or SignIn(auth_kind="none")
