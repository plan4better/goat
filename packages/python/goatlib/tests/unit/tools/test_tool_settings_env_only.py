"""Credentials come from the job's own environment, never from Windmill.

A job's database login and storage keys are what its grant put into its
process environment (``goatlib.grants.enter_grant``); a Windmill variable
``f/goat/<name>`` must never override them, nor supply the connection key the
workers no longer hold. Every other setting may still be overridden by a
Windmill variable, and a variable that does not exist (404) is the normal case:
it is logged at debug, not as an error.
"""

import dataclasses
import logging
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from goatlib import grants
from goatlib.grants import DbLogin, GrantBundle, encode_key, enter_grant, new_key
from goatlib.tools import base
from goatlib.tools.base import ENV_ONLY, ToolSettings

pytestmark = pytest.mark.unit

JOB_USER = "goat_job_0123456789ab"


class FakeVariables:
    """Stands in for the Windmill variable lookup: answers ``value`` for
    every name, or ``values[name]`` once ``values`` is set; the names asked
    for are recorded."""

    def __init__(self, value: str) -> None:
        self.value = value
        self.values: dict[str, str] | None = None
        self.asked: list[str] = []

    def __call__(self, cls: type, name: str) -> str | None:
        self.asked.append(name)
        if self.values is not None:
            return self.values.get(name)
        return self.value


@pytest.fixture
def windmill_answers(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeVariables]:
    fake = FakeVariables("from-windmill")
    monkeypatch.setattr(ToolSettings, "_windmill_variable", classmethod(fake))
    yield fake


