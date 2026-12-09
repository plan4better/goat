"use client";

import { getCogMetadata } from "@geomatico/maplibre-cog-protocol";
import {
  Alert,
  Box,
  Button,
  CircularProgress,
  IconButton,
  Stack,
  Tab,
  Tabs,
  TextField,
  Tooltip,
  Typography,
  useTheme,
} from "@mui/material";
import { differenceInCalendarDays, formatDistance } from "date-fns";
import type { ReactNode } from "react";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import { ICON_NAME, ICON_SIZE, Icon } from "@p4b/ui/components/Icon";

import { useDateFnsLocale } from "@/i18n/utils";

import { type ConnectionFailure, FAILURE_KEY, KIND_LABEL } from "@/lib/utils/connections";
import { lastRoleSegment, sharedAudienceOf } from "@/lib/utils/content";
import type { CogPreview } from "@/lib/utils/externalService";
import { cogPreview, pickedLayers, selectionBounds, serviceLayers } from "@/lib/utils/externalService";
import type { Connection, ConnectionKind, ServiceDescription } from "@/lib/validations/connection";

import type { ConnectionView } from "@/hooks/addLayer/useConnectionView";

import ConnectLayerList from "@/components/addLayer/ConnectLayerList";
import ConnectPreview from "@/components/addLayer/ConnectPreview";
import UploadDestinationPill from "@/components/addLayer/UploadDestinationPill";
import LabeledField from "@/components/common/LabeledField";
import type { PopperMenuItem } from "@/components/common/PopperMenu";
import StatusPill from "@/components/common/StatusPill";
import MarkBlock from "@/components/dashboard/common/MarkBlock";
import AudienceChip from "@/components/dashboard/content/AudienceChip";
import ContentKebab from "@/components/dashboard/content/ContentKebab";

/** Values that may hold `&`, `<` or `/` (a host, a service's text): React escapes them once, i18next must not as
 * well. */
const PLAIN = { escapeValue: false };

/** A sentence with an optional value left out: no double space. */
const tidy = (text: string) => text.replace(/\s{2,}/g, " ").trim();

/** A few projections, then a count: some services list twenty-five. Web Mercator first, since it decides. */
const projectionSummary = (crs: string[], more: (count: number) => string) => {
  const ordered = [...crs].sort((a, b) => Number(b === "EPSG:3857") - Number(a === "EPSG:3857"));
  const shown = ordered.slice(0, 4).join(", ");
  return ordered.length > 4 ? `${shown} ${more(ordered.length - 4)}` : shown;
};

/** How many days a connection has been failing, at least one. */
const failingDays = (connection: Connection): number => {
  const since = connection.failing_since ?? connection.checked_at;
  const days = since ? differenceInCalendarDays(new Date(), new Date(since)) : 1;
  return Number.isFinite(days) ? Math.max(1, days) : 1;
};

/** The service's words under what went wrong. */
const FailureText = ({
  failure,
  detail,
  kind,
}: {
  failure: ConnectionFailure;
  detail?: string;
  kind: ConnectionKind;
}) => {
  const { t } = useTranslation("common");
  return (
    <Stack spacing={1}>
      <Typography variant="body2" color="error">
        {failure === "unrecognised"
          ? t("connection_failure_not_a_service", { type: KIND_LABEL[kind], interpolation: PLAIN })
          : t(FAILURE_KEY[failure])}
      </Typography>
      {detail && (
        <Typography variant="caption" color="text.secondary" sx={{ overflowWrap: "anywhere" }}>
          {t("connection_failure_detail", { detail, interpolation: PLAIN })}
        </Typography>
      )}
    </Stack>
  );
};

/** The name, edited in place: Enter or leaving the field saves once, Escape keeps the old name and does not close
 * the dialog. */
export const RenameField = ({
  name,
  onDone,
}: {
  name: string;
  /** The typed name, or none when the edit was dropped. */
  onDone: (value?: string) => void;
}) => {
  const { t } = useTranslation("common");
  // The field goes away once done; a blur on the way out must not save a second time.
  const done = useRef(false);
  const finish = (value?: string) => {
    if (done.current) return;
    done.current = true;
    onDone(value);
  };
  return (
    <TextField
      size="small"
      autoFocus
      defaultValue={name}
      inputProps={{ "aria-label": t("rename") }}
      onBlur={(event) => finish(event.target.value)}
      onKeyDown={(event) => {
        if (event.key === "Enter") {
          event.preventDefault();
          finish((event.target as HTMLInputElement).value);
        } else if (event.key === "Escape") {
          event.stopPropagation();
          finish();
        }
      }}
    />
  );
};

