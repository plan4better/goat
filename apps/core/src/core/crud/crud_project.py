import json
from collections.abc import Sequence
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from fastapi import HTTPException, status
from fastapi_pagination import Page
from fastapi_pagination import Params as PaginationParams
from goatlib.models.project import DEFAULT_INITIAL_VIEW_STATE
from sqlalchemy import Table, Text, cast, select, text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession
from sqlmodel import and_, not_, or_

from core.core import revision
from core.core.config import settings
from core.core.content import (
    build_shared_with_object,
    create_query_shared_content,
    fetch_grants_by_resource,
    grant_conditions,
)
from core.crud.base import CRUDBase
from core.crud.crud_connection import (
    KEEP_UPDATED_READ_FIELDS,
    layer_links,
    layer_read_fields,
)
from core.crud.crud_layer_project import layer_project as crud_layer_project
from core.crud.crud_user_project import user_project as crud_user_project
from core.db.models import (
    Project,
    ResourceGrant,
    Role,
)
from core.db.models._link_model import UserProjectLink
from core.db.models.project import ProjectPublic
from core.schemas.common import OrderEnum
from core.schemas.project import (
    InitialViewState,
    IProjectBaseUpdate,
    IProjectRead,
    ProjectPublicConfig,
    ProjectPublicProjectConfig,
    ProjectPublicRead,
)


