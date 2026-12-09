"""A job's credentials arrive as a single-use grant: sealed by processes with
a one-time key, redeemed once by the job, entered into the job's own process.

The database login and the storage keys go into the job's environment, where
every tool reads them through ``ToolSettings.from_env``; the connection's
sign-in stays in the module, for ``current_signin``.
"""

import json
import os
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from goatlib import grants
from goatlib.grants import (
    DbLogin,
    GrantBundle,
    GrantError,
    GrantExpired,
    GrantMissing,
    GrantRefused,
    GrantUnavailable,
    SignIn,
    StorageCredentials,
    current_signin,
    decode_key,
    encode_key,
    enter_grant,
    new_key,
    redeem,
    seal,
    unseal,
)
from goatlib.tools.base import ToolSettings

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
JOB_USER = "goat_job_0123456789ab"
JOB_PASSWORD = "s3cr3t-pw-91"
PROCESSES = "http://processes.example.org"
GRANT_ID = "0b6f7c1e-3d2a-4f8e-9a1b-2c3d4e5f6a7b"
#: The hosts processes seals a sign-in to.
HOSTS = ("geo.example.org",)

#: Every name ``enter_grant`` may write, so each test starts and ends with
#: the environment it found.
_GRANT_ENV = (
    "POSTGRES_USER",
    "POSTGRES_PASSWORD",
    "POSTGRES_ROLE",
    "POSTGRES_DATABASE_URI",
    "S3_ACCESS_KEY_ID",
    "S3_SECRET_ACCESS_KEY",
    "S3_SESSION_TOKEN",
    "CATALOG_S3_ACCESS_KEY_ID",
    "CATALOG_S3_SECRET_ACCESS_KEY",
)


@pytest.fixture(autouse=True)
def job_process(monkeypatch: pytest.MonkeyPatch) -> None:
    """A job process holding no grant and no credentials of its own."""
    for name in _GRANT_ENV:
        # setenv first, so teardown also removes a name that was absent
        # (delenv records nothing for an absent name), which enter_grant
        # would otherwise leave in the environment of every later test.
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    monkeypatch.setattr(grants, "_entered", None)
    monkeypatch.setenv("PROCESSES_INTERNAL_URL", PROCESSES)
    monkeypatch.setenv("WM_TOKEN", "wm-token")


def bundle(
    connection_id: str | None = "c",
    signin: SignIn | None = None,
    storage: StorageCredentials | None = None,
) -> GrantBundle:
    return GrantBundle(
        connection_id=connection_id,
        signin=signin,
        db=DbLogin(user=JOB_USER, password=JOB_PASSWORD, valid_until=NOW),
        storage=storage,
    )


class FakeRedeem:
    """Stands in for ``redeem``: answers ``answer`` and records each call."""

    def __init__(self) -> None:
        self.answer = bundle()
        self.calls: list[dict[str, Any]] = []

    def __call__(self, grant_id: str, grant_key: str, **kwargs: Any) -> GrantBundle:
        decode_key(grant_key)
        self.calls.append({"grant_id": grant_id, **kwargs})
        return self.answer


@pytest.fixture
def fake_redeem(monkeypatch: pytest.MonkeyPatch) -> FakeRedeem:
    fake = FakeRedeem()
    monkeypatch.setattr(grants, "redeem", fake)
    return fake


# Sealing


def test_seal_round_trip() -> None:
    k = new_key()
    b = GrantBundle(
        connection_id="c",
        signin=SignIn(auth_kind="basic", username="u", password="p", hosts=HOSTS),
        db=None,
        storage=None,
    )
    assert unseal(seal(b, k, grant_id="g"), k, grant_id="g") == b


def test_seal_round_trip_with_everything() -> None:
    k = new_key()
    catalog = StorageCredentials(
        access_key_id="cat-id",
        secret_access_key="cat-secret",
        session_token=None,
        expires_at=NOW,
        bucket="catalog",
        prefixes=["catalog/"],
    )
    b = bundle(
        signin=SignIn(
            auth_kind="api_key",
            key="k-1",
            key_in="header",
            key_name="X-Key",
            hosts=HOSTS,
            https_only=True,
        ),
        storage=StorageCredentials(
            access_key_id="id",
            secret_access_key="secret",
            session_token="token",
            expires_at=NOW + timedelta(hours=1),
            bucket="goat",
            prefixes=["goat/users/u/", "goat/tmp/u/"],
            catalog=catalog,
        ),
    )
    assert unseal(seal(b, k, grant_id="g"), k, grant_id="g") == b