/** Pins the connection to the rail, or unpins it: the size of the row's and the header's menu button beside it. */
export const PinButton = ({ pinned, onToggle }: { pinned: boolean; onToggle: () => void }) => {
  const { t } = useTranslation("common");
  const theme = useTheme();
  const label = t(pinned ? "connection_unpin" : "connection_pin");
  return (
    <Tooltip title={label} disableInteractive>
      <IconButton
        size="small"
        aria-label={label}
        aria-pressed={pinned}
        onClick={onToggle}
        sx={{ width: theme.spacing(7), height: theme.spacing(7), borderRadius: 1, flexShrink: 0 }}>
        <Icon
          iconName={ICON_NAME.BOOKMARK}
          style={{ fontSize: ICON_SIZE.medium }}
          htmlColor={pinned ? theme.palette.primary.main : theme.palette.text.secondary}
        />
      </IconButton>
    </Tooltip>
  );
};

/** Name (inline rename for editors), Live or Copy, what and where it is, pin, audience, Share and the menu. */
const Header = ({
  controller,
  connection,
  onShare,
  onEdit,
  onDelete,
}: {
  controller: ConnectionView;
  connection: Connection;
  onShare?: () => void;
  onEdit?: () => void;
  onDelete?: () => void;
}) => {
  const { t } = useTranslation("common");
  const theme = useTheme();
  const dateLocale = useDateFnsLocale();
  const { view } = controller;
  const [renaming, setRenaming] = useState(false);
  const role = lastRoleSegment(connection.my_role ?? "");
  const canEdit = role === "owner" || role === "editor";
  // Sharing needs editor, as the share route does.
  const share = canEdit ? onShare : undefined;
  const live = view.footerKey !== "connection_footer_copy";
  const audience = sharedAudienceOf(connection);

  const type = KIND_LABEL[connection.kind];
  const meta = view.describedAt
    ? t("connection_meta", {
        type,
        host: connection.host,
        time: formatDistance(new Date(view.describedAt), new Date(), { addSuffix: true, locale: dateLocale }),
        interpolation: PLAIN,
      })
    : [type, connection.host].filter(Boolean).join(" · ");

  const menuItems: PopperMenuItem[] = [
    ...(canEdit ? [{ id: "rename", label: t("rename"), icon: ICON_NAME.EDIT }] : []),
    { id: "refresh", label: t("connection_refresh_layers"), icon: ICON_NAME.REFRESH },
    ...(canEdit && onEdit ? [{ id: "edit", label: t("connection_edit"), icon: ICON_NAME.EDITPEN }] : []),
    ...(role === "owner" && onDelete
      ? [{ id: "delete", label: t("delete"), icon: ICON_NAME.TRASH, color: theme.palette.error.main }]
      : []),
  ];
  const select = (item: PopperMenuItem) => {
    if (item.id === "rename") setRenaming(true);
    else if (item.id === "refresh") view.refreshLayers();
    else if (item.id === "edit") onEdit?.();
    else if (item.id === "delete") onDelete?.();
  };
  const finishRename = (value?: string) => {
    setRenaming(false);
    if (value !== undefined) void view.rename(value);
  };

  return (
    <Stack direction="row" spacing={3} alignItems="center" sx={{ px: 6, pt: 5, pb: 4, minWidth: 0 }}>
      <MarkBlock kind="connection" connectionKind={connection.kind} />
      <Box sx={{ flex: 1, minWidth: 0 }}>
        <Stack direction="row" spacing={2} alignItems="center" sx={{ minWidth: 0 }}>
          {renaming ? (
            <RenameField name={connection.name} onDone={finishRename} />
          ) : (
            <Typography
              variant="subtitle1"
              fontWeight="fontWeightBold"
              noWrap
              onDoubleClick={canEdit ? () => setRenaming(true) : undefined}>
              {connection.name}
            </Typography>
          )}
          <StatusPill tone={live ? "primary" : "neutral"}>
            {t(live ? "connection_badge_live" : "connection_badge_copy")}
          </StatusPill>
        </Stack>
        <Typography variant="caption" color="text.secondary" component="div" noWrap>
          {meta}
        </Typography>
      </Box>
      <Stack direction="row" spacing={1} alignItems="center" sx={{ flexShrink: 0 }}>
        <PinButton pinned={connection.pinned} onToggle={() => void view.togglePinned()} />
        {audience && <AudienceChip audience={audience} onClick={share} />}
        {share && (
          <Button
            size="small"
            variant="outlined"
            startIcon={
              <Icon
                iconName={ICON_NAME.SHARE}
                style={{ fontSize: ICON_SIZE.medium }}
                htmlColor="currentColor"
              />
            }
            onClick={share}>
            {t("share")}
          </Button>
        )}
        <ContentKebab items={menuItems} onSelect={select} />
      </Stack>
    </Stack>
  );
};

