import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { toast } from "react-toastify";

import { detailOf, statusOf } from "@/lib/api/apiError";
import {
  gatewayUrl,
  getConnectionPreviewAccess,
  markConnectionUsed,
  refreshConnections,
  reportConnectionStatus,
  resolveLayers,
  setConnectionPinned,
  updateConnection,
  useConnection,
  useConnectionUsage,
} from "@/lib/api/connections";
import { refreshContentFeed } from "@/lib/api/content";
import { getWritableFolders, useFolders } from "@/lib/api/folders";
import { createLayer, createRasterLayer } from "@/lib/api/layers";
import { useJobs } from "@/lib/api/processes";
import { addProjectLayers, useProject, useProjectLayers } from "@/lib/api/projects";
import { addRunningJobIds } from "@/lib/store/jobs/slice";
import { xyzTiles } from "@/lib/transformers/xyz";
import { type ConnectionFailure, addressCharactersRefused, failureOf } from "@/lib/utils/connections";
import { inspectWithCourier } from "@/lib/utils/courier";
import { defaultLayerName, extentWkt, pickedLayers, selectionBounds } from "@/lib/utils/externalService";
import type { GetContentQueryParams } from "@/lib/validations/common";
import type {
  Connection,
  ConnectionUsage,
  InspectResult,
  OfferedStyle,
  ServiceDescription,
  ServiceLayer,
} from "@/lib/validations/connection";
import type { Folder } from "@/lib/validations/folder";
import { createRasterLayerSchema } from "@/lib/validations/layer";

import type { FlowController } from "@/hooks/addLayer/flow";
import { useShareNotice } from "@/hooks/addLayer/useShareNotice";
import { isFinalRefusal, retryDelayMs } from "@/hooks/map/useGatewayAccess";
import { useAppDispatch } from "@/hooks/store/ContextHooks";

/** What the preview map draws: tile templates and the size of their images when the answer names one (WMS), or a COG
 * through the cog protocol. An XYZ template is drawn as the map draws it (`xyzTiles`): one address per subdomain, and
 * a TMS one with `scheme: "tms"`. */
export type ConnectionPreview = { tiles: string[]; tileSize?: number; scheme?: "tms" } | { cog: string };

/** A preview of tiles, at the size their answer names. */
const tilesPreview = (tiles: string, tileSize?: number | null): ConnectionPreview => ({
  tiles: [tiles],
  ...(tileSize ? { tileSize } : {}),
});

export type ConnectionFooterKey =
  | "connection_footer_browser"
  | "connection_footer_server"
  | "connection_footer_copy";

export type ConnectionViewState = {
  connection?: Connection;
  /** The connection itself cannot be read: it is gone, or the caller has no access to it. */
  unavailable: boolean;
  /** What the service offers, as the inspect route answered. */
  description?: ServiceDescription;
  status: "loading" | "ready" | "failed";
  failure?: ConnectionFailure;
  /** The service's own words, redacted, when it gave any. */
  failureDetail?: string;
  /** The "reading the service" spinner: on a first read without a stored description, or while a refresh runs.
   * A stored description arrives from the database, so nothing spins while it does. */
  reading: boolean;
  preview?: ConnectionPreview;
  footerKey: ConnectionFooterKey;
  usage?: ConnectionUsage;
  /** When the description shown was read from the service. */
  describedAt?: string;
  refreshing: boolean;
  /** Reads the service again ("Refresh layer list"); ticked layers it still offers stay ticked. */
  refreshLayers: () => void;
  /** Picked layer names, in pick order: a WMS draws them in that order. */
  selected: string[];
  toggleLayer: (name: string) => void;
  /** The layer last picked, which the details describe. */
  focusedId: string | null;
  name: string;
  setName: (value: string) => void;
  folders?: Folder[];
  selectedFolder?: Folder | null;
  setSelectedFolder: (folder: Folder | null) => void;
  /** Renames the connection (its editors). */
  rename: (name: string) => Promise<void>;
  togglePinned: () => Promise<void>;
};

