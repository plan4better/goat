"use client";

import { Alert, Box, useMediaQuery, useTheme } from "@mui/material";
import type { ReactNode } from "react";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useMap } from "react-map-gl/maplibre";

import { ICON_NAME, Icon } from "@p4b/ui/components/Icon";

import { useConnection, useConnections } from "@/lib/api/connections";
import { useSpaces } from "@/lib/api/content";
import { useFolders } from "@/lib/api/folders";
import { lastRoleSegment } from "@/lib/utils/content";
import type { GetContentQueryParams } from "@/lib/validations/common";
import type { Connection } from "@/lib/validations/connection";
import type { ContentItem, ContentRole, Space } from "@/lib/validations/content";

import type { FlowController, WorkflowUse } from "@/hooks/addLayer/flow";
import { useCatalogFlow } from "@/hooks/addLayer/useCatalogFlow";
import { useConnectionView } from "@/hooks/addLayer/useConnectionView";
import { useCreateFlow } from "@/hooks/addLayer/useCreateFlow";
import { useDatasetPickerFlow } from "@/hooks/addLayer/useDatasetPickerFlow";
import { useEditConnectionFlow } from "@/hooks/addLayer/useEditConnectionFlow";
import { type FetchSource, useFetchFlow } from "@/hooks/addLayer/useFetchFlow";
import { useNewConnectionFlow } from "@/hooks/addLayer/useNewConnectionFlow";
import { useUploadFlow } from "@/hooks/addLayer/useUploadFlow";

import AllConnectionsBody from "@/components/addLayer/AllConnectionsBody";
import CatalogBody from "@/components/addLayer/CatalogBody";
import { ConnectRail, type ConnectView } from "@/components/addLayer/ConnectPicker";
import ConnectionDeleteDialog from "@/components/addLayer/ConnectionDeleteDialog";
import ConnectionViewBody from "@/components/addLayer/ConnectionViewBody";
import CreateBody from "@/components/addLayer/CreateBody";
import DatasetPickerBody from "@/components/addLayer/DatasetPickerBody";
import FetchBody from "@/components/addLayer/FetchBody";
import NewConnectionBody from "@/components/addLayer/NewConnectionBody";
import UploadBody from "@/components/addLayer/UploadBody";
import { type AddLayerSourceId, addLayerSource } from "@/components/addLayer/sources";
import AppDialog, { AppDialogFooter } from "@/components/common/AppDialog";
import { SETTINGS_PANE_HEIGHT } from "@/components/map/panels/common/SettingsColumn";
import ShareDialog from "@/components/modals/content/ShareDialog";

/**
 * The chrome one source is shown in: a title, the body, and the flow's own control.
 *
 * A frame per source rather than one dialog holding all of them behind a tab bar. The
 * sources are not peers — uploading a file is a short form, browsing the catalog is a
 * search over thousands of collections — and each is sized for its own job here, which is
 * why nothing in this file animates a width or hides a body while the frame moves.
 *
 * It owns none of the rules: the flow publishes an `action` and the footer draws it.
 */
const AddLayerFrame = ({
  sourceId,
  controller,
  aside,
  instant,
  titleKey,
  hideAction,
  onClose,
  children,
}: {
  sourceId: AddLayerSourceId;
  /** In place of the source's own label. */
  titleKey?: string;
  controller: FlowController;
  /** A rail beside the body that stays while the body changes. */
  aside?: ReactNode;
  /** Skips the opening animation, for a frame that replaces one already open. */
  instant?: boolean;
  /** Leaves the footer with Cancel alone: a body that only browses, or one opened only to look at. */
  hideAction?: boolean;
  onClose: () => void;
  children: ReactNode;
}) => {
  const { t } = useTranslation("common");
  const source = addLayerSource(sourceId);

  const close = () => {
    controller.reset();
    onClose();
  };

  return (
    <AppDialog
      open
      onClose={close}
      icon={source.icon}
      title={t(titleKey ?? source.labelKey)}
      // Set outright rather than capped, because each source has a width of its own and
      // MUI's paper rules would otherwise win.
      maxWidth={source.width ?? 860}
      // The paper is a flex item: without this, content wider than the dialog (a long chip,
      // a wide field) stretched it past the window, and centring pushed it off the left edge.
      paperSx={{ minWidth: 0 }}
      // A browsing source lays out its own edges — a filter rail has to reach the frame —
      // so the dialog does not pad it and leave it to undo that. Forms keep their padding.
      bleed={source.wide}
      bodySx={source.wide ? undefined : { pt: 5 }}
      transitionDuration={instant ? 0 : undefined}
      notice={
        controller.action.notice ? (
          <Alert severity="info" icon={<Icon iconName={ICON_NAME.USERS} style={{ fontSize: 15 }} />}>
            {controller.action.notice}
          </Alert>
        ) : undefined
      }
      footer={
        <AppDialogFooter
          onCancel={close}
          primaryLabel={hideAction ? undefined : controller.action.label}
          onPrimary={() => void controller.action.run()}
          primaryDisabled={controller.action.disabled}
          primaryLoading={controller.isBusy}
          primaryTooltip={controller.action.disabled ? (controller.action.reason ?? "") : ""}
        />
      }>
      {aside ? (
        // One height for every pane, so changing what is chosen never resizes the dialog.
        <Box
          sx={{
            display: "flex",
            flexDirection: { xs: "column", md: "row" },
            flex: 1,
            minHeight: 0,
            // Room for the map beside the settings, never taller than the window allows.
            height: SETTINGS_PANE_HEIGHT,
          }}>
          {aside}
          <Box sx={{ flex: 1, minWidth: 0, display: "flex", flexDirection: "column" }}>{children}</Box>
        </Box>
      ) : (
        children
      )}
    </AppDialog>
  );
};

