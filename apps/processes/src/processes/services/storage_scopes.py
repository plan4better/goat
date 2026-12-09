"""What a job's storage credentials are scoped to (spec 9.4).

A tools job gets storage credentials of its own only for the objects its tool
reads or writes in object storage; DuckLake data, tiles and bundles live on
the data volume and need none. The prefixes are the ones the tools use
(goatlib's `layer_import`, `layer_update`, `bundle_import`, `project_import`,
`layer_export`, `project_export`, `catalog_materialize`): a change to where a
tool reads or writes changes this table too.

An upload is read from the directory of its key, the caller's own upload
folder `<bucket path>/users/<caller>/imports/uploads/` (core's dataset
upload; `access._is_own_upload` checks the shape). A key outside it raises
ValueError, which the caller answers with 403.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

from processes.services.access import _is_own_upload

# Tools that read the caller's upload named by `s3_key`, when they have one
# (layer_import and layer_update also import from a WFS or a connection).
_UPLOAD_READERS = frozenset(
    {"layer_import", "layer_update", "bundle_import", "project_import"}
)


@dataclass(frozen=True)
class StorageScope:
    """Prefixes of one bucket a job reads and writes. `bucket` is the role
    of the bucket (`uploads`: the data bucket, S3_BUCKET_NAME; `catalog`:
    the catalog store), not its name. A job may read what it writes (an
    export signs its download link). The empty prefix is the whole bucket."""

    bucket: Literal["uploads", "catalog"]
    read: tuple[str, ...] = ()
    write: tuple[str, ...] = ()

    @property
    def prefixes(self) -> tuple[str, ...]:
        """Every prefix the job touches, read ones first."""
        return tuple(dict.fromkeys((*self.read, *self.write)))


def _upload_folder(key: Any, user_id: UUID) -> str:
    """The caller's upload folder holding `key`, or ValueError."""
    if not isinstance(key, str) or not _is_own_upload(key, user_id):
        raise ValueError("s3_key must name one of the caller's own uploads")
    return key.rsplit("/", 1)[0] + "/"


def _project_id(args: Mapping[str, Any]) -> str:
    try:
        return str(UUID(str(args.get("project_id"))))
    except ValueError:
        raise ValueError("project_id must be a project id") from None


def storage_scope_for(
    tool: str, args: Mapping[str, Any], user_id: UUID
) -> StorageScope | None:
    """The storage a run of `tool` with `args` for `user_id` needs; None
    when it needs none."""
    key = args.get("s3_key")
    if tool in _UPLOAD_READERS:
        if key in (None, ""):
            return None
        folder = _upload_folder(key, user_id)
        if tool == "project_import":
            # The thumbnail goes to thumbnails/<new project id>/, an id the
            # job makes itself, so the whole thumbnails prefix.
            return StorageScope(
                bucket="uploads", read=(folder,), write=("thumbnails/",)
            )
        return StorageScope(bucket="uploads", read=(folder,))
    if tool == "layer_export":
        return StorageScope(bucket="uploads", write=(f"users/{user_id}/exports/",))
    if tool == "project_export":
        project = _project_id(args)
        # The project's thumbnail: as generate_thumbnails names it, or as a
        # project import stored it.
        return StorageScope(
            bucket="uploads",
            read=(f"thumbnails/projects/{project}_", f"thumbnails/{project}/"),
            write=(f"exports/{user_id}/",),
        )
    if tool == "catalog_materialize":
        return StorageScope(bucket="catalog", read=("",))
    return None