class CRUDProject(CRUDBase[Project, Any, Any]):
    async def space_labels(
        self, async_session: AsyncSession, space_ids: list[UUID | None]
    ) -> dict[UUID, dict[str, str | None]]:
        """``space_kind`` and ``space_name`` per space, in one round trip.

        The name is the owning team's or organisation's. A personal space has
        none: its owner's display name is not what a project's badge shows, and
        exposing it would leak the owner to anyone who can read the project.
        ``space_id`` itself is already on the project row, so it is not
        returned here.
        """
        wanted = [sid for sid in space_ids if sid is not None]
        if not wanted:
            return {}
        result = await async_session.execute(
            text(
                "SELECT s.id, s.kind, CASE s.kind "
                "WHEN 'team' THEN t.name WHEN 'organization' THEN o.name END AS name "
                f"FROM {settings.SCHEMA}.space s "
                f"LEFT JOIN {settings.SCHEMA}.team t ON t.id = s.team_id "
                f"LEFT JOIN {settings.SCHEMA}.organization o ON o.id = s.organization_id "
                "WHERE s.id = ANY(CAST(:ids AS uuid[]))"
            ),
            {"ids": [str(sid) for sid in dict.fromkeys(wanted)]},
        )
        return {
            row.id: {"space_kind": row.kind, "space_name": row.name} for row in result
        }

    async def space_label(
        self, async_session: AsyncSession, space_id: UUID | None
    ) -> dict[str, str | None]:
        """`space_labels` for a single project's space; empty for no space."""
        if space_id is None:
            return {"space_kind": None, "space_name": None}
        labels = await self.space_labels(async_session, [space_id])
        return labels.get(space_id, {"space_kind": None, "space_name": None})

    async def restricted_inherited(
        self, async_session: AsyncSession, project: Project
    ) -> bool:
        """Whether a restricted ancestor folder closes this project while its
        own flag is off, as the content feed reports it."""
        if project.restricted or project.folder_id is None:
            return False
        result = await async_session.execute(
            text(
                f"SELECT {settings.SCHEMA}.restricted_applies('project', :id, :folder_id)"
            ),
            {"id": project.id, "folder_id": project.folder_id},
        )
        return bool(result.scalar())

    async def personally_owned_layer_counts(
        self, async_session: AsyncSession, project_ids: list[UUID | None]
    ) -> dict[UUID, int | None]:
        """Per project: the count of its linked live layers whose own space
        is a *personal* space — ``None`` for a project that is itself in a
        personal space (D13 health check; Home shows this only on
        team/organisation projects).

        One round trip for the whole batch (a correlated subquery per row),
        never a per-row query — the listing page calls this once, same as
        `space_labels`.
        """
        wanted = [pid for pid in project_ids if pid is not None]
        if not wanted:
            return {}
        result = await async_session.execute(
            text(
                "SELECT p.id AS project_id, "
                "CASE WHEN sp.kind = 'personal' THEN NULL ELSE ("
                "  SELECT COUNT(DISTINCT lp.layer_id) "
                f"    FROM {settings.SCHEMA}.layer_project lp "
                f"    JOIN {settings.SCHEMA}.layer l "
                "         ON l.id = lp.layer_id AND l.deleted_at IS NULL "
                f"    JOIN {settings.SCHEMA}.space ls "
                "         ON ls.id = l.space_id AND ls.kind = 'personal' "
                "   WHERE lp.project_id = p.id"
                ") END AS personally_owned_layer_count "
                f"FROM {settings.SCHEMA}.project p "
                f"LEFT JOIN {settings.SCHEMA}.space sp ON sp.id = p.space_id "
                "WHERE p.id = ANY(CAST(:ids AS uuid[]))"
            ),
            {"ids": [str(pid) for pid in dict.fromkeys(wanted)]},
        )
        return {row.project_id: row.personally_owned_layer_count for row in result}

    async def personally_owned_layer_count(
        self, async_session: AsyncSession, project_id: UUID | None
    ) -> int | None:
        """`personally_owned_layer_counts` for a single project."""
        if project_id is None:
            return None
        counts = await self.personally_owned_layer_counts(async_session, [project_id])
        return counts.get(project_id)

    async def get_my_role(
        self, async_session: AsyncSession, *, project_id: UUID, user_id: UUID
    ) -> str | None:
        """Strongest project role across every path the user reaches the project
        by (ownership, direct/team/organisation grant, folder grant), via
        `effective_role` — prefixed with ``"project-"``. None when there is no
        path.
        """
        result = await async_session.execute(
            text(f"SELECT {settings.SCHEMA}.effective_role('project', :pid, :uid)"),
            {"pid": str(project_id), "uid": str(user_id)},
        )
        role = result.scalar()
        return f"project-{role}" if role else None

    async def create(
        self,
        async_session: AsyncSession,
        project_in: Project,
        initial_view_state: InitialViewState | None = None,
    ) -> IProjectRead:
        """Create project"""

        # Create project
        project = await CRUDBase(Project).create(
            db=async_session,
            obj_in=project_in,
        )
        # Seed the owner's view state from the create payload when one was
        # given; fall back to the default otherwise (e.g. a caller with no
        # view state of its own).
        seeded_view_state: dict[str, Any] = (
            initial_view_state.model_dump(exclude_none=True)
            if initial_view_state is not None
            else dict(DEFAULT_INITIAL_VIEW_STATE)
        )

        # Create link between user and project for initial view state
        await crud_user_project.create(
            async_session,
            obj_in=UserProjectLink(
                user_id=project.user_id,
                project_id=project.id,
                initial_view_state=seeded_view_state,
            ).model_dump(),
        )
        # Doing unneeded type conversion to make sure the relations of project are not loaded
        return IProjectRead(
            **project.model_dump(),
            **await self.space_label(async_session, project.space_id),
            personally_owned_layer_count=await self.personally_owned_layer_count(
                async_session, project.id
            ),
        )

    async def get_live_or_404(
        self, async_session: AsyncSession, project_id: UUID
    ) -> Project:
        """Fetch a project, 404ing if it doesn't exist or is trashed.

        A trashed project behaves as gone for every normal route that reaches
        it via `project_id` in the path — its sub-resources (layers,
        layer-tree, groups, report layouts, workflows) included, so a soft
        delete can't be worked around by going through a child route. The
        trash listing (`GET /content/trash`) is the only place a trashed
        project is still surfaced.
        """
        project = await self.get(async_session, id=project_id)
        if project is None or project.deleted_at is not None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Project not found"
            )
        return project

    async def get_projects(
        self,
        async_session: AsyncSession,
        user_id: UUID,
        page_params: PaginationParams,
        folder_id: UUID | None = None,
        search: str | None = None,
        order_by: str | None = None,
        order: OrderEnum | None = None,
        ids: list | None = None,
        team_id: UUID | None = None,
        organization_id: UUID | None = None,
        team_ids: list[UUID] | None = None,
        user_organization_id: UUID | None = None,
    ) -> Page[IProjectRead]:
        """Get projects for a user and folder"""

        # Build query and filters
        use_folder_grant_query = False
        if team_id or organization_id:
            grantee_conditions = grant_conditions(None, team_id, organization_id)
            if folder_id:
                # Check whether this folder is accessible via a ResourceGrant for the
                # given team/org. If so, bypass the direct-grant filter below —
                # projects in folder-shared folders have no such grant of their own.
                grant_result = await async_session.execute(
                    select(ResourceGrant.id)
                    .where(
                        ResourceGrant.resource_type == "folder",
                        ResourceGrant.resource_id == folder_id,
                        or_(*grantee_conditions),
                    )
                    .limit(1)
                )
                use_folder_grant_query = grant_result.first() is not None
                filters = [Project.folder_id == folder_id]
            else:
                # At team/org root: exclude projects that live inside a folder
                # already shared with this team/org — those surface when navigating
                # into the folder, not at the root level.
                folder_granted_ids = select(ResourceGrant.resource_id).where(
                    ResourceGrant.resource_type == "folder",
                    or_(*grantee_conditions),
                )
                # NULL-safe: folder_id IS NULL means no folder, so always include it.
                # Without this, NULL NOT IN (...) evaluates to UNKNOWN (= excluded).
                filters = [
                    or_(
                        Project.folder_id.is_(None),
                        not_(Project.folder_id.in_(folder_granted_ids)),
                    )
                ]
        elif folder_id:
            # Check if the folder is shared with the user via a grant.
            # If so, show all projects in the folder (not just the user's own).
            has_grant = False
            folder_grant_conditions = []
            if team_ids:
                folder_grant_conditions.append(
                    and_(
                        ResourceGrant.grantee_type == "team",
                        ResourceGrant.grantee_id.in_(team_ids),
                    )
                )
            if user_organization_id:
                folder_grant_conditions.append(
                    and_(
                        ResourceGrant.grantee_type == "organization",
                        ResourceGrant.grantee_id == user_organization_id,
                    )
                )
            if folder_grant_conditions:
                grant_result = await async_session.execute(
                    select(ResourceGrant.id)
                    .where(
                        ResourceGrant.resource_type == "folder",
                        ResourceGrant.resource_id == folder_id,
                        or_(*folder_grant_conditions),
                    )
                    .limit(1)
                )
                has_grant = grant_result.first() is not None

            filters = [Project.folder_id == folder_id]
            if not has_grant:
                filters.append(Project.user_id == user_id)
        else:
            filters = [Project.user_id == user_id]

        # Every listing hides trashed projects; effective_role already hides
        # them from anyone but the space owner/admin restoring them. A
        # frozen template-source copy (T2) is hidden from every listing too
        # — only the template row pointing at it is content a user sees.
        filters.append(Project.deleted_at.is_(None))
        filters.append(Project.is_template_source.is_(False))

        if ids:
            query = select(Project).where(
                Project.id.in_(ids),
                Project.deleted_at.is_(None),
                Project.is_template_source.is_(False),
            )
        elif use_folder_grant_query:
            # Folder is shared via ResourceGrant — bypass the team/org grant join
            # so we see all projects in the folder regardless of their own grants.
            query = create_query_shared_content(
                Project,
                filters,
                team_id=None,
                organization_id=None,
            )
        else:
            query = create_query_shared_content(
                Project,
                filters,
                team_id=team_id,
                organization_id=organization_id,
            )

        # Get roles
        roles = await CRUDBase(Role).get_all(
            async_session,
        )
        role_mapping = {role.id: role.name for role in roles}

        # Get projects
        projects = await self.get_multi(
            async_session,
            query=query,
            page_params=page_params,
            search_text={"name": search} if search else {},
            order_by=order_by,
            order=order,
        )
        effective_team_id = None if use_folder_grant_query else team_id
        effective_org_id = None if use_folder_grant_query else organization_id
        grants_by_resource = None
        if not effective_team_id and not effective_org_id:
            grants_by_resource = await fetch_grants_by_resource(
                async_session, "project", [row[0].id for row in projects.items]
            )
        projects.items = build_shared_with_object(
            items=projects.items,
            role_mapping=role_mapping,
            model_name="project",
            team_id=effective_team_id,
            organization_id=effective_org_id,
            grants_by_resource=grants_by_resource,
        )
        # One lookup for the whole page: Home badges every project with the
        # space it belongs to.
        labels = await self.space_labels(
            async_session, [item.get("space_id") for item in projects.items]
        )
        # One more lookup for the whole page: the "personally owned datasets
        # in this project" health count (D13), never a per-row round trip.
        owned_counts = await self.personally_owned_layer_counts(
            async_session, [item.get("id") for item in projects.items]
        )
        for item in projects.items:
            item.update(
                labels.get(
                    item.get("space_id"), {"space_kind": None, "space_name": None}
                )
            )
            item["personally_owned_layer_count"] = owned_counts.get(item.get("id"))
        return projects

    async def update_base(
        self,
        async_session: AsyncSession,
        id: UUID,
        project: IProjectBaseUpdate,
        user_id: UUID,
    ) -> IProjectRead:
        """Update project base.

        A change of the dashboard (`builder_config`) is checked against
        `builder_base_revision` and raises `builder_revision`, in the same
        statement as the other fields of the request (`core.core.revision`).
        Raises ChangedElsewhereError.
        """
        values = project.model_dump(
            exclude_unset=True, exclude={"builder_base_revision"}
        )
        stored = await self.get(async_session, id=id)
        if stored is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Project not found"
            )
        # The dashboard has no volatile parts: one equal to the stored one is
        # left out, so it neither raises the revision nor needs the check.
        if "builder_config" in values and revision.significant_builder_config(
            values["builder_config"]
        ) == revision.significant_builder_config(stored.builder_config):
            del values["builder_config"]

        updated_project: Project | None = stored
        if "builder_config" in values:
            table: Table = getattr(Project, "__table__")
            row = await revision.save_change(
                async_session,
                table=table,
                where=[table.c.id == id],
                values=values,
                revision="builder_revision",
                user_id=user_id,
                base_revision=project.builder_base_revision,
                document=f"Dashboard of project {id}",
            )
            updated_project = None if row is None else Project(**row)
        elif values:
            updated_project = await self.update(
                async_session, db_obj=stored, obj_in={**values, "updated_by": user_id}
            )
        if updated_project is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Project not found"
            )

        return IProjectRead(
            **updated_project.model_dump(),
            **await self.space_label(async_session, updated_project.space_id),
            personally_owned_layer_count=await self.personally_owned_layer_count(
                async_session, updated_project.id
            ),
        )

    async def get_public_project(
        self, *, async_session: AsyncSession, project_id: UUID
    ) -> ProjectPublicRead | None:
        # Local imports to avoid module-level cycles between crud_project,
        # the analytics model (which imports the organization model), and
        # the project model.
        from core.db.models.organization_analytics import OrganizationAnalytics
        from core.schemas.project import PublicAnalytics

        result = await async_session.execute(
            select(ProjectPublic).where(ProjectPublic.project_id == project_id)
        )
        project_public = result.scalars().first()
        if not project_public:
            return None

        # Resolve the assigned analytics instance (if any) via the direct
        # FK; a dangling reference (instance deleted mid-request) simply
        # yields no analytics block.
        analytics: PublicAnalytics | None = None
        if project_public.analytics_id is not None:
            analytics_row = (
                (
                    await async_session.execute(
                        select(OrganizationAnalytics).where(
                            OrganizationAnalytics.id == project_public.analytics_id
                        )
                    )
                )
                .scalars()
                .first()
            )
            if analytics_row is not None:
                analytics = PublicAnalytics(
                    provider=analytics_row.provider,
                    config=analytics_row.config,
                )

        return ProjectPublicRead(
            **project_public.model_dump(),
            analytics=analytics,
        )

    async def publish_project(
        self,
        *,
        async_session: AsyncSession,
        project_id: UUID,
        user_id: UUID | None = None,
    ) -> ProjectPublic:
        project = (
            (
                await async_session.execute(
                    select(Project).where(Project.id == project_id)
                )
            )
            .scalars()
            .first()
        )
        if not project:
            raise Exception("Project not found")
        project_public: ProjectPublic | None = (
            (
                await async_session.execute(
                    select(ProjectPublic).where(ProjectPublic.project_id == project_id)
                )
            )
            .scalars()
            .first()
        )
        # The public page opens where the project's creator left it, else
        # where the publisher did, else where any member did. A project with
        # no view at all (its creator removed, no one else opened it) opens on
        # the default view rather than failing the publish.
        initial_view_state = (
            await async_session.execute(
                select(UserProjectLink.initial_view_state)
                .where(
                    UserProjectLink.project_id == project_id,
                    UserProjectLink.initial_view_state.is_not(None),
                    cast(UserProjectLink.initial_view_state, Text).not_in(
                        ("{}", "null")
                    ),
                )
                .order_by(
                    (UserProjectLink.user_id == project.user_id).desc(),
                    (UserProjectLink.user_id == user_id).desc(),
                    UserProjectLink.id,
                )
                .limit(1)
            )
        ).scalar_one_or_none() or dict(DEFAULT_INITIAL_VIEW_STATE)
        # D7: a non-shareable link never reaches the public config — publishing
        # would hand the layer to everyone, and its adder could not share it at
        # all.
        project_layers = await crud_layer_project.get_layers(
            async_session=async_session, project_id=project_id, only_shareable=True
        )
        published_link_ids = {pl.id for pl in project_layers}
        # `catalog_materialize` is served live precisely because it keeps
        # moving; a snapshot of it would describe a long-ready layer as pending
        # forever. The public viewer needs the item, not the job.
        for pl in project_layers:
            props = getattr(pl, "other_properties", None)
            if isinstance(props, dict) and "catalog_materialize" in props:
                pl.other_properties = {
                    k: v for k, v in props.items() if k != "catalog_materialize"
                }

        # Import here to avoid circular imports
        from core.crud.crud_layer_project_group import layer_project_group
        from core.schemas.project import ILayerProjectGroupRead

        project_layer_groups_db = await layer_project_group.get_groups_by_project(
            async_session=async_session, project_id=project_id
        )

        # Convert to schema objects
        project_layer_groups = [
            ILayerProjectGroupRead(**group.model_dump())
            for group in project_layer_groups_db
        ]

        new_project_public_project_config = ProjectPublicProjectConfig(
            id=project.id,
            name=project.name,
            description=project.description,
            tags=project.tags,
            thumbnail_url=project.thumbnail_url,
            initial_view_state=initial_view_state,
            basemap=project.basemap,
            custom_basemaps=project.custom_basemaps,
            # Kept in step with the layers above, so the public config never
            # orders a link it does not carry.
            layer_order=[
                link_id
                for link_id in (project.layer_order or [])
                if link_id in published_link_ids
            ],
            max_extent=project.max_extent,
            folder_id=project.folder_id,
            builder_config=project.builder_config,
        )
        from core.services.map_document import map_snapshot

        map_document, styles = await map_snapshot(
            async_session,
            project_id=project.id,
            user_id=user_id,
            link_ids=published_link_ids,
            view_state=initial_view_state,
        )
        new_project_public_config = ProjectPublicConfig(
            layers=project_layers,
            layer_groups=project_layer_groups,
            project=new_project_public_project_config,
            map=map_document,
            styles=styles,
        )
        new_config = json.loads(new_project_public_config.model_dump_json())
        # Keep updated changes with every run; a snapshot of it would show a
        # copy as refreshing or paused for as long as the publication lives.
        for published_layer in new_config["layers"]:
            for field in KEEP_UPDATED_READ_FIELDS:
                published_layer.pop(field, None)

        # Update in place when a public row already exists so we preserve
        # custom_domain_id, password, subdomain, analytics_id across
        # re-publish. The previous delete+recreate flow silently dropped
        # the custom-domain assignment every time the user clicked "Update".
        if project_public:
            project_public.config = new_config
            await async_session.commit()
            await async_session.refresh(project_public)
            return project_public

        new_project_public = ProjectPublic(
            project_id=project_id,
            config=new_config,
        )
        async_session.add(new_project_public)
        await async_session.commit()
        return new_project_public

    async def unpublish_project(
        self, *, async_session: AsyncSession, project_id: str
    ) -> None:
        public_project = (
            (
                await async_session.execute(
                    select(ProjectPublic).where(ProjectPublic.project_id == project_id)
                )
            )
            .scalars()
            .first()
        )
        # Unpublishing a project that has no public page is a no-op, so a
        # repeated click or a stale page cannot fail.
        if public_project:
            await async_session.delete(public_project)
            await async_session.commit()
        return None

    async def unpublish_projects_in(
        self, async_session: AsyncSession, folder_ids: list[UUID]
    ) -> None:
        """Unpublish every project inside these folders that has a public
        page. Used when a folder is soft-deleted so a project's
        public URL 404s immediately instead of continuing to serve the
        last-published config."""
        project_ids = (
            (
                await async_session.execute(
                    select(ProjectPublic.project_id)
                    .join(Project, Project.id == ProjectPublic.project_id)
                    .where(Project.folder_id.in_(folder_ids))
                )
            )
            .scalars()
            .all()
        )
        for project_id in project_ids:
            await self.unpublish_project(
                async_session=async_session, project_id=str(project_id)
            )

    async def delete(self, db: AsyncSession, *, id: UUID) -> None:
        """Soft delete: set `deleted_at` and, if published, unpublish first —
        rows stay so a restore can undo this; DuckLake data for the
        project's layers is untouched (the purge task removes it later)."""
        project = await db.get(Project, id)
        if project is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Project not found"
            )
        if project.deleted_at is not None:
            return
        public = (
            await db.execute(
                select(ProjectPublic.id).where(ProjectPublic.project_id == id)
            )
        ).scalar_one_or_none()
        if public is not None:
            await self.unpublish_project(async_session=db, project_id=str(id))
        project.deleted_at = datetime.now(timezone.utc)
        db.add(project)
        await db.commit()