@pytest.fixture
def direct_wmill(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """``wmill``'s own variable lookups answer "from-windmill" and record the
    paths asked for, so a lookup that bypasses ``_windmill_variable`` (a
    plain ``wmill.get_variable`` call) is seen too."""
    import wmill
    import wmill.client

    asked: list[str] = []

    def get_variable(*args: Any) -> str:
        asked.append(str(args[-1]))
        return "from-windmill"

    monkeypatch.setattr(wmill, "get_variable", get_variable, raising=False)
    monkeypatch.setattr(wmill.client, "get_variable", get_variable, raising=False)
    monkeypatch.setattr(
        wmill.client.Windmill, "get_variable", get_variable, raising=False
    )
    return asked


@pytest.fixture
def job_process(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "POSTGRES_USER",
        "POSTGRES_PASSWORD",
        "POSTGRES_ROLE",
        "POSTGRES_DATABASE_URI",
        "S3_ACCESS_KEY_ID",
        "S3_SECRET_ACCESS_KEY",
        "S3_SESSION_TOKEN",
        "CATALOG_S3_ACCESS_KEY_ID",
        "CATALOG_S3_SECRET_ACCESS_KEY",
    ):
        # setenv first, so teardown also removes a name that was absent
        # (delenv records nothing for an absent name), which enter_grant
        # would otherwise leave in the environment of every later test.
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    monkeypatch.setattr(grants, "_entered", None)
    monkeypatch.setenv("PROCESSES_INTERNAL_URL", "http://processes.example.org")
    monkeypatch.setenv("WM_TOKEN", "wm-token")


def test_env_only_names() -> None:
    assert (
        frozenset(
            {
                "CONNECTION_SECRETS_KEY",
                "POSTGRES_USER",
                "POSTGRES_ROLE",
                "POSTGRES_PASSWORD",
                "POSTGRES_DATABASE_URI",
                "S3_ACCESS_KEY_ID",
                "S3_SECRET_ACCESS_KEY",
                "S3_SESSION_TOKEN",
                "CATALOG_S3_ACCESS_KEY_ID",
                "CATALOG_S3_SECRET_ACCESS_KEY",
                "SCHEMA",
                "CUSTOMER_SCHEMA",
                "DUCKLAKE_CATALOG_SCHEMA",
            }
        )
        == ENV_ONLY
    )


def test_schemas_never_from_windmill(
    monkeypatch: pytest.MonkeyPatch, windmill_answers: FakeVariables
) -> None:
    """The schemas a job works in are the ones its role's grants govern: a
    variable f/goat/SCHEMA (or the catalog schema's) never repoints it."""
    windmill_answers.values = {
        "SCHEMA": "elsewhere",
        "CUSTOMER_SCHEMA": "elsewhere",
        "DUCKLAKE_CATALOG_SCHEMA": "elsewhere_lake",
    }
    for name in ("SCHEMA", "CUSTOMER_SCHEMA", "DUCKLAKE_CATALOG_SCHEMA"):
        monkeypatch.delenv(name, raising=False)
    settings = ToolSettings.from_env()
    assert settings.customer_schema == "customer"
    assert settings.ducklake_catalog_schema == "ducklake"
    monkeypatch.setenv("SCHEMA", "goat_data")
    monkeypatch.setenv("DUCKLAKE_CATALOG_SCHEMA", "lake_meta")
    settings = ToolSettings.from_env()
    assert settings.customer_schema == "goat_data"
    assert settings.ducklake_catalog_schema == "lake_meta"
    assert not {"SCHEMA", "CUSTOMER_SCHEMA", "DUCKLAKE_CATALOG_SCHEMA"} & set(
        windmill_answers.asked
    )


def test_connections_key_never_from_windmill(
    monkeypatch: pytest.MonkeyPatch,
    windmill_answers: FakeVariables,
    direct_wmill: list[str],
) -> None:
    monkeypatch.delenv("CONNECTION_SECRETS_KEY", raising=False)
    assert ToolSettings._get_secret("CONNECTION_SECRETS_KEY") == ""
    for name in ENV_ONLY:
        monkeypatch.setenv(name, f"env-{name}")
        assert ToolSettings._get_secret(name) == f"env-{name}"
    assert not set(windmill_answers.asked) & ENV_ONLY
    assert not [path for path in direct_wmill if path.split("/")[-1] in ENV_ONLY]
    # Any other name is still looked up: the fake is live.
    assert ToolSettings._get_secret("GEOCODING_URL") == "from-windmill"
    assert windmill_answers.asked == ["GEOCODING_URL"]


def test_user_and_role_never_from_windmill(
    monkeypatch: pytest.MonkeyPatch,
    job_process: None,
    windmill_answers: FakeVariables,
) -> None:
    windmill_answers.values = {"POSTGRES_USER": "goat", "POSTGRES_ROLE": "goat"}
    login = DbLogin(user=JOB_USER, password="job-pw", valid_until=datetime.now(UTC))
    monkeypatch.setattr(
        grants,
        "redeem",
        lambda *a, **k: GrantBundle(
            connection_id=None, signin=None, db=login, storage=None
        ),
    )
    enter_grant("0b6f7c1e-3d2a-4f8e-9a1b-2c3d4e5f6a7b", encode_key(new_key()))
    settings = ToolSettings.from_env()
    assert settings.postgres_user == JOB_USER
    assert settings.postgres_password == "job-pw"
    assert settings.postgres_role == "goat_job"
    assert "POSTGRES_USER" not in windmill_answers.asked
    assert "POSTGRES_ROLE" not in windmill_answers.asked
    assert not set(windmill_answers.asked) & ENV_ONLY


def test_tool_settings_has_no_connections_key() -> None:
    assert "connection_secrets_key" not in {
        f.name for f in dataclasses.fields(ToolSettings)
    }


# The Windmill lookup


def windmill_answering(
    monkeypatch: pytest.MonkeyPatch, status: int, value: Any = None
) -> list[httpx.Request]:
    """A Windmill whose variable lookup answers ``status``."""
    from wmill.client import Windmill

    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if status == 200:
            return httpx.Response(200, json=value)
        return httpx.Response(status, text="Variable not found")

    client = Windmill(
        base_url="http://windmill.example.org", token="t", workspace="goat"
    )
    client.client = httpx.Client(
        base_url=client.base_url,
        headers=client.headers,
        transport=httpx.MockTransport(handler),
    )
    monkeypatch.setattr(base, "_windmill_client", lambda: client)
    return seen


def test_variable_404_is_quiet(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    seen = windmill_answering(monkeypatch, 404)
    monkeypatch.setenv("S3_FORCE_PATH_STYLE", "true")
    with caplog.at_level(logging.DEBUG):
        assert ToolSettings._get_secret("S3_FORCE_PATH_STYLE", "false") == "true"
    assert [str(r.url) for r in seen] == [
        "http://windmill.example.org/api/w/goat/variables/get_value/f/goat/S3_FORCE_PATH_STYLE"
    ]
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert [r for r in caplog.records if "S3_FORCE_PATH_STYLE" in r.getMessage()]


def test_variable_lookup_failure_is_an_error(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    windmill_answering(monkeypatch, 500)
    monkeypatch.setenv("GEOCODING_URL", "http://geocoder")
    with caplog.at_level(logging.DEBUG):
        assert ToolSettings._get_secret("GEOCODING_URL") == "http://geocoder"
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert [r.name for r in errors] == ["goatlib.tools.base"]
    assert "GEOCODING_URL" in errors[0].getMessage()


def test_variable_from_windmill_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    windmill_answering(monkeypatch, 200, "http://override")
    monkeypatch.setenv("GEOCODING_URL", "http://geocoder")
    assert ToolSettings._get_secret("GEOCODING_URL") == "http://override"


def test_env_only_name_skips_the_lookup(
    monkeypatch: pytest.MonkeyPatch, direct_wmill: list[str]
) -> None:
    seen = windmill_answering(monkeypatch, 200, "from-windmill")
    for name in ENV_ONLY:
        monkeypatch.setenv(name, "from-env")
        assert ToolSettings._get_secret(name) == "from-env"
    assert seen == []
    assert direct_wmill == []


def test_no_lookup_outside_windmill(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without a Windmill job's environment there is no client to ask."""
    for name in ("BASE_INTERNAL_URL", "WM_BASE_URL", "WM_WORKSPACE", "WM_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    assert base._windmill_client() is None
    monkeypatch.setenv("SCHEMA", "other")
    assert ToolSettings._get_secret("SCHEMA", "customer") == "other"


def test_windmill_logging_quiets_httpx() -> None:
    httpx_logger = logging.getLogger("httpx")
    before = httpx_logger.level
    try:
        base.SimpleToolRunner._configure_logging_for_windmill()
        assert httpx_logger.getEffectiveLevel() == logging.WARNING
    finally:
        httpx_logger.setLevel(before)


def test_postgres_role_in_connect_args() -> None:
    settings = ToolSettings(
        postgres_server="db",
        postgres_port=5432,
        postgres_user=JOB_USER,
        postgres_password="pw",
        postgres_db="goat",
        ducklake_postgres_uri="postgresql://db/goat",
        ducklake_catalog_schema="ducklake",
        ducklake_data_dir="/tmp/ducklake",
        postgres_role="goat_job",
    )
    assert settings.postgres_connect_args()["server_settings"]["role"] == "goat_job"
    pooled = dataclasses.replace(settings, postgres_transaction_pooler=True)
    assert "role" not in pooled.postgres_connect_args()["server_settings"]
    plain = dataclasses.replace(settings, postgres_role=None)
    assert "role" not in plain.postgres_connect_args()["server_settings"]


def test_s3_session_token_reaches_boto3(monkeypatch: pytest.MonkeyPatch) -> None:
    import boto3

    made: list[dict[str, Any]] = []
    monkeypatch.setattr(boto3, "client", lambda *a, **k: made.append(k))
    settings = ToolSettings(
        postgres_server="db",
        postgres_port=5432,
        postgres_user=JOB_USER,
        postgres_password="pw",
        postgres_db="goat",
        ducklake_postgres_uri="postgresql://db/goat",
        ducklake_catalog_schema="ducklake",
        ducklake_data_dir="/tmp/ducklake",
        s3_access_key_id="id",
        s3_secret_access_key="secret",
        s3_session_token="session",
    )
    settings.get_s3_client()
    settings.get_s3_public_client()
    assert [k["aws_session_token"] for k in made] == ["session", "session"]


def test_s3_session_token_from_env(
    monkeypatch: pytest.MonkeyPatch, windmill_answers: FakeVariables
) -> None:
    windmill_answers.values = {}
    monkeypatch.setenv("S3_SESSION_TOKEN", "session")
    assert ToolSettings.from_env().s3_session_token == "session"
    monkeypatch.setenv("S3_SESSION_TOKEN", "")
    assert ToolSettings.from_env().s3_session_token is None


def test_s3_session_token_reaches_duckdb() -> None:
    from goatlib.storage.s3_config import apply_duckdb_s3_settings

    executed: list[tuple[str, Any]] = []

    class Con:
        def execute(self, sql: str, params: Any = None) -> None:
            executed.append((sql, params))

    apply_duckdb_s3_settings(
        Con(),
        endpoint_url=None,
        access_key="id",
        secret_key="secret",
        session_token="session",
    )
    assert ("SET s3_session_token = ?", ["session"]) in executed
    executed.clear()
    apply_duckdb_s3_settings(Con(), endpoint_url=None, access_key="id", secret_key="s")
    assert not [sql for sql, _ in executed if "session_token" in sql]
