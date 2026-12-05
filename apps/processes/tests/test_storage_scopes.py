"""What a job's storage credentials would be scoped to, tool by tool.

The prefixes are the ones the tools really read and write (goatlib's
`layer_import`, `layer_update`, `bundle_import`, `project_import`,
`layer_export`, `project_export`, `catalog_materialize`); the uploads prefix
is the directory of the caller's own upload key, whatever bucket path core
put in front of it.
"""

from datetime import datetime, timezone
from uuid import UUID

import pytest

from processes.services.storage_credentials import NullIssuer, storage_issuer
from processes.services.storage_scopes import StorageScope, storage_scope_for

U1 = UUID("11111111-1111-4111-8111-111111111111")
U2 = UUID("22222222-2222-4222-8222-222222222222")
PROJECT = "33333333-3333-4333-8333-333333333333"
# Core's bucket path (S3_BUCKET_PATH) in front of the user's folder; empty in
# most deployments, so both shapes are pinned.
BUCKET_PATHS = ["", "dev"]


def uploads(bucket_path: str, user: UUID) -> str:
    folder = f"users/{user}/imports/uploads/"
    return f"{bucket_path}/{folder}" if bucket_path else folder


@pytest.mark.parametrize("bp", BUCKET_PATHS)
def test_scope_for_update_with_upload(bp: str) -> None:
    scope = storage_scope_for(
        "layer_update", {"s3_key": f"{uploads(bp, U1)}a.gpkg"}, U1
    )
    assert scope == StorageScope(bucket="uploads", read=(uploads(bp, U1),))
    assert scope.prefixes == (uploads(bp, U1),)


@pytest.mark.parametrize("tool", ["layer_import", "layer_update", "bundle_import"])
def test_scope_for_imports_reads_the_uploads_folder_only(tool: str) -> None:
    scope = storage_scope_for(tool, {"s3_key": f"{uploads('', U1)}a.zip"}, U1)
    assert scope is not None
    assert scope.read == (uploads("", U1),)
    assert scope.write == ()


@pytest.mark.parametrize("tool", ["project_import", "bundle_import"])
@pytest.mark.parametrize("bp", BUCKET_PATHS)
def test_scope_for_archive_imports(tool: str, bp: str) -> None:
    scope = storage_scope_for(tool, {"s3_key": f"{uploads(bp, U1)}a.zip"}, U1)
    assert scope is not None
    assert scope.bucket == "uploads"
    assert scope.read == (uploads(bp, U1),)
    if tool == "project_import":
        # The thumbnail goes to thumbnails/<new project id>/, an id the job
        # makes itself (project_import.py, "Upload thumbnail if present").
        assert scope.write == ("thumbnails/",)
    else:
        assert scope.write == ()


@pytest.mark.parametrize("tool", ["layer_import", "layer_update"])
def test_imports_without_an_upload_need_no_storage(tool: str) -> None:
    assert storage_scope_for(tool, {"wfs_url": "https://example.com/wfs"}, U1) is None
    assert storage_scope_for(tool, {"s3_key": ""}, U1) is None


def test_scope_for_layer_export() -> None:
    scope = storage_scope_for("layer_export", {"layer_id": PROJECT}, U1)
    assert scope == StorageScope(bucket="uploads", write=(f"users/{U1}/exports/",))
    # What it writes it reads back too (the download link is signed for it).
    assert scope.prefixes == (f"users/{U1}/exports/",)


def test_scope_for_project_export() -> None:
    scope = storage_scope_for("project_export", {"project_id": PROJECT}, U1)
    assert scope == StorageScope(
        bucket="uploads",
        read=(f"thumbnails/projects/{PROJECT}_", f"thumbnails/{PROJECT}/"),
        write=(f"exports/{U1}/",),
    )


def test_project_export_needs_its_project() -> None:
    with pytest.raises(ValueError):
        storage_scope_for("project_export", {}, U1)
    with pytest.raises(ValueError):
        storage_scope_for("project_export", {"project_id": "../x"}, U1)


def test_scope_for_catalog_materialize() -> None:
    assert storage_scope_for("catalog_materialize", {}, U1) == StorageScope(
        bucket="catalog", read=("",)
    )


@pytest.mark.parametrize("tool", ["buffer", "clip", "heatmap_gravity", "unknown"])
def test_other_tools_get_no_storage(tool: str) -> None:
    assert storage_scope_for(tool, {"s3_key": f"{uploads('', U1)}a.gpkg"}, U1) is None


@pytest.mark.parametrize(
    "key",
    [
        f"users/{U2}/imports/uploads/a.gpkg",
        f"users/{U1}/imports/uploads/../../{U2}/imports/uploads/a.gpkg",
        f"users/{U1}/imports/uploads/",
        f"users/{U1}/imports/uploads/sub/a.gpkg",
        f"users/{U1}/exports/a.zip",
        "thumbnails/a.png",
    ],
)
@pytest.mark.parametrize("tool", ["layer_update", "project_import", "bundle_import"])
def test_scope_refuses_foreign_key(tool: str, key: str) -> None:
    with pytest.raises(ValueError):
        storage_scope_for(tool, {"s3_key": key}, U1)


async def test_the_default_issuer_issues_nothing() -> None:
    issuer = storage_issuer()
    assert isinstance(issuer, NullIssuer)
    scope = StorageScope(bucket="uploads", read=(uploads("", U1),))
    now = datetime(2026, 12, 1, tzinfo=timezone.utc)
    assert await issuer.issue(scope, expires_at=now) is None
    assert await issuer.revoke_expired(now=now) == 0