project = CRUDProject(Project)


# --- what published snapshots show of a connection layer (spec 12) ------------

# The published layer entries naming one of the patched layers take the new
# values (`||` replaces those keys); every other entry, and everything else in
# the config, is left as published. A locked entry carries none of the fields
# and stays as it is. `jsonb_array_elements` fails on anything but an array,
# and SQL does not promise the order of AND-ed conditions, so both statements
# test the type in a CASE, which is evaluated in order: a row whose `layers`
# is not an array is never read as one, and never fails an apply.
_PUBLISHED_WITH_LAYERS = """
SELECT pp.id FROM {schema}.project_public pp
 WHERE CASE WHEN jsonb_typeof(pp.config -> 'layers') = 'array'
            THEN EXISTS (SELECT 1 FROM jsonb_array_elements(pp.config -> 'layers') e
                          WHERE e.value ->> 'layer_id' = ANY(:keys))
            ELSE FALSE END
 ORDER BY pp.id
"""
_PATCH_SNAPSHOT = """
UPDATE {schema}.project_public pp
   SET config = CASE WHEN jsonb_typeof(pp.config -> 'layers') = 'array'
       THEN jsonb_set(pp.config, '{{layers}}', COALESCE(
           (SELECT jsonb_agg(CASE WHEN p.patch IS NOT NULL
                                       AND e.value -> 'locked' IS DISTINCT FROM 'true'::jsonb
                                  THEN e.value || p.patch ELSE e.value END
                             ORDER BY e.ordinality)
              FROM jsonb_array_elements(pp.config -> 'layers')
                   WITH ORDINALITY AS e (value, ordinality)
              LEFT JOIN jsonb_each(CAST(:patches AS jsonb)) AS p (layer_id, patch)
                     ON p.layer_id = e.value ->> 'layer_id'),
           '[]'::jsonb))
       ELSE pp.config END
 WHERE pp.id = :id
"""