/**
 * One wrapper per source, so only the flow being used is mounted.
 *
 * Hooks cannot be called conditionally, so a single component holding all three would run
 * all three: opening the upload dialog would start the catalog flow's queries as well.
 * Split, each dialog costs only what it is for.
 */
const UploadDialog = ({
  projectId,
  defaultFolderId,
  initialFile,
  autoOpenSetup,
  onClose,
}: {
  projectId?: string;
  defaultFolderId?: string;
  initialFile?: File;
  autoOpenSetup?: boolean;
  onClose: () => void;
}) => {
  const controller = useUploadFlow({ projectId, defaultFolderId, initialFile, onDone: onClose });
  return (
    <AddLayerFrame sourceId="upload" controller={controller} onClose={onClose}>
      <UploadBody controller={controller} autoOpenSetup={autoOpenSetup} />
    </AddLayerFrame>
  );
};

const CreateDialog = ({ projectId, onClose }: { projectId?: string; onClose: () => void }) => {
  const controller = useCreateFlow({ projectId, onDone: onClose });
  return (
    <AddLayerFrame sourceId="create" controller={controller} onClose={onClose}>
      <CreateBody controller={controller} />
    </AddLayerFrame>
  );
};

/** The map's bounds when a dialog opens; absent on the dashboard, where there is no map. */
const useViewport = () => {
  const { map } = useMap();
  // Read once: the map cannot move behind a modal.
  const [viewport] = useState<[number, number, number, number] | undefined>(() => {
    const bounds = map?.getBounds();
    return bounds ? [bounds.getWest(), bounds.getSouth(), bounds.getEast(), bounds.getNorth()] : undefined;
  });
  return viewport;
};

type ConnectPaneProps = {
  projectId?: string;
  defaultFolderId?: string;
  rail: ReactNode;
  instant: boolean;
  workflow?: WorkflowUse;
  onClose: () => void;
};

/** The folders query the other Add Layer flows send, so they share one answer. */
const FOLDER_QUERY: GetContentQueryParams = { order: "descendent", order_by: "updated_at" };

/** A new connection, saved in the project's space, else in the space of the folder the dialog was opened from.
 * The connection made, or an existing one with the same address, opens in its own view. */
const NewConnectionPane = ({
  projectId,
  defaultFolderId,
  rail,
  instant,
  onClose,
  onOpen,
}: ConnectPaneProps & { onOpen: (id: string) => void }) => {
  const { folders, isLoading } = useFolders(FOLDER_QUERY);
  // Null while the folder is looked up, so Connect waits for its space as it waits for a project's.
  const spaceId =
    defaultFolderId && isLoading ? null : folders?.find((folder) => folder.id === defaultFolderId)?.space_id;
  const controller = useNewConnectionFlow({ projectId, spaceId, onCreated: onOpen });
  return (
    <AddLayerFrame
      sourceId="connect"
      controller={controller}
      aside={rail}
      instant={instant}
      // The connectors only lead to a form: Connect belongs to the form.
      hideAction={!controller.form.kind}
      onClose={onClose}>
      <NewConnectionBody controller={controller} onOpenConnection={onOpen} />
    </AddLayerFrame>
  );
};

