"""The trash — listing what a caller may restore, and restoring it.

A soft delete (`crud_folder.delete`, `crud_project.delete`, `CRUDBundle.delete`,
`DELETE /layer/{id}`) only sets `deleted_at`; nothing is removed until the
purge runs after the retention window. `effective_role` already
restricts a trashed item to its space owner/admin (rank 3), so
`authz.can(db, type, id, user, "delete")` on a trashed item is exactly "may
restore it".
"""

from datetime import timedelta
from typing import List, Union, cast
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import select, text
from sqlalchemy import update as sql_update
from sqlalchemy.ext.asyncio import AsyncSession

from core.core import authz
from core.core.config import settings
from core.crud.crud_connection import children_follow
from core.crud.crud_folder import folder as crud_folder
from core.crud.crud_keep_updated import resume_after_restore
from core.db.models._link_model import BundleLayerLink
from core.db.models.bundle import Bundle
from core.db.models.connection import Connection
from core.db.models.folder import Folder
from core.db.models.layer import Layer
from core.db.models.project import Project
from core.db.models.template import Template
from core.db.session import session_manager
from core.schemas.content import ResourceType, TrashItem

_MODEL_BY_TYPE: dict[
    ResourceType,
    type[Layer] | type[Project] | type[Bundle] | type[Template] | type[Connection],
] = {
    "layer": Layer,
    "project": Project,
    "bundle": Bundle,
    "template": Template,
    "connection": Connection,
}

# Retention window before the purge task removes a trashed item for good.
PURGE_AFTER_DAYS = 30


