"""processes' start: the job group and its grants, and the connection key
that must not sit in Windmill; plus the job login's CREATE ROLE text.

No database here: the integration tests (tests/integration/test_job_logins.py)
run the same functions against PostgreSQL.
"""

import base64
import hashlib
import hmac
import logging
from datetime import datetime, timezone
from typing import Any

import pytest

from processes import main
from processes.services import job_logins
from processes.services.job_logins import (
    JobCredentials,
    PgLogin,
    create_login_statements,
    prepare_job_roles,
    scram_verifier,
)

PASSWORD = "pl41n-t3xt-pa55w0rd"
UNTIL = datetime(2026, 12, 1, 13, 0, tzinfo=timezone.utc)


def test_login_password_not_in_statement() -> None:
    statements = create_login_statements(
        "goat_job_0123456789ab", PASSWORD, valid_until=UNTIL, group="goat_job"
    )
    text = "\n".join(statements)
    assert "SCRAM-SHA-256$4096:" in text
    assert PASSWORD not in text
    assert statements == [
        statements[0],
        """ALTER ROLE "goat_job_0123456789ab" SET role = 'goat_job'""",
    ]
    assert statements[0].startswith(
        """CREATE ROLE "goat_job_0123456789ab" LOGIN PASSWORD 'SCRAM-SHA-256$4096:"""
    )
    assert "VALID UNTIL '2026-12-01T13:00:00+00:00'" in statements[0]
    assert statements[0].endswith('IN ROLE "goat_job"')


def test_scram_verifier_matches_the_password() -> None:
    """RFC 5802 / 7677: the stored key is H(HMAC(salted, "Client Key"))."""
    verifier = scram_verifier(PASSWORD)
    method, rest = verifier.split("$", 1)
    iterations_salt, keys = rest.split("$")
    iterations, salt_b64 = iterations_salt.split(":")
    stored_b64, server_b64 = keys.split(":")
    assert method == "SCRAM-SHA-256" and iterations == "4096"
    salted = hashlib.pbkdf2_hmac(
        "sha256", PASSWORD.encode(), base64.b64decode(salt_b64), 4096
    )
    client_key = hmac.new(salted, b"Client Key", "sha256").digest()
    assert base64.b64decode(stored_b64) == hashlib.sha256(client_key).digest()
    assert (
        base64.b64decode(server_b64)
        == hmac.new(salted, b"Server Key", "sha256").digest()
    )
    assert scram_verifier(PASSWORD) != verifier  # a fresh salt each time


@pytest.mark.parametrize("name", ["", "Goat", "goat-job", 'a"b', "a b", "x" * 64])
def test_role_names_are_checked(name: str) -> None:
    with pytest.raises(ValueError):
        create_login_statements(name, PASSWORD, valid_until=UNTIL, group="goat_job")
    with pytest.raises(ValueError):
        create_login_statements(
            "goat_job_0123456789ab", PASSWORD, valid_until=UNTIL, group=name
        )


def test_job_credentials_default_to_a_login_only() -> None:
    assert JobCredentials() == JobCredentials(db=True, storage=None)


def test_login_repr_has_no_password() -> None:
    login = PgLogin("goat_job_admin", PASSWORD, "db", 5432, "goat")
    assert PASSWORD not in repr(login)


class _Calls:
    def __init__(self, fail: set[str] | None = None) -> None:
        self.fail = fail or set()
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def ensure_job_group(self, group: str, **kwargs: Any) -> bool:
        self.calls.append(("ensure_job_group", {"group": group, **kwargs}))
        if "ensure" in self.fail:
            raise OSError("admin unreachable")
        return "exists" not in self.fail

    async def admin_holds_group(self, group: str, **kwargs: Any) -> bool:
        self.calls.append(("admin_holds_group", {"group": group, **kwargs}))
        return "admin" not in self.fail

    async def run_job_grants(self, **kwargs: Any) -> None:
        self.calls.append(("run_job_grants", kwargs))
        if "grants" in self.fail:
            raise RuntimeError("goat_job_grants: boom")


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> _Calls:
    found = _Calls()
    _patch(monkeypatch, found)
    return found


def _patch(monkeypatch: pytest.MonkeyPatch, found: _Calls) -> None:
    monkeypatch.setattr(job_logins, "ensure_job_group", found.ensure_job_group)
    monkeypatch.setattr(job_logins, "admin_holds_group", found.admin_holds_group)
    monkeypatch.setattr(job_logins, "run_job_grants", found.run_job_grants)