def test_other_grant_id_refused() -> None:
    k = new_key()
    b = bundle()
    with pytest.raises(GrantRefused):
        unseal(seal(b, k, grant_id="g1"), k, grant_id="g2")


def test_other_key_or_tampered_ciphertext_refused() -> None:
    k = new_key()
    sealed = seal(bundle(), k, grant_id="g")
    with pytest.raises(GrantRefused):
        unseal(sealed, new_key(), grant_id="g")
    tampered = sealed[:-1] + bytes([sealed[-1] ^ 1])
    with pytest.raises(GrantRefused):
        unseal(tampered, k, grant_id="g")
    with pytest.raises(GrantRefused):
        unseal(b"short", k, grant_id="g")


def test_each_seal_uses_a_fresh_nonce() -> None:
    k = new_key()
    assert seal(bundle(), k, grant_id="g") != seal(bundle(), k, grant_id="g")


def test_sealed_bundle_holds_no_plaintext() -> None:
    sealed = seal(bundle(), new_key(), grant_id="g")
    assert JOB_PASSWORD.encode() not in sealed
    assert JOB_USER.encode() not in sealed


def test_key_encoding() -> None:
    k = new_key()
    assert len(k) == 32
    text = encode_key(k)
    assert "=" not in text
    assert decode_key(text) == k
    with pytest.raises(ValueError):
        decode_key(encode_key(b"x" * 16))
    with pytest.raises(ValueError):
        decode_key("not base64 at all!")


def test_repr_has_no_secret() -> None:
    assert "s3cr3t-pw-91" not in repr(
        SignIn(auth_kind="basic", username="u", password="s3cr3t-pw-91", hosts=HOSTS)
    )
    assert "k3y-77-zz" not in repr(
        SignIn(auth_kind="api_key", key="k3y-77-zz", hosts=HOSTS)
    )
    assert "s3cr3t-pw-91" not in repr(
        DbLogin(user="goat_job_0123456789ab", password="s3cr3t-pw-91", valid_until=NOW)
    )
    storage = StorageCredentials(
        access_key_id="id",
        secret_access_key="st0r3-s3cr3t-55",
        session_token="s3ss10n-t0k3n-66",
        expires_at=NOW,
        bucket="goat",
        prefixes=[],
    )
    assert "st0r3-s3cr3t-55" not in repr(storage)
    assert "s3ss10n-t0k3n-66" not in repr(storage)


# Redemption


def redeem_against(status: int, body: Any = None) -> tuple[list[httpx.Request], Any]:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status, json=body)

    return seen, httpx.MockTransport(handler)


def test_redeem_returns_the_unsealed_bundle() -> None:
    import base64

    k = new_key()
    b = bundle()
    ciphertext = base64.b64encode(seal(b, k, grant_id="g")).decode()
    seen, transport = redeem_against(200, {"ciphertext": ciphertext})
    got = redeem(
        "g",
        encode_key(k),
        processes_url=PROCESSES + "/",
        wm_token="wm-token",
        _transport=transport,
    )
    assert got == b
    [request] = seen
    assert request.method == "POST"
    assert str(request.url) == f"{PROCESSES}/internal/grants/g/redeem"
    assert request.headers["Authorization"] == "Bearer wm-token"


@pytest.mark.parametrize(
    ("status", "error"),
    [(404, GrantUnavailable), (410, GrantExpired), (403, GrantRefused)],
)
def test_redeem_maps_statuses(status: int, error: type[GrantError]) -> None:
    seen, transport = redeem_against(status, {"reason": "expired"})
    with pytest.raises(error):
        redeem(
            "g",
            encode_key(new_key()),
            processes_url=PROCESSES,
            wm_token="wm-token",
            _transport=transport,
        )
    [request] = seen
    assert request.headers["Authorization"] == "Bearer wm-token"
    assert str(request.url) == "http://processes.example.org/internal/grants/g/redeem"


def test_redeem_other_failures_name_no_body() -> None:
    _, transport = redeem_against(500, {"detail": "leaky-body-text"})
    with pytest.raises(GrantError) as failed:
        redeem(
            "g",
            encode_key(new_key()),
            processes_url=PROCESSES,
            wm_token="wm-token",
            _transport=transport,
        )
    assert type(failed.value) is GrantError
    assert "leaky-body-text" not in str(failed.value)
    assert "500" in str(failed.value)