/** OpenStreetMap and Overture share one flow, so switching between them keeps the area. */
const OpenDataPane = ({
  source,
  projectId,
  defaultFolderId,
  rail,
  instant,
  workflow,
  onClose,
}: ConnectPaneProps & { source: FetchSource }) => {
  const viewport = useViewport();
  const controller = useFetchFlow({
    projectId,
    defaultFolderId,
    // A workflow's area is kept with the node, never the map view of the moment.
    viewport: workflow ? undefined : viewport,
    initialSource: source,
    workflow,
    onDone: onClose,
  });
  const { fetch } = controller;
  useEffect(() => {
    if (fetch.source !== source) fetch.setSource(source);
  }, [fetch, source]);
  return (
    <AddLayerFrame
      sourceId="connect"
      controller={controller}
      aside={rail}
      instant={instant}
      // A workflow only fetches; it connects no web services.
      titleKey={workflow ? "fetch_data" : undefined}
      onClose={onClose}>
      <FetchBody controller={controller} />
    </AddLayerFrame>
  );
};

/** What a body that runs nothing hands its frame. */
const NO_ACTION: FlowController = {
  action: { label: "", disabled: true, run: () => undefined },
  isBusy: false,
  reset: () => undefined,
};

/** The rail alone while the connections load, so no view opens only to give way to another. */
const LoadingPane = ({ rail, instant, onClose }: ConnectPaneProps) => (
  <AddLayerFrame
    sourceId="connect"
    controller={NO_ACTION}
    aside={rail}
    instant={instant}
    hideAction
    onClose={onClose}>
    <Box />
  </AddLayerFrame>
);

/** Opening the share dialog for a connection, offered only for one `canShare` admits. */
type ShareProps = {
  onShare: (connection: Connection) => void;
  canShare: (connection: Connection) => boolean;
};

/** Every connection as a table, each opening its own view or its edit form. */
const AllConnectionsPane = ({
  projectId,
  onOpen,
  onShare,
  canShare,
  rail,
  instant,
  onClose,
}: ConnectPaneProps & ShareProps & { onOpen: (view: ConnectView) => void }) => (
  <AddLayerFrame
    sourceId="connect"
    controller={NO_ACTION}
    aside={rail}
    instant={instant}
    hideAction
    onClose={onClose}>
    <AllConnectionsBody
      projectId={projectId}
      onOpen={(id) => onOpen({ kind: "connection", id })}
      onEdit={(id) => onOpen({ kind: "connection", id, mode: "edit" })}
      onShare={onShare}
      canShare={canShare}
    />
  </AddLayerFrame>
);

/** One connection: its layers, a preview and the layer they become. `readOnly` leaves the footer without the
 * action that adds its layers. */
const ConnectionPane = ({
  id,
  readOnly,
  projectId,
  defaultFolderId,
  rail,
  instant,
  onClose,
  onOpen,
  onShare,
  canShare,
}: ConnectPaneProps &
  ShareProps & { id: string; readOnly?: boolean; onOpen: (view: ConnectView) => void }) => {
  const controller = useConnectionView({
    connectionId: id,
    projectId,
    defaultFolderId,
    readOnly,
    onDone: onClose,
  });
  const [deleting, setDeleting] = useState(false);
  const { connection } = controller.view;
  return (
    <AddLayerFrame
      sourceId="connect"
      controller={controller}
      aside={rail}
      instant={instant}
      hideAction={readOnly}
      onClose={onClose}>
      <ConnectionViewBody
        controller={controller}
        readOnly={readOnly}
        onShare={connection && canShare(connection) ? () => onShare(connection) : undefined}
        onEdit={() => onOpen({ kind: "connection", id, mode: "edit" })}
        onDelete={() => setDeleting(true)}
      />
      {deleting && connection && (
        <ConnectionDeleteDialog
          connection={connection}
          projectId={projectId}
          onClose={() => setDeleting(false)}
          onDeleted={() => onOpen({ kind: "all" })}
        />
      )}
    </AddLayerFrame>
  );
};

/** The form of a saved connection once it is read; saving, or its name in the breadcrumb, leads back to its
 * view. */
const EditConnectionPane = ({
  id,
  projectId,
  rail,
  instant,
  onClose,
  onOpen,
}: ConnectPaneProps & { id: string; onOpen: (view: ConnectView) => void }) => {
  const { connection, isError } = useConnection(id);
  // A connection that cannot be read (deleted meanwhile, or access gone) has no form: back to the list.
  const gone = !connection && !!isError;
  useEffect(() => {
    if (gone) onOpen({ kind: "all" });
  }, [gone, onOpen]);
  if (!connection) return <LoadingPane rail={rail} instant={instant} onClose={onClose} />;
  return (
    <EditConnectionFrame
      connection={connection}
      projectId={projectId}
      rail={rail}
      instant={instant}
      onClose={onClose}
      onBack={() => onOpen({ kind: "connection", id })}
    />
  );
};

