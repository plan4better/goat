"""geoapi reads the repo-wide AUTH flag and refuses to start without Keycloak.

The module-level ``settings`` is built at import, so these tests construct
the ``Settings`` class directly.
"""

import pytest

from geoapi.config import Settings

ON = ["true", "True", "1", "yes", "on", ""]
OFF = ["false", "False", "0", "no", "off"]

_ENV = (
    "AUTH",
    "GEOAPI_AUTH",
    "KEYCLOAK_SERVER_URL",
    "GEOAPI_KEYCLOAK_SERVER_URL",
    "REALM_NAME",
    "GEOAPI_REALM_NAME",
    "GEOAPI_HIDDEN_FIELDS",
    "AUTH_ALLOWED_CLIENTS",
    "GEOAPI_AUTH_ALLOWED_CLIENTS",
    "CONNECTION_PRIVATE_HOSTS",
    "GEOAPI_CONNECTION_PRIVATE_HOSTS",
    "CONNECTION_SECRETS_KEY",
    "GEOAPI_CONNECTION_SECRETS_KEY",
    "RASTER_PRIVATE_HOSTS",
    "GEOAPI_RASTER_PRIVATE_HOSTS",
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _ENV:
        monkeypatch.delenv(name, raising=False)


@pytest.mark.parametrize("raw", ON)
def test_auth_on_spellings(monkeypatch: pytest.MonkeyPatch, raw: str) -> None:
    monkeypatch.setenv("AUTH", raw)
    monkeypatch.setenv("KEYCLOAK_SERVER_URL", "http://kc")
    assert Settings().AUTH is True


@pytest.mark.parametrize("raw", OFF)
def test_auth_off_spellings(monkeypatch: pytest.MonkeyPatch, raw: str) -> None:
    monkeypatch.setenv("AUTH", raw)
    assert Settings().AUTH is False


def test_auth_unset_is_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KEYCLOAK_SERVER_URL", "http://kc")
    assert Settings().AUTH is True


def test_auth_on_without_keycloak_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUTH", "true")
    with pytest.raises(ValueError, match="KEYCLOAK_SERVER_URL"):
        Settings()


def test_no_plan4better_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUTH", "false")
    assert "plan4better" not in Settings().KEYCLOAK_SERVER_URL


def test_keycloak_reads_bare_env_vars(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KEYCLOAK_SERVER_URL", "http://kc")
    monkeypatch.setenv("REALM_NAME", "goat")
    s = Settings()
    assert s.KEYCLOAK_SERVER_URL == "http://kc"
    assert s.REALM_NAME == "goat"


def test_prefixed_keycloak_override_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KEYCLOAK_SERVER_URL", "http://kc")
    monkeypatch.setenv("GEOAPI_KEYCLOAK_SERVER_URL", "http://geoapi-kc")
    assert Settings().KEYCLOAK_SERVER_URL == "http://geoapi-kc"


def test_hidden_fields_comma_format(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUTH", "false")
    monkeypatch.setenv("GEOAPI_HIDDEN_FIELDS", "bbox, $minx,,$maxy")
    assert Settings().HIDDEN_FIELDS == {"bbox", "$minx", "$maxy"}


def test_hidden_fields_json_format(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUTH", "false")
    monkeypatch.setenv("GEOAPI_HIDDEN_FIELDS", '["bbox", "$minx"]')
    assert Settings().HIDDEN_FIELDS == {"bbox", "$minx"}


def test_hidden_fields_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUTH", "false")
    assert Settings().HIDDEN_FIELDS == {"bbox", "$minx", "$miny", "$maxx", "$maxy"}


@pytest.mark.parametrize("name", ["GEOAPI_ENFORCE_READ_AUTHZ", "ENFORCE_READ_AUTHZ"])
def test_read_authz_enforcement_reads_both_names(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """The Helm chart sets the bare name; it must not be silently ignored."""
    monkeypatch.setenv("KEYCLOAK_SERVER_URL", "http://kc")
    monkeypatch.setenv(name, "true")
    assert Settings().ENFORCE_READ_AUTHZ is True


def test_read_authz_enforcement_is_off_unless_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("KEYCLOAK_SERVER_URL", "http://kc")
    monkeypatch.delenv("GEOAPI_ENFORCE_READ_AUTHZ", raising=False)
    monkeypatch.delenv("ENFORCE_READ_AUTHZ", raising=False)
    assert Settings().ENFORCE_READ_AUTHZ is False


def test_allowed_clients_default_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUTH", "false")
    assert Settings().AUTH_ALLOWED_CLIENTS == ""


def test_allowed_clients_reads_the_bare_name(monkeypatch: pytest.MonkeyPatch) -> None:
    """One name for every service: the GEOAPI_ prefix does not apply."""
    monkeypatch.setenv("AUTH", "false")
    monkeypatch.setenv("AUTH_ALLOWED_CLIENTS", "goat-web,goat-scripts")
    assert Settings().AUTH_ALLOWED_CLIENTS == "goat-web,goat-scripts"


def test_connection_private_hosts_separate(monkeypatch: pytest.MonkeyPatch) -> None:
    """Connections read only their own list, never the raster list (which
    names GOAT's internal object store), and never a union of both."""
    monkeypatch.setenv("AUTH", "false")
    monkeypatch.setenv("CONNECTION_PRIVATE_HOSTS", "a.example.org")
    monkeypatch.setenv("RASTER_PRIVATE_HOSTS", "garage")
    settings = Settings()
    assert settings.connection_private_hosts == {"a.example.org"}
    assert settings.raster_private_hosts == ("garage",)


def test_connection_private_hosts_in_canonical_form(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AUTH", "false")
    monkeypatch.setenv("CONNECTION_PRIVATE_HOSTS", " Map.Example.org., [FD00::1],,")
    assert Settings().connection_private_hosts == frozenset(
        {"map.example.org", "fd00::1"}
    )


def test_connection_settings_default_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUTH", "false")
    monkeypatch.setenv("RASTER_PRIVATE_HOSTS", "garage")
    settings = Settings()
    assert settings.connection_private_hosts == frozenset()
    assert settings.CONNECTION_SECRETS_KEY.get_secret_value() == ""


def test_connection_secrets_key_reads_the_bare_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Core encrypts with the same key: one name for every service, and the
    key never shows in the settings' text."""
    monkeypatch.setenv("AUTH", "false")
    monkeypatch.setenv("CONNECTION_SECRETS_KEY", "new-key,old-key")
    settings = Settings()
    assert settings.CONNECTION_SECRETS_KEY.get_secret_value() == "new-key,old-key"
    assert "new-key" not in repr(settings)
    assert "new-key" not in str(settings)