def test_redeem_with_another_key_refused() -> None:
    import base64

    sealed = base64.b64encode(seal(bundle(), new_key(), grant_id="g")).decode()
    _, transport = redeem_against(200, {"ciphertext": sealed})
    with pytest.raises(GrantRefused):
        redeem(
            "g",
            encode_key(new_key()),
            processes_url=PROCESSES,
            wm_token="wm-token",
            _transport=transport,
        )


# Entering the grant in the job


def test_enter_grant_sets_environment(
    monkeypatch: pytest.MonkeyPatch, fake_redeem: FakeRedeem
) -> None:
    monkeypatch.setenv("POSTGRES_DATABASE_URI", "postgresql://postgres:pw@db/goat")
    k = new_key()
    entered = enter_grant(GRANT_ID, encode_key(k))
    assert entered == bundle()
    assert os.environ["POSTGRES_USER"] == "goat_job_0123456789ab"
    assert os.environ["POSTGRES_PASSWORD"] == JOB_PASSWORD
    assert os.environ["POSTGRES_ROLE"] == "goat_job"
    assert "POSTGRES_DATABASE_URI" not in os.environ
    # Without storage in the grant, no storage keys are set.
    assert "S3_ACCESS_KEY_ID" not in os.environ
    [call] = fake_redeem.calls
    assert call == {
        "grant_id": GRANT_ID,
        "processes_url": PROCESSES,
        "wm_token": "wm-token",
    }


def test_enter_grant_sets_storage_keys(
    monkeypatch: pytest.MonkeyPatch, fake_redeem: FakeRedeem
) -> None:
    monkeypatch.setenv("S3_SESSION_TOKEN", "stale-token")
    fake_redeem.answer = bundle(
        storage=StorageCredentials(
            access_key_id="job-id",
            secret_access_key="job-secret",
            session_token=None,
            expires_at=NOW,
            bucket="goat",
            prefixes=["goat/users/u/"],
            catalog=StorageCredentials(
                access_key_id="cat-id",
                secret_access_key="cat-secret",
                session_token=None,
                expires_at=NOW,
                bucket="catalog",
                prefixes=[""],
            ),
        )
    )
    enter_grant(GRANT_ID, encode_key(new_key()))
    assert os.environ["S3_ACCESS_KEY_ID"] == "job-id"
    assert os.environ["S3_SECRET_ACCESS_KEY"] == "job-secret"
    assert "S3_SESSION_TOKEN" not in os.environ
    assert os.environ["CATALOG_S3_ACCESS_KEY_ID"] == "cat-id"
    assert os.environ["CATALOG_S3_SECRET_ACCESS_KEY"] == "cat-secret"


def test_ducklake_uri_from_login(
    monkeypatch: pytest.MonkeyPatch, fake_redeem: FakeRedeem
) -> None:
    monkeypatch.setenv("POSTGRES_SERVER", "pooler")
    monkeypatch.setenv("DUCKLAKE_POSTGRES_SERVER", "lake")
    monkeypatch.setattr(
        ToolSettings, "_windmill_variable", classmethod(lambda c, n: None)
    )
    enter_grant(GRANT_ID, encode_key(new_key()))
    uri = ToolSettings.from_env().ducklake_postgres_uri
    assert "@lake:" in uri
    assert "goat_job_0123456789ab:" in uri
    assert "pooler" not in uri


def test_enter_grant_without_grant_or_password_refuses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("POSTGRES_PASSWORD", raising=False)
    with pytest.raises(GrantMissing):
        enter_grant(None, None)


