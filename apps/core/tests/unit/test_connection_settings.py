"""core's settings for saved connections: the secrets key, the private hosts
of the http sign-in exemption and GOAT's own storage hosts.

The module-level ``settings`` is built at import, so these tests construct
the ``Settings`` class directly.
"""

import pytest
from core.core.config import HOSTED_ARTWORK_URL, Settings
from cryptography.fernet import Fernet
from goatlib.secrets import SecretBox

_ENV_UNDER_TEST = [
    "CONNECTION_SECRETS_KEY",
    "CONNECTION_PRIVATE_HOSTS",
    "RASTER_PRIVATE_HOSTS",
    "S3_PUBLIC_ENDPOINT_URL",
    "ASSETS_URL",
    "STATIC_ASSETS_URL",
    "ASSETS_S3_ENDPOINT_URL",
    "ASSETS_SERVED_BY_CORE",
    "AWS_S3_ASSETS_BUCKET",
    "AWS_REGION",
]


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _ENV_UNDER_TEST:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AUTH", "false")
    monkeypatch.setenv("POSTGRES_SERVER", "localhost")
    monkeypatch.setenv("POSTGRES_USER", "goat")
    monkeypatch.setenv("POSTGRES_PASSWORD", "goat")
    monkeypatch.setenv("POSTGRES_DB", "goat")


def test_no_secrets_key_means_no_box() -> None:
    settings = Settings()
    assert settings.CONNECTION_SECRETS_KEY.get_secret_value() == ""
    assert settings.connection_secret_box() is None


def test_secrets_keys_newest_first(monkeypatch: pytest.MonkeyPatch) -> None:
    old, new = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    token = SecretBox([old]).encrypt({"key": "k"})
    monkeypatch.setenv("CONNECTION_SECRETS_KEY", f" {new} , {old} ")
    box = Settings().connection_secret_box()
    assert box is not None
    # Reads with either key, writes with the first.
    assert box.decrypt(token) == {"key": "k"}
    assert SecretBox([new]).decrypt(box.rotate(token)) == {"key": "k"}
    # Never printed with the settings.
    assert new not in repr(Settings())


@pytest.mark.parametrize("raw", ["not-a-key", ",", f"{'a' * 44},"])
def test_a_malformed_secrets_key_refuses_to_start(
    monkeypatch: pytest.MonkeyPatch, raw: str
) -> None:
    monkeypatch.setenv("CONNECTION_SECRETS_KEY", raw)
    with pytest.raises(ValueError, match="CONNECTION_SECRETS_KEY") as error:
        Settings()
    assert raw not in str(error.value) or raw == ","


def test_private_hosts_canonical(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "CONNECTION_PRIVATE_HOSTS", "Geo.Example.org, ,[FD00::1],maps.example.org."
    )
    assert Settings().connection_private_hosts() == frozenset(
        {"geo.example.org", "fd00::1", "maps.example.org"}
    )


def test_private_hosts_never_read_the_raster_setting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RASTER_PRIVATE_HOSTS", "minio.example.org")
    assert Settings().connection_private_hosts() == frozenset()


def test_goat_storage_hosts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("S3_PUBLIC_ENDPOINT_URL", "https://S3.example.org")
    monkeypatch.setenv("ASSETS_URL", "https://assets.example.org/goat/")
    monkeypatch.setenv("STATIC_ASSETS_URL", "https://cdn.example.com/static")
    hosts = Settings().goat_storage_hosts()
    hosted = HOSTED_ARTWORK_URL.split("//", 1)[1]
    assert hosts == frozenset(
        {"s3.example.org", "assets.example.org", "cdn.example.com", hosted}
    )


def test_goat_storage_hosts_skip_unset_values() -> None:
    hosts = Settings().goat_storage_hosts()
    # ASSETS_URL defaults to the AWS bucket's own URL.
    assert hosts == frozenset(
        {
            HOSTED_ARTWORK_URL.split("//", 1)[1],
            "goat-assets.s3.eu-central-1.amazonaws.com",
        }
    )