async def patch_public_snapshots(
    conn: AsyncConnection, layer_ids: Sequence[UUID]
) -> int:
    """Rewrite what published snapshots show of these layers' sources, from
    the current rows, and return how many published projects were patched.

    Of every entry in `project_public.config->'layers'` naming one of the
    layers (a project may show a layer more than once, and a layer removed
    since publishing is still public), only the fields that come from its
    source change (`url`, `connection`, `connection_state`,
    `connection_legend_urls`, `connection_styles`,
    `connection_source_layer`), by the rules of a layer
    read (`layer_read_fields`): no legend URL for server delivery, and no
    `url` either. Nothing else is republished, so an edit made after
    publishing stays unpublished until the owner publishes again: fixing a
    source must not publish anything the owner has not published.

    Runs on the caller's connection: fixing an address patches in the same
    transaction as it writes, and reads the rows it wrote.
    """
    wanted = list(dict.fromkeys(layer_ids))
    if not wanted:
        return 0
    schema = settings.SCHEMA
    published = (
        (
            await conn.execute(
                text(_PUBLISHED_WITH_LAYERS.format(schema=schema)),
                {"keys": [str(layer_id) for layer_id in wanted]},
            )
        )
        .scalars()
        .all()
    )
    if not published:
        return 0
    urls: dict[UUID, str | None] = {
        row.id: row.url
        for row in await conn.execute(
            text(f"SELECT id, url FROM {schema}.layer WHERE id = ANY(:ids)"),
            {"ids": wanted},
        )
    }
    links = await layer_links(conn, wanted)
    patches: dict[str, dict[str, Any]] = {}
    for layer_id in wanted:
        if layer_id not in urls:
            continue
        fields = layer_read_fields(links.get(layer_id))
        summary, styles = fields["connection"], fields["connection_styles"]
        server = summary is not None and summary.delivery == "server"
        patches[str(layer_id)] = {
            "url": None if server else urls[layer_id],
            "connection": summary.model_dump(mode="json") if summary else None,
            "connection_state": fields["connection_state"],
            "connection_legend_urls": fields["connection_legend_urls"],
            "connection_styles": (
                [style.model_dump(mode="json") for style in styles]
                if styles is not None
                else None
            ),
            "connection_source_layer": fields["connection_source_layer"],
        }
    patched = 0
    for public_id in published:
        result = await conn.execute(
            text(_PATCH_SNAPSHOT.format(schema=schema)),
            {"id": public_id, "patches": json.dumps(patches)},
        )
        patched += result.rowcount
    return patched