def test_enter_grant_without_grant_keeps_static_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A maintenance or print job, or a dev stack: its own credentials."""
    monkeypatch.setenv("POSTGRES_PASSWORD", "static")
    assert enter_grant(None, None) is None
    assert os.environ["POSTGRES_PASSWORD"] == "static"


@pytest.mark.parametrize(("grant_id", "grant_key"), [("g", None), (None, "k")])
def test_enter_grant_with_half_a_grant_refuses(
    monkeypatch: pytest.MonkeyPatch, grant_id: str | None, grant_key: str | None
) -> None:
    monkeypatch.setenv("POSTGRES_PASSWORD", "static")
    with pytest.raises(GrantMissing):
        enter_grant(grant_id, grant_key)


def test_enter_grant_without_processes_address_fails(
    monkeypatch: pytest.MonkeyPatch, fake_redeem: FakeRedeem
) -> None:
    monkeypatch.delenv("PROCESSES_INTERNAL_URL")
    with pytest.raises(GrantError, match="PROCESSES_INTERNAL_URL"):
        enter_grant(GRANT_ID, encode_key(new_key()))


def test_current_signin_other_connection(
    fake_redeem: FakeRedeem,
) -> None:
    signin = SignIn(auth_kind="basic", username="u", password="p", hosts=HOSTS)
    fake_redeem.answer = bundle(connection_id="A", signin=signin)
    enter_grant(GRANT_ID, encode_key(new_key()))
    assert current_signin("A") == signin
    with pytest.raises(GrantRefused, match="another connection"):
        current_signin("B")


def test_current_signin_of_a_grant_without_one(
    fake_redeem: FakeRedeem,
) -> None:
    fake_redeem.answer = bundle(connection_id=None, signin=None)
    enter_grant(GRANT_ID, encode_key(new_key()))
    assert current_signin("A") == SignIn(auth_kind="none")


def test_current_signin_without_a_grant() -> None:
    with pytest.raises(GrantMissing):
        current_signin("A")


def test_bundle_json_is_what_seal_encrypts() -> None:
    """The plaintext is the bundle's JSON; the secrets are in it (so the job
    gets them) while the repr keeps them out."""
    b = bundle(
        signin=SignIn(auth_kind="basic", username="u", password="pw-x", hosts=HOSTS)
    )
    assert json.loads(b.model_dump_json())["signin"]["password"] == "pw-x"
    assert "pw-x" not in repr(b)


def test_a_sign_in_names_its_hosts() -> None:
    """A sign-in without the hosts it may go to does not validate, so a
    grant sealed without them does not open."""
    with pytest.raises(ValueError):
        SignIn(auth_kind="basic", username="u", password="p")
    with pytest.raises(ValueError):
        SignIn(auth_kind="api_key", key="k", hosts=("",))
    assert SignIn(auth_kind="none").hosts == ()
    k = new_key()
    # Built without validation, as a sealer that forgot the hosts would.
    unsealed = GrantBundle.model_construct(
        connection_id="c",
        signin=SignIn.model_construct(
            auth_kind="basic", username="u", password="p", hosts=(), https_only=False
        ),
        db=None,
        storage=None,
    )
    with pytest.raises(GrantRefused):
        unseal(seal(unsealed, k, grant_id="g"), k, grant_id="g")


@pytest.mark.parametrize(
    ("address", "https_only", "sealed"),
    [
        ("https://geo.example.org/wfs", True, True),
        ("https://GEO.example.org:8443/wfs", True, True),
        ("http://geo.example.org/wfs", True, False),
        ("http://geo.example.org/wfs", False, True),
        ("https://other.example.org/wfs", False, False),
        ("https://geo.example.org.other.example.org/wfs", False, False),
        ("https://geo.example.org@other.example.org/wfs", False, False),
        ("ftp://geo.example.org/wfs", False, False),
        ("not an address", False, False),
    ],
)
def test_sealed_for(address: str, https_only: bool, sealed: bool) -> None:
    signin = SignIn(
        auth_kind="basic",
        username="u",
        password="p",
        hosts=HOSTS,
        https_only=https_only,
    )
    assert signin.sealed_for(address) is sealed


def test_seal_refuses_a_short_key() -> None:
    """AES-GCM would take a 16 or 24 byte key; a grant key is 32 bytes."""
    for size in (16, 24):
        with pytest.raises(ValueError, match="not valid"):
            seal(bundle(), b"k" * size, grant_id="g")


@pytest.mark.parametrize("grant_id", ["../x", "not-a-uuid", "g/../../jobs/child"])
def test_enter_grant_refuses_an_id_that_is_no_uuid(
    fake_redeem: FakeRedeem, grant_id: str
) -> None:
    """The id becomes part of the redeem route's path."""
    with pytest.raises(GrantRefused, match="grant id"):
        enter_grant(grant_id, encode_key(new_key()))
    assert fake_redeem.calls == []


def test_decode_key_non_ascii_message() -> None:
    with pytest.raises(ValueError, match="^The grant key is not valid$"):
        decode_key("schlüssel-ä")