const EditConnectionFrame = ({
  connection,
  projectId,
  rail,
  instant,
  onClose,
  onBack,
}: {
  connection: Connection;
  projectId?: string;
  rail: ReactNode;
  instant: boolean;
  onClose: () => void;
  onBack: () => void;
}) => {
  const controller = useEditConnectionFlow({ connection, projectId, onSaved: onBack });
  return (
    <AddLayerFrame
      sourceId="connect"
      controller={controller}
      aside={rail}
      instant={instant}
      onClose={onClose}>
      <NewConnectionBody
        controller={controller}
        onOpenConnection={onBack}
        edit={{ connectionName: connection.name, onBack }}
      />
    </AddLayerFrame>
  );
};

const WORKFLOW_KINDS: ConnectView["kind"][] = ["osm", "overture"];

const CONTENT_ROLES: ContentRole[] = ["owner", "editor", "viewer"];

/** The connection as the Content page lists it, which is what the share dialog takes. Its role is read through
 * `lastRoleSegment`, as every connection view reads it. */
const asContentItem = (connection: Connection): ContentItem => {
  const role = lastRoleSegment(connection.my_role ?? "") as ContentRole;
  return {
    type: "connection",
    id: connection.id,
    name: connection.name,
    space_id: connection.space_id ?? "",
    folder_id: connection.folder_id,
    created_at: connection.created_at ?? "",
    updated_at: connection.updated_at ?? "",
    my_role: CONTENT_ROLES.includes(role) ? role : "viewer",
    shared_with: connection.shared_with,
    is_public: false,
    is_shortcut: false,
    restricted: connection.restricted,
    // The connection read does not say whether a folder above restricts it.
    restricted_inherited: false,
    connection_kind: connection.kind,
    connection_status: connection.status,
  };
};

/** The share dialog of the Content page for a connection, opened from its view or the table. */
const ConnectionShareDialog = ({
  connection,
  space,
  onClose,
}: {
  connection: Connection;
  space: Space;
  onClose: () => void;
}) => {
  const { t } = useTranslation("common");
  // The folders the dialog names a grant inherited from; the query the other flows send, so they share one answer.
  const { folders } = useFolders(FOLDER_QUERY);
  return (
    <ShareDialog
      item={asContentItem(connection)}
      space={space}
      folders={folders ?? []}
      onClose={onClose}
      notice={t("connection_share_notice")}
    />
  );
};

/**
 * One dialog for everything that is connected rather than uploaded: the user's own connections
 * to web services, or open data GOAT hosts. The rail stays; only the side beside it changes.
 */
const ConnectDialog = ({
  projectId,
  defaultFolderId,
  workflow,
  connectionId,
  readOnly,
  onClose,
}: {
  projectId?: string;
  defaultFolderId?: string;
  workflow?: WorkflowUse;
  connectionId?: string;
  readOnly?: boolean;
  onClose: () => void;
}) => {
  // A workflow takes open data only, so it asks for no connection.
  const { connections, isLoading } = useConnections(workflow ? null : undefined);
  const { spaces } = useSpaces();
  const [sharing, setSharing] = useState<Connection | null>(null);
  // Sharing needs editor, as the share route does, and the connection's space among the user's own: the dialog
  // says where it lives, and a connection shared in from a space the user is not in has none to show.
  const shareSpaceOf = (connection: Connection): Space | undefined => {
    const role = lastRoleSegment(connection.my_role ?? "");
    if (role !== "owner" && role !== "editor") return undefined;
    return spaces.find((space) => space.id === connection.space_id);
  };
  const share: ShareProps = { onShare: setSharing, canShare: (connection) => !!shareSpaceOf(connection) };
  const sharingSpace = sharing ? shareSpaceOf(sharing) : undefined;
  // A workflow node opens on OpenStreetMap or what it saved; `connectionId` on that connection.
  const [view, setView] = useState<ConnectView | undefined>(() => {
    if (workflow) return { kind: workflow.initial?.params.source === "overture" ? "overture" : "osm" };
    if (connectionId) return { kind: "connection", id: connectionId };
    return undefined;
  });
  // Otherwise on all connections, or on a new one for someone who has none yet, chosen once when the list
  // first answers (a failed list answers none): a later answer never swaps the view under someone typing.
  if (!view && !isLoading) setView(connections.length ? { kind: "all" } : { kind: "new" });
  // The first frame opens as a dialog does; each one after replaces it in place.
  const opened = useRef(false);
  useEffect(() => {
    opened.current = true;
  });
  const rail = (
    <ConnectRail
      view={view}
      onPick={setView}
      kinds={workflow ? WORKFLOW_KINDS : undefined}
      connections={isLoading ? undefined : connections}
      personalSpaceId={spaces.find((space) => space.kind === "personal")?.id}
    />
  );
  const pane = {
    projectId,
    defaultFolderId,
    rail,
    instant: opened.current,
    workflow,
    onClose,
  };
  const renderPane = () => {
    if (!view) return <LoadingPane {...pane} />;
    if (view.kind === "new")
      return <NewConnectionPane {...pane} onOpen={(id) => setView({ kind: "connection", id })} />;
    if (view.kind === "all") return <AllConnectionsPane {...pane} {...share} onOpen={setView} />;
    // Keyed, so another connection opens with nothing carried over from the last one.
    if (view.kind === "connection" && view.mode === "edit")
      return <EditConnectionPane key={view.id} {...pane} id={view.id} onOpen={setView} />;
    if (view.kind === "connection")
      return (
        <ConnectionPane
          key={view.id}
          {...pane}
          {...share}
          id={view.id}
          readOnly={readOnly}
          onOpen={setView}
        />
      );
    return <OpenDataPane {...pane} source={view.kind} />;
  };
  return (
    <>
      {renderPane()}
      {sharing && sharingSpace && (
        <ConnectionShareDialog connection={sharing} space={sharingSpace} onClose={() => setSharing(null)} />
      )}
    </>
  );
};