/** What the focused layer is: its title, name, abstract and projections. */
const Details = ({
  description,
  focusedId,
  selected,
}: {
  description: ServiceDescription;
  focusedId: string | null;
  selected: string[];
}) => {
  const { t } = useTranslation("common");
  const live = description.mode === "live";
  const focus =
    serviceLayers(description).find((layer) => layer.name === focusedId) ??
    pickedLayers(description, selected)[0];
  if (!focus)
    return (
      <Typography variant="body2" color="text.secondary">
        {t(description.multiple ? "connect_service_pick_layers" : "connect_service_pick_layer")}
      </Typography>
    );
  return (
    <Stack spacing={2} sx={{ minWidth: 0 }}>
      <Stack direction="row" spacing={2} alignItems="baseline" sx={{ minWidth: 0 }}>
        <Typography variant="body1" fontWeight="fontWeightBold" noWrap>
          {focus.title}
        </Typography>
        <Typography variant="caption" color="text.secondary" noWrap>
          {focus.name}
        </Typography>
      </Stack>
      {focus.abstract && (
        <Typography variant="body2" color="text.secondary">
          {focus.abstract}
        </Typography>
      )}
      {focus.crs.length > 0 && (
        <Stack direction="row" spacing={3}>
          <Typography
            variant="caption"
            fontWeight="fontWeightMedium"
            color="text.secondary"
            sx={{ flexShrink: 0 }}>
            {t(live ? "connect_service_projections" : "connect_service_projection")}
          </Typography>
          <Typography variant="caption" sx={{ overflowWrap: "anywhere" }}>
            {live
              ? projectionSummary(focus.crs, (count) => t("connect_service_more_projections", { count }))
              : t("connect_service_reprojected", { crs: focus.crs[0] })}
          </Typography>
        </Stack>
      )}
    </Stack>
  );
};

/** The layers beside a Map and a Details tab; a WFS has no map before its features are copied. */
const LayerBrowser = ({
  controller,
  description,
}: {
  controller: ConnectionView;
  description: ServiceDescription;
}) => {
  const { t } = useTranslation("common");
  const theme = useTheme();
  const { view } = controller;
  const live = description.mode === "live";
  const [tab, setTab] = useState<"map" | "details">("map");
  const shown = live ? tab : "details";
  return (
    <Box sx={{ display: "flex", flexDirection: { xs: "column", md: "row" }, flex: 1, minHeight: 0 }}>
      <Box
        sx={{
          width: { xs: "100%", md: theme.spacing(100) },
          height: { xs: theme.spacing(80), md: "auto" },
          flexShrink: 0,
          minHeight: 0,
          borderRight: { md: `1px solid ${theme.palette.divider}` },
          borderBottom: { xs: `1px solid ${theme.palette.divider}`, md: "none" },
        }}>
        <ConnectLayerList
          description={description}
          selected={view.selected}
          focusedId={view.focusedId}
          onToggle={view.toggleLayer}
        />
      </Box>
      <Stack spacing={3} sx={{ flex: 1, minWidth: 0, minHeight: 0, p: 5 }}>
        {live && (
          <Tabs value={tab} onChange={(_, value) => setTab(value)} sx={{ minHeight: 0 }}>
            <Tab value="map" label={t("map")} />
            <Tab value="details" label={t("details")} />
          </Tabs>
        )}
        <Box sx={{ flex: 1, minHeight: 0, overflowY: "auto" }}>
          {shown === "map" ? (
            <ConnectPreview
              preview={view.preview}
              sourceKey={view.selected.join("\n")}
              bounds={selectionBounds(description, view.selected)}
            />
          ) : (
            <Details description={description} focusedId={view.focusedId} selected={view.selected} />
          )}
        </Box>
      </Stack>
    </Box>
  );
};

