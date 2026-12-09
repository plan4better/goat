"""`POST /internal/grants/{grant_id}/redeem`: the job's own token, once.

The answers are the ones goatlib's ``grants.redeem`` maps: 200 with the
ciphertext in standard base64, 403 refused (``GrantRefused``), 404 gone
(``GrantUnavailable``, which skips the job like an expiry), 410 expired
(``GrantExpired``). The store runs on ``FakeGrantPool`` (conftest).
"""

from __future__ import annotations

import base64
import logging
import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from goatlib.grants import decode_key, unseal

from processes.main import app
from processes.services import access, grants, job_logins
from processes.services.grants import attach_job, issue_grant
from processes.services.job_logins import JobCredentials

USER = uuid.UUID("7d0e3b0a-1f7a-4a59-9a0e-5c1d6f2b3a40")
JOB = "01a23228-9907-fb20-0dac-f60ba7077089"
# Shaped like a Windmill job token, which the auth-context middleware tries
# (and fails) to read as a Keycloak token on its way in.
TOKEN = "jwt_eyJhbGciOiJIUzI1NiJ9.eyJqb2JfaWQiOiJ4In0.c2lnbmF0dXJl"


@pytest.fixture
def pool(monkeypatch: pytest.MonkeyPatch, fake_grant_store: Any) -> Any:
    async def get_pool() -> Any:
        return fake_grant_store.pool

    async def job_of_token(token: str) -> str | None:
        return JOB if token == TOKEN else None

    monkeypatch.setattr(access, "get_pool", get_pool)
    monkeypatch.setattr(job_logins, "role_admin_login", lambda: None)
    monkeypatch.setattr(grants.windmill_client, "job_of_token", job_of_token)
    return fake_grant_store.pool


async def issued(pool: Any, job_id: str | None = JOB) -> grants.IssuedGrant:
    grant = await issue_grant(
        pool, connection_id=None, credentials=JobCredentials(), user_id=USER
    )
    if job_id:
        await attach_job(pool, grant.grant_id, job_id)
    return grant


def post(grant_id: object, headers: dict[str, str] | None = None) -> Any:
    return TestClient(app).post(
        f"/internal/grants/{grant_id}/redeem", headers=headers or {}
    )


async def test_redeem_returns_the_ciphertext_once(pool: Any) -> None:
    grant = await issued(pool)
    first = post(grant.grant_id, {"Authorization": f"Bearer {TOKEN}"})
    assert first.status_code == 200, first.text
    ciphertext = base64.b64decode(first.json()["ciphertext"], validate=True)
    bundle = unseal(ciphertext, decode_key(grant.key), grant_id=str(grant.grant_id))
    assert bundle.connection_id is None
    second = post(grant.grant_id, {"Authorization": f"Bearer {TOKEN}"})
    assert second.status_code == 404


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": ""},
        {"Authorization": "Bearer"},
        {"Authorization": f"Basic {TOKEN}"},
        {"Authorization": f"Bearer {TOKEN} extra"},
    ],
    ids=["none", "empty", "no token", "other scheme", "two tokens"],
)
async def test_redeem_without_token(pool: Any, headers: dict[str, str]) -> None:
    grant = await issued(pool)
    response = post(grant.grant_id, headers)
    assert response.status_code == 403
    assert response.json() == {"detail": "Not allowed"}
    assert grant.grant_id in pool.grants


async def test_redeem_with_another_jobs_token(pool: Any) -> None:
    grant = await issued(pool, job_id="01a23228-98ce-763f-9d7d-99c70a75df91")
    response = post(grant.grant_id, {"Authorization": f"Bearer {TOKEN}"})
    assert response.status_code == 403
    assert grant.grant_id in pool.grants


async def test_redeem_expired(pool: Any) -> None:
    grant = await issued(pool)
    pool.grants[grant.grant_id]["expired"] = True
    response = post(grant.grant_id, {"Authorization": f"Bearer {TOKEN}"})
    assert response.status_code == 410
    assert response.json() == {"reason": "expired"}
    assert grant.grant_id not in pool.grants


async def test_redeem_expired_with_another_jobs_token(pool: Any) -> None:
    """403, not 410: another job does not learn the grant expired, and the
    grant stays for its own job."""
    grant = await issued(pool, job_id="01a23228-98ce-763f-9d7d-99c70a75df91")
    pool.grants[grant.grant_id]["expired"] = True
    response = post(grant.grant_id, {"Authorization": f"Bearer {TOKEN}"})
    assert response.status_code == 403
    assert grant.grant_id in pool.grants


async def test_redeem_unknown_grant(pool: Any) -> None:
    response = post(uuid.uuid4(), {"Authorization": f"Bearer {TOKEN}"})
    assert response.status_code == 404


@pytest.mark.parametrize("grant_id", ["not-a-uuid", "..%2Fjobs%2Fchild", "1" * 40])
async def test_redeem_path_must_be_a_uuid(pool: Any, grant_id: str) -> None:
    response = post(grant_id, {"Authorization": f"Bearer {TOKEN}"})
    assert response.status_code in (404, 422)
    assert pool.statements == []


async def test_nothing_secret_is_logged(
    pool: Any, caplog: pytest.LogCaptureFixture
) -> None:
    grant = await issued(pool)
    caplog.set_level(logging.DEBUG)
    response = post(grant.grant_id, {"Authorization": f"Bearer {TOKEN}"})
    assert response.status_code == 200
    text = caplog.text
    assert TOKEN not in text
    assert grant.key not in text
    assert response.json()["ciphertext"] not in text


def test_route_is_not_in_the_api_description() -> None:
    paths = TestClient(app).get("/api/openapi.json").json()["paths"]
    assert not any(path.startswith("/internal") for path in paths)