export type ConnectionView = FlowController & { view: ConnectionViewState };

/** A signed preview path lives 900 s; it is asked for again at 80 % of that. */
const PREVIEW_LIFETIME_MS = 900_000;
const PREVIEW_REFRESH_MS = 720_000;

/** How long picking several WMS layers settles before their combined template is asked for. */
const RESOLVE_DEBOUNCE_MS = 300;

/** The folders query the other Add Layer flows send, so they share one answer. */
const FOLDER_QUERY: GetContentQueryParams = { order: "descendent", order_by: "updated_at" };

/** What a failed courier read reports, worded as the gateway words a failing service: the status alone, never the
 * service's own text, which everyone who opens the connection would read. */
const neutralDetail = (status?: number | null): string =>
  status == null
    ? "The server does not answer"
    : status < 400
      ? "The server's answer cannot be used"
      : `The server answers ${status}`;

/** What a raster layer shows of the service: the picked WMS layers, one WMTS layer, nothing for an address that
 * is itself the layer. */
const resourceOf = (description: ServiceDescription, layers: ServiceLayer[]): Record<string, unknown> => {
  if (description.direct) return {};
  if (description.kind === "wms") return { layers: layers.map((layer) => layer.name) };
  if (description.kind === "wmts" && layers.length) return { layer: layers[0].name };
  return {};
};

/** The styles one picked service layer offers, by name and title: a server layer's legends come from the gateway. */
const offeredStyles = (layers: ServiceLayer[]): OfferedStyle[] =>
  layers.length === 1 ? layers[0].styles.map((style) => ({ name: style.name, title: style.title })) : [];

const isOffered = (description: ServiceDescription, name: string) =>
  pickedLayers(description, [name]).length > 0;

/**
 * One saved connection: what its service offers, a preview of the picked layers, and the layer they become;
 * no UI.
 *
 * The inspect route answers from the description our server stored when there is one, so the list shows at once;
 * otherwise our server reads the service, or the browser carries the documents when only it reaches the service.
 * Browser delivery draws from templates the gateway builds; server delivery draws through the gateway's signed
 * paths, and the layer stores only what it shows of the service. A WFS feature type is copied into GOAT.
 */