ADMIN = PgLogin("goat_job_admin", "pw", "db", 5432, "goat")


async def test_start_creates_the_group_then_runs_the_grants(
    calls: _Calls, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(job_logins.settings, "DUCKLAKE_CATALOG_SCHEMA", "lake_x")
    await prepare_job_roles(admin=ADMIN)
    assert [name for name, _ in calls.calls] == ["ensure_job_group", "run_job_grants"]
    assert calls.calls[0][1]["group"] == "goat_job"
    assert calls.calls[1][1]["group"] == "goat_job"
    assert calls.calls[1][1]["catalog_schema"] == "lake_x"


async def test_start_without_a_role_admin_still_runs_the_grants(
    calls: _Calls, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(job_logins, "role_admin_login", lambda: None)
    with caplog.at_level(logging.INFO, logger=job_logins.__name__):
        await prepare_job_roles()
    assert [name for name, _ in calls.calls] == ["run_job_grants"]
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "JOB_ROLE_ADMIN_PASSWORD" in warnings[0].getMessage()


@pytest.mark.parametrize("fail", ["ensure", "grants"])
async def test_start_failures_are_logged_not_raised(
    fail: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    found = _Calls(fail={fail})
    _patch(monkeypatch, found)
    with caplog.at_level(logging.INFO, logger=job_logins.__name__):
        await prepare_job_roles(admin=ADMIN)
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1
    # Both steps were tried: a missing group does not stop the grants run.
    assert [name for name, _ in found.calls] == ["ensure_job_group", "run_job_grants"]


async def test_start_names_the_fix_when_the_admin_lacks_the_group(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The group exists but someone else made it: every job login would fail."""
    found = _Calls(fail={"exists", "admin"})
    _patch(monkeypatch, found)
    with caplog.at_level(logging.INFO, logger=job_logins.__name__):
        await prepare_job_roles(admin=ADMIN)
    errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert errors == [
        "goat_job_admin does not hold ADMIN on the goat_job role, so it cannot "
        "create job logins. As a superuser run: GRANT goat_job TO goat_job_admin "
        "WITH ADMIN OPTION"
    ]
    assert [name for name, _ in found.calls] == [
        "ensure_job_group",
        "admin_holds_group",
        "run_job_grants",
    ]


async def test_start_checks_nothing_more_when_it_created_the_group(
    calls: _Calls,
) -> None:
    await prepare_job_roles(admin=ADMIN)
    assert "admin_holds_group" not in [name for name, _ in calls.calls]


class _FakeWindmill:
    def __init__(self, value: str | None = None, error: Exception | None = None):
        self.value = value
        self.error = error
        self.asked: list[str] = []

    async def get_variable(self, path: str) -> str | None:
        self.asked.append(path)
        if self.error is not None:
            raise self.error
        return self.value


async def test_warns_on_windmill_key_variable(caplog: pytest.LogCaptureFixture) -> None:
    secret = "c2VjcmV0LWtleS12YWx1ZS0xMjM0NTY3ODkw"
    fake = _FakeWindmill(value=secret)
    with caplog.at_level(logging.INFO):
        await main.check_windmill_connection_key(fake)
    assert fake.asked == ["f/goat/CONNECTION_SECRETS_KEY"]
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1
    message = errors[0].getMessage()
    assert "f/goat/CONNECTION_SECRETS_KEY" in message
    assert secret not in caplog.text


async def test_no_windmill_key_variable_is_quiet(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.INFO):
        await main.check_windmill_connection_key(_FakeWindmill(value=None))
    assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []


async def test_windmill_unreachable_is_logged_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake = _FakeWindmill(error=RuntimeError("windmill down"))
    with caplog.at_level(logging.INFO):
        await main.check_windmill_connection_key(fake)
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1
    assert "f/goat/CONNECTION_SECRETS_KEY" in errors[0].getMessage()


async def test_a_failed_windmill_lookup_is_logged_once(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The real client logs its own failure (naming the variable) and
    raises; the check adds no second line."""
    client = main.windmill_client

    class Broken:
        workspace = "goat"

        def get(self, endpoint: str, raise_for_status: bool = True, **kwargs: object):
            raise RuntimeError("status 500")

    monkeypatch.setattr(client, "_get_client", lambda: Broken())
    with caplog.at_level(logging.INFO):
        await main.check_windmill_connection_key(client)
    errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1
    assert "f/goat/CONNECTION_SECRETS_KEY" in errors[0]