/** How many times a COG's details were read, for the key each read gets. */
let cogReads = 0;

/**
 * What the browser can preview of a COG it reads itself, from the file's details as the map's COG reader reads
 * them; `undefined` while they are read and without a COG address. The reader keeps every file it opened by its
 * address, a failed one too, so each read passes the address with a key of its own as a fragment, which no request
 * carries: a read that failed is not kept for the next one, nor for the address the map draws from once the file
 * can be drawn.
 */
const useCogPreview = (url: string | undefined): CogPreview | undefined => {
  const [preview, setPreview] = useState<{ url: string; preview: CogPreview }>();
  useEffect(() => {
    if (!url) return;
    let current = true;
    getCogMetadata(`${url}#preview-${++cogReads}`).then(
      (details) => current && setPreview({ url, preview: cogPreview(details) }),
      () => current && setPreview({ url, preview: cogPreview(null) })
    );
    return () => {
      current = false;
    };
  }, [url]);
  return url && preview?.url === url ? preview.preview : undefined;
};

/** A tile template or COG: the address is the layer, so there is only the preview. */
const DirectLayer = ({ controller, connection }: { controller: ConnectionView; connection: Connection }) => {
  const { t } = useTranslation("common");
  const theme = useTheme();
  // A COG the browser reads itself is drawn only once it knows it can draw it, fitted to the file; one GOAT's
  // server delivers comes as tiles.
  const preview = controller.view.preview;
  const cogUrl = preview && "cog" in preview ? preview.cog : undefined;
  const cog = useCogPreview(cogUrl);
  return (
    <Box
      sx={{
        display: "flex",
        flexDirection: { xs: "column", md: "row" },
        gap: 5,
        flex: 1,
        minHeight: 0,
        p: 5,
      }}>
      <Box sx={{ flex: 1, minHeight: theme.spacing(60) }}>
        {cogUrl ? (
          <ConnectPreview
            preview={cog?.kind === "draw" ? preview : undefined}
            sourceKey=""
            bounds={cog?.kind === "draw" ? cog.bounds : undefined}
            checking={!cog}
            note={cog?.kind === "unavailable" ? t("connect_service_cog_no_preview") : undefined}
          />
        ) : (
          <ConnectPreview preview={preview} sourceKey="" />
        )}
      </Box>
      <Stack spacing={3} sx={{ width: { xs: "100%", md: theme.spacing(75) }, flexShrink: 0 }}>
        <Typography variant="body2" color="text.secondary">
          {t(connection.kind === "cog" ? "connect_service_direct_cog" : "connect_service_direct_tiles")}
        </Typography>
        <Typography variant="caption" color="text.secondary" sx={{ overflowWrap: "anywhere" }}>
          {connection.url}
        </Typography>
      </Stack>
    </Box>
  );
};

const Centered = ({ children }: { children: ReactNode }) => (
  <Stack spacing={3} alignItems="center" justifyContent="center" sx={{ flex: 1, p: 8 }}>
    {children}
  </Stack>
);

/**
 * One connection, from its own description: the header, the failing banner, the layers with a preview, and the
 * name and folder the picked layers get. The frame's action adds them. Share, Edit address and sign-in, and Delete
 * show only when the host hands their handlers.
 */