const CatalogDialog = ({ projectId, onClose }: { projectId?: string; onClose: () => void }) => {
  // Absent on the dashboard, where there is no map: then nothing is boosted.
  const viewport = useViewport();
  const controller = useCatalogFlow({ projectId, onDone: onClose, viewport });
  return (
    <AddLayerFrame sourceId="catalog" controller={controller} onClose={onClose}>
      <CatalogBody controller={controller} />
    </AddLayerFrame>
  );
};

const MyDatasetsDialog = ({ projectId, onClose }: { projectId?: string; onClose: () => void }) => {
  const theme = useTheme();
  // The frame full-screens below `sm` (AppDialog's default), and a full-screen
  // paper is the whole viewport: the shelf fills the body rather than standing
  // at its own height and leaving a gap between the feed and the footer.
  const fullScreen = useMediaQuery(theme.breakpoints.down("sm"));
  const controller = useDatasetPickerFlow({ projectId, onDone: onClose });
  return (
    <AddLayerFrame sourceId="explorer" controller={controller} onClose={onClose}>
      <DatasetPickerBody mode="add" selection={controller.selection} fullHeight={fullScreen} />
    </AddLayerFrame>
  );
};

/**
 * A layer from one source, in a dialog of its own.
 *
 * Nothing is mounted until a source is asked for, so a host may render this permanently.
 */
const AddLayerDialog = ({
  source,
  projectId,
  defaultFolderId,
  initialFile,
  autoOpenSetup,
  workflow,
  connectionId,
  readOnly,
  onClose,
}: {
  /** Which source to show; `null` shows nothing. */
  source: AddLayerSourceId | null;
  projectId?: string;
  defaultFolderId?: string;
  /** A file the host already holds, e.g. one dropped on the map. */
  initialFile?: File;
  /** Opens the file's own settings as soon as they can be shown. */
  autoOpenSetup?: boolean;
  /** Connect service only: hands an OpenStreetMap or Overture choice to a workflow node, then closes. */
  workflow?: WorkflowUse;
  /** Connect service only: opens on this connection rather than on the list or a new one. */
  connectionId?: string;
  /** Connect service only: shows a connection without the action that adds its layers. */
  readOnly?: boolean;
  onClose: () => void;
}) => {
  if (source === "upload")
    return (
      <UploadDialog
        projectId={projectId}
        defaultFolderId={defaultFolderId}
        initialFile={initialFile}
        autoOpenSetup={autoOpenSetup}
        onClose={onClose}
      />
    );
  if (source === "create") return <CreateDialog projectId={projectId} onClose={onClose} />;
  if (source === "catalog") return <CatalogDialog projectId={projectId} onClose={onClose} />;
  if (source === "connect")
    return (
      <ConnectDialog
        projectId={projectId}
        defaultFolderId={defaultFolderId}
        workflow={workflow}
        connectionId={connectionId}
        readOnly={readOnly}
        onClose={onClose}
      />
    );
  if (source === "explorer") return <MyDatasetsDialog projectId={projectId} onClose={onClose} />;
  return null;
};

export default AddLayerDialog;
