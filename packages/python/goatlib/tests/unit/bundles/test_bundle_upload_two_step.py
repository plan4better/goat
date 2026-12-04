"""An upload is imported in two steps, as a network cut is.

The import job ingests the layers, marks the bundle ready with its artifacts
building, places it in the project, and queues the build as a job of its own.
The build runs in a fresh process, so nothing the ingest held carries into it,
and a failed build leaves the bundle with failed artifacts to rebuild instead
of deleting an import whose layers are fine.
"""

from types import SimpleNamespace

import pytest
from goatlib.bundles import runner as runner_module
from goatlib.bundles.runner import BundleImportRunner, ImportedLayer
from goatlib.models.bundle import BundleStatus, get_spec

BUNDLE = "22222222-2222-2222-2222-222222222222"


class _Db:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def update_bundle_metadata(self, *, bundle_id, metadata) -> None:
        self.calls.append("metadata")

    async def create_artifact(self, *, bundle_id, kind, build_status) -> None:
        self.calls.append(f"artifact {kind.value} {build_status.value}")

    async def update_bundle_status(self, *, bundle_id, status) -> None:
        self.calls.append(f"status {status.value}")

    async def mark_bundle_artifacts_failed(self, bundle_id) -> None:
        self.calls.append("artifacts failed")


class _Importer:
    def validate(self, source_path):
        return SimpleNamespace(valid=True)

    def extract_metadata(self, source_path):
        return SimpleNamespace(stated=lambda: {})


class _Pool:
    async def close(self) -> None:
        pass


@pytest.fixture
def setup(monkeypatch: pytest.MonkeyPatch):
    """A runner whose stores are recorded: ``db.calls`` in order, the queued
    build jobs in ``queued``, builds run inside the import in ``built``."""
    db = _Db()
    queued: list[dict] = []
    built: list[str] = []
    state = {"queue_fails": False, "ingest_fails": False}

    def queue(**kwargs) -> str:
        if state["queue_fails"]:
            raise RuntimeError("windmill unreachable")
        queued.append(kwargs)
        return "job-1"

    async def allow(*args, **kwargs) -> None:
        pass

    monkeypatch.setattr(runner_module, "_queue_artifact_build", queue)
    monkeypatch.setattr(runner_module, "authorize_bundle_ingest", allow)
    monkeypatch.setattr(runner_module, "ToolDatabaseService", lambda pool, schema: db)
    monkeypatch.setattr(runner_module, "get_importer", lambda bundle_type: _Importer())

    runner = BundleImportRunner()
    runner.settings = SimpleNamespace(customer_schema="customer")

    async def pool():
        return _Pool()

    async def ingest(db_, **kwargs):
        if state["ingest_fails"]:
            raise RuntimeError("no layers")
        db.calls.append("ingest")
        return [
            ImportedLayer(
                layer_id="L1", role="stops", name="Stops", layer_type="feature"
            )
        ]

    async def rollback(db_, **kwargs):
        db.calls.append("rollback")

    async def place(db_, **kwargs):
        db.calls.append(f"project {kwargs['project_id']}")

    async def build(db_, **kwargs):
        built.append(kwargs["bundle_id"])

    runner.get_postgres_pool = pool
    runner._ingest_layers = ingest
    runner._rollback_bundle = rollback
    runner._add_bundle_to_project = place
    runner.build_and_store_artifacts = build
    runner.cleanup = lambda: None
    return SimpleNamespace(
        runner=runner, db=db, queued=queued, built=built, state=state
    )


async def _upload(setup):
    return await setup.runner.ingest_into_bundle(
        bundle_id=BUNDLE,
        source_path="feed.zip",
        bundle_type="pt_network_gtfs",
        user_id="u",
        folder_id="f",
        project_id="p",
    )


async def test_an_upload_is_ready_once_its_layers_are(setup) -> None:
    result = await _upload(setup)

    assert setup.db.calls == [
        "ingest",
        "metadata",
        "artifact pt_network_graph building",
        "artifact pt_network_linkage building",
        f"status {BundleStatus.ready.value}",
        "project p",
    ]
    # Built by a job of its own, queued once the bundle is in the project.
    assert setup.built == []
    assert setup.queued == [{"bundle_id": BUNDLE, "user_id": "u"}]
    assert result.artifact_build_job_id == "job-1"


async def test_a_build_that_cannot_be_queued_leaves_the_layers_and_fails(
    setup,
) -> None:
    setup.state["queue_fails"] = True
    result = await _upload(setup)

    assert setup.db.calls[-1] == "artifacts failed"
    assert "rollback" not in setup.db.calls
    assert result.artifact_build_job_id is None


async def test_a_failed_ingest_still_rolls_the_upload_back(setup) -> None:
    setup.state["ingest_fails"] = True
    with pytest.raises(RuntimeError, match="no layers"):
        await _upload(setup)

    assert setup.db.calls == ["rollback"]
    assert setup.queued == []


async def test_a_type_built_from_its_source_still_builds_in_the_import(
    setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The upload is not kept past the import job, so a build that reads it
    cannot wait for a job of its own."""
    from_source = get_spec("pt_network_gtfs").model_copy(
        update={"artifacts_build_from_layers": False}
    )
    monkeypatch.setattr(runner_module, "get_spec", lambda bundle_type: from_source)
    result = await _upload(setup)

    assert setup.built == [BUNDLE]
    assert setup.queued == []
    assert f"status {BundleStatus.ready.value}" in setup.db.calls
    assert result.artifact_build_job_id is None