const ConnectionViewBody = ({
  controller,
  readOnly,
  onShare,
  onEdit,
  onDelete,
}: {
  controller: ConnectionView;
  /** Opened only to look at: no name or folder for a layer. */
  readOnly?: boolean;
  onShare?: () => void;
  onEdit?: () => void;
  onDelete?: () => void;
}) => {
  const { t } = useTranslation("common");
  const theme = useTheme();
  const { view } = controller;
  const { connection, description } = view;
  if (!connection)
    return view.unavailable ? (
      <Centered>
        <Typography variant="body2" color="text.secondary" role="alert">
          {t("connection_unavailable")}
        </Typography>
      </Centered>
    ) : (
      <Box sx={{ flex: 1 }} />
    );

  const role = lastRoleSegment(connection.my_role ?? "");
  const canEdit = role === "owner" || role === "editor";
  const failing = connection.status === "failed" || connection.status === "needs_sign_in";
  const days = failingDays(connection);

  return (
    <Stack sx={{ flex: 1, minHeight: 0 }}>
      <Header
        controller={controller}
        connection={connection}
        onShare={onShare}
        onEdit={onEdit}
        onDelete={onDelete}
      />

      {(failing || (connection.delivery === "server" && connection.auth_kind === "none")) && (
        <Stack spacing={2} sx={{ px: 6, pb: 3 }}>
          {failing && (
            <Alert
              severity="warning"
              action={
                canEdit && onEdit ? (
                  <Button color="inherit" size="small" onClick={onEdit}>
                    {t("connection_edit_address")}
                  </Button>
                ) : undefined
              }>
              {tidy(
                t("connection_failing", {
                  count: days,
                  days,
                  detail: connection.status_detail ?? "",
                  projects: view.usage?.project_count ?? 0,
                  interpolation: PLAIN,
                })
              )}
            </Alert>
          )}
          {/* Drawn through GOAT without a sign-in: the browser could not load the service itself. */}
          {connection.delivery === "server" && connection.auth_kind === "none" && (
            <Alert severity="info">{t("connection_via_gateway")}</Alert>
          )}
        </Stack>
      )}

      <Box
        sx={{
          display: "flex",
          flexDirection: "column",
          flex: 1,
          minHeight: 0,
          borderTop: `1px solid ${theme.palette.divider}`,
        }}>
        {view.reading ? (
          <Centered>
            <CircularProgress size={theme.spacing(6)} />
            <Typography variant="body2" color="text.secondary">
              {t("connect_service_reading")}
            </Typography>
          </Centered>
        ) : view.status === "failed" && view.failure ? (
          <Centered>
            <Box role="alert" sx={{ maxWidth: theme.spacing(140) }}>
              <FailureText failure={view.failure} detail={view.failureDetail} kind={connection.kind} />
            </Box>
          </Centered>
        ) : description ? (
          <>
            {view.failure && (
              <Box role="alert" sx={{ px: 6, py: 3, borderBottom: `1px solid ${theme.palette.divider}` }}>
                <FailureText failure={view.failure} detail={view.failureDetail} kind={connection.kind} />
              </Box>
            )}
            {description.direct ? (
              <DirectLayer controller={controller} connection={connection} />
            ) : (
              <LayerBrowser controller={controller} description={description} />
            )}
          </>
        ) : null}
      </Box>

      <Stack
        direction={{ xs: "column", sm: "row" }}
        spacing={4}
        alignItems={{ xs: "stretch", sm: "flex-end" }}
        sx={{ px: 6, pt: 3.5, pb: 4, borderTop: `1px solid ${theme.palette.divider}` }}>
        {!readOnly && description && (
          <>
            <Box sx={{ width: { xs: "100%", sm: theme.spacing(90) } }}>
              <LabeledField
                id="connection-layer-name"
                label={t("layer_name")}
                value={view.name}
                onChange={(event) => view.setName(event.target.value)}
              />
            </Box>
            <Box>
              <Typography variant="body2" fontWeight="fontWeightBold" sx={{ display: "block", mb: 1.5 }}>
                {t("connect_service_save_to")}
              </Typography>
              <Box sx={{ height: theme.spacing(10), display: "flex", alignItems: "center" }}>
                <UploadDestinationPill
                  folders={view.folders}
                  selected={view.selectedFolder}
                  onSelect={view.setSelectedFolder}
                />
              </Box>
            </Box>
          </>
        )}
        <Box sx={{ flex: 1 }} />
        <Stack spacing={1} sx={{ maxWidth: { sm: theme.spacing(75) }, textAlign: { sm: "right" }, pb: 1 }}>
          {!readOnly && description?.multiple && view.selected.length > 1 && (
            <Typography variant="caption" color="text.secondary">
              {t("connect_service_combine", { count: view.selected.length })}
            </Typography>
          )}
          <Typography variant="caption" color="text.secondary">
            {t(view.footerKey)}
          </Typography>
        </Stack>
      </Stack>
    </Stack>
  );
};

export default ConnectionViewBody;