class CRUDTrash:
    async def list(
        self, db: AsyncSession, *, user_id: UUID, space_id: UUID
    ) -> List[TrashItem]:
        """Trashed roots in this space the caller may restore.

        A trashed item whose own folder is also trashed is folded into that
        folder's entry rather than listed on its own — restoring the folder
        brings its whole subtree back, so there is one actionable row per
        independently-trashed subtree, not one per row in it. A service of an
        OGC services entry is never listed: it comes back with its entry.
        """
        # Read live, not as a module-level constant: settings.SCHEMA is
        # patched per test run (tests/conftest.py's set_test_mode, after this
        # module has already been imported) — caching it at import time would
        # silently query the wrong schema.
        schema = settings.SCHEMA
        rows = (
            await db.execute(
                text(
                    f"""
                SELECT 'folder' AS type, f.id, f.name, f.deleted_at FROM {schema}.folder f
                 WHERE f.space_id = :s AND f.deleted_at IS NOT NULL
                   AND (f.parent_id IS NULL OR NOT EXISTS (
                        SELECT 1 FROM {schema}.folder p
                         WHERE p.id = f.parent_id AND p.deleted_at IS NOT NULL))
                UNION ALL
                SELECT 'project', p.id, p.name, p.deleted_at FROM {schema}.project p
                 WHERE p.space_id = :s AND p.deleted_at IS NOT NULL
                   AND NOT p.is_template_source
                   AND NOT EXISTS (
                        SELECT 1 FROM {schema}.folder f
                         WHERE f.id = p.folder_id AND f.deleted_at IS NOT NULL)
                UNION ALL
                SELECT 'layer', l.id, l.name, l.deleted_at FROM {schema}.layer l
                 WHERE l.space_id = :s AND l.deleted_at IS NOT NULL
                   AND (l.folder_id IS NULL OR NOT EXISTS (
                        SELECT 1 FROM {schema}.folder f
                         WHERE f.id = l.folder_id AND f.deleted_at IS NOT NULL))
                   AND NOT EXISTS (
                        SELECT 1 FROM {schema}.bundle_layer bl
                        JOIN {schema}.bundle b ON b.id = bl.bundle_id
                        WHERE bl.layer_id = l.id AND b.deleted_at IS NOT NULL)
                UNION ALL
                SELECT 'bundle', b.id, b.name, b.deleted_at FROM {schema}.bundle b
                 WHERE b.space_id = :s AND b.deleted_at IS NOT NULL
                   AND (b.folder_id IS NULL OR NOT EXISTS (
                        SELECT 1 FROM {schema}.folder f
                         WHERE f.id = b.folder_id AND f.deleted_at IS NOT NULL))
                UNION ALL
                SELECT 'template', t.id, t.name, t.deleted_at FROM {schema}.template t
                 WHERE t.space_id = :s AND t.deleted_at IS NOT NULL
                   AND NOT EXISTS (
                        SELECT 1 FROM {schema}.folder f
                         WHERE f.id = t.folder_id AND f.deleted_at IS NOT NULL)
                UNION ALL
                SELECT 'connection', c.id, c.name, c.deleted_at FROM {schema}.connection c
                 WHERE c.space_id = :s AND c.deleted_at IS NOT NULL
                   AND c.parent_id IS NULL
                   AND NOT EXISTS (
                        SELECT 1 FROM {schema}.folder f
                         WHERE f.id = c.folder_id AND f.deleted_at IS NOT NULL)
                 ORDER BY 4 DESC
                """
                ),
                {"s": space_id},
            )
        ).all()

        items = [
            TrashItem(
                type=row[0],
                id=row[1],
                name=row[2],
                deleted_at=row[3],
                purge_after=row[3] + timedelta(days=PURGE_AFTER_DAYS),
            )
            for row in rows
        ]

        result: List[TrashItem] = []
        for item in items:
            if await authz.can(db, item.type, item.id, user_id, "delete"):
                result.append(item)
        return result

    async def restore(
        self,
        db: AsyncSession,
        *,
        user_id: UUID,
        items: List[tuple[ResourceType, UUID]],
    ) -> None:
        """Restore each item (and, for a folder, its subtree). Every item is
        authorized before any of them is mutated.

        A soft delete stamps every row it touches with exactly one `now` per
        batch, but only rows that were live at that moment (guarded by
        `deleted_at IS NULL` in `crud_folder.delete`/`CRUDBundle.delete`) — an
        item trashed independently *before* its folder/bundle was deleted
        keeps its own earlier timestamp. Restore must undo one batch, not
        "everything currently trashed under this folder/bundle" — otherwise
        restoring a folder resurrects content that was trashed on its own
        before the folder delete. So every bulk clear here is scoped to rows
        whose `deleted_at` still equals the container's own `deleted_at`,
        read *before* it is cleared.

        A restored connection's kept-updated copies resume at their next
        slot (`crud_keep_updated.resume_after_restore`), so a slot that
        passed while it was in the trash starts no catch-up run: moved
        before a connection restored on its own leaves the trash, and after
        a folder's layers are back for one restored with its folder.

        An OGC services entry brings its services back (a folder delete
        stamps them with it) and they follow it where it lands; a service on
        its own is no item of the trash (404).
        """
        for rtype, rid in items:
            if rtype == "connection":
                service = await db.get(Connection, rid)
                if service is not None and service.parent_id is not None:
                    raise HTTPException(
                        status_code=status.HTTP_404_NOT_FOUND,
                        detail="Connection not found",
                    )
            await authz.require(db, rtype, rid, user_id, "delete")

        for rtype, rid in items:
            if rtype == "folder":
                folder = await db.get(Folder, rid)
                if folder is None or folder.deleted_at is None:
                    continue
                batch_ts = folder.deleted_at
                ids = await crud_folder.subtree_ids(db, rid)
                connection_ids = (
                    (
                        await db.execute(
                            select(Connection.id).where(
                                Connection.folder_id.in_(ids),
                                Connection.deleted_at == batch_ts,
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                for model in (Layer, Project, Bundle, Template, Connection):
                    await db.execute(
                        sql_update(model)
                        .where(model.folder_id.in_(ids), model.deleted_at == batch_ts)
                        .values(deleted_at=None)
                    )
                # After the layers: a copy trashed with the folder is one again.
                await resume_after_restore(db, connection_ids)
                await db.execute(
                    sql_update(Folder)
                    .where(Folder.id.in_(ids), Folder.deleted_at == batch_ts)
                    .values(deleted_at=None)
                )
                await self._reparent_if_parent_trashed(db, rid)
            else:
                model = _MODEL_BY_TYPE[rtype]
                obj = await db.get(model, rid)
                if obj is None or obj.deleted_at is None:
                    continue
                batch_ts = obj.deleted_at
                if rtype == "connection":
                    if not await self._restore_connection(rid):
                        # The purge took it meanwhile: nothing to restore.
                        db.expunge(obj)
                        continue
                else:
                    await db.execute(
                        sql_update(model).where(model.id == rid).values(deleted_at=None)
                    )
                if rtype == "bundle":
                    await db.execute(
                        sql_update(Layer)
                        .where(
                            Layer.id.in_(
                                select(BundleLayerLink.layer_id).where(
                                    BundleLayerLink.bundle_id == rid
                                )
                            ),
                            Layer.deleted_at == batch_ts,
                        )
                        .values(deleted_at=None)
                    )
                if rtype == "template":
                    # C1: mirror `crud_template.delete`'s own side — deleting
                    # a template soft-deletes its hidden frozen source copy
                    # in the same batch, so restoring it must bring that copy
                    # back too, scoped to the same batch (never a copy that
                    # was independently trashed on its own before or after).
                    template_obj = cast(Template, obj)
                    if template_obj.source_project_id is not None:
                        await db.execute(
                            sql_update(Project)
                            .where(
                                Project.id == template_obj.source_project_id,
                                Project.deleted_at == batch_ts,
                            )
                            .values(deleted_at=None)
                        )
                await self._rehome_if_folder_trashed(db, model, rid)
                if rtype == "connection":
                    await db.flush()
                    await children_follow(db, [rid])

        await db.commit()

    async def _restore_connection(self, connection_id: UUID) -> bool:
        """Bring a connection and, for an OGC services entry, its services
        back from the trash, in one transaction (the request session commits
        every statement on its own). The invariant: the purge never sees the
        entry live and its services still stamped, else it would delete the
        services of a live entry. The rows are locked first, entries before
        services, the order the purge locks them in; a purge that holds them
        first is waited out and leaves nothing (False). Every stamp on a
        service is cleared: a service is never trashed on its own, only with
        its entry or its folder. The copies resume at their next slot
        (`resume_after_restore`) before they are live again."""
        schema = settings.SCHEMA
        async with session_manager.transaction() as conn:
            family = (
                (
                    await conn.execute(
                        text(
                            f"SELECT id FROM {schema}.connection "
                            "WHERE (id = :c AND deleted_at IS NOT NULL) "
                            "OR parent_id = :c "
                            "ORDER BY parent_id IS NOT NULL, id FOR UPDATE"
                        ),
                        {"c": connection_id},
                    )
                )
                .scalars()
                .all()
            )
            if connection_id not in family:
                return False
            await resume_after_restore(conn, [connection_id])
            await conn.execute(
                text(
                    f"UPDATE {schema}.connection SET deleted_at = NULL "
                    "WHERE id = ANY(:ids) AND deleted_at IS NOT NULL"
                ),
                {"ids": list(family)},
            )
        return True

    async def _reparent_if_parent_trashed(
        self, db: AsyncSession, folder_id: UUID
    ) -> None:
        """After restoring a folder, detach it from a still-trashed parent —
        otherwise it stays invisible, nested under a trashed ancestor.

        Either way (reparented to root, or staying where it was), the slot
        it lands in may have been taken by a live sibling created while this
        folder sat in the trash — the unique indexes only ever see live
        rows. Auto-suffix the name with the migration's ``" (n)"`` scheme
        rather than let that surface as a raw IntegrityError.
        """
        folder = await db.get(Folder, folder_id)
        if folder is None:
            return
        new_parent_id = folder.parent_id
        if folder.parent_id is not None:
            parent = await db.get(Folder, folder.parent_id)
            if parent is None or parent.deleted_at is not None:
                new_parent_id = None
        assert folder.space_id is not None
        deduped_name = await crud_folder.dedupe_name(
            db,
            space_id=folder.space_id,
            parent_id=new_parent_id,
            name=folder.name,
            exclude_id=folder_id,
        )
        if new_parent_id != folder.parent_id or deduped_name != folder.name:
            folder.parent_id = new_parent_id
            folder.name = deduped_name
            db.add(folder)

    async def _rehome_if_folder_trashed(
        self,
        db: AsyncSession,
        model: type[Layer]
        | type[Project]
        | type[Bundle]
        | type[Template]
        | type[Connection],
        resource_id: UUID,
    ) -> None:
        """After restoring a layer/project/bundle/template/connection, detach
        it from a still-trashed folder: re-homed to the space's `home` root
        folder, exactly like a project or bundle, rather than losing its
        folder outright (a layer's `folder_id` is nullable, so that was
        possible, but it left the restored layer unreachable from any folder
        listing)."""
        obj: Union[Layer, Project, Bundle, Template, Connection, None] = await db.get(
            model, resource_id
        )
        if obj is None or obj.folder_id is None:
            return
        folder = await db.get(Folder, obj.folder_id)
        if folder is not None and folder.deleted_at is None:
            return
        obj.folder_id = await self._space_home_folder(db, obj.space_id, obj.user_id)
        db.add(obj)

    async def _space_home_folder(
        self, db: AsyncSession, space_id: UUID | None, user_id: UUID | None
    ) -> UUID:
        """The space's `home` root folder, or its first live root folder, or a
        newly created `home` folder if the space has none."""
        if space_id is not None:
            home = (
                await db.execute(
                    select(Folder.id).where(
                        Folder.space_id == space_id,
                        Folder.parent_id.is_(None),
                        Folder.deleted_at.is_(None),
                        Folder.name == "home",
                    )
                )
            ).scalar_one_or_none()
            if home is not None:
                return cast(UUID, home)
            any_root = (
                (
                    await db.execute(
                        select(Folder.id)
                        .where(
                            Folder.space_id == space_id,
                            Folder.parent_id.is_(None),
                            Folder.deleted_at.is_(None),
                        )
                        .order_by(Folder.created_at)
                    )
                )
                .scalars()
                .first()
            )
            if any_root is not None:
                return cast(UUID, any_root)
        new_folder = Folder(user_id=user_id, space_id=space_id, name="home")
        db.add(new_folder)
        await db.flush()
        assert new_folder.id is not None
        return cast(UUID, new_folder.id)


trash = CRUDTrash()
