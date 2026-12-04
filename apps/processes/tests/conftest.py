"""Pytest configuration for Processes API tests."""

import os

# processes.config builds its settings at import and refuses AUTH on (the
# default) without a Keycloak server; this placeholder satisfies that check.
os.environ.setdefault("KEYCLOAK_SERVER_URL", "http://keycloak.test")


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _access_check_allows_everything(monkeypatch: pytest.MonkeyPatch) -> None:
    """The access check asks Postgres, which the mocked suite has not got.

    Tests of the check itself (test_access.py) replace this with their own
    answer; the SQL is tested against a real database in
    apps/core/tests/authz/test_processes_access_sql.py.
    """

    async def allow_all(user_id: object, entries: list) -> list:
        return []

    monkeypatch.setattr("processes.services.access.denied_references", allow_all)


@pytest.fixture(autouse=True)
def _no_layer_is_a_connection_copy(monkeypatch: pytest.MonkeyPatch) -> None:
    """The generic process route asks Postgres whether a `layer_update`
    names a connection copy; in the mocked suite none is. Tests of that
    refusal (test_generic_refresh_refused.py) answer it themselves; the SQL
    runs in tests/integration/test_refresh_all_queue.py."""

    async def no_copy(layer_id: object) -> None:
        return None

    monkeypatch.setattr("processes.routers.processes.linked_copy", no_copy)


class FakeGrantPool:
    """The grant store's SQL, in memory: what `processes.services.grants`
    and `job_submit` send to `connection`, `connection_layer` and
    `connection_job_grant`, recognised by the statement's text."""

    def __init__(self) -> None:
        # Connection rows by id, as the entry join returns them.
        self.connections: dict[object, dict[str, object]] = {}
        # connection_layer: layer id -> connection id.
        self.links: dict[object, object] = {}
        # Grant rows by id: connection_id, job_id, ciphertext, expired.
        self.grants: dict[object, dict[str, object]] = {}
        self.statements: list[str] = []

    async def fetchrow(self, sql: str, *args: object) -> dict[str, object] | None:
        self.statements.append(sql)
        if "JOIN" in sql and ".connection e" in sql:
            return self.connections.get(args[0])
        if "connection_job_grant" in sql and sql.lstrip().startswith("SELECT"):
            row = self.grants.get(args[0])
            if row is None:
                return None
            return {"job_id": row["job_id"], "expired": row["expired"]}
        raise AssertionError(f"unexpected fetchrow: {sql}")

    async def fetchval(self, sql: str, *args: object) -> object:
        self.statements.append(sql)
        if "connection_layer" in sql:
            return self.links.get(args[0])
        if "DELETE FROM" in sql and "IS NOT DISTINCT FROM" in sql:
            row = self.grants.get(args[0])
            if row is None or row["job_id"] != args[1]:
                return None
            del self.grants[args[0]]
            return args[0]
        if "DELETE FROM" in sql and "RETURNING ciphertext" in sql:
            row = self.grants.get(args[0])
            if row is None or row["job_id"] != args[1] or row["expired"]:
                return None
            del self.grants[args[0]]
            return row["ciphertext"]
        raise AssertionError(f"unexpected fetchval: {sql}")

    async def execute(self, sql: str, *args: object) -> str:
        self.statements.append(sql)
        if sql.startswith("INSERT INTO") and "connection_job_grant" in sql:
            grant_id, connection_id, ciphertext, ttl = args
            assert ttl == 3600.0
            self.grants[grant_id] = {
                "connection_id": connection_id,
                "job_id": None,
                "ciphertext": ciphertext,
                "expired": False,
            }
            return "INSERT 0 1"
        if sql.startswith("UPDATE") and "SET job_id" in sql:
            if args[0] in self.grants:
                self.grants[args[0]]["job_id"] = args[1]
            return "UPDATE 1"
        if sql.startswith("DELETE FROM") and "connection_job_grant" in sql:
            self.grants.pop(args[0], None)
            return "DELETE 1"
        raise AssertionError(f"unexpected execute: {sql}")


class FakeGrantStore:
    """Stands in for issuing, binding and discarding grants, so the mocked
    suite submits tools jobs without a database or role admin."""

    def __init__(self) -> None:
        self.issued: list[dict[str, object]] = []
        self.attached: dict[object, str] = {}
        self.discarded: list[object] = []
        # Recorded parents: job id -> (script path, user id).
        self.parents: dict[str, tuple[str, object]] = {}
        # Runs the redeem route ended: (schema, job id, result, keywords).
        self.finished_jobs: list[tuple[str, str, object, dict[str, object]]] = []
        self.pool = FakeGrantPool()

    async def issue_grant(self, pool: object, **kwargs: object) -> object:
        import uuid

        from processes.services.grants import IssuedGrant

        issued = IssuedGrant(grant_id=uuid.uuid4(), key="fake-grant-key")
        self.issued.append({"grant_id": issued.grant_id, **kwargs})
        return issued

    async def attach_job(self, pool: object, grant_id: object, job_id: str) -> None:
        self.attached[grant_id] = job_id

    async def discard_grant(self, pool: object, issued: object) -> None:
        self.discarded.append(issued.grant_id)  # type: ignore[attr-defined]

    async def record_parent(
        self, pool: object, job_id: str, script_path: str, user_id: object
    ) -> None:
        self.parents[job_id] = (script_path, user_id)

    async def recorded_parent(
        self, pool: object, job_id: str
    ) -> tuple[str, object] | None:
        return self.parents.get(job_id)

    async def finish_run_of_job(
        self, pool: object, schema: str, job_id: str, result: object, **kwargs: object
    ) -> None:
        self.finished_jobs.append((schema, job_id, result, kwargs))


@pytest.fixture(autouse=True)
def fake_grant_store(monkeypatch: pytest.MonkeyPatch) -> FakeGrantStore:
    """Grants, parent records and the runs an expired grant ends go to
    memory, not Postgres. Tests of the
    store itself (test_grants.py, test_child_job_parents.py) call the real
    functions, imported before this patch."""
    store = FakeGrantStore()

    async def grant_pool() -> FakeGrantPool:
        return store.pool

    monkeypatch.setattr("processes.services.grants.issue_grant", store.issue_grant)
    monkeypatch.setattr("processes.services.grants.attach_job", store.attach_job)
    monkeypatch.setattr("processes.services.grants.discard_grant", store.discard_grant)
    monkeypatch.setattr("processes.services.job_submit._grant_pool", grant_pool)
    monkeypatch.setattr(
        "processes.services.child_jobs.record_parent", store.record_parent
    )
    monkeypatch.setattr(
        "processes.services.child_jobs.recorded_parent", store.recorded_parent
    )
    monkeypatch.setattr(
        "processes.services.grants.finish_run_of_job", store.finish_run_of_job
    )
    return store