export const useConnectionView = ({
  connectionId,
  projectId,
  defaultFolderId,
  readOnly,
  onDone,
}: {
  connectionId: string;
  projectId?: string;
  defaultFolderId?: string;
  /** Shows the connection without the action that adds its layers. */
  readOnly?: boolean;
  onDone?: () => void;
}): ConnectionView => {
  const { t } = useTranslation("common");
  const dispatch = useAppDispatch();
  const { mutate: mutateJobs } = useJobs({ read: false });
  const { project, mutate: mutateProject } = useProject(projectId);
  const { mutate: mutateProjectLayers } = useProjectLayers(projectId);
  const notice = useShareNotice(projectId);
  const { folders: allFolders } = useFolders(FOLDER_QUERY);
  const folders = getWritableFolders(allFolders);
  const { connection, isError: connectionError } = useConnection(connectionId);
  const { usage } = useConnectionUsage(connectionId);

  const [description, setDescription] = useState<ServiceDescription>();
  const [describedAt, setDescribedAt] = useState<string>();
  const [status, setStatus] = useState<ConnectionViewState["status"]>("loading");
  const [failure, setFailure] = useState<ConnectionFailure>();
  const [failureDetail, setFailureDetail] = useState<string>();
  const [refreshing, setRefreshing] = useState(false);
  const [selected, setSelected] = useState<string[]>([]);
  const [focusedId, setFocusedId] = useState<string | null>(null);
  const [customName, setCustomName] = useState<string | null>(null);
  const [selectedFolder, setSelectedFolder] = useState<Folder | null>();
  const [isBusy, setIsBusy] = useState(false);
  /** A preview that needed a request, with the picks it was asked for, so an answer for older picks never shows. */
  const [asked, setAsked] = useState<{ key: string; preview?: ConnectionPreview }>();
  const folderInitialized = useRef(false);
  /** Bumped on every read, so a slow answer cannot land late. */
  const attempt = useRef(0);
  /** The address last read, and the connection last marked used. */
  const readFor = useRef<string | undefined>(undefined);
  const markedFor = useRef<string | undefined>(undefined);

  // The project's own folder, as for an upload; otherwise the one the host was showing.
  useEffect(() => {
    if (!folders.length || folderInitialized.current) return;
    const initial =
      folders.find((folder) => folder.id === project?.folder_id) ??
      folders.find((folder) => folder.id === defaultFolderId);
    if (initial) {
      setSelectedFolder(initial);
      folderInitialized.current = true;
    }
  }, [folders, project?.folder_id, defaultFolderId]);

  const read = useCallback(async (target: Connection, refresh: boolean) => {
    const current = ++attempt.current;
    setRefreshing(refresh);
    let answer: InspectResult | ConnectionFailure;
    try {
      // The stored address byte for byte and no sign-in kind: reading the connection is enough, and the gateway
      // signs in with the stored sign-in.
      answer = await inspectWithCourier({
        url: target.url,
        kind: target.kind,
        connection_id: target.id,
        refresh,
      });
    } catch (error) {
      const code = statusOf(error);
      answer = code === 400 || code === 422 ? "invalid" : "unreachable";
    }
    if (current !== attempt.current) return;
    setRefreshing(false);
    // Only the browser knows whether a service it fetched answered; once per read.
    if (typeof answer !== "string" && answer.fetched_by === "browser") {
      const report =
        answer.state === "described"
          ? reportConnectionStatus(target.id, "ok")
          : reportConnectionStatus(target.id, "failed", neutralDetail(answer.upstream_status));
      report.catch(() => undefined);
    }
    const next = typeof answer !== "string" && answer.state === "described" ? answer.description : undefined;
    if (!next || typeof answer === "string") {
      setFailure(typeof answer === "string" ? answer : failureOf(answer));
      setFailureDetail((typeof answer !== "string" && answer.detail) || undefined);
      // A refresh that fails keeps the list it would have replaced.
      setStatus((previous) => (refresh && previous === "ready" ? "ready" : "failed"));
      return;
    }
    setFailure(undefined);
    setFailureDetail(undefined);
    setDescription(next);
    setDescribedAt(answer.described_at ?? undefined);
    setStatus("ready");
    if (refresh) {
      setSelected((previous) => previous.filter((name) => isOffered(next, name)));
      setFocusedId((previous) => (previous && isOffered(next, previous) ? previous : null));
    } else {
      // The layers a pasted GetMap address named start ticked.
      const preselected = next.preselect.filter((name) => isOffered(next, name));
      const picked = next.multiple ? preselected : preselected.slice(0, 1);
      setSelected(picked);
      setFocusedId(picked[0] ?? null);
    }
  }, []);

  // Opening reads the connection's service; a changed address (an edit) reads it again. Keyed by the address, not
  // the object: marking the connection used hands back a new one.
  useEffect(() => {
    if (!connection) return;
    const key = `${connection.id}\n${connection.kind}\n${connection.url}`;
    if (readFor.current === key) return;
    readFor.current = key;
    if (markedFor.current !== connection.id) {
      markedFor.current = connection.id;
      markConnectionUsed(connection.id).catch(() => undefined);
    }
    void read(connection, false);
  }, [connection, read]);

  const refreshLayers = useCallback(() => {
    if (connection) void read(connection, true);
  }, [connection, read]);

  const toggleLayer = useCallback(
    (name: string) => {
      if (!description) return;
      const layer = description.layers.find((entry) => entry.name === name);
      if (!layer || layer.refusal) return;
      setFocusedId(name);
      setSelected((previous) =>
        description.multiple
          ? previous.includes(name)
            ? previous.filter((entry) => entry !== name)
            : [...previous, name]
          : [name]
      );
    },
    [description]
  );

  const picked = useMemo(
    () => (description ? pickedLayers(description, selected) : []),
    [description, selected]
  );
  const pickKey = picked.map((layer) => layer.name).join("\n");
  const delivery = connection?.delivery;
  const id = connection?.id;

  // One picked layer of a browser delivered service draws from the template its description carries.
  const ownRequest =
    delivery === "browser" && description?.mode === "live" && !description.direct && picked.length === 1
      ? picked[0].browser
      : undefined;

  // Everything else asks: several WMS layers and an address that is the layer ask the gateway for their template,
  // a server delivered connection for a signed preview path, asked again before it expires. As for the map's layers,
  // a refusal stops the preview, a failure that may pass is asked again later.
  useEffect(() => {
    if (!id || !description || description.mode !== "live") return;
    const names = pickKey ? pickKey.split("\n") : [];
    const key = pickKey;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const show = (preview?: ConnectionPreview) => {
      if (!cancelled) setAsked({ key, preview });
    };

    if (delivery === "server") {
      if (!description.direct && !names.length) return;
      let failures = 0;
      let answeredAt = 0;
      const ask = async () => {
        try {
          const access = await getConnectionPreviewAccess(id, { layers: names });
          if (cancelled) return;
          failures = 0;
          answeredAt = Date.now();
          show(tilesPreview(gatewayUrl(access.tiles), access.tile_size));
          timer = setTimeout(ask, PREVIEW_REFRESH_MS);
        } catch (error) {
          if (cancelled) return;
          // Refused or gone: no preview, and no further requests.
          if (isFinalRefusal(error)) return show(undefined);
          // The preview shown stays while its path works.
          if (!answeredAt || Date.now() - answeredAt >= PREVIEW_LIFETIME_MS) show(undefined);
          failures += 1;
          timer = setTimeout(ask, retryDelayMs(failures));
        }
      };
      void ask();
    } else if (description.direct || names.length > 1) {
      const resolve = async () => {
        try {
          const resource = resourceOf(description, pickedLayers(description, names));
          const [result] = await resolveLayers(description, [resource]);
          if (!result?.offered || !result.url) return show(undefined);
          show(
            description.kind === "cog"
              ? { cog: result.url }
              : description.kind === "xyz"
                ? xyzTiles(result.url)
                : tilesPreview(result.url, result.tile_size)
          );
        } catch {
          show(undefined);
        }
      };
      if (description.direct) void resolve();
      else timer = setTimeout(() => void resolve(), RESOLVE_DEBOUNCE_MS);
    }
    return () => {
      cancelled = true;
      if (timer) clearTimeout(timer);
    };
  }, [id, delivery, description, pickKey]);

  const preview: ConnectionPreview | undefined = ownRequest
    ? tilesPreview(ownRequest.template, ownRequest.tile_size)
    : asked?.key === pickKey
      ? asked.preview
      : undefined;

  const suggestedName = description ? defaultLayerName(description, selected) : "";
  const name = customName ?? suggestedName;
  const hasPick = !!description && (description.direct || picked.length > 0);
  const isImport = description?.mode === "copy";

  const reset = useCallback(() => {
    setSelected([]);
    setFocusedId(null);
    setCustomName(null);
    setIsBusy(false);
    setSelectedFolder(undefined);
    folderInitialized.current = false;
  }, []);

  const submit = useCallback(async () => {
    if (readOnly || !connection || !description || !selectedFolder || !hasPick || !name.trim()) return;
    const layerName = name.trim();
    try {
      setIsBusy(true);
      if (description.mode === "copy") {
        // The connection holds the address and the sign-in: the import names the feature type alone, and
        // `layer_import` adds the layer to the project itself once the features are in.
        const job = await createLayer(
          {
            name: layerName,
            folder_id: selectedFolder.id,
            public_read: false,
            connection_id: connection.id,
            type_name: picked[0].name,
          },
          projectId
        );
        if (job?.jobID) {
          mutateJobs();
          dispatch(addRunningJobIds([job.jobID]));
        }
        toast.info(t("connect_service_import_started", { name: layerName }));
      } else {
        const bounds = selectionBounds(description, selected);
        const resource = resourceOf(description, picked);
        const base = {
          name: layerName,
          folder_id: selectedFolder.id,
          type: "raster" as const,
          data_type: description.kind,
          other_properties: {},
          connection_id: connection.id,
          ...(bounds ? { extent: extentWkt(bounds) } : {}),
        };
        let payload: Record<string, unknown>;
        if (connection.delivery === "server") {
          // The gateway builds every request: the layer stores what it shows of the service, no address.
          const styles = offeredStyles(picked);
          payload = { ...base, resource, ...(styles.length ? { styles } : {}) };
        } else {
          const [resolved] = await resolveLayers(description, [resource]);
          if (!resolved?.offered || !resolved.url) throw new Error("The service does not offer this layer");
          payload = {
            ...base,
            url: resolved.url,
            legend_urls: resolved.legend_urls,
            resource: resolved.resource ?? resource,
            ...(resolved.styles.length ? { styles: resolved.styles } : {}),
          };
        }
        const layer = await createRasterLayer(createRasterLayerSchema.parse(payload), projectId);
        if (projectId) {
          await addProjectLayers(projectId, [layer.id]);
          mutateProjectLayers();
          mutateProject();
        }
        toast.success(t("connect_service_added", { name: layerName }));
      }
      refreshContentFeed();
      void refreshConnections();
      reset();
      onDone?.();
    } catch (error) {
      console.error("error", error);
      toast.error(
        t(
          addressCharactersRefused(error) ? "address_characters_not_allowed" : "error_adding_external_dataset"
        )
      );
      setIsBusy(false);
    }
  }, [
    readOnly,
    connection,
    description,
    selectedFolder,
    hasPick,
    name,
    picked,
    selected,
    projectId,
    mutateJobs,
    dispatch,
    t,
    mutateProjectLayers,
    mutateProject,
    reset,
    onDone,
  ]);

  const rename = useCallback(
    async (value: string) => {
      const next = value.trim();
      if (!connection || !next || next === connection.name) return;
      try {
        await updateConnection(connection.id, { name: next });
        void refreshConnections();
      } catch (error) {
        toast.error(detailOf(error) ?? t("error"));
      }
    },
    [connection, t]
  );

  const togglePinned = useCallback(async () => {
    if (!connection) return;
    try {
      await setConnectionPinned(connection.id, !connection.pinned);
      void refreshConnections();
    } catch (error) {
      toast.error(detailOf(error) ?? t("error"));
    }
  }, [connection, t]);

  const reason = !description
    ? undefined
    : !hasPick
      ? t(description.multiple ? "connect_service_pick_layers" : "connect_service_pick_layer")
      : !name.trim()
        ? t("connect_service_name_needed")
        : !selectedFolder
          ? t("connect_service_folder_needed")
          : undefined;

  const count = description?.direct ? 1 : Math.max(picked.length, 1);
  const action = useMemo(
    () => ({
      label: t("connection_add_layers", { count }),
      disabled: !!readOnly || !description || !!reason || isBusy,
      reason,
      notice,
      run: submit,
    }),
    [t, count, readOnly, description, reason, isBusy, notice, submit]
  );

  const footerKey: ConnectionFooterKey =
    connection?.kind === "wfs" || isImport
      ? "connection_footer_copy"
      : delivery === "server"
        ? "connection_footer_server"
        : "connection_footer_browser";

  return {
    action,
    isBusy,
    reset,
    view: {
      connection,
      unavailable: !connection && [403, 404].includes(statusOf(connectionError) ?? 0),
      description,
      status,
      failure,
      failureDetail,
      reading: refreshing || (status === "loading" && !!connection && !connection.described_at),
      preview: description?.mode === "live" ? preview : undefined,
      footerKey,
      usage,
      describedAt,
      refreshing,
      refreshLayers,
      selected,
      toggleLayer,
      focusedId,
      name,
      setName: setCustomName,
      folders,
      selectedFolder,
      setSelectedFolder,
      rename,
      togglePinned,
    },
  };
};
